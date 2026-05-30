#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
wordbank.py — 混淆词库生成

需求要点：
- 每次执行都重新生成，并输出到项目根的 ``obf_out`` 目录。
- 输出 5 种风格词表（每行一个词，且不重复）：
  - img_words.txt：snake_case，2-5 个词
  - class_words.txt：PascalCase，1-3 个词（文件名也可沿用类名）
  - method_words.txt：camelCase，3-6 个词
  - property_words.txt：camelCase，2-5 个词
  - string_words.txt：camelCase，2-5 个词（strings key / json key 风格）

注意：
- 用户原文里「字符串key风格的词」写入 property_words.txt 可能是笔误；此实现写入 string_words.txt，
  避免覆盖 property_words.txt。
"""

from __future__ import annotations

import os
import random
import shutil
import sys
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Set, Tuple


# ---------------------------------------------------------------------------
# 词表（基础集合 + 扩充）
# ---------------------------------------------------------------------------


def _base_prefix_a() -> List[str]:
    # 用户给的 PREFIX_A + 扩充（尽量保持偏业务/工程语义）
    base = [
        "user",
        "account",
        "profile",
        "session",
        "member",
        "client",
        "device",
        "order",
        "payment",
        "wallet",
        "message",
        "notice",
        "alert",
        "report",
        "metric",
        "event",
        "action",
        "record",
        "history",
        "access",
        "auth",
        "login",
        "token",
        "secure",
        "policy",
        "config",
        "system",
        "remote",
        "local",
        "cache",
        "network",
        "request",
        "response",
        "route",
        "page",
        "view",
        "widget",
        "theme",
        "layout",
        "module",
        "content",
        "media",
        "image",
        "video",
        "audio",
        "stream",
        "upload",
        "download",
        "search",
        "filter",
        "market",
        "trade",
        "price",
        "product",
        "store",
        "cart",
        "coupon",
        "reward",
        "review",
        "social",
    ]
    extra = [
        "backup",
        "restore",
        "sync",
        "queue",
        "worker",
        "batch",
        "job",
        "task",
        "trace",
        "logger",
        "audit",
        "debug",
        "crash",
        "health",
        "monitor",
        "status",
        "feature",
        "flag",
        "experiment",
        "abtest",
        "segment",
        "group",
        "role",
        "permission",
        "privacy",
        "consent",
        "safety",
        "risk",
        "fraud",
        "limit",
        "quota",
        "throttle",
        "latency",
        "timeout",
        "retry",
        "circuit",
        "fallback",
        "profiled",
        "cacheline",
        "snapshot",
        "checkpoint",
        "delta",
        "diff",
        "merge",
        "patch",
        "schema",
        "index",
        "cursor",
        "cursoring",
        "cursorpos",
        "payload",
        "header",
        "cookie",
        "sessionid",
        "fingerprint",
        "signature",
        "digest",
        "hash",
        "salt",
        "nonce",
        "key",
        "secret",
        "vault",
        "keystore",
        "certificate",
        "endpoint",
        "gateway",
        "proxy",
        "router",
        "switch",
        "bridge",
        "adapter",
        "connector",
        "channel",
        "pipeline",
        "codec",
        "format",
        "encode",
        "decode",
        "compress",
        "decompress",
        "archive",
        "bundle",
        "package",
        "manifest",
        "resource",
        "asset",
        "catalog",
        "template",
        "render",
        "draw",
        "color",
        "font",
        "icon",
        "sprite",
        "thumb",
        "preview",
        "cover",
        "banner",
        "splash",
        "onboarding",
        "guide",
        "tour",
        "walkthrough",
        "rating",
        "feedback",
        "support",
        "help",
        "faq",
        "ticket",
        "chat",
        "call",
        "voice",
        "camera",
        "microphone",
        "album",
        "library",
        "playlist",
        "favorite",
        "bookmark",
        "follow",
        "like",
        "share",
        "comment",
        "reply",
        "thread",
        "topic",
        "tag",
        "label",
        "badge",
        "rank",
        "level",
        "score",
        "balance",
        "invoice",
        "refund",
        "charge",
        "billing",
        "checkout",
        "shipment",
        "delivery",
        "address",
        "location",
        "geo",
        "nearby",
        "map",
        "routeplan",
        "schedule",
        "calendar",
        "reminder",
        "alarm",
        "timer",
        "clock",
        "locale",
        "language",
        "timezone",
        "country",
        "region",
        "city",
        "formatting",
        "validator",
        "sanitize",
        "normalize",
        "transform",
        "convert",
        "compute",
        "aggregate",
        "summary",
        "stat",
        "analytics",
        "insight",
        "signal",
        "telemetry",
        "kpi",
        "dashboard",
        "experimenter",
        "cohort",
        "funnel",
        "retention",
        "activation",
        "engagement",
        "growth",
    ]
    return base + extra


def _base_prefix_b() -> List[str]:
    base = [
        "Core",
        "Info",
        "Meta",
        "Data",
        "State",
        "Scope",
        "Center",
        "Context",
        "Bridge",
        "Service",
        "Manager",
        "Provider",
        "Gateway",
        "Client",
        "Store",
        "Model",
        "Entry",
        "Record",
        "Policy",
    ]
    extra = [
        "Factory",
        "Builder",
        "Router",
        "Engine",
        "Kernel",
        "Module",
        "Layer",
        "Stack",
        "Pipeline",
        "Executor",
        "Scheduler",
        "Worker",
        "Daemon",
        "Monitor",
        "Tracker",
        "Observer",
        "Dispatcher",
        "Resolver",
        "Formatter",
        "Validator",
        "Serializer",
        "Decoder",
        "Encoder",
        "Compressor",
        "Archiver",
        "Indexer",
        "Registry",
        "Container",
        "Pool",
        "Queue",
        "Cache",
        "Session",
        "Profile",
        "Auth",
        "Security",
        "Crypto",
        "Audit",
        "Log",
        "Trace",
        "Metric",
        "Event",
        "Action",
        "Signal",
        "BridgeKit",
        "UIKit",
        "Net",
        "HTTP",
        "RPC",
        "Socket",
        "Stream",
        "Media",
        "Image",
        "Video",
        "Audio",
        "Search",
        "Filter",
        "Sort",
        "Option",
        "Config",
        "Feature",
        "Flag",
        "Experiment",
        "Cohort",
        "Growth",
        "Billing",
        "Payment",
        "Order",
        "Wallet",
        "Reward",
        "Coupon",
        "Storefront",
        "Catalog",
        "Inventory",
        "Shipping",
        "Delivery",
        "Support",
        "Help",
        "Feedback",
    ]
    return base + extra


def _base_middle_a() -> List[str]:
    base = [
        "sync",
        "fetch",
        "build",
        "parse",
        "track",
        "update",
        "create",
        "delete",
        "render",
        "resolve",
        "handle",
        "process",
        "notify",
        "verify",
        "validate",
        "format",
        "collect",
        "observe",
        "schedule",
        "dispatch",
        "manage",
        "refresh",
        "restore",
        "persist",
        "deliver",
        "prepare",
        "monitor",
        "compare",
        "convert",
        "select",
        "compute",
        "merge",
        "split",
        "upload",
        "download",
        "encrypt",
        "decode",
        "archive",
        "bundle",
        "trigger",
    ]
    extra = [
        "load",
        "save",
        "open",
        "close",
        "start",
        "stop",
        "pause",
        "resume",
        "restart",
        "reset",
        "clear",
        "flush",
        "warmup",
        "prefetch",
        "replay",
        "retry",
        "throttle",
        "debounce",
        "queue",
        "enqueue",
        "dequeue",
        "publish",
        "subscribe",
        "emit",
        "consume",
        "scan",
        "index",
        "lookup",
        "search",
        "filter",
        "sort",
        "rank",
        "group",
        "aggregate",
        "summarize",
        "diff",
        "patch",
        "migrate",
        "upgrade",
        "downgrade",
        "rollback",
        "backup",
        "snapshot",
        "checkpoint",
        "sign",
        "hash",
        "digest",
        "compress",
        "decompress",
        "encode",
        "decode64",
        "deserialize",
        "serialize",
        "marshal",
        "unmarshal",
        "sanitize",
        "normalize",
        "transform",
        "adapt",
        "bridge",
        "route",
        "forward",
        "proxy",
        "wrap",
        "unwrap",
        "bind",
        "unbind",
        "attach",
        "detach",
        "mount",
        "unmount",
        "register",
        "unregister",
        "install",
        "uninstall",
        "enable",
        "disable",
        "toggle",
        "lock",
        "unlock",
        "grant",
        "revoke",
        "authorize",
        "authenticate",
    ]
    return base + extra


def _base_middle_b() -> List[str]:
    base = [
        "Request",
        "Response",
        "Payload",
        "Result",
        "Status",
        "Context",
        "Config",
        "Policy",
        "State",
        "Record",
        "Session",
        "Profile",
        "History",
        "Message",
        "Action",
        "Route",
        "Filter",
        "Option",
        "Metric",
        "Signal",
    ]
    extra = [
        "Token",
        "Nonce",
        "Signature",
        "Digest",
        "Header",
        "Cookie",
        "Query",
        "Param",
        "Argument",
        "Cursor",
        "Page",
        "Limit",
        "Offset",
        "Vector",
        "Matrix",
        "Region",
        "Locale",
        "Format",
        "Schema",
        "Model",
        "Entity",
        "Item",
        "List",
        "Map",
        "Set",
        "Stack",
        "Queue",
        "Buffer",
        "Stream",
        "Blob",
        "File",
        "Asset",
        "Image",
        "Video",
        "Audio",
        "Text",
        "String",
        "Key",
        "Value",
        "Pair",
        "Tuple",
        "Error",
        "Exception",
        "Warning",
        "Trace",
        "Log",
        "Event",
        "Notice",
        "Alert",
        "Report",
        "Summary",
        "Detail",
        "Info",
        "Meta",
        "Core",
        "Layer",
        "Bridge",
        "Adapter",
        "Proxy",
        "Gateway",
        "Client",
        "Server",
        "Endpoint",
        "Channel",
        "Pipeline",
        "Task",
        "Job",
        "Worker",
        "Scheduler",
        "Monitor",
    ]
    return base + extra


def _base_suffix_a() -> List[str]:
    base = [
        "Manager",
        "Service",
        "Provider",
        "Controller",
        "Handler",
        "Coordinator",
        "Processor",
        "Resolver",
        "Builder",
        "Factory",
        "Repository",
        "Gateway",
        "Client",
        "Adapter",
        "Observer",
        "Dispatcher",
        "Validator",
        "Formatter",
        "Presenter",
        "Scheduler",
        "Registry",
        "Monitor",
        "Tracker",
        "Bridge",
        "Mediator",
        "Proxy",
        "Container",
        "Loader",
        "Parser",
        "Store",
        "Binder",
        "Router",
        "Engine",
        "Pipeline",
        "Center",
        "Context",
        "Session",
        "Module",
        "Helper",
        "Strategy",
    ]
    extra = [
        "Kernel",
        "Runtime",
        "Facade",
        "Delegate",
        "Datasource",
        "Interactor",
        "Usecase",
        "Gateway",
        "Orchestrator",
        "Aggregator",
        "Emitter",
        "Subscriber",
        "Publisher",
        "Notifier",
        "Reporter",
        "Logger",
        "Tracer",
        "Auditor",
        "Guard",
        "Shield",
        "Signer",
        "Encrypter",
        "Decrypter",
        "Hasher",
        "Compressor",
        "Archiver",
        "Indexer",
        "Searcher",
        "Filter",
        "Sorter",
        "Ranker",
        "Estimator",
        "Calculator",
        "Composer",
        "Mixer",
        "Splitter",
        "Merger",
        "Patcher",
        "Migrator",
        "Upgrader",
        "Downgrader",
        "Rollbacker",
        "Backuper",
        "Restorer",
        "Synchronizer",
        "Collector",
        "Sampler",
        "Profiler",
        "Meter",
        "Counter",
        "Timer",
        "Clock",
    ]
    return base + extra


def _base_suffix_b() -> List[str]:
    base = [
        "",
        "Core",
        "Impl",
        "Layer",
        "Group",
        "Node",
        "Unit",
        "Kit",
        "Hub",
        "Flow",
        "Stack",
        "Base",
        "Set",
        "Scope",
        "Link",
        "Chain",
        "Field",
        "View",
        "Zone",
    ]
    extra = [
        "Box",
        "Vault",
        "Space",
        "Room",
        "Dock",
        "Line",
        "Wire",
        "Pipe",
        "Edge",
        "Ring",
        "Grid",
        "Cloud",
        "Mesh",
        "Graph",
        "Tree",
        "Leaf",
        "Root",
        "Step",
        "Stage",
        "Phase",
        "Plan",
        "Play",
        "Track",
        "Stream",
        "Lane",
        "Route",
        "Gate",
        "Port",
        "Slot",
        "Page",
        "Panel",
        "Sheet",
        "Card",
        "Tab",
        "Cell",
        "Item",
        "Entry",
        "Record",
        "Index",
        "Cursor",
        "Token",
        "Key",
        "Value",
        "Blob",
        "File",
    ]
    return base + extra


def build_component_sets(min_size: int = 320) -> Tuple[List[str], List[str], List[str], List[str], List[str], List[str]]:
    """
    返回 6 个组件集合，且每个集合至少 min_size 个词（通过扩充与去重保证）。
    """
    def uniq(xs: Sequence[str]) -> List[str]:
        out: List[str] = []
        seen: Set[str] = set()
        for x in xs:
            x = x.strip()
            if not x or x in seen:
                continue
            seen.add(x)
            out.append(x)
        return out

    a = uniq(_base_prefix_a())
    b = uniq(_base_prefix_b())
    ma = uniq(_base_middle_a())
    mb = uniq(_base_middle_b())
    sa = uniq(_base_suffix_a())
    sb = uniq(_base_suffix_b())

    # 通过「派生词」补足数量：不改变语义风格（小写/首字母大写）
    def pad_lower(xs: List[str]) -> List[str]:
        if len(xs) >= min_size:
            return xs
        derived: List[str] = []
        for x in xs:
            derived.append(x + "x")
            derived.append("pre" + x)
            derived.append(x + "plus")
            derived.append(x + "kit")
        return uniq(xs + derived)[: max(min_size, len(xs))]

    def pad_title(xs: List[str]) -> List[str]:
        if len(xs) >= min_size:
            return xs
        derived: List[str] = []
        for x in xs:
            derived.append(x + "Plus")
            derived.append("Pre" + x)
            derived.append(x + "Kit")
            derived.append(x + "Hub")
        return uniq(xs + derived)[: max(min_size, len(xs))]

    a = pad_lower(a)
    b = pad_title(b)
    ma = pad_lower(ma)
    mb = pad_title(mb)
    sa = pad_title(sa)
    sb = pad_title(sb)

    # 最终确保 >= min_size（不足就继续用索引派生）
    def force(xs: List[str], title: bool) -> List[str]:
        if len(xs) >= min_size:
            return xs
        out = xs[:]
        i = 0
        while len(out) < min_size:
            base = xs[i % len(xs)]
            if title:
                out.append(f"{base}{i}X")
            else:
                out.append(f"{base}{i}x")
            i += 1
        return out

    a = force(a, False)
    b = force(b, True)
    ma = force(ma, False)
    mb = force(mb, True)
    sa = force(sa, True)
    sb = force(sb, True)
    return a, b, ma, mb, sa, sb


# ---------------------------------------------------------------------------
# 词风格格式化
# ---------------------------------------------------------------------------


def _camel(tokens: Sequence[str], first_upper: bool) -> str:
    if not tokens:
        return ""
    parts: List[str] = []
    for i, t in enumerate(tokens):
        if not t:
            continue
        if i == 0 and not first_upper:
            parts.append(t[:1].lower() + t[1:])
        else:
            parts.append(t[:1].upper() + t[1:])
    return "".join(parts)


def _snake(tokens: Sequence[str]) -> str:
    return "_".join([t.lower() for t in tokens if t])


def _pick_unique_words(
    rng: random.Random,
    target_count: int,
    min_tokens: int,
    max_tokens: int,
    token_pool: Sequence[str],
    formatter,
    *,
    exclude: Optional[Set[str]] = None,
) -> List[str]:
    """
    组合 token_pool 生成不重复的词。

    :param exclude: 额外排除集合（用于跨多次生成的“历史去重”）。
    """
    out: List[str] = []
    seen: Set[str] = set()
    banned = exclude or set()
    attempts = 0
    max_attempts = target_count * 200
    while len(out) < target_count and attempts < max_attempts:
        attempts += 1
        n = rng.randint(min_tokens, max_tokens)
        tokens = [rng.choice(token_pool) for _ in range(n)]
        w = formatter(tokens)
        if not w or w in seen or w in banned:
            continue
        seen.add(w)
        out.append(w)
    if len(out) < target_count:
        # 极端情况下（池太小或排除太多）用序号补齐，保证可用且不重复且不命中 exclude
        i = 0
        seed = out[0] if out else formatter([token_pool[0] if token_pool else "word"])
        while len(out) < target_count:
            base = out[len(out) % len(out)] if out else seed
            w = f"{base}{i}"
            if w not in seen and w not in banned:
                seen.add(w)
                out.append(w)
            i += 1
    return out


def _make_unique_after_prefix(
    rng: random.Random,
    words: Sequence[str],
    target_count: int,
    min_tokens: int,
    max_tokens: int,
    token_pool: Sequence[str],
    formatter,
    prefixer,
    global_banned: Set[str],
) -> List[str]:
    """
    前缀应用后做全局去重，并补齐到目标数量。
    """
    out: List[str] = []
    local_seen: Set[str] = set()

    def add(w: str) -> bool:
        if not w or w in local_seen or w in global_banned:
            return False
        local_seen.add(w)
        out.append(w)
        return True

    for w in words:
        add(w)

    attempts = 0
    max_attempts = target_count * 400
    while len(out) < target_count and attempts < max_attempts:
        attempts += 1
        candidate = prefixer(
            _pick_unique_words(
                rng,
                1,
                min_tokens,
                max_tokens,
                token_pool,
                formatter,
                exclude=global_banned | local_seen,
            )
        )[0]
        add(candidate)

    i = 0
    seed = out[0] if out else prefixer(["word"])[0]
    while len(out) < target_count:
        candidate = f"{seed}{i}"
        add(candidate)
        i += 1

    global_banned.update(out)
    return out


# ---------------------------------------------------------------------------
# 跨多次生成的去重缓存（SQLite）
# ---------------------------------------------------------------------------


def _cache_dir() -> Path:
    """
    使用用户可写缓存目录，避免打包 App 在只读 .app 内写入失败。
    """
    override = os.environ.get("OBJC_OBFUSCATOR_CACHE_DIR")
    if override:
        d = Path(override).expanduser()
    elif sys.platform == "darwin":
        d = Path.home() / "Library" / "Caches" / "ObjCObfuscator"
    else:
        cache_home = os.environ.get("XDG_CACHE_HOME")
        d = (Path(cache_home).expanduser() if cache_home else Path.home() / ".cache") / "ObjCObfuscator"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _legacy_cache_dir() -> Path:
    return Path(__file__).resolve().parent / ".cache"


def _wordbank_db_path(project_root: Path) -> Path:
    """
    每个工程根目录一份 db：避免不同工程互相污染（同名词在不同工程可重复使用）。
    """
    # 用绝对路径做稳定 key，防止不同工程同名目录冲突
    import hashlib

    key = str(project_root.resolve()).encode("utf-8")
    digest = hashlib.sha1(key).hexdigest()[:12]
    db_path = _cache_dir() / f"wordbank_{digest}.sqlite"

    legacy_path = _legacy_cache_dir() / db_path.name
    if not db_path.exists() and legacy_path.is_file():
        try:
            shutil.copy2(legacy_path, db_path)
        except OSError:
            pass

    return db_path


def clear_all_cache_files() -> int:
    """
    清理词库 SQLite 缓存文件，返回删除文件数。
    """
    removed = 0
    seen: Set[Path] = set()
    for cache_dir in (_cache_dir(), _legacy_cache_dir()):
        if not cache_dir.exists():
            continue
        for p in cache_dir.glob("wordbank_*.sqlite"):
            rp = p.resolve()
            if rp in seen:
                continue
            seen.add(rp)
            try:
                p.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def _connect_wordbank(project_root: Path) -> sqlite3.Connection:
    db = _wordbank_db_path(project_root)
    conn = sqlite3.connect(str(db))
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS used_words (
            kind TEXT NOT NULL,
            word TEXT NOT NULL,
            used_at TEXT NOT NULL,
            PRIMARY KEY (kind, word)
        )
        """
    )
    conn.commit()
    return conn


