#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
reader.py — 工程文件枚举与映射表生成（资源扫描 + libclang 代码符号扫描）

设计要点：
- 只处理用户指定的扩展名；输出列为 name / path / type / source / change。
- 代码侧使用 libclang 遍历 AST；对 Apple clang 17 需配合 clang==17.x Python 绑定。
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, FrozenSet, List, Optional, Sequence, Set, Tuple

# rich：终端高亮、面板、进度条
from rich.console import Console
from rich.panel import Panel
from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn, TimeElapsedColumn
from rich.text import Text

# libclang Python 绑定（版本需与 libclang.dylib 匹配）
try:
    from clang.cindex import Config, Cursor, CursorKind, Index
except ImportError:  # pragma: no cover - 运行环境未安装时由上层提示
    Config = None  # type: ignore
    Cursor = None  # type: ignore
    CursorKind = None  # type: ignore
    Index = None  # type: ignore


# ---------------------------------------------------------------------------
# 常量：扩展名与映射类型
# ---------------------------------------------------------------------------

# 资源：图片 / 音频 / 视频 / JSON / Xcode Localizable.strings（key 会单独成行）
RESOURCE_EXTS: Set[str] = {".png", ".jpg", ".jpeg", ".mp3", ".mp4", ".json", ".strings"}

# 代码：仅 Objective-C 相关源文件
CODE_EXTS: Set[str] = {".h", ".m", ".mm", ".pch"}

# 资源扩展名 -> 映射 type 列
RESOURCE_TYPE_BY_EXT: dict[str, str] = {
    ".png": "image",
    ".jpg": "image",
    ".jpeg": "image",
    ".mp3": "mp3",
    ".mp4": "mp4",
    ".json": "json",
    ".strings": "strings",
}

# 与 collect_extensions 合并使用的默认忽略「目录名 / 文件名」（不含路径，只比最后一段）
# 另见：凡目录名以 .framework 结尾的 bundle（如 Foo.framework）一律不进入；.txt / .cer 文件一律不收集。
DEFAULT_IGNORE_NAMES: FrozenSet[str] = frozenset(
    {
        ".git",
        ".svn",
        "DerivedData",
        "build",
        "Carthage",
        ".build",
        "node_modules",
        # 工具输出/缓存目录：避免把自身产物再次扫描进 mapping
        "obf_out",
        ".cache",
        # 常见资源目录名：不参与混淆扫描
        "txt",
        "cer",
    }
)

# 不参与混淆映射的文件后缀（证书、纯文本等）
DEFAULT_IGNORE_FILE_SUFFIXES: FrozenSet[str] = frozenset({".txt", ".cer"})

# 代码符号 type 列（libclang）
TYPE_INTERFACE = "interface"  # @interface 名称
TYPE_CLASS = "class"  # @implementation 关联的类名
TYPE_METHOD = "method"  # 实例/类方法选择子
TYPE_PROPERTY = "property"  # @property 名称
TYPE_STRING = "string"  # 字符串字面量（含 ObjC @"..."）

SOURCE_SCAN = "scan"  # 资源侧：纯扫描
SOURCE_CLANG = "clang"  # 代码侧：clang 解析

# Xcode Asset Catalog：*.imageset/Contents.json — name 为图集名（与 imageNamed:@"图集名" 一致）
TYPE_IMAGESET = "imageset"

# 代码侧其他常见符号类型（libclang）
TYPE_PROTOCOL = "protocol"  # @protocol
TYPE_ENUM = "enum"  # enum / NS_ENUM
TYPE_TYPEDEF = "typedef"  # typedef（常用于 NS_ENUM / block 等）
TYPE_CATEGORY = "category"  # @interface Foo (Bar)


# ---------------------------------------------------------------------------
# 数据行：对应 mapping 的一行
# ---------------------------------------------------------------------------


@dataclass
class MappingRow:
    """单行映射：name / path / type / source / change（change 默认可为空，供后续混淆填写）。"""

    name: str
    path: str  # 相对项目根的路径，使用 posix 风格
    type: str
    source: str
    change: str = ""

    def as_tab_fields(self) -> List[str]:
        """输出为 TSV 字段（制表符分隔）。"""
        return [self.name, self.path, self.type, self.source, self.change]


# ---------------------------------------------------------------------------
# 文件读取类：递归收集指定扩展名
# ---------------------------------------------------------------------------


