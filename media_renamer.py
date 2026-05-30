#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
media_renamer.py — 图片/音视频重命名与代码引用替换
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import reader

MEDIA_FILE_TYPES = {"image", "mp3", "mp4"}
RENAMABLE_FILE_TYPES = MEDIA_FILE_TYPES | {"json"}
MEDIA_EXTS = {".png", ".jpg", ".jpeg", ".mp3", ".mp4"}
CODE_EXTS = {".h", ".m", ".mm", ".pch"}
INTERFACE_BUILDER_EXTS = {".storyboard", ".xib"}
JSON_EXTS = {".json"}

# 提取 ObjC 字符串字面量 @"..." 中的内容（不含引号内的转义细节，足够用于资源名匹配）
_OBJC_AT_STRING_CONTENT = re.compile(r'@"([^"]*)"')


def _objc_string_contents_in_line(line: str) -> Set[str]:
    return {m.group(1) for m in _OBJC_AT_STRING_CONTENT.finditer(line)}


@dataclass
class RenamePlan:
    old_name: str
    new_name: str
    typ: str
    rel_path: str


@dataclass
class LeftoverHit:
    file: str
    line: int
    old_name: str
    text: str


@dataclass
class ReplaceLog:
    file: str
    line: int
    rule: str
    old_name: str
    new_name: str
    before: str
    after: str


def collect_code_files(project_root: Path, ignore_names: Optional[Set[str]] = None) -> List[Path]:
    """
    收集项目下所有代码文件（.h/.m/.mm/.pch）。
    """
    root = project_root.resolve()
    skip = reader.merged_ignore_names(list(ignore_names or []))
    out: List[Path] = []
    for dirpath, dirnames, filenames in os.walk(root, topdown=True):
        dirnames[:] = [d for d in dirnames if d not in skip and not d.startswith(".") and not d.endswith(".framework")]
        for fn in filenames:
            if fn in skip:
                continue
            p = Path(dirpath) / fn
            if p.suffix.lower() in CODE_EXTS:
                out.append(p.resolve())
    out.sort()
    return out


def collect_interface_builder_files(project_root: Path, ignore_names: Optional[Set[str]] = None) -> List[Path]:
    """
    收集项目下所有 Interface Builder 文件（.storyboard/.xib）。
    """
    root = project_root.resolve()
    skip = reader.merged_ignore_names(list(ignore_names or []))
    out: List[Path] = []
    for dirpath, dirnames, filenames in os.walk(root, topdown=True):
        dirnames[:] = [d for d in dirnames if d not in skip and not d.startswith(".") and not d.endswith(".framework")]
        for fn in filenames:
            if fn in skip:
                continue
            p = Path(dirpath) / fn
            if p.suffix.lower() in INTERFACE_BUILDER_EXTS:
                out.append(p.resolve())
    out.sort()
    return out


def collect_json_files(project_root: Path, ignore_names: Optional[Set[str]] = None) -> List[Path]:
    """
    收集普通 JSON 文件。Asset Catalog 的 Contents.json 由 apply_media_renames 单独维护。
    """
    root = project_root.resolve()
    skip = reader.merged_ignore_names(list(ignore_names or []))
    out: List[Path] = []
    for dirpath, dirnames, filenames in os.walk(root, topdown=True):
        dirnames[:] = [d for d in dirnames if d not in skip and not d.startswith(".") and not d.endswith(".framework")]
        for fn in filenames:
            if fn in skip:
                continue
            p = Path(dirpath) / fn
            if p.suffix.lower() not in JSON_EXTS:
                continue
            if p.name == "Contents.json" and p.parent.name.endswith(".imageset"):
                continue
            out.append(p.resolve())
    out.sort()
    return out


def load_words_file(path: Path) -> List[str]:
    words: List[str] = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        words.append(s)
    return words


def choose_word_file(wordbank_dir: Path) -> Path:
    p = wordbank_dir / "img_words.txt"
    if not p.is_file():
        raise FileNotFoundError(str(p))
    return p


def _preserve_scale_suffix(filename: str, new_base: str) -> str:
    p = Path(filename)
    ext = p.suffix
    stem = p.stem
    m = re.match(r"^(.*?)(@(?:2x|3x))$", stem)
    if m:
        return f"{new_base}{m.group(2)}{ext}"
    return f"{new_base}{ext}"


def _resolve_existing_source(root: Path, rel_path: str, filename: str) -> Tuple[Path, Optional[str]]:
    """
    mapping 里的 rel_path 可能来自旧目录结构；原路径不存在时，按文件名做唯一匹配兜底。
    """
    p = root / rel_path
    if p.exists():
        return p, None
    matches: List[Path] = []
    for dirpath, dirnames, filenames in os.walk(root, topdown=True):
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and not d.endswith(".framework")]
        if filename in filenames:
            matches.append((Path(dirpath) / filename).resolve())
            if len(matches) > 1:
                break
    if len(matches) == 1:
        return matches[0], matches[0].relative_to(root).as_posix()
    return p, None


def build_media_rename_plan(
    rows: Sequence[reader.MappingRow],
    words: Sequence[str],
    *,
    prefix_filters: Optional[Sequence[str]] = None,
) -> List[RenamePlan]:
    """
    基于 str.tab rows 与词库构建重命名计划。
    """
    plan: List[RenamePlan] = []
    used_new: Set[str] = set()
    word_iter = iter(words)

    def next_word() -> str:
        for w in word_iter:
            if w and w not in used_new:
                used_new.add(w)
                return w
        raise RuntimeError("词库不足，请重新生成词库。")

    filters = [x.strip() for x in (prefix_filters or []) if x.strip()]

    for r in rows:
        # 多个前缀（空格分割）时，命中任意一个即保留；不输入则不过滤
        if filters and not any(f in r.name for f in filters):
            continue
        if r.type == "imageset":
            plan.append(RenamePlan(r.name, next_word(), r.type, r.path))
        elif r.type in RENAMABLE_FILE_TYPES:
            old_file = r.name
            # image 文件保留 @2x/@3x 尾缀
            if r.type == "image":
                new_file = _preserve_scale_suffix(old_file, next_word())
            else:
                ext = Path(old_file).suffix
                new_file = f"{next_word()}{ext}"
            plan.append(RenamePlan(old_file, new_file, r.type, r.path))
    return plan


