#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
resource_mutator.py — 资源文件批量“指纹扰动”

目标：
- 在项目目录下仅对图片/音视频资源修改文件内容，使 MD5 变化；
- 同时更新文件修改时间（mtime）。

说明：
- 这里的“修改 MD5”通过在文件末尾追加一段标记字节实现。
- 该行为会改变文件二进制内容；极少数严格校验格式的资源可能受影响。
"""

from __future__ import annotations

import hashlib
import os
import secrets
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Sequence, Set

import reader


# 代码文件后缀：这些文件不作为“资源”处理
CODE_EXTS = {".h", ".m", ".mm", ".pch"}

# 仅处理这些资源后缀（用户要求：只修改图片 + 音视频）
TARGET_MEDIA_EXTS = {".png", ".jpg", ".jpeg", ".mp3", ".mp4"}

# 工具自身输出与缓存目录默认跳过，避免污染结果
DEFAULT_EXTRA_SKIP_DIRS = {"obf_out", ".cache"}


@dataclass
class MutateItem:
    path: str
    old_md5: str
    new_md5: str
    old_mtime: str
    new_mtime: str


@dataclass
class MutateResult:
    project_root: Path
    total_candidates: int
    changed: List[MutateItem]
    skipped: int


def _md5_of_file(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _fmt_mtime(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def _should_skip_dir(name: str, ignore_names: Set[str]) -> bool:
    if name in ignore_names:
        return True
    if name.startswith("."):
        return True
    if name.endswith(".framework"):
        return True
    return False


def _collect_resource_files(
    project_root: Path,
    ignore_names: Optional[Sequence[str]] = None,
) -> List[Path]:
    """
    收集图片/音视频资源候选。
    """
    root = project_root.resolve()
    merged = reader.merged_ignore_names(ignore_names)
    merged.update(DEFAULT_EXTRA_SKIP_DIRS)

    out: List[Path] = []
    for dirpath, dirnames, filenames in os.walk(root, topdown=True):
        dirnames[:] = [d for d in dirnames if not _should_skip_dir(d, merged)]
        base = Path(dirpath)
        for name in filenames:
            if name in merged:
                continue
            p = (base / name).resolve()
            suf = p.suffix.lower()
            if suf in CODE_EXTS:
                continue
            # 仅处理图片与音视频，其他资源不动（json/strings 等跳过）
            if suf not in TARGET_MEDIA_EXTS:
                continue
            # 跳过证书/txt 默认忽略规则（与 reader 一致）
            if reader._skip_file_basename(name, merged):  # type: ignore[attr-defined]
                continue
            out.append(p)

    out.sort()
    return out


def mutate_resources_md5_and_mtime(
    project_root: Path,
    *,
    ignore_names: Optional[Sequence[str]] = None,
    marker_prefix: bytes = b"\nOBF_MD5:",
) -> MutateResult:
    """
    批量修改资源文件：
    1) 末尾追加 marker（确保 md5 变化）
    2) touch 更新时间
    """
    root = project_root.resolve()
    candidates = _collect_resource_files(root, ignore_names=ignore_names)
    changed: List[MutateItem] = []
    skipped = 0

    for p in candidates:
        try:
            st_before = p.stat()
            old_mtime = _fmt_mtime(st_before.st_mtime)
            old_md5 = _md5_of_file(p)

            # 追加随机 marker，保证每次执行都会产生新 hash
            nonce = secrets.token_hex(8).encode("ascii")
            with p.open("ab") as f:
                f.write(marker_prefix + nonce)

            # 更新时间戳
            now = datetime.now().timestamp()
            os.utime(p, (now, now))

            st_after = p.stat()
            new_mtime = _fmt_mtime(st_after.st_mtime)
            new_md5 = _md5_of_file(p)
            if new_md5 == old_md5:
                skipped += 1
                continue

            rel = p.relative_to(root).as_posix()
            changed.append(
                MutateItem(
                    path=rel,
                    old_md5=old_md5,
                    new_md5=new_md5,
                    old_mtime=old_mtime,
                    new_mtime=new_mtime,
                )
            )
        except OSError:
            skipped += 1

    return MutateResult(
        project_root=root,
        total_candidates=len(candidates),
        changed=changed,
        skipped=skipped,
    )