def merged_ignore_names(user_extra: Optional[Sequence[str]] = None) -> Set[str]:
    """
    合并默认忽略名与用户输入；**Pods 始终忽略**；并与 DEFAULT_IGNORE_NAMES（含 txt、cer 等）合并。

    忽略名用于：遍历时若「目录名」或「文件名」与之**完全相等**则跳过（仅比较最后一段路径名）。
    此外 **\*.framework** 目录、**.txt / .cer** 后缀文件在 collect_extensions 内单独处理。
    """
    names: Set[str] = set(DEFAULT_IGNORE_NAMES)
    names.add("Pods")
    if user_extra:
        for raw in user_extra:
            s = (raw or "").strip()
            if s:
                names.add(s)
    return names


def _skip_directory(name: str, skip: Set[str]) -> bool:
    """是否不进入该子目录：忽略名单、隐藏目录、Xcode ``*.framework`` bundle。"""
    if name in skip:
        return True
    if name.startswith("."):
        return True
    if name.endswith(".framework"):
        return True
    return False


def _skip_file_basename(name: str, skip: Set[str]) -> bool:
    """是否跳过该文件：忽略名单命中，或后缀为 .txt / .cer（不参与混淆）。"""
    if name in skip:
        return True
    suf = Path(name).suffix.lower()
    if suf in DEFAULT_IGNORE_FILE_SUFFIXES:
        return True
    return False


class ProjectFileReader:
    """
    从项目根目录递归枚举符合条件的文件。

    典型用法：先实例化并传入根路径，再调用 collect_extensions。
    """

    def __init__(self, root: Path) -> None:
        # 解析为绝对路径，避免相对路径歧义
        self.root: Path = root.resolve()

    def collect_extensions(
        self,
        extensions: Set[str],
        *,
        ignore_names: Optional[Set[str]] = None,
    ) -> List[Path]:
        """
        收集 root 下所有后缀在 extensions 内的文件路径（绝对路径）。

        :param extensions: 后缀集合，例如 {'.m', '.h'}，建议带点、小写。
        :param ignore_names: 额外忽略的目录名/文件名（不含路径）；内部会与 DEFAULT_IGNORE_NAMES 及 Pods 合并。
        :return: 排序后的 Path 列表。
        """
        # None 与空集合均表示「仅默认 + Pods」；非空则追加用户指定的目录名/文件名
        skip = merged_ignore_names(list(ignore_names or []))
        exts = {e.lower() if e.startswith(".") else f".{e.lower()}" for e in extensions}
        found: List[Path] = []
        root = self.root
        if not root.is_dir():
            return found

        for dirpath, dirnames, filenames in os.walk(root, topdown=True):
            # 原地修改 dirnames：不进入忽略名、隐藏目录、以及 *.framework 包
            dirnames[:] = [d for d in dirnames if not _skip_directory(d, skip)]
            base = Path(dirpath)
            for name in filenames:
                if _skip_file_basename(name, skip):
                    continue
                p = base / name
                suf = p.suffix.lower()
                if suf in exts:
                    found.append(p.resolve())

        found.sort()
        return found

    def relative_posix(self, absolute_path: Path) -> str:
        """将绝对路径转为相对于项目根的 posix 相对路径字符串。"""
        try:
            return absolute_path.resolve().relative_to(self.root).as_posix()
        except ValueError:
            # 不在 root 下时退回 as_posix
            return absolute_path.as_posix()


# ---------------------------------------------------------------------------
# libclang：配置与 AST 遍历
# ---------------------------------------------------------------------------


def _candidate_libclang_paths() -> List[str]:
    """尝试随 app 携带的 libclang，再回退到 macOS 常见位置。"""
    paths: List[str] = []

    probe_roots = [
        Path(sys.executable).resolve().parent,
        Path(__file__).resolve().parent,
        Path.cwd(),
    ]
    for root in probe_roots:
        paths.extend(
            str(p)
            for p in (
                root / "libclang.dylib",
                root / "Resources" / "libclang.dylib",
                root / "Contents" / "Resources" / "libclang.dylib",
                root.parent / "Resources" / "libclang.dylib",
                root.parent / "MacOS" / "libclang.dylib",
            )
        )

    paths.extend([
        "/Library/Developer/CommandLineTools/usr/lib/libclang.dylib",
        "/Applications/Xcode.app/Contents/Developer/Toolchains/XcodeDefault.xctoolchain/usr/lib/libclang.dylib",
    ])

    seen: Set[str] = set()
    existing: List[str] = []
    for p in paths:
        if p not in seen and os.path.isfile(p):
            seen.add(p)
            existing.append(p)
    return existing


_LIBCLANG_LOCK = threading.Lock()
_LIBCLANG_CONFIGURED_PATH: Optional[str] = None