def build_media_rename_plan_from_change(
    rows: Sequence[reader.MappingRow],
    *,
    prefix_filters: Optional[Sequence[str]] = None,
) -> Tuple[List[RenamePlan], List[reader.MappingRow]]:
    """
    直接使用 mapping 的 change 构建计划（稳定、可重复）。

    返回 (plan, missing_change_rows)：
    - plan: 可执行改名计划
    - missing_change_rows: 需要改名但 change 为空的行
    """
    filters = [x.strip() for x in (prefix_filters or []) if x.strip()]
    plan: List[RenamePlan] = []
    missing: List[reader.MappingRow] = []

    for r in rows:
        if r.type not in ({"imageset"} | RENAMABLE_FILE_TYPES):
            continue
        if filters and not any(f in r.name for f in filters):
            continue

        ch = (r.change or "").strip()
        # 语义：pass = 显式跳过，不参与改名
        if ch.lower() == "pass":
            continue
        if not ch:
            missing.append(r)
            continue

        if r.type == "imageset":
            new_name = ch
        elif r.type == "image":
            # image: change 可写“base”或“full.ext”；始终保留 @2x/@3x
            if "." in ch:
                p = Path(ch)
                base = p.stem
            else:
                base = ch
            new_name = _preserve_scale_suffix(r.name, base)
        else:
            # mp3/mp4/json: change 可写“base”或“full.ext”
            if "." in ch:
                new_name = ch
            else:
                new_name = f"{ch}{Path(r.name).suffix}"

        plan.append(RenamePlan(r.name, new_name, r.type, r.path))

    return plan, missing


def apply_media_renames(project_root: Path, plan: Sequence[RenamePlan]) -> List[str]:
    """
    执行资源重命名 + 同级 Contents.json 更新；imageset 行会重命名 *.imageset 目录。
    """
    root = project_root.resolve()
    logs: List[str] = []
    # 1) 先改普通媒体/json文件
    for it in plan:
        if it.typ not in RENAMABLE_FILE_TYPES:
            continue
        p, resolved_rel = _resolve_existing_source(root, it.rel_path, it.old_name)
        if not p.exists():
            logs.append(f"skip-missing: {it.rel_path}")
            continue
        if resolved_rel:
            logs.append(f"resolved-moved: {it.rel_path} -> {resolved_rel}")
        new_path = p.with_name(it.new_name)
        new_rel = new_path.relative_to(root).as_posix()
        if new_path.exists():
            logs.append(f"skip-target-exists: {it.rel_path} -> {new_rel}")
            continue
        try:
            p.rename(new_path)
            logs.append(f"renamed: {it.rel_path} -> {new_rel}")
        except OSError as e:
            logs.append(f"skip-rename-error: {it.rel_path} -> {new_rel} ({e})")
            continue

    # 2) 更新 Contents.json（同级）
    #    key: 目录路径 -> {旧文件名: 新文件名}
    by_dir: Dict[Path, Dict[str, str]] = {}
    for it in plan:
        if it.typ not in MEDIA_FILE_TYPES:
            continue
        p = root / it.rel_path
        d = p.parent
        by_dir.setdefault(d, {})[it.old_name] = it.new_name

    for d, mapping in by_dir.items():
        cj = d / "Contents.json"
        if not cj.is_file():
            continue
        try:
            obj = json.loads(cj.read_text(encoding="utf-8"))
        except Exception:
            continue

        def walk(x):
            if isinstance(x, dict):
                for k, v in list(x.items()):
                    if k == "filename" and isinstance(v, str) and v in mapping:
                        x[k] = mapping[v]
                    else:
                        walk(v)
            elif isinstance(x, list):
                for i in x:
                    walk(i)

        walk(obj)
        cj_rel = cj.relative_to(root).as_posix()
        try:
            cj.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            logs.append(f"contents-updated: {cj_rel}")
        except OSError as e:
            logs.append(f"skip-contents-error: {cj_rel} ({e})")

    # 3) imageset 目录重命名（最后做）
    for it in plan:
        if it.typ != "imageset":
            continue
        cj = root / it.rel_path
        old_dir = cj.parent
        if not old_dir.name.endswith(".imageset"):
            logs.append(f"skip-not-imageset-dir: {it.rel_path}")
            continue
        old_rel = old_dir.relative_to(root).as_posix()
        new_dir = old_dir.with_name(f"{it.new_name}.imageset")
        new_rel = new_dir.relative_to(root).as_posix()
        if not old_dir.exists():
            logs.append(f"skip-missing: {old_rel}")
            continue
        if new_dir.exists():
            logs.append(f"skip-target-exists: {old_rel} -> {new_rel}")
            continue
        try:
            old_dir.rename(new_dir)
            logs.append(f"renamed: {old_rel} -> {new_rel}")
        except OSError as e:
            logs.append(f"skip-rename-error: {old_rel} -> {new_rel} ({e})")
            continue

    return logs