def load_used_words(project_root: Path, kind: str) -> Set[str]:
    """
    读取某类词表历史已使用的词（用于防止跨多次生成重复）。
    """
    project_root = project_root.resolve()
    conn = _connect_wordbank(project_root)
    cur = conn.execute("SELECT word FROM used_words WHERE kind = ?", (kind,))
    words = {row[0] for row in cur.fetchall()}
    conn.close()
    return words


def _apply_prefix_img(words: Sequence[str], prefix: str) -> List[str]:
    """snake_case 词前加 ``前缀_``。"""
    p = (prefix or "").strip().rstrip("_")
    if not p:
        return list(words)
    return [f"{p}_{w}" for w in words]


def _apply_prefix_class(words: Sequence[str], prefix: str) -> List[str]:
    """PascalCase：前缀首字母大写后直接与词拼接。"""
    p = (prefix or "").strip()
    if not p:
        return list(words)
    p = p[0].upper() + p[1:]
    return [p + w for w in words]


def _apply_prefix_camel(words: Sequence[str], prefix: str) -> List[str]:
    """camelCase：前缀首字母小写后直接与词拼接。"""
    p = (prefix or "").strip()
    if not p:
        return list(words)
    p = p[0].lower() + p[1:]
    return [p + w for w in words]


def record_used_words(project_root: Path, kind: str, words: Sequence[str]) -> None:
    """
    记录本次生成的词到 SQLite（下次生成会被排除）。
    """
    project_root = project_root.resolve()
    conn = _connect_wordbank(project_root)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn.executemany(
        "INSERT OR IGNORE INTO used_words(kind, word, used_at) VALUES (?, ?, ?)",
        [(kind, w, now) for w in words],
    )
    conn.commit()
    conn.close()