def configure_libclang(lib_path: Optional[str] = None) -> str:
    """
    设置 libclang 动态库路径；必须在创建 Index 之前调用。

    :param lib_path: 显式路径；为空则自动探测。
    :return: 实际使用的库路径。
    :raises RuntimeError: 无法找到 libclang 或绑定未安装。
    """
    if Config is None:
        raise RuntimeError("未安装 clang Python 绑定，请执行: pip install clang==17.0.6（与系统 libclang 主版本一致）")

    # clang.cindex 仅允许在首次真正使用 libclang 前 set_library_file。
    # 同进程二次调用时如果再 set 会抛异常，因此这里做一次性保护。
    with _LIBCLANG_LOCK:
        global _LIBCLANG_CONFIGURED_PATH

        # 若当前进程已配置过，直接复用，避免重复 set_library_file 触发异常。
        if _LIBCLANG_CONFIGURED_PATH and os.path.isfile(_LIBCLANG_CONFIGURED_PATH):
            return _LIBCLANG_CONFIGURED_PATH

        candidates: List[str] = []
        if lib_path and os.path.isfile(lib_path):
            candidates.append(lib_path)
        candidates.extend(_candidate_libclang_paths())

        for p in candidates:
            try:
                Config.set_library_file(p)
                _LIBCLANG_CONFIGURED_PATH = p
                return p
            except Exception as e:  # noqa: BLE001
                msg = str(e)
                # 若 libclang 已在更早处被加载，继续复用当前已加载实例。
                if "library file must be set before before using any other functionalities in libclang" in msg:
                    _LIBCLANG_CONFIGURED_PATH = p
                    return p
                continue

    raise RuntimeError(
        "未找到 libclang.dylib。请安装 Xcode 或 Command Line Tools，"
        "或通过环境变量 OBFUSCATE_LIBCLANG 指定库路径。"
    )


def _clang_default_args() -> List[str]:
    """
    解析用的额外参数：Objective-C ARC + Apple SDK（若可用）。

    无 SDK 时仍可能产生诊断，但多数工程符号仍可遍历。
    """
    args: List[str] = ["-fobjc-arc"]
    if sys.platform == "darwin":
        # iOS 工程优先用 iPhoneSimulator / iPhoneOS SDK；否则会落到 macOS SDK 导致 UIKit 找不到。
        sdk_candidates = [
            ["xcrun", "--sdk", "iphonesimulator", "--show-sdk-path"],
            ["xcrun", "--sdk", "iphoneos", "--show-sdk-path"],
            ["xcrun", "--show-sdk-path"],
        ]
        for cmd in sdk_candidates:
            try:
                sdk = subprocess.check_output(
                    cmd,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=10,
                ).strip()
                if sdk and os.path.isdir(sdk):
                    args.extend(["-isysroot", sdk])
                    break
            except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired):
                continue
    return args


def _parse_language_args(file_path: Path) -> List[str]:
    """按扩展名选择 -x 语言，使 .h / .pch 按 Objective-C 头解析。"""
    suf = file_path.suffix.lower()
    if suf in (".h", ".pch"):
        return ["-x", "objective-c-header"]
    if suf == ".mm":
        return ["-x", "objective-c++"]
    return ["-x", "objective-c"]


def _safe_cursor_kind(cursor: Cursor) -> Optional[CursorKind]:
    """部分游标 kind 在绑定与库版本不完全一致时会抛 ValueError，需兜底。"""
    try:
        return cursor.kind
    except ValueError:
        return None


def _resolved_file_path(cursor: Cursor) -> Optional[Path]:
    """游标所在文件路径；无文件（如翻译单元根）时返回 None。"""
    loc = cursor.location
    if loc.file is None:
        return None
    try:
        return Path(loc.file.name).resolve()
    except OSError:
        return Path(os.path.normpath(loc.file.name))


def _prune_foreign_file(cursor: Cursor, main_file: Path) -> bool:
    """
    若游标已落在「非当前源文件」中，返回 True 表示应剪枝（不再向下遍历）。

    根节点等 location.file 为 None 时不剪枝，以便进入主文件里的声明。
    """
    p = _resolved_file_path(cursor)
    if p is None:
        return False
    try:
        return p != main_file.resolve()
    except OSError:
        return os.path.normpath(p) != os.path.normpath(str(main_file))


def _record_cursor_in_main_file(cursor: Cursor, main_file: Path) -> bool:
    """是否应对该游标生成映射行（必须属于主文件）。"""
    p = _resolved_file_path(cursor)
    if p is None:
        return False
    try:
        return p == main_file.resolve()
    except OSError:
        return os.path.normpath(p) == os.path.normpath(str(main_file))