def replace_json_resource_refs(
    project_root: Path,
    plan: Sequence[RenamePlan],
    *,
    ignore_names: Optional[Set[str]] = None,
    progress_cb: Optional[Callable[[str, int, int, str], None]] = None,
) -> List[ReplaceLog]:
    """
    替换普通 .json 文件里引用到的资源名。按文本替换，尽量保持动画 JSON 等原格式不变。
    """
    root = project_root.resolve()
    resource_map = _interface_builder_resource_map(plan)
    if not resource_map:
        return []
    files = collect_json_files(root, ignore_names=ignore_names)
    logs: List[ReplaceLog] = []
    total = len(files)
    keys = sorted(resource_map.keys(), key=len, reverse=True)

    for idx, p in enumerate(files, start=1):
        rel = p.relative_to(root).as_posix()
        if progress_cb:
            progress_cb("replace-json", idx, total, rel)
        try:
            text = p.read_text(encoding="utf-8")
        except Exception:
            continue
        cur = text
        for old in keys:
            new = resource_map[old]
            if old not in cur:
                continue
            before = cur
            cur = cur.replace(old, new)
            if cur != before:
                line = before[: before.find(old)].count("\n") + 1
                logs.append(
                    ReplaceLog(
                        file=rel,
                        line=line,
                        rule="json-resource",
                        old_name=old,
                        new_name=new,
                        before=old,
                        after=new,
                    )
                )
        if cur != text:
            p.write_text(cur, encoding="utf-8")
    return logs


def replace_xcode_resource_file_refs(
    project_root: Path,
    plan: Sequence[RenamePlan],
) -> List[str]:
    """
    同步 Xcode project.pbxproj 里的资源文件名引用。
    主要覆盖 Copy Bundle Resources 中的普通图片/json/mp3/mp4，以及可能出现的 imageset 目录名。
    """
    root = project_root.resolve()
    mapping: Dict[str, str] = {}
    for it in plan:
        if it.typ == "imageset":
            mapping[f"{it.old_name}.imageset"] = f"{it.new_name}.imageset"
            mapping[it.old_name] = it.new_name
            continue
        if it.typ in RENAMABLE_FILE_TYPES:
            mapping[it.old_name] = it.new_name
    if not mapping:
        return []

    keys = sorted(mapping.keys(), key=len, reverse=True)
    pat = re.compile(r"(?<![A-Za-z0-9_+.-])(" + "|".join(re.escape(k) for k in keys) + r")(?![A-Za-z0-9_+.-])")

    def repl(m: re.Match) -> str:
        return mapping.get(m.group(1), m.group(1))

    logs: List[str] = []
    for pbx in root.glob("*.xcodeproj/project.pbxproj"):
        try:
            text = pbx.read_text(encoding="utf-8")
        except Exception:
            continue
        new_text, cnt = pat.subn(repl, text)
        if cnt <= 0 or new_text == text:
            continue
        try:
            pbx.write_text(new_text, encoding="utf-8")
            logs.append(f"pbxproj-resource-updated: {pbx.relative_to(root).as_posix()} ({cnt} refs)")
        except OSError as e:
            logs.append(f"skip-pbxproj-resource-error: {pbx.relative_to(root).as_posix()} ({e})")
    return logs


def _asset_catalog_reference_name(filename: str) -> str:
    stem = Path(filename).stem
    m = re.match(r"^(.*?)(@(?:2x|3x))$", stem)
    if m:
        return m.group(1)
    return stem


def _interface_builder_resource_map(plan: Sequence[RenamePlan]) -> Dict[str, str]:
    mapping: Dict[str, str] = {}
    for it in plan:
        if it.typ == "imageset":
            mapping[it.old_name] = it.new_name
            continue
        if it.typ == "image":
            mapping[it.old_name] = it.new_name
            old_ref = _asset_catalog_reference_name(it.old_name)
            new_ref = _asset_catalog_reference_name(it.new_name)
            if old_ref and new_ref:
                mapping.setdefault(old_ref, new_ref)
            continue
        if it.typ in {"mp3", "mp4"}:
            mapping[it.old_name] = it.new_name
            old_stem = Path(it.old_name).stem
            new_stem = Path(it.new_name).stem
            if old_stem and new_stem:
                mapping.setdefault(old_stem, new_stem)
    return mapping


def build_resource_reference_map(plan: Sequence[RenamePlan]) -> Dict[str, str]:
    """
    构建代码/IB/JSON 中可能出现的资源引用名映射。
    图片文件会同时覆盖完整文件名和不带扩展名、去 @2x/@3x 的引用名。
    """
    return _interface_builder_resource_map(plan)


_IB_IMAGE_ATTRS = {
    "image",
    "highlightedImage",
    "selectedImage",
    "backgroundImage",
    "disabledImage",
    "focusedImage",
    "maskImage",
    "shadowImage",
    "minimumTrackImage",
    "maximumTrackImage",
    "thumbImage",
    "progressImage",
    "trackImage",
    "launchImage",
    "largeContentImage",
    "placeholderImage",
}
_IB_ATTR_VALUE = re.compile(r'([A-Za-z_:][\w:.-]*\s*=\s*")([^"]+)(")')


def replace_interface_builder_resource_refs(
    project_root: Path,
    plan: Sequence[RenamePlan],
    *,
    ignore_names: Optional[Set[str]] = None,
    progress_cb: Optional[Callable[[str, int, int, str], None]] = None,
) -> List[ReplaceLog]:
    """
    替换 .storyboard/.xib 中的资源引用。
    只改常见图片属性，和 <image name="..."> 资源声明，避免误改 customClass 等非资源字段。
    """
    root = project_root.resolve()
    resource_map = _interface_builder_resource_map(plan)
    if not resource_map:
        return []

    files = collect_interface_builder_files(root, ignore_names=ignore_names)
    logs: List[ReplaceLog] = []
    total = len(files)

    for idx, p in enumerate(files, start=1):
        rel = p.relative_to(root).as_posix()
        if progress_cb:
            progress_cb("replace-ib", idx, total, rel)
        try:
            lines = p.read_text(encoding="utf-8").splitlines()
        except Exception:
            continue

        changed = False
        for i, line in enumerate(lines, start=1):
            is_image_resource_line = "<image " in line

            def repl(m):
                attr_raw = m.group(1)
                attr_name = attr_raw.split("=", 1)[0].strip()
                old = m.group(2)
                if attr_name not in _IB_IMAGE_ATTRS and not (is_image_resource_line and attr_name == "name"):
                    return m.group(0)
                new = resource_map.get(old)
                if not new:
                    return m.group(0)
                logs.append(
                    ReplaceLog(
                        file=rel,
                        line=i,
                        rule=f"ib:{attr_name}",
                        old_name=old,
                        new_name=new,
                        before=line.strip(),
                        after=line.replace(m.group(0), f"{m.group(1)}{new}{m.group(3)}").strip(),
                    )
                )
                return f"{m.group(1)}{new}{m.group(3)}"

            new_line = _IB_ATTR_VALUE.sub(repl, line)
            if new_line != line:
                lines[i - 1] = new_line
                changed = True

        if changed:
            p.write_text("\n".join(lines) + "\n", encoding="utf-8")

    return logs