def generate_wordlists(
    project_root: Path,
    *,
    count_img: int = 1200,
    count_class: int = 1200,
    count_method: int = 1500,
    count_property: int = 1500,
    count_string: int = 1500,
    avoid_reuse_across_runs: bool = True,
    prefix_img: str = "",
    prefix_class: str = "",
    prefix_method: str = "",
    prefix_property: str = "",
    prefix_string: str = "",
) -> Path:
    """
    生成 5 份词库文件，写入 ``project_root/obf_out``，返回输出目录。

    ``prefix_*``：可选；生成后再拼到每条词前（img 为 ``前缀_词``，class 为首字母大写前缀 + 词，
    method/property/string 为首字母小写前缀 + 词）。
    """
    project_root = project_root.resolve()
    out_dir = project_root / "obf_out"
    out_dir.mkdir(parents=True, exist_ok=True)

    # 组件集合（每个 >= 320）
    prefix_a, prefix_b, middle_a, middle_b, suffix_a, suffix_b = build_component_sets(min_size=320)

    # 组装 token pool：同时支持小写 token 与 Title token
    lower_pool: List[str] = []
    title_pool: List[str] = []

    lower_pool.extend(prefix_a)
    lower_pool.extend(middle_a)
    lower_pool.extend([x[:1].lower() + x[1:] for x in prefix_b])
    lower_pool.extend([x[:1].lower() + x[1:] for x in middle_b])
    lower_pool.extend([x[:1].lower() + x[1:] for x in suffix_a])
    lower_pool.extend([x[:1].lower() + x[1:] for x in suffix_b if x])

    title_pool.extend(prefix_b)
    title_pool.extend(middle_b)
    title_pool.extend(suffix_a)
    title_pool.extend([x for x in suffix_b if x])

    # 随机源：每次运行不同
    rng = random.SystemRandom()

    # 跨多次生成去重：先读历史已用词，生成时排除；生成完成后写回 SQLite
    used_img = load_used_words(project_root, "img") if avoid_reuse_across_runs else set()
    used_class = load_used_words(project_root, "class") if avoid_reuse_across_runs else set()
    used_method = load_used_words(project_root, "method") if avoid_reuse_across_runs else set()
    used_property = load_used_words(project_root, "property") if avoid_reuse_across_runs else set()
    used_string = load_used_words(project_root, "string") if avoid_reuse_across_runs else set()
    global_used: Set[str] = set()
    if avoid_reuse_across_runs:
        global_used.update(used_img)
        global_used.update(used_class)
        global_used.update(used_method)
        global_used.update(used_property)
        global_used.update(used_string)

    img_words_raw = _pick_unique_words(rng, count_img, 2, 5, lower_pool, _snake, exclude=global_used)
    img_words = _make_unique_after_prefix(
        rng,
        _apply_prefix_img(img_words_raw, prefix_img),
        count_img,
        2,
        5,
        lower_pool,
        _snake,
        lambda words: _apply_prefix_img(words, prefix_img),
        global_used,
    )

    class_words_raw = _pick_unique_words(
        rng, count_class, 1, 3, title_pool, lambda ts: _camel(ts, True), exclude=global_used
    )
    class_words = _make_unique_after_prefix(
        rng,
        _apply_prefix_class(class_words_raw, prefix_class),
        count_class,
        1,
        3,
        title_pool,
        lambda ts: _camel(ts, True),
        lambda words: _apply_prefix_class(words, prefix_class),
        global_used,
    )

    method_words_raw = _pick_unique_words(
        rng, count_method, 3, 6, lower_pool, lambda ts: _camel(ts, False), exclude=global_used
    )
    method_words = _make_unique_after_prefix(
        rng,
        _apply_prefix_camel(method_words_raw, prefix_method),
        count_method,
        3,
        6,
        lower_pool,
        lambda ts: _camel(ts, False),
        lambda words: _apply_prefix_camel(words, prefix_method),
        global_used,
    )

    property_words_raw = _pick_unique_words(
        rng, count_property, 2, 5, lower_pool, lambda ts: _camel(ts, False), exclude=global_used
    )
    property_words = _make_unique_after_prefix(
        rng,
        _apply_prefix_camel(property_words_raw, prefix_property),
        count_property,
        2,
        5,
        lower_pool,
        lambda ts: _camel(ts, False),
        lambda words: _apply_prefix_camel(words, prefix_property),
        global_used,
    )

    string_words_raw = _pick_unique_words(
        rng, count_string, 2, 5, lower_pool, lambda ts: _camel(ts, False), exclude=global_used
    )
    string_words = _make_unique_after_prefix(
        rng,
        _apply_prefix_camel(string_words_raw, prefix_string),
        count_string,
        2,
        5,
        lower_pool,
        lambda ts: _camel(ts, False),
        lambda words: _apply_prefix_camel(words, prefix_string),
        global_used,
    )

    # 写文件（每行一个词，不重复）；文件头注释标明词库类型
    def _write_with_header(path: Path, kind: str, words: Sequence[str]) -> None:
        header = [
            f"# obfuscate wordbank type: {kind}",
            f"# generated_at: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            "# format: one word per line",
        ]
        path.write_text("\n".join(header) + "\n" + "\n".join(words) + "\n", encoding="utf-8")

    _write_with_header(out_dir / "img_words.txt", "image/media", img_words)
    _write_with_header(out_dir / "class_words.txt", "class/file", class_words)
    _write_with_header(out_dir / "method_words.txt", "method", method_words)
    _write_with_header(out_dir / "property_words.txt", "property", property_words)
    _write_with_header(out_dir / "string_words.txt", "string-key", string_words)

    if avoid_reuse_across_runs:
        record_used_words(project_root, "img", img_words)
        record_used_words(project_root, "class", class_words)
        record_used_words(project_root, "method", method_words)
        record_used_words(project_root, "property", property_words)
        record_used_words(project_root, "string", string_words)

    # 记录一份元信息，方便排查
    meta = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "counts": {
            "img_words": len(img_words),
            "class_words": len(class_words),
            "method_words": len(method_words),
            "property_words": len(property_words),
            "string_words": len(string_words),
        },
        "component_set_sizes": {
            "PREFIX_A": len(prefix_a),
            "PREFIX_B": len(prefix_b),
            "MIDDLE_A": len(middle_a),
            "MIDDLE_B": len(middle_b),
            "SUFFIX_A": len(suffix_a),
            "SUFFIX_B": len(suffix_b),
        },
        "avoid_reuse_across_runs": avoid_reuse_across_runs,
        "prefixes": {
            "img": (prefix_img or "").strip(),
            "class": (prefix_class or "").strip(),
            "method": (prefix_method or "").strip(),
            "property": (prefix_property or "").strip(),
            "string": (prefix_string or "").strip(),
        },
        "previously_used_counts": {
            "img": len(used_img),
            "class": len(used_class),
            "method": len(used_method),
            "property": len(used_property),
            "string": len(used_string),
        },
    }
    (out_dir / "wordbank_meta.json").write_text(
        __import__("json").dumps(meta, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    return out_dir