def _collect_property_names(cursor: Cursor, main_file: Path) -> Set[str]:
    """遍历 AST，仅统计主文件内的 @property 名称（用于过滤隐式 getter/setter）。"""
    names: Set[str] = set()

    def walk(c: Cursor) -> None:
        if _prune_foreign_file(c, main_file):
            return
        if _record_cursor_in_main_file(c, main_file):
            k = _safe_cursor_kind(c)
            if k == CursorKind.OBJC_PROPERTY_DECL:
                s = c.spelling or ""
                if s:
                    names.add(s)
        for ch in c.get_children():
            walk(ch)

    walk(cursor)
    return names


def _is_property_accessor_method(selector: str, property_names: Set[str]) -> bool:
    """
    判断 ObjC 方法选择子是否为某 @property 的隐式 getter 或 setter。

    - getter 通常与属性同名（如 title）。
    - setter 形如 setTitle:（首字母大写拼接在 set 之后）。
    """
    if not selector:
        return False
    if selector in property_names:
        return True
    if not (selector.startswith("set") and selector.endswith(":") and len(selector) > 4):
        return False
    rest = selector[3:-1]  # 如 Title
    if not rest:
        return False
    derived = rest[0].lower() + rest[1:]  # title
    return derived in property_names


def _objc_file_stem_for_property_dedupe(rel: str) -> str:
    """
    将路径映射到「主类」stem，用于把 .h / .m / Foo+Cat.m 与同一类的 @property 对齐。
    例：NovelaBaseViewController.h、NovelaBaseViewController.m、NovelaBaseViewController+Foo.m → NovelaBaseViewController
    """
    stem = Path(rel).stem
    if "+" in stem:
        return stem.split("+", 1)[0]
    return stem


def dedupe_accessor_methods_vs_property_rows(rows: List[MappingRow]) -> int:
    """
    全项目行合并后：若某「主类 stem」下已有 @property，则删除同 stem 下与之同名的 getter/setter method 行。

    背景：libclang 按文件扫描时，.m 内看不到仅在 .h 里声明的 @property，自定义 getter 会被记成 method；
    合并 .h 与 .m 的结果后去重，只保留 property 行（与单文件内跳过隐式 getter 的策略一致）。
    返回删除的 method 行数。
    """
    by_stem: dict[str, Set[str]] = {}
    for r in rows:
        if r.type != TYPE_PROPERTY or not r.name:
            continue
        st = _objc_file_stem_for_property_dedupe(r.path)
        by_stem.setdefault(st, set()).add(r.name)

    if not by_stem:
        return 0

    kept: List[MappingRow] = []
    removed = 0
    for r in rows:
        if r.type != TYPE_METHOD:
            kept.append(r)
            continue
        sel = r.name or ""
        st = _objc_file_stem_for_property_dedupe(r.path)
        pnames = by_stem.get(st)
        if pnames and _is_property_accessor_method(sel, pnames):
            removed += 1
            continue
        kept.append(r)
    rows[:] = kept
    return removed