def _apply_line_replace(
    line: str,
    *,
    pattern: str,
    repl: str,
) -> Tuple[str, int]:
    """单行替换并返回(新行,替换次数)。"""
    return re.subn(pattern, repl, line)


def _replace_objc_literal(
    line: str,
    *,
    old: str,
    new_inner: str,
) -> Tuple[str, int]:
    """
    替换 line 内 @"old" 为 @"new_inner"；new_inner 可包含反斜杠（如 \\xNN）。
    """
    pat = re.compile(rf'(@"){re.escape(old)}(")')
    return pat.subn(lambda m: f'{m.group(1)}{new_inner}{m.group(2)}', line)


def _has_plain_objc_literal(line: str, old: str) -> bool:
    """是否存在未做 16 进制编码的 @\"old\"（与 _replace_objc_literal 判定一致）。"""
    return bool(re.search(rf'(@"){re.escape(old)}(")', line))


def _decode_objc_string_escapes(s: str) -> str:
    """
    将 ObjC/C 风格字面量内容中的常见转义（如 \\n、\\t、\\xNN、\\uNNNN）解析为真实字符。
    这样再做 \\xNN 编码时可保持运行时语义不变。
    """
    out: List[str] = []
    i = 0
    n = len(s)
    simple_map = {
        "n": "\n",
        "r": "\r",
        "t": "\t",
        "b": "\b",
        "f": "\f",
        "v": "\v",
        "a": "\a",
        "\\": "\\",
        '"': '"',
        "'": "'",
        "0": "\0",
    }
    while i < n:
        ch = s[i]
        if ch != "\\" or i + 1 >= n:
            out.append(ch)
            i += 1
            continue
        c = s[i + 1]
        if c in simple_map:
            out.append(simple_map[c])
            i += 2
            continue
        if c in {"x", "X"}:
            j = i + 2
            hex_digits: List[str] = []
            while j < n and len(hex_digits) < 2 and s[j] in "0123456789abcdefABCDEF":
                hex_digits.append(s[j])
                j += 1
            if hex_digits:
                out.append(chr(int("".join(hex_digits), 16)))
                i = j
                continue
            out.append("\\")
            i += 1
            continue
        if c in {"u", "U"}:
            need = 4 if c == "u" else 8
            j = i + 2
            digits = s[j : j + need]
            if len(digits) == need and all(d in "0123456789abcdefABCDEF" for d in digits):
                try:
                    out.append(chr(int(digits, 16)))
                    i = j + need
                    continue
                except ValueError:
                    pass
            out.append("\\")
            i += 1
            continue
        # 其它未知转义：保留反斜杠后的原字符（与多数编译器“吞掉反斜杠”行为一致）
        out.append(c)
        i += 2
    return "".join(out)


def objc_hex_escape(s: str, *, decode_escapes: bool = False) -> str:
    """
    将字符串转为 ObjC 可见的 \\xNN 序列（基于 UTF-8 字节）。
    """
    src = _decode_objc_string_escapes(s) if decode_escapes else s
    b = src.encode("utf-8")
    return "".join(f"\\x{v:02x}" for v in b)


def replace_code_image_refs_verbose(
    project_root: Path,
    symbol_map: Dict[str, str],
    *,
    extra_macros: Sequence[str],
    progress_cb: Optional[Callable[[str, int, int, str], None]] = None,
) -> List[ReplaceLog]:
    """
    替换代码中图片加载引用：
    - imageNamed:@"old" / imageNamed(@"old")
    - 自定义宏 Macro(@"old")
    返回逐条替换日志。
    """
    root = project_root.resolve()
    logs: List[ReplaceLog] = []

    macro_names = ["imageNamed"] + [m.strip() for m in extra_macros if m.strip()]
    macro_names = list(dict.fromkeys(macro_names))
    extra_only = [m for m in macro_names if m != "imageNamed"]
    map_keys = set(symbol_map.keys())

    code_files = collect_code_files(root)
    total = len(code_files)
    for idx_file, p in enumerate(code_files, start=1):
        rel = p.relative_to(root).as_posix()
        if progress_cb:
            progress_cb("replace-call", idx_file, total, rel)
        try:
            lines = p.read_text(encoding="utf-8").splitlines()
        except Exception:
            continue

        changed = False
        for i, line in enumerate(lines, start=1):
            cur = line
            # 本行不可能出现可替换的加载调用时直接跳过（避免 O(行×映射条数)）
            if "@\"" not in line:
                lines[i - 1] = cur
                continue
            if "imageNamed" not in line and not any(m in line for m in extra_only):
                lines[i - 1] = cur
                continue
            # 只处理本行初始出现的 @"old"（与映射求交）；替换过程中 cur 会变，故集合在循环前固定
            initial_old_names = _objc_string_contents_in_line(cur).intersection(map_keys)
            for old in initial_old_names:
                new = symbol_map[old]
                # imageNamed:@"x"
                patterns = [
                    (
                        "imageNamed-colon",
                        rf'(imageNamed\s*:\s*@"){re.escape(old)}(")',
                        rf"\1{new}\2",
                    ),
                    (
                        "imageNamed-call",
                        rf'(imageNamed\s*\(\s*@"){re.escape(old)}("\s*\))',
                        rf"\1{new}\2",
                    ),
                ]
                for macro in macro_names:
                    if macro == "imageNamed":
                        continue
                    patterns.append(
                        (
                            f"macro:{macro}",
                            rf'({re.escape(macro)}\s*\(\s*@"){re.escape(old)}("\s*\))',
                            rf"\1{new}\2",
                        )
                    )

                for rule, pat, repl in patterns:
                    nxt, cnt = _apply_line_replace(cur, pattern=pat, repl=repl)
                    if cnt > 0:
                        logs.append(
                            ReplaceLog(
                                file=rel,
                                line=i,
                                rule=rule,
                                old_name=old,
                                new_name=new,
                                before=cur.strip(),
                                after=nxt.strip(),
                            )
                        )
                        cur = nxt
                        changed = True
            lines[i - 1] = cur

        if changed:
            p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return logs


