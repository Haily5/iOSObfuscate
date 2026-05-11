#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
mapping_cache.py — 映射表双层缓存（内存 ≈ Redis + SQLite ≈ 持久化）

设计：
- **内存**：同一次进程内优先命中，读写最快。
- **SQLite**：落盘；进程重启后从库恢复并回填内存（等价于「Redis 未命中则查 SQL」）。
- **写入**：菜单 1/2 写出 .tab 后，同时 ``save`` → 更新内存 + UPSERT SQLite。
- **后续修改**（若你在内存中改 rows）：调用 ``sync_rows_to_sql`` 只把内存写回库（不自动改 .tab 文件）。

混淆阶段：``get_active_mapping()`` 返回用户最近一次在菜单 3 选定的映射；或业务侧直接 ``load`` / ``load_from_tab_file``。
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import sqlite3
import threading
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Set, Tuple

from reader import (
    MappingRow,
    dedupe_accessor_methods_vs_property_rows,
    read_mapping_tab,
    read_mapping_tab_has_change,
    read_mapping_tab_title,
)

# ---------------------------------------------------------------------------
# 常量与路径
# ---------------------------------------------------------------------------

Kind = Literal["media", "string", "code", "config", "resource"]

KIND_RESOURCE: Kind = "resource"
KIND_MEDIA: Kind = "media"
KIND_STRING: Kind = "string"
KIND_CODE: Kind = "code"
KIND_CONFIG: Kind = "config"

# SQLite 库文件位置：使用用户可写缓存目录，避免打包 App 在只读 .app 内写入失败。
def _legacy_sqlite_path() -> Path:
    return Path(__file__).resolve().parent / ".cache" / "mapping_snapshots.sqlite"


def _sqlite_path() -> Path:
    override = os.environ.get("OBJC_OBFUSCATOR_CACHE_DIR")
    if override:
        base = Path(override).expanduser()
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches" / "ObjCObfuscator"
    else:
        cache_home = os.environ.get("XDG_CACHE_HOME")
        base = (Path(cache_home).expanduser() if cache_home else Path.home() / ".cache") / "ObjCObfuscator"
    base.mkdir(parents=True, exist_ok=True)
    db_path = base / "mapping_snapshots.sqlite"

    legacy_path = _legacy_sqlite_path()
    if not db_path.exists() and legacy_path.is_file():
        try:
            shutil.copy2(legacy_path, db_path)
        except OSError:
            pass

    return db_path


# 内存：键为 (规范化项目根, kind)，值为快照 dict
_memory: Dict[Tuple[str, str], Dict[str, Any]] = {}
_lock = threading.Lock()

# 当前为「混淆」步骤选中的映射（菜单 3 设置）
_active: Optional[Dict[str, Any]] = None


# ---------------------------------------------------------------------------
# 序列化
# ---------------------------------------------------------------------------


def _rows_to_json(rows: List[MappingRow]) -> str:
    return json.dumps([asdict(r) for r in rows], ensure_ascii=False)


def _json_to_rows(s: str) -> List[MappingRow]:
    data = json.loads(s)
    return [MappingRow(**item) for item in data]


def _norm_project_root(p: Path) -> str:
    return str(p.resolve())