class ClangCodeScanner:
    """
    使用 libclang 扫描单个源文件，提取 interface / class / method / property / string。

    实例化前会配置 libclang；同一 Index 可复用多次 parse。
    """

    def __init__(self, project_root: Path, libclang: Optional[str] = None) -> None:
        self.root = project_root.resolve()
        path = os.environ.get("OBFUSCATE_LIBCLANG") or libclang
        self._lib_path = configure_libclang(path)
        self._index = Index.create()
        self._base_args = _clang_default_args()

    def scan_file(self, absolute_path: Path) -> List[MappingRow]:
        """
        解析单个文件，返回 MappingRow 列表（path 为相对 project_root 的 posix）。

        :param absolute_path: 磁盘上的绝对路径。
        """
        rel = ProjectFileReader(self.root).relative_posix(absolute_path)
        lang = _parse_language_args(absolute_path)
        args = lang + self._base_args

        # 从磁盘读取源文件内容；parse 的 path 参数用于诊断中的文件名显示
        try:
            src_bytes = absolute_path.read_bytes()
        except OSError:
            return []

        tu = self._index.parse(
            str(absolute_path),
            args=args,
            options=0,
            unsaved_files=[(str(absolute_path), src_bytes)],
        )

        main_file = absolute_path.resolve()

        rows: List[MappingRow] = []
        seen: Set[Tuple[str, str, str]] = set()
        property_names = _collect_property_names(tu.cursor, main_file)

        def add_row(name: str, typ: str) -> None:
            if not name:
                return
            key = (name, rel, typ)
            if key in seen:
                return
            seen.add(key)
            rows.append(MappingRow(name=name, path=rel, type=typ, source=SOURCE_CLANG))

        def walk(cursor: Cursor) -> None:
            # 剪枝：不进入 #import 展开后的系统头文件 AST
            if _prune_foreign_file(cursor, main_file):
                return

            kind = _safe_cursor_kind(cursor)
            if kind is None:
                for ch in cursor.get_children():
                    walk(ch)
                return

            # 仅记录属于当前 .m/.h 文件的符号
            if not _record_cursor_in_main_file(cursor, main_file):
                for ch in cursor.get_children():
                    walk(ch)
                return

            # @interface Foo
            if kind == CursorKind.OBJC_INTERFACE_DECL:
                add_row(cursor.spelling or "", TYPE_INTERFACE)
            # @implementation Foo
            elif kind == CursorKind.OBJC_IMPLEMENTATION_DECL:
                add_row(cursor.spelling or "", TYPE_CLASS)
            # @protocol Foo
            elif kind == CursorKind.OBJC_PROTOCOL_DECL:
                add_row(cursor.spelling or "", TYPE_PROTOCOL)
            # @interface Foo (Bar)  —— ObjC category
            elif kind == CursorKind.OBJC_CATEGORY_DECL:
                add_row(cursor.spelling or "", TYPE_CATEGORY)
            # enum Foo / NS_ENUM(...) —— 仅记录声明名；匿名 enum 可能为空
            elif kind == CursorKind.ENUM_DECL:
                add_row(cursor.spelling or "", TYPE_ENUM)
            # typedef Foo —— 仅记录 typedef 的名字（常见于 NS_ENUM / block）
            elif kind == CursorKind.TYPEDEF_DECL:
                add_row(cursor.spelling or "", TYPE_TYPEDEF)
            # @property
            elif kind == CursorKind.OBJC_PROPERTY_DECL:
                add_row(cursor.spelling or "", TYPE_PROPERTY)
            # 方法：跳过 @property 自动生成的 getter/setter，避免与 property 行重复
            elif kind in (CursorKind.OBJC_INSTANCE_METHOD_DECL, CursorKind.OBJC_CLASS_METHOD_DECL):
                sel = cursor.spelling or ""
                if sel and not _is_property_accessor_method(sel, property_names):
                    add_row(sel, TYPE_METHOD)
            # 字符串字面量（C/ObjC）
            elif kind == CursorKind.STRING_LITERAL:
                lit = cursor.spelling or ""
                if lit:
                    add_row(lit, TYPE_STRING)

            for ch in cursor.get_children():
                walk(ch)

        walk(tu.cursor)
        return rows


# ---------------------------------------------------------------------------
# 资源行构建
# ---------------------------------------------------------------------------


def xcasset_imageset_symbol_for_contents_json(path: Path) -> Optional[str]:
    """
    若 ``path`` 为 ``…/某图集名.imageset/Contents.json``，返回图集名（与 ObjC 中 ``@"某图集名"`` 一致）。

    普通工程里的 ``Contents.json``（非 .imageset 下）返回 None，仍按文件名 ``Contents.json`` 处理。
    """
    if path.name != "Contents.json":
        return None
    parent_name = path.parent.name
    suffix = ".imageset"
    if not parent_name.endswith(suffix):
        return None
    stem = parent_name[: -len(suffix)]
    return stem if stem else None


def parse_strings_file_keys(path: Path) -> List[str]:
    """
    解析 Xcode 风格的 Localizable.strings：每行 ``"key" = "value";``，key 记入映射 name。

    - 忽略空行与 ``//`` 单行注释（含 ``//MARK:``）。
    - 编码优先 UTF-8（含 BOM）；失败时尝试 UTF-16（旧工程偶见）。
    """
    try:
        raw = path.read_bytes()
    except OSError:
        return []
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = raw.decode("utf-16")
        except UnicodeDecodeError:
            text = raw.decode("utf-8", errors="replace")

    keys: List[str] = []
    for line in text.splitlines():
        line_strip = line.strip()
        if not line_strip or line_strip.startswith("//"):
            continue
        # 仅匹配行首的 "key" = ，避免误匹配 value 中的引号
        m = re.match(r'^"((?:[^"\\]|\\.)*)"\s*=\s*', line_strip)
        if not m:
            continue
        raw_key = m.group(1)
        # 常见转义：\" \\ \n
        raw_key = raw_key.replace('\\"', '"').replace("\\\\", "\\").replace("\\n", "\n")
        if raw_key:
            keys.append(raw_key)
    return keys