def replace_media_code_refs_combined(
    project_root: Path,
    *,
    symbol_map_image_calls: Dict[str, str],
    symbol_map_all: Dict[str, str],
    extra_macros: Sequence[str],
    progress_cb: Optional[Callable[[str, int, int, str], None]] = None,
) -> Tuple[List[ReplaceLog], List[ReplaceLog]]:
    """
    单次遍历代码文件：先替换 imageNamed / 自定义宏，再替换行内剩余的 @\"old\"（全量资源映射）。
    每个文件只读、写各一次，避免「加载调用 + 扫描 + 再替换」三次全量扫盘。
    """
    root = project_root.resolve()
    logs_call: List[ReplaceLog] = []
    logs_plain: List[ReplaceLog] = []

    macro_names = ["imageNamed"] + [m.strip() for m in extra_macros if m.strip()]
    macro_names = list(dict.fromkeys(macro_names))
    extra_only = [m for m in macro_names if m != "imageNamed"]
    map_keys_call = set(symbol_map_image_calls.keys())
    map_keys_all = set(symbol_map_all.keys())

    code_files = collect_code_files(root)
    total = len(code_files)
    for idx_file, p in enumerate(code_files, start=1):
        rel = p.relative_to(root).as_posix()
        if progress_cb:
            progress_cb("replace-combined", idx_file, total, rel)
        try:
            lines = p.read_text(encoding="utf-8").splitlines()
        except Exception:
            continue

        changed = False
        for i, line in enumerate(lines, start=1):
            cur = line

            # --- 阶段 A：imageNamed / 宏 ---
            if "@\"" in line and ("imageNamed" in line or any(m in line for m in extra_only)):
                initial_old_names = _objc_string_contents_in_line(cur).intersection(map_keys_call)
                for old in initial_old_names:
                    new = symbol_map_image_calls[old]
                    patterns = [
                        (
                            "imageNamed-colon",
                            rf'(imageNamed\s*:\s*@"){re.escape(old)}(")',
                            rf"\1{new}\2",
                        ),
                        (
                            "imageNamed-call",
                            rf'(imageNamed\s*\(\s*@"){re.escape(old)}("\s*\))',
                            rf"\1{new}\2",
                        ),
                    ]
                    for macro in macro_names:
                        if macro == "imageNamed":
                            continue
                        patterns.append(
                            (
                                f"macro:{macro}",
                                rf'({re.escape(macro)}\s*\(\s*@"){re.escape(old)}("\s*\))',
                                rf"\1{new}\2",
                            )
                        )
                    for rule, pat, repl in patterns:
                        nxt, cnt = _apply_line_replace(cur, pattern=pat, repl=repl)
                        if cnt > 0:
                            logs_call.append(
                                ReplaceLog(
                                    file=rel,
                                    line=i,
                                    rule=rule,
                                    old_name=old,
                                    new_name=new,
                                    before=cur.strip(),
                                    after=nxt.strip(),
                                )
                            )
                            cur = nxt
                            changed = True

            # --- 阶段 B：普通 @"old" -> @"new"（音视频名等同理）---
            if "@\"" in cur:
                plain_keys = _objc_string_contents_in_line(cur).intersection(map_keys_all)
                for old in sorted(plain_keys, key=len, reverse=True):
                    new = symbol_map_all[old]
                    nxt, cnt = _apply_line_replace(
                        cur,
                        pattern=rf'(@"){re.escape(old)}(")',
                        repl=rf"\1{new}\2",
                    )
                    if cnt > 0:
                        logs_plain.append(
                            ReplaceLog(
                                file=rel,
                                line=i,
                                rule="plain-string",
                                old_name=old,
                                new_name=new,
                                before=cur.strip(),
                                after=nxt.strip(),
                            )
                        )
                        cur = nxt
                        changed = True

            lines[i - 1] = cur

        if changed:
            p.write_text("\n".join(lines) + "\n", encoding="utf-8")

    return logs_call, logs_plain