# ---------------------------------------------------------------------------
# SQLite
# ---------------------------------------------------------------------------


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(_sqlite_path()))
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS mapping_snapshots (
            project_root TEXT NOT NULL,
            kind TEXT NOT NULL,
            tab_path TEXT NOT NULL,
            title TEXT NOT NULL DEFAULT '',
            has_change INTEGER NOT NULL DEFAULT 0,
            rows_json TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (project_root, kind)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS mapping_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_root TEXT NOT NULL,
            kind TEXT NOT NULL,
            tab_path TEXT NOT NULL,
            title TEXT NOT NULL DEFAULT '',
            has_change INTEGER NOT NULL DEFAULT 0,
            rows_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    # 兼容旧表：若无 title 列则补齐
    cols = {r[1] for r in conn.execute("PRAGMA table_info(mapping_snapshots)").fetchall()}
    if "title" not in cols:
        conn.execute("ALTER TABLE mapping_snapshots ADD COLUMN title TEXT NOT NULL DEFAULT ''")
    if "has_change" not in cols:
        conn.execute("ALTER TABLE mapping_snapshots ADD COLUMN has_change INTEGER NOT NULL DEFAULT 0")
    conn.commit()
    return conn


# ---------------------------------------------------------------------------
# 对外 API
# ---------------------------------------------------------------------------


def _iso_now_local() -> str:
    """写入 SQLite / 展示的更新时间：本地时区 ISO8601。"""
    return datetime.now().astimezone().isoformat()


def save(
    project_root: Path,
    kind: Kind,
    rows: List[MappingRow],
    tab_path: Path,
    *,
    title: str = "",
) -> None:
    """
    写出 .tab 之后调用：同步到内存 + SQLite。

    :param kind: ``resource``（菜单 1）或 ``code``（菜单 2）。
    """
    key_root = _norm_project_root(project_root)
    tab_resolved = str(tab_path.resolve())
    now = _iso_now_local()
    payload = _rows_to_json(rows)
    has_change = 1 if any((r.change or "").strip() for r in rows) else 0

    snap = {
        "rows": rows,
        "tab_path": tab_resolved,
        "title": title,
        "has_change": has_change,
        "updated_at": now,
        "project_root": key_root,
        "kind": kind,
    }

    with _lock:
        _memory[(key_root, kind)] = snap
        conn = _connect()
        conn.execute(
            """
            INSERT OR REPLACE INTO mapping_snapshots
            (project_root, kind, tab_path, title, has_change, rows_json, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (key_root, kind, tab_resolved, title, has_change, payload, now),
        )
        conn.execute(
            """
            INSERT INTO mapping_history
            (project_root, kind, tab_path, title, has_change, rows_json, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (key_root, kind, tab_resolved, title, has_change, payload, now),
        )
        conn.commit()
        conn.close()


def load(project_root: Path, kind: Kind) -> Optional[Tuple[List[MappingRow], Path, str, str, bool]]:
    """
    加载某项目、某类映射：**先内存，未命中再 SQLite**，命中后回填内存。

    :return: ``(rows, tab_path, updated_at_iso, title, has_change)`` 或 ``None``。
    """
    key_root = _norm_project_root(project_root)
    key = (key_root, kind)

    with _lock:
        if key in _memory:
            s = _memory[key]
            rows = s["rows"]
            if kind == KIND_CODE:
                dedupe_accessor_methods_vs_property_rows(rows)
            return rows, Path(s["tab_path"]), s["updated_at"], s.get("title", ""), bool(s.get("has_change", 0))

        conn = _connect()
        cur = conn.execute(
            """
            SELECT rows_json, tab_path, updated_at, title, has_change
            FROM mapping_snapshots
            WHERE project_root = ? AND kind = ?
            """,
            (key_root, kind),
        )
        row = cur.fetchone()
        conn.close()

        if row is None:
            return None

        rows_json, tab_path, updated_at, title, has_change = row
        rows = _json_to_rows(rows_json)
        if kind == KIND_CODE:
            dedupe_accessor_methods_vs_property_rows(rows)
        snap = {
            "rows": rows,
            "tab_path": tab_path,
            "title": title,
            "has_change": has_change,
            "updated_at": updated_at,
            "project_root": key_root,
            "kind": kind,
        }
        _memory[key] = snap
        return rows, Path(tab_path), updated_at, title, bool(has_change)


def sync_rows_to_sql(project_root: Path, kind: Kind, rows: List[MappingRow]) -> bool:
    """
    仅在**内存中改动了 rows** 时调用：把新 rows 写回 SQLite（动态更新「库」）。

    若此前无快照（未 save / load 过），返回 False。
    ``tab_path`` 沿用上次扫描生成的 .tab 路径；``updated_at`` 刷新。
    """
    key_root = _norm_project_root(project_root)
    key = (key_root, kind)
    now = _iso_now_local()
    payload = _rows_to_json(rows)

    with _lock:
        tab_path: Optional[str] = None
        if key in _memory:
            tab_path = _memory[key]["tab_path"]
        else:
            conn = _connect()
            cur = conn.execute(
                "SELECT tab_path FROM mapping_snapshots WHERE project_root = ? AND kind = ?",
                (key_root, kind),
            )
            one = cur.fetchone()
            conn.close()
            if one is None:
                return False
            tab_path = one[0]

        _memory[key] = {
            "rows": rows,
            "tab_path": tab_path,
            "title": _memory[key]["title"] if key in _memory else "",
            "has_change": 1 if any((r.change or "").strip() for r in rows) else 0,
            "updated_at": now,
            "project_root": key_root,
            "kind": kind,
        }

        conn = _connect()
        conn.execute(
            """
            INSERT OR REPLACE INTO mapping_snapshots
            (project_root, kind, tab_path, title, has_change, rows_json, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (key_root, kind, tab_path, _memory[key].get("title", ""), _memory[key].get("has_change", 0), payload, now),
        )
        conn.execute(
            """
            INSERT INTO mapping_history
            (project_root, kind, tab_path, title, has_change, rows_json, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (key_root, kind, tab_path, _memory[key].get("title", ""), _memory[key].get("has_change", 0), payload, now),
        )
        conn.commit()
        conn.close()
    return True


def load_from_tab_file(tab_path: Path) -> List[MappingRow]:
    """直接解析任意 .tab 文件（不经内存/SQL 缓存）。"""
    return read_mapping_tab(tab_path.resolve())


def load_from_tab_file_with_title(tab_path: Path) -> Tuple[List[MappingRow], str]:
    """读取 .tab 的行与标题。"""
    p = tab_path.resolve()
    return read_mapping_tab(p), read_mapping_tab_title(p)


def save_from_tab_file(project_root: Path, kind: Kind, tab_path: Path) -> Tuple[List[MappingRow], str]:
    """
    直接从 .tab 文件加载并写入缓存（内存 + SQLite），返回 (rows, title)。
    """
    rows, title = load_from_tab_file_with_title(tab_path)
    save(project_root, kind, rows, tab_path, title=title)
    return rows, title


def list_snapshots(project_root: Path, kind: Kind) -> List[Dict[str, Any]]:
    """
    列出该项目/类型的所有历史 mapping（最新在前）。
    """
    root = _norm_project_root(project_root)
    conn = _connect()
    cur = conn.execute(
        """
        SELECT id, tab_path, title, has_change, updated_at
        FROM mapping_history
        WHERE project_root = ? AND kind = ?
        ORDER BY id DESC
        """,
        (root, kind),
    )
    rows = [
        {
            "id": r[0],
            "tab_path": r[1],
            "title": r[2],
            "has_change": bool(r[3]),
            "updated_at": r[4],
        }
        for r in cur.fetchall()
    ]
    conn.close()
    return rows


def load_snapshot_by_id(project_root: Path, kind: Kind, snapshot_id: int) -> Optional[Tuple[List[MappingRow], Path, str, str, bool]]:
    root = _norm_project_root(project_root)
    conn = _connect()
    cur = conn.execute(
        """
        SELECT rows_json, tab_path, updated_at, title, has_change
        FROM mapping_history
        WHERE id = ? AND project_root = ? AND kind = ?
        """,
        (snapshot_id, root, kind),
    )
    row = cur.fetchone()
    conn.close()
    if row is None:
        return None
    rows_json, tab_path, updated_at, title, has_change = row
    rows = _json_to_rows(rows_json)
    return rows, Path(tab_path), updated_at, title, bool(has_change)


def set_active_mapping(
    project_root: Optional[Path],
    kind: str,
    rows: List[MappingRow],
    source_label: str,
) -> None:
    """
    供「混淆」步骤读取：记录用户当前选用的映射来源说明。

    ``source_label`` 例如：``缓存:resource``、``文件:/path/to/x.tab``。
    """
    global _active
    _active = {
        "project_root": str(project_root.resolve()) if project_root else None,
        "kind": kind,
        "rows": rows,
        "source_label": source_label,
        "count": len(rows),
    }


def get_active_mapping() -> Optional[Dict[str, Any]]:
    """返回最近一次 ``set_active_mapping`` 的内容；若无则 None。"""
    return _active


def clear_active_mapping() -> None:
    global _active
    _active = None


def clear_all_cache_files() -> int:
    """
    清理 mapping sqlite 与内存缓存，返回删除文件数。
    """
    global _memory, _active
    _memory = {}
    _active = None
    n = 0
    seen: set[Path] = set()
    for p in (_sqlite_path(), _legacy_sqlite_path()):
        rp = p.resolve()
        if rp in seen:
            continue
        seen.add(rp)
        if p.exists():
            p.unlink()
            n += 1
    return n


def query_by_change(project_root: Path, obfuscated_name: str) -> List[Dict[str, Any]]:
    """
    按混淆后名字反查（只查当前项目 root 的最新 resource/code 快照）。
    """
    root = _norm_project_root(project_root)
    q = (obfuscated_name or "").strip()
    if not q:
        return []
    q_alt = f"\"{q}\"" if not (q.startswith("\"") and q.endswith("\"")) else q.strip("\"")

    results: List[Dict[str, Any]] = []
    for kind in (KIND_MEDIA, KIND_STRING, KIND_CODE, KIND_RESOURCE):
        loaded = load(project_root, kind)
        if loaded is None:
            continue
        rows, tab_path, updated_at, title, _has_change = loaded
        for r in rows:
            ch = (r.change or "").strip()
            if not ch:
                continue
            if ch == q or ch == q_alt:
                results.append(
                    {
                        "project_root": root,
                        "kind": kind,
                        "title": title,
                        "tab_path": str(tab_path),
                        "updated_at": updated_at,
                        "row": r,
                    }
                )
    return results


def query_by_name_or_change(project_root: Path, query: str) -> List[Dict[str, Any]]:
    """
    支持按原始 name 或混淆后 change 查询（只查当前项目 root 的最新快照）。
    """
    root = _norm_project_root(project_root)
    q = (query or "").strip()
    if not q:
        return []
    q_alt = f"\"{q}\"" if not (q.startswith("\"") and q.endswith("\"")) else q.strip("\"")

    results: List[Dict[str, Any]] = []
    seen: Set[Tuple[str, str, str, str]] = set()
    for kind in (KIND_MEDIA, KIND_STRING, KIND_CODE, KIND_RESOURCE):
        loaded = load(project_root, kind)
        if loaded is None:
            continue
        rows, tab_path, updated_at, title, _has_change = loaded
        for r in rows:
            ch = (r.change or "").strip()
            matched_by: List[str] = []
            if r.name == q or r.name == q_alt:
                matched_by.append("name")
            if ch and (ch == q or ch == q_alt):
                matched_by.append("change")
            if not matched_by:
                continue
            key = (kind, r.type, r.name, r.path)
            if key in seen:
                continue
            seen.add(key)
            results.append(
                {
                    "project_root": root,
                    "kind": kind,
                    "title": title,
                    "tab_path": str(tab_path),
                    "updated_at": updated_at,
                    "matched_by": "/".join(matched_by),
                    "row": r,
                }
            )
    return results