def build_resource_mapping_rows(reader: ProjectFileReader, paths: Sequence[Path]) -> List[MappingRow]:
    """
    将扫描到的资源路径转为映射行。

    普通资源：一行对应一个文件（name 为文件名）。
    ``.strings``：每个本地化 key 单独一行，type 为 ``strings``，name 为 key 字符串。

    **Asset Catalog 图片集**（``…/Name.imageset/Contents.json``）：
    - ``name`` 为 **图集名** ``Name``（与 ``[UIImage imageNamed:@"Name"]`` / ``@"Name"`` 一致），不再使用 ``Contents.json`` 作 name。
    - ``path`` 仍指向 **Contents.json** 文件，混淆阶段据此修改 JSON 内 ``filename`` 等字段，并同步重命名同级位图、
      以及 ``Name.imageset`` 目录；代码侧替换 ``@"Name"`` 为 ``@"change"``。
    """
    rows: List[MappingRow] = []
    for p in paths:
        rel = reader.relative_posix(p)
        ext = p.suffix.lower()
        if ext == ".strings":
            for key in parse_strings_file_keys(p):
                rows.append(
                    MappingRow(name=key, path=rel, type="strings", source=SOURCE_SCAN)
                )
        elif ext == ".json":
            sym = xcasset_imageset_symbol_for_contents_json(p)
            if sym is not None:
                rows.append(
                    MappingRow(name=sym, path=rel, type=TYPE_IMAGESET, source=SOURCE_SCAN)
                )
            else:
                typ = RESOURCE_TYPE_BY_EXT.get(ext, ext.lstrip("."))
                rows.append(
                    MappingRow(
                        name=p.name,
                        path=rel,
                        type=typ,
                        source=SOURCE_SCAN,
                    )
                )
        else:
            typ = RESOURCE_TYPE_BY_EXT.get(ext, ext.lstrip("."))
            rows.append(
                MappingRow(
                    name=p.name,
                    path=rel,
                    type=typ,
                    source=SOURCE_SCAN,
                )
            )
    return rows


# ---------------------------------------------------------------------------
# 写入 mapping 文件（TSV + 注释头）
# ---------------------------------------------------------------------------


def default_obf_output_dir_name() -> str:
    """默认输出目录名：项目根下的 ``obf_out``（所有 tab 统一放此目录下）。"""
    return "obf_out"


def project_folder_name(root: Path) -> str:
    """取项目根目录文件名片段，作为默认文件名前缀。"""
    return root.resolve().name or "project"