def find_leftover_plain_strings(
    project_root: Path,
    old_names: Iterable[str],
    *,
    progress_cb: Optional[Callable[[str, int, int, str], None]] = None,
    on_hit: Optional[Callable[[LeftoverHit, int], None]] = None,
) -> List[LeftoverHit]:
    """
    查找代码里残留 @"old" 字符串（不判断是否已替换过加载函数）。
    使用正则按行提取 @"..." 内容与名称集合求交，避免 O(行×名称数)。

    :param on_hit: 每发现一条命中时回调 (hit, 从 1 开始的序号)，用于边扫边展示。
    """
    root = project_root.resolve()
    hits: List[LeftoverHit] = []
    names = list(dict.fromkeys([x for x in old_names if x]))
    if not names:
        return hits
    name_set = set(names)

    code_files = collect_code_files(root)
    total = len(code_files)
    hit_idx = 0
    for idx_file, p in enumerate(code_files, start=1):
        rel = p.relative_to(root).as_posix()
        if progress_cb:
            progress_cb("scan-plain", idx_file, total, rel)
        try:
            lines = p.read_text(encoding="utf-8").splitlines()
        except Exception:
            continue
        for i, line in enumerate(lines, start=1):
            if "@\"" not in line:
                continue
            for content in _objc_string_contents_in_line(line):
                if content in name_set:
                    hit_idx += 1
                    h = LeftoverHit(rel, i, content, line.strip())
                    hits.append(h)
                    if on_hit:
                        on_hit(h, hit_idx)
    return hits


def replace_plain_string_literals_verbose(
    project_root: Path,
    symbol_map: Dict[str, str],
) -> List[ReplaceLog]:
    """
    自动替换剩余 @"old" 字符串，并返回逐条替换日志。
    """
    root = project_root.resolve()
    logs: List[ReplaceLog] = []

    for dirpath, _, filenames in os.walk(root):
        for fn in filenames:
            p = Path(dirpath) / fn
            if p.suffix.lower() not in CODE_EXTS:
                continue
            try:
                lines = p.read_text(encoding="utf-8").splitlines()
            except Exception:
                continue
            changed = False
            rel = p.relative_to(root).as_posix()
            for i, line in enumerate(lines, start=1):
                cur = line
                if "@\"" not in cur:
                    lines[i - 1] = cur
                    continue
                keys_here = _objc_string_contents_in_line(cur).intersection(symbol_map.keys())
                for old in keys_here:
                    new = symbol_map[old]
                    # 仅替换 @"old"
                    nxt, cnt = _apply_line_replace(
                        cur,
                        pattern=rf'(@"){re.escape(old)}(")',
                        repl=rf"\1{new}\2",
                    )
                    if cnt > 0:
                        logs.append(
                            ReplaceLog(
                                file=rel,
                                line=i,
                                rule="plain-string",
                                old_name=old,
                                new_name=new,
                                before=cur.strip(),
                                after=nxt.strip(),
                            )
                        )
                        cur = nxt
                        changed = True
                lines[i - 1] = cur
            if changed:
                p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return logs


def replace_plain_string_literals_one_pass(
    project_root: Path,
    symbol_map: Dict[str, str],
    *,
    skip_keys: Optional[Set[Tuple[str, int, str]]] = None,
    progress_cb: Optional[Callable[[str, int, int, str], None]] = None,
) -> List[ReplaceLog]:
    """
    单次遍历代码文件：将 @"key" 替换为 mapping 的 change 明文（与 by_hits 语义一致）。
    用于一键流程，避免「先全量扫描再按命中文件替换」的二次读盘。
    """
    root = project_root.resolve()
    skip = skip_keys or set()
    logs: List[ReplaceLog] = []
    keys = set(symbol_map.keys())
    if not keys:
        return logs

    code_files = collect_code_files(root)
    total = len(code_files)
    for idx_file, p in enumerate(code_files, start=1):
        rel = p.relative_to(root).as_posix()
        if progress_cb:
            progress_cb("replace-str-plain", idx_file, total, rel)
        try:
            lines = p.read_text(encoding="utf-8").splitlines()
        except Exception:
            continue
        changed = False
        for i, line in enumerate(lines, start=1):
            cur = line
            if "@\"" not in cur:
                continue
            candidates = sorted(
                _objc_string_contents_in_line(cur).intersection(keys),
                key=len,
                reverse=True,
            )
            for old in candidates:
                if (rel, i, old) in skip:
                    continue
                new_plain = symbol_map[old]
                if not _has_plain_objc_literal(cur, old):
                    continue
                nxt, cnt = _replace_objc_literal(cur, old=old, new_inner=new_plain)
                if cnt > 0:
                    logs.append(
                        ReplaceLog(
                            file=rel,
                            line=i,
                            rule="plain-string",
                            old_name=old,
                            new_name=new_plain,
                            before=cur.strip(),
                            after=nxt.strip(),
                        )
                    )
                    cur = nxt
                    changed = True
            lines[i - 1] = cur
        if changed:
            p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return logs


def _build_hex_literal_worklist(symbol_map: Dict[str, str]) -> List[Tuple[str, str]]:
    """
    将 strings 映射展开为待编码的明文 -> hex_inner 列表。
    同时包含 key 与 change：兼容「尚未做文案替换」与「已替换为 change 明文」两种代码状态。
    同一明文只保留一条，按字符串长度降序排序以减轻子串干扰。
    """
    inner_to_hex: Dict[str, str] = {}
    for name, ch in symbol_map.items():
        if not ch or ch.lower() == "pass":
            continue
        hx = objc_hex_escape(ch, decode_escapes=True)
        inner_to_hex[name] = hx
        if ch != name:
            inner_to_hex[ch] = hx
    plains = sorted(inner_to_hex.keys(), key=len, reverse=True)
    return [(pl, inner_to_hex[pl]) for pl in plains]


def _objc_literal_inner_is_hex_only(s: str) -> bool:
    """
    判断 @\"…\" 内是否已是纯 \\xHH 序列（避免二次编码）。
    """
    if not s:
        return False
    return bool(re.fullmatch(r"(?:\\x[0-9a-fA-F]{2})+", s))