def write_mapping_tab(
    output_path: Path,
    rows: Sequence[MappingRow],
    *,
    title: str = "Obfuscate mapping",
    extra_meta: Optional[Dict[str, str]] = None,
) -> None:
    """
    写入制表符分隔文件；顶部为多行 # 注释说明列含义，便于人工阅读与后续工具解析。

    :param output_path: 输出文件路径（父目录需存在或随后创建）。
    :param rows: 数据行。
    :param title: 文件头标题说明。
    :param extra_meta: 可选文件级元数据，写为 ``# meta\t<key>\t<value>`` 注释行。
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    lines: List[str] = []
    has_change = any((r.change or "").strip() for r in rows)
    meta = dict(extra_meta or {})
    # 未显式传入时，尽量保留原文件的 meta（避免重写 tab 时丢失前缀等配置）
    if not meta and output_path.is_file():
        try:
            meta = read_mapping_tab_meta(output_path)
        except Exception:
            meta = {}
    # 文件级注释：说明格式与列含义（用户需求：每一列有注释）
    lines.append(f"# {title}")
    lines.append("# 列说明（从左到右，字段之间为 Tab）：")
    lines.append("#   name   — 读取到的符号或文件名（类名、方法选择子、属性名、字符串字面量、资源文件名等）")
    lines.append("#   path   — 相对项目根的路径（posix）")
    lines.append(
        "#   type   — image | mp3 | mp4 | json | imageset | strings | interface | class | protocol | category | enum | typedef | method | string | property"
    )
    lines.append(
        "#          imageset：*.imageset/Contents.json；name 为图集名（与 @\"图集名\" 一致），path 指向 Contents.json"
    )
    lines.append("#   source — scan 表示资源扫描；clang 表示 libclang 解析")
    lines.append("#   change — 混淆后的目标名（生成时为空，供后续填写）")
    lines.append(f"# has_change\t{1 if has_change else 0}")
    if meta:
        for k in sorted(meta.keys()):
            key = (k or "").strip()
            if not key:
                continue
            val = str(meta[k] if meta[k] is not None else "").replace("\t", " ").strip()
            lines.append(f"# meta\t{key}\t{val}")
    lines.append("#")
    lines.append("# name\tpath\ttype\tsource\tchange")
    header = MappingRow(name="name", path="path", type="type", source="source", change="change")
    lines.append("\t".join(header.as_tab_fields()))
    for r in rows:
        lines.append("\t".join(r.as_tab_fields()))

    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def read_mapping_tab(path: Path) -> List[MappingRow]:
    """
    从 write_mapping_tab 写出的 TSV 读回 ``MappingRow`` 列表（忽略 ``#`` 注释行与表头行）。

    用于：用户指定历史 .tab 文件、或从磁盘恢复与 SQLite 同步的数据。
    """
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return []

    rows: List[MappingRow] = []
    for line in text.splitlines():
        line = line.rstrip("\r\n")
        if not line or line.startswith("#"):
            continue
        # 跳过列名表头（无 # 前缀）
        if line.startswith("name\t") and "\tpath\t" in line[:48]:
            continue
        parts = line.split("\t", 4)
        if len(parts) != 5:
            continue
        name, pth, typ, src, chg = parts
        rows.append(MappingRow(name=name, path=pth, type=typ, source=src, change=chg))
    dedupe_accessor_methods_vs_property_rows(rows)
    return rows


def read_mapping_tab_meta(path: Path) -> Dict[str, str]:
    """
    读取 mapping 文件中的文件级元信息（``# meta\\tkey\\tvalue``）。
    不存在或读取失败时返回空 dict。
    """
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return {}
    out: Dict[str, str] = {}
    for line in text.splitlines():
        s = line.strip()
        if not s.startswith("# meta\t"):
            continue
        parts = s[1:].strip().split("\t", 2)
        if len(parts) < 3:
            continue
        _, key, value = parts
        key = key.strip()
        if not key:
            continue
        out[key] = value.strip()
    return out


def read_mapping_tab_title(path: Path) -> str:
    """
    读取 mapping 文件标题：取第一行 ``# ...`` 的文本；读取失败时返回空字符串。
    """
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return ""
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("#"):
            return s.lstrip("#").strip()
        break
    return ""


def read_mapping_tab_has_change(path: Path) -> bool:
    """
    读取 mapping 的 has_change 元信息；无该行时按数据行推断。
    """
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return False
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("# has_change"):
            return s.endswith("\t1") or s.endswith(" 1")
    rows = read_mapping_tab(path)
    return any((r.change or "").strip() for r in rows)


# ---------------------------------------------------------------------------
# 炫酷单行展示：资源 / 代码文件列表与符号统计
# ---------------------------------------------------------------------------


def _truncate(s: str, max_len: int = 72) -> str:
    if len(s) <= max_len:
        return s
    return s[: max_len - 1] + "…"


def _resource_line_type_tag(rel_path: str) -> str:
    """终端标签：与 build_resource_mapping_rows 中 type 语义一致。"""
    p = Path(rel_path)
    if p.name == "Contents.json" and p.parent.name.endswith(".imageset"):
        return TYPE_IMAGESET
    ext = p.suffix.lower()
    return RESOURCE_TYPE_BY_EXT.get(ext, ext.lstrip(".") or "?")


def render_resource_file_line(
    console: Console,
    index: int,
    total: int,
    rel_path: str,
    *,
    strings_key_count: Optional[int] = None,
) -> None:
    """单行展示一个资源文件：序号、进度、路径、类型标签；``.strings`` 可显示解析出的 key 数量。"""
    tag = _resource_line_type_tag(rel_path)
    t = Text()
    t.append(f"[{index:>5}/{total}] ", style="dim")
    t.append(f"[{tag:^8}]", style="bold cyan")
    if strings_key_count is not None:
        t.append(f" keys={strings_key_count:>4} ", style="green")
    sym = xcasset_imageset_symbol_for_contents_json(Path(rel_path))
    if sym is not None:
        t.append(f' @"{sym}" ', style="dim green")
    if strings_key_count is not None:
        tw = 80
    elif sym is not None:
        tw = 72
    else:
        tw = 90
    t.append(" │ ", style="dim")
    t.append(_truncate(rel_path, tw), style="white")
    console.print(t)


def render_code_file_line(console: Console, index: int, total: int, rel_path: str, symbol_count: int) -> None:
    """单行展示代码文件及该文件解析到的符号数量。"""
    t = Text()
    t.append(f"[{index:>5}/{total}] ", style="dim")
    t.append("[.objc]", style="bold magenta")
    t.append(f" sym={symbol_count:>4} ", style="green")
    t.append("│ ", style="dim")
    # 代码扫描路径按用户要求完整展示，不做省略号截断
    t.append(rel_path, style="white")
    console.print(t)


def run_with_progress(
    console: Console,
    items: Sequence[str],
    label: str,
    line_fn: Callable[[int, str], None],
) -> None:
    """用 rich Progress 显示总体进度，并对每一项调用 line_fn 打印炫酷单行。"""
    total = len(items)
    if total == 0:
        console.print(Panel.fit("[yellow]未发现任何文件[/yellow]", title=label))
        return

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TextColumn("{task.completed}/{task.total}"),
        TimeElapsedColumn(),
        console=console,
        transient=True,
    ) as progress:
        task = progress.add_task(f"[bold]{label}[/bold]", total=total)
        for i, item in enumerate(items, start=1):
            line_fn(i, item)
            progress.advance(task)


# ---------------------------------------------------------------------------
# 对外 API：扫描资源 / 扫描代码（供 start 菜单调用）
# ---------------------------------------------------------------------------


def scan_resources(
    project_root: Path,
    console: Console,
    ignore_names: Optional[Set[str]] = None,
) -> Tuple[List[MappingRow], List[Path]]:
    """
    扫描资源文件列表并生成行；返回 (rows, paths)。

    ``.strings`` 会按 key 展开为多行；控制台对每个 ``.strings`` 文件展示解析到的 key 数。
    """
    reader = ProjectFileReader(project_root)
    paths = reader.collect_extensions(RESOURCE_EXTS, ignore_names=ignore_names)
    rels = [reader.relative_posix(p) for p in paths]

    def line_fn(i: int, rel: str) -> None:
        p = paths[i - 1]
        nk: Optional[int] = None
        if p.suffix.lower() == ".strings":
            nk = len(parse_strings_file_keys(p))
        render_resource_file_line(console, i, len(rels), rel, strings_key_count=nk)

    run_with_progress(console, rels, "资源扫描", line_fn)
    rows = build_resource_mapping_rows(reader, paths)
    return rows, paths


def scan_code(
    project_root: Path,
    console: Console,
    libclang: Optional[str] = None,
    ignore_names: Optional[Set[str]] = None,
) -> Tuple[List[MappingRow], List[Path]]:
    """
    扫描 .h/.m/.mm/.pch，使用 libclang 提取符号；返回 (合并后的 rows, 代码文件路径列表)。

    每个文件解析后单行展示路径与符号数。
    """
    reader = ProjectFileReader(project_root)
    paths = reader.collect_extensions(CODE_EXTS, ignore_names=ignore_names)
    if not paths:
        return [], []

    scanner = ClangCodeScanner(project_root, libclang=libclang)
    all_rows: List[MappingRow] = []

    def line_fn(i: int, rel: str) -> None:
        abs_p = project_root / rel
        file_rows = scanner.scan_file(abs_p.resolve())
        all_rows.extend(file_rows)
        render_code_file_line(console, i, len(paths), rel, len(file_rows))

    rels = [reader.relative_posix(p) for p in paths]
    run_with_progress(console, rels, "libclang 解析", line_fn)

    dedupe_accessor_methods_vs_property_rows(all_rows)
    return all_rows, paths


def resolve_default_output_dir(project_root: Path, user_out: Optional[str]) -> Path:
    """
    解析输出目录：未提供时使用 ``项目根/obf_out``（所有 tab 统一落在该文件夹下）。
    """
    if user_out and user_out.strip():
        return Path(user_out.strip()).expanduser().resolve()
    return project_root.resolve() / default_obf_output_dir_name()


def resolve_output_file(
    output_dir: Path,
    filename: Optional[str],
    default_suffix: str,
    project_root: Path,
) -> Path:
    """
    解析输出文件名：未提供则 项目名_日期.default_suffix。
    default_suffix 例如 '.res.tab' 或 '.code.tab'。
    """
    if filename and filename.strip():
        name = filename.strip()
    else:
        # 项目名 + 日期(YYYYMMDD) + 时分秒 — 与需求一致（.res / .code / .str 等后缀由调用方传入）
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        name = f"{project_folder_name(project_root)}_{stamp}{default_suffix}"
    if not name.endswith(".tab"):
        name = name + ".tab"
    return output_dir / name