def _replace_line_all_objc_strings_to_hex(line: str) -> Tuple[str, List[Tuple[str, str]]]:
    """
    将一行内所有 @\"…\" 中非「纯 hex」的字面量内容替换为 UTF-8 的 \\x 序列。
    返回新行与 [(原 inner, hex_inner), ...]（按从左到右顺序）。
    """
    pat = re.compile(r'(@")([^"]*)(")')
    matches = list(pat.finditer(line))
    repls: List[Tuple[int, int, str, str, str]] = []
    for m in matches:
        inner = m.group(2)
        if _objc_literal_inner_is_hex_only(inner):
            continue
        hx = objc_hex_escape(inner, decode_escapes=True)
        new_seg = f"{m.group(1)}{hx}{m.group(3)}"
        repls.append((m.start(), m.end(), new_seg, inner, hx))
    if not repls:
        return line, []
    cur = line
    log_pairs: List[Tuple[str, str]] = []
    for start, end, new_seg, inner, hx in sorted(repls, key=lambda x: -x[0]):
        cur = cur[:start] + new_seg + cur[end:]
        log_pairs.append((inner, hx))
    log_pairs.reverse()
    return cur, log_pairs


def replace_all_objc_string_literals_to_hex(
    project_root: Path,
    *,
    ignore_names: Optional[Set[str]] = None,
    progress_cb: Optional[Callable[[str, int, int, str], None]] = None,
) -> List[ReplaceLog]:
    """
    遍历代码文件，将**所有** ObjC 字面量 @\"…\" 中内容改为 UTF-8 \\xNN 形式；
    已是纯 \\xHH… 的片段跳过（避免重复编码）。
    不依赖 str.tab；与 #import \"…\" 无关（仅处理 @ 前缀字面量）。
    """
    root = project_root.resolve()
    logs: List[ReplaceLog] = []
    code_files = collect_code_files(root, ignore_names=ignore_names)
    total = len(code_files)
    for idx_file, p in enumerate(code_files, start=1):
        rel = p.relative_to(root).as_posix()
        if progress_cb:
            progress_cb("replace-all-str-hex", idx_file, total, rel)
        try:
            lines = p.read_text(encoding="utf-8").splitlines()
        except Exception:
            continue
        changed = False
        for i, line in enumerate(lines, start=1):
            nxt, pairs = _replace_line_all_objc_strings_to_hex(line)
            if nxt == line:
                continue
            for inner, hx in pairs:
                logs.append(
                    ReplaceLog(
                        file=rel,
                        line=i,
                        rule="all-at-string-hex",
                        old_name=inner,
                        new_name=hx,
                        before=line.strip(),
                        after=nxt.strip(),
                    )
                )
            lines[i - 1] = nxt
            changed = True
        if changed:
            try:
                p.write_text("\n".join(lines) + "\n", encoding="utf-8")
            except Exception:
                # 遇到无权限文件（如 Pods）时跳过，避免中断整轮替换。
                continue
    return logs


def replace_string_literals_hex_one_pass(
    project_root: Path,
    symbol_map: Dict[str, str],
    *,
    ignore_names: Optional[Set[str]] = None,
    skip_keys: Optional[Set[Tuple[str, int, str]]] = None,
    progress_cb: Optional[Callable[[str, int, int, str], None]] = None,
) -> List[ReplaceLog]:
    """
    单次遍历代码文件：将仍为非 16 进制的 @\"…\" 替换为 UTF-8 \\xNN 字面量。
    若某条映射对应的字面量已是 16 进制形态（无对应明文 @\"key\" / @\"change\"），则跳过。
    skip_keys: (file, line, old_name) 不替换；old_name 为字面量中的明文（与 worklist 的 plain 一致）。
    """
    root = project_root.resolve()
    skip = skip_keys or set()
    logs: List[ReplaceLog] = []
    work = _build_hex_literal_worklist(symbol_map)
    if not work:
        return logs

    code_files = collect_code_files(root, ignore_names=ignore_names)
    total = len(code_files)
    for idx_file, p in enumerate(code_files, start=1):
        rel = p.relative_to(root).as_posix()
        if progress_cb:
            progress_cb("replace-str-hex", idx_file, total, rel)
        try:
            lines = p.read_text(encoding="utf-8").splitlines()
        except Exception:
            continue
        changed = False
        for i, line in enumerate(lines, start=1):
            cur = line
            if "@\"" not in cur:
                continue
            for plain_inner, new_hex in work:
                if (rel, i, plain_inner) in skip:
                    continue
                if not _has_plain_objc_literal(cur, plain_inner):
                    continue
                nxt, cnt = _replace_objc_literal(cur, old=plain_inner, new_inner=new_hex)
                if cnt > 0:
                    logs.append(
                        ReplaceLog(
                            file=rel,
                            line=i,
                            rule="plain-string-hex",
                            old_name=plain_inner,
                            new_name=plain_inner,
                            before=cur.strip(),
                            after=nxt.strip(),
                        )
                    )
                    cur = nxt
                    changed = True
            lines[i - 1] = cur
        if changed:
            try:
                p.write_text("\n".join(lines) + "\n", encoding="utf-8")
            except Exception:
                continue
    return logs


def replace_strings_file_keys(
    project_root: Path,
    rows: Sequence[reader.MappingRow],
    *,
    progress_cb: Optional[Callable[[str, int, int, str], None]] = None,
) -> List[ReplaceLog]:
    """
    将 .strings 文件中的 key（左侧 "key" = ...）按 mapping.change 回写到原文件。
    仅处理 type == "strings" 且 change 非空且不为 pass 的行。
    """
    root = project_root.resolve()
    per_file: Dict[str, Dict[str, str]] = {}
    for r in rows:
        if r.type != "strings":
            continue
        old = (r.name or "").strip()
        new = (r.change or "").strip()
        if not old or not new or new.lower() == "pass" or old == new:
            continue
        per_file.setdefault(r.path, {})[old] = new

    logs: List[ReplaceLog] = []
    items = sorted(per_file.items(), key=lambda kv: kv[0])
    total = len(items)
    for idx_file, (rel, key_map) in enumerate(items, start=1):
        if progress_cb:
            progress_cb("replace-strings-file", idx_file, total, rel)
        p = root / rel
        if not p.is_file():
            continue
        try:
            lines = p.read_text(encoding="utf-8").splitlines()
        except Exception:
            continue

        changed = False
        for i, line in enumerate(lines, start=1):
            m = re.match(r'^(\s*")([^"]+)("(\s*=.*))$', line)
            if not m:
                continue
            old_key = m.group(2)
            if old_key not in key_map:
                continue
            new_key = key_map[old_key]
            new_line = f'{m.group(1)}{new_key}{m.group(3)}'
            if new_line == line:
                continue
            logs.append(
                ReplaceLog(
                    file=rel,
                    line=i,
                    rule="strings-key",
                    old_name=old_key,
                    new_name=new_key,
                    before=line.strip(),
                    after=new_line.strip(),
                )
            )
            lines[i - 1] = new_line
            changed = True

        if changed:
            p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return logs


def replace_plain_string_literals_by_hits(
    project_root: Path,
    hits: Sequence[LeftoverHit],
    symbol_map: Dict[str, str],
    *,
    skip_keys: Optional[Set[Tuple[str, int, str]]] = None,
    progress_cb: Optional[Callable[[str, int, int, str], None]] = None,
) -> List[ReplaceLog]:
    """
    按命中的候选列表定向替换 @"old"。

    :param skip_keys: 需要跳过的 (file, line, old_name)。
    """
    root = project_root.resolve()
    skip = skip_keys or set()
    logs: List[ReplaceLog] = []

    # 只处理候选涉及的文件，避免全量扫描
    files: Dict[str, List[LeftoverHit]] = {}
    for h in hits:
        files.setdefault(h.file, []).append(h)

    items = sorted(files.items(), key=lambda kv: kv[0])
    total = len(items)
    for idx_file, (rel, one_file_hits) in enumerate(items, start=1):
        if progress_cb:
            progress_cb("replace-plain", idx_file, total, rel)
        p = root / rel
        if not p.is_file():
            continue
        try:
            lines = p.read_text(encoding="utf-8").splitlines()
        except Exception:
            continue

        changed = False
        # line -> [hit...]
        by_line: Dict[int, List[LeftoverHit]] = {}
        for h in one_file_hits:
            by_line.setdefault(h.line, []).append(h)

        for line_no, hs in by_line.items():
            idx = line_no - 1
            if idx < 0 or idx >= len(lines):
                continue
            cur = lines[idx]
            before_line = cur.strip()
            file_ref = hs[0].file
            # 同一行同一 old 去重；按长度降序，减少前缀串互相干扰
            olds_ordered = sorted(
                {
                    h.old_name
                    for h in hs
                    if (h.file, h.line, h.old_name) not in skip and h.old_name in symbol_map
                },
                key=len,
                reverse=True,
            )
            for old in olds_ordered:
                new = symbol_map[old]
                if not _has_plain_objc_literal(cur, old):
                    continue
                nxt, cnt = _replace_objc_literal(cur, old=old, new_inner=new)
                if cnt > 0:
                    logs.append(
                        ReplaceLog(
                            file=file_ref,
                            line=line_no,
                            rule="plain-string",
                            old_name=old,
                            new_name=new,
                            before=before_line,
                            after=nxt.strip(),
                        )
                    )
                    cur = nxt
                    changed = True
            lines[idx] = cur

        if changed:
            p.write_text("\n".join(lines) + "\n", encoding="utf-8")

    return logs


def replace_plain_string_literals_by_hits_hex(
    project_root: Path,
    hits: Sequence[LeftoverHit],
    symbol_map: Dict[str, str],
    *,
    skip_keys: Optional[Set[Tuple[str, int, str]]] = None,
    progress_cb: Optional[Callable[[str, int, int, str], None]] = None,
) -> List[ReplaceLog]:
    """
    按命中的候选列表定向替换 @"old" -> @"\\xNN..."（new 来自 mapping.change）。
    """
    root = project_root.resolve()
    skip = skip_keys or set()
    logs: List[ReplaceLog] = []

    files: Dict[str, List[LeftoverHit]] = {}
    for h in hits:
        files.setdefault(h.file, []).append(h)

    items = sorted(files.items(), key=lambda kv: kv[0])
    total = len(items)
    for idx_file, (rel, one_file_hits) in enumerate(items, start=1):
        if progress_cb:
            progress_cb("replace-plain-hex", idx_file, total, rel)
        p = root / rel
        if not p.is_file():
            continue
        try:
            lines = p.read_text(encoding="utf-8").splitlines()
        except Exception:
            continue

        changed = False
        by_line: Dict[int, List[LeftoverHit]] = {}
        for h in one_file_hits:
            by_line.setdefault(h.line, []).append(h)

        for line_no, hs in by_line.items():
            idx = line_no - 1
            if idx < 0 or idx >= len(lines):
                continue
            cur = lines[idx]
            before_line = cur.strip()
            file_ref = hs[0].file
            olds_ordered = sorted(
                {
                    h.old_name
                    for h in hs
                    if (h.file, h.line, h.old_name) not in skip and h.old_name in symbol_map
                },
                key=len,
                reverse=True,
            )
            for old in olds_ordered:
                new_plain = symbol_map[old]
                if not _has_plain_objc_literal(cur, old):
                    continue
                new_hex = objc_hex_escape(new_plain, decode_escapes=True)
                nxt, cnt = _replace_objc_literal(cur, old=old, new_inner=new_hex)
                if cnt > 0:
                    logs.append(
                        ReplaceLog(
                            file=file_ref,
                            line=line_no,
                            rule="plain-string-hex",
                            old_name=old,
                            new_name=new_plain,
                            before=before_line,
                            after=nxt.strip(),
                        )
                    )
                    cur = nxt
                    changed = True
            lines[idx] = cur

        if changed:
            p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return logs
