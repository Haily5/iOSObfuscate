#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
code_obfuscator.py — 代码符号/文件名混淆
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import reader

CODE_EXTS = {".h", ".m", ".mm", ".pch"}


@dataclass
class ReplaceLog:
    file: str
    line: int
    rule: str
    old: str
    new: str
    before: str
    after: str


def collect_code_files(project_root: Path, ignore_names: Optional[Set[str]] = None) -> List[Path]:
    root = project_root.resolve()
    skip = reader.merged_ignore_names(list(ignore_names or []))
    out: List[Path] = []
    for dirpath, dirnames, filenames in os.walk(root, topdown=True):
        dirnames[:] = [d for d in dirnames if d not in skip and not d.startswith(".") and not d.endswith(".framework")]
        base = Path(dirpath)
        for fn in filenames:
            if fn in skip:
                continue
            p = base / fn
            if p.suffix.lower() in CODE_EXTS:
                out.append(p.resolve())
    out.sort()
    return out


def _upper_first(s: str) -> str:
    return s[:1].upper() + s[1:] if s else s


# #import "Foo.h" / #include "bar.h" 内为 C 引号路径，不是 ObjC @"" 字符串；符号替换时跳过这些区间
_IMPORT_QUOTED_PATH = re.compile(r'#\s*(?:import|include)\s+"([^"]*)"')


def _import_quoted_path_spans(line: str) -> List[Tuple[int, int]]:
    return [(m.start(1), m.end(1)) for m in _IMPORT_QUOTED_PATH.finditer(line)]


def _range_overlaps_spans(start: int, end: int, spans: Sequence[Tuple[int, int]]) -> bool:
    for a, b in spans:
        if start < b and end > a:
            return True
    return False


def _regex_subn_skip_spans(line: str, pattern: str, repl: str, spans: Sequence[Tuple[int, int]]) -> Tuple[str, int]:
    """
    类似 re.subn，但不替换与 spans 相交的匹配（用于保护 #import/#include 双引号内路径）。
    repl 为普通替换串（无反向引用）。
    """
    if not spans:
        return re.subn(pattern, repl, line)
    pat = re.compile(pattern)
    parts: List[str] = []
    last = 0
    cnt = 0
    for m in pat.finditer(line):
        if _range_overlaps_spans(m.start(), m.end(), spans):
            parts.append(line[last : m.end()])
            last = m.end()
            continue
        parts.append(line[last : m.start()])
        parts.append(repl)
        last = m.end()
        cnt += 1
    parts.append(line[last:])
    return "".join(parts), cnt


def _regex_subn_skip_spans_compiled(
    line: str,
    pat: Any,
    repl: str,
    spans: Sequence[Tuple[int, int]],
) -> Tuple[str, int]:
    """与 _regex_subn_skip_spans 相同，使用已 compile 的 Pattern，避免每行重复编译。"""
    if not spans:
        return pat.subn(repl, line)
    parts: List[str] = []
    last = 0
    cnt = 0
    for m in pat.finditer(line):
        if _range_overlaps_spans(m.start(), m.end(), spans):
            parts.append(line[last : m.end()])
            last = m.end()
            continue
        parts.append(line[last : m.start()])
        parts.append(repl)
        last = m.end()
        cnt += 1
    parts.append(line[last:])
    return "".join(parts), cnt


def _regex_subfn_skip_spans_compiled(
    line: str,
    pat: Any,
    repl_fn: Callable[[Any], str],
    spans: Sequence[Tuple[int, int]],
) -> Tuple[str, int]:
    """repl_fn(match) 生成替换串；pat 为已 compile。"""
    if not spans:
        return pat.subn(lambda m: repl_fn(m), line)
    parts: List[str] = []
    last = 0
    cnt = 0
    for m in pat.finditer(line):
        if _range_overlaps_spans(m.start(), m.end(), spans):
            parts.append(line[last : m.end()])
            last = m.end()
            continue
        parts.append(line[last : m.start()])
        parts.append(repl_fn(m))
        last = m.end()
        cnt += 1
    parts.append(line[last:])
    return "".join(parts), cnt


def _regex_subfn_skip_spans(
    line: str,
    pattern: str,
    repl_fn: Callable[[Any], str],
    spans: Sequence[Tuple[int, int]],
) -> Tuple[str, int]:
    """与 _regex_subn_skip_spans 相同，但替换串由 repl_fn(match) 生成。"""
    if not spans:
        pat = re.compile(pattern)
        return pat.subn(lambda m: repl_fn(m), line)
    pat = re.compile(pattern)
    parts: List[str] = []
    last = 0
    cnt = 0
    for m in pat.finditer(line):
        if _range_overlaps_spans(m.start(), m.end(), spans):
            parts.append(line[last : m.end()])
            last = m.end()
            continue
        parts.append(line[last : m.start()])
        parts.append(repl_fn(m))
        last = m.end()
        cnt += 1
    parts.append(line[last:])
    return "".join(parts), cnt


def _split_objc_selector_keywords(sel: str) -> List[str]:
    """
    将 libclang 给出的选择子拆成关键字片段。
    例：'doSomething:withFoo:andBar:' -> ['doSomething:', 'withFoo:', 'andBar:']
    无参数方法 'dealloc' / 'init' -> ['dealloc'] / ['init']
    """
    if not sel:
        return []
    if ":" not in sel:
        return [sel]
    parts: List[str] = []
    start = 0
    while start < len(sel):
        j = sel.find(":", start)
        if j < 0:
            tail = sel[start:]
            if tail:
                parts.append(tail)
            break
        parts.append(sel[start : j + 1])
        start = j + 1
    return parts


def _selector_segment_count(sel: str) -> int:
    """ObjC 选择子段数：无参方法记 1，有参方法按关键字段数量计。"""
    ks = _split_objc_selector_keywords(sel)
    return len(ks) if ks else 0


def _normalize_method_change_for_old_selector(old_sel: str, ch: str) -> str:
    """
    将 method 行里的 change 规范成与 old_sel 段数一致。
    常见兜底：
    - old: a:b:  new: x      -> x:b:
    - old: a:b:c: new: x:    -> x:b:c:
    其余情况保持原样，交给后续段数校验决定是否跳过。
    """
    old_parts = _split_objc_selector_keywords(old_sel)
    if not old_parts:
        return ch
    if len(old_parts) == _selector_segment_count(ch):
        # 1 段选择子里，old 可能是带参数方法（如 foo:），而 change 可能漏写 ':'。
        if len(old_parts) == 1 and old_parts[0].endswith(":") and ch and not ch.endswith(":"):
            return ch + ":"
        return ch
    if len(old_parts) <= 1:
        return ch
    if ":" not in ch:
        return ch + ":" + "".join(old_parts[1:])
    ch_parts = _split_objc_selector_keywords(ch)
    if len(ch_parts) == 1 and ch.endswith(":"):
        return ch + "".join(old_parts[1:])
    return ch


def _normalize_keyword_segment_to_match_old(old_kw: str, new_kw: str) -> str:
    """
    若旧片段为「带冒号的关键字」而映射里新名漏写末尾 ':'，补上 ':'，避免
    '- (T *)foo:(U *)x' 被改成 '- (T *)bar(U *)x' 这类非法声明。
    """
    if old_kw.endswith(":") and new_kw and not new_kw.endswith(":"):
        return new_kw + ":"
    return new_kw


def _normalize_full_selector_new(old_full: str, new_full: str) -> str:
    """按片段对齐 old/new 选择子，为漏写 ':' 的片段补冒号后拼接成完整选择子。"""
    ok = _split_objc_selector_keywords(old_full)
    nk = _split_objc_selector_keywords(new_full)
    if len(ok) != len(nk) or not ok:
        return new_full
    return "".join(
        _normalize_keyword_segment_to_match_old(a, b) for a, b in zip(ok, nk)
    )


def _selector_keyword_pattern(old_kw: str) -> str:
    """匹配 ObjC 方法关键字：带冒号片段用「非标识符前缀」；无冒号用完整词边界。"""
    if ":" in old_kw:
        return r"(?<![A-Za-z0-9_])" + re.escape(old_kw)
    return r"(?<![A-Za-z0-9_])" + re.escape(old_kw) + r"(?![A-Za-z0-9_])"


@dataclass
class MethodRewritePlan:
    """单文件内 ObjC 方法替换：预编译正则，避免逐行重复 compile。"""

    at_selector: List[Tuple[Any, str]]  # (compiled_pat, new_full)
    nssel: List[Tuple[Any, str]]  # (pat, replacement_literal)
    selreg: List[Tuple[Any, str]]
    # 多段选择子按“完整关键字链”匹配替换，优先段数多/总长度长，避免短方法覆盖长方法
    chained_keywords: List[Tuple[Tuple[str, ...], Tuple[str, ...]]]
    keywords: List[Tuple[Any, str]]  # (pat, new_kw) 仅单段选择子：整段关键字替换，不做多段拆开匹配
    # 无冒号选择子（如 getter）的实例变量：_foo -> _bar（libclang 常记为 method 而非 property）
    backing_ivars: List[Tuple[Any, str]] = field(default_factory=list)


def build_method_rewrite_plan(method_map: Dict[str, str]) -> MethodRewritePlan:
    """
    由 method 映射构建预编译计划（按完整选择子长度降序）。
    规则：方法替换只看“第一关键字段”（first keyword），其余参数段不参与联动。
    例如：
    - old: foo:bar:  new: x:y:   => 仅建立 foo: -> x:
    - old: foo:errorMsg: new: x:z: => 仅建立 foo: -> x:
    """
    at_sel: List[Tuple[Any, str]] = []
    nss: List[Tuple[Any, str]] = []
    sreg: List[Tuple[Any, str]] = []
    chained_list: List[Tuple[Tuple[str, ...], Tuple[str, ...]]] = []
    kw_list: List[Tuple[Any, str]] = []
    first_kw_map: Dict[str, str] = {}
    for old_full, new_full in sorted(method_map.items(), key=lambda kv: len(kv[0]), reverse=True):
        if not old_full or old_full == new_full:
            continue
        # 保护：选择子段数不一致会把 @selector(...) 改成非法签名（导致 respondsToSelector 判定失败）。
        if _selector_segment_count(old_full) != _selector_segment_count(new_full):
            continue
        nf = _normalize_full_selector_new(old_full, new_full)
        old_parts = _split_objc_selector_keywords(old_full)
        new_parts = _split_objc_selector_keywords(nf)
        if not old_parts or not new_parts:
            continue
        old_first = old_parts[0]
        new_first = _normalize_keyword_segment_to_match_old(old_first, new_parts[0])
        if old_first == new_first:
            continue
        if old_first not in first_kw_map:
            first_kw_map[old_first] = new_first
    for old_first in sorted(first_kw_map.keys(), key=len, reverse=True):
        kw_list.append((re.compile(_selector_keyword_pattern(old_first)), first_kw_map[old_first]))
    # 仅「整段选择子无冒号」时， backing ivar 与 getter 同名，否则 \b 关键字替换不到 _foo 内的 foo
    backing: List[Tuple[Any, str]] = []
    for old_full, new_full in sorted(method_map.items(), key=lambda kv: len(kv[0]), reverse=True):
        if not old_full or old_full == new_full:
            continue
        if ":" in old_full:
            continue
        nf = _normalize_full_selector_new(old_full, new_full)
        if ":" in nf:
            continue
        backing.append(
            (re.compile(r"\b_" + re.escape(old_full) + r"\b"), "_" + nf)
        )
    return MethodRewritePlan(at_sel, nss, sreg, chained_list, kw_list, backing)


def _is_ident_char(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


def _is_valid_selector_kw_start(text: str, idx: int) -> bool:
    if idx <= 0:
        return True
    return not _is_ident_char(text[idx - 1])


def _apply_chained_keywords_once(
    line: str,
    old_parts: Sequence[str],
    new_parts: Sequence[str],
    spans: Sequence[Tuple[int, int]],
) -> Tuple[str, int]:
    """
    在单行内按“完整关键字链”匹配并替换（如 a:b: -> x:y:）。
    只替换关键字标签，不触碰参数表达式本体；用于协议声明与消息发送。
    """
    if len(old_parts) < 2 or len(old_parts) != len(new_parts):
        return line, 0
    search_from = 0
    total = 0
    cur = line
    while True:
        i0 = cur.find(old_parts[0], search_from)
        if i0 < 0:
            break
        if not _is_valid_selector_kw_start(cur, i0):
            search_from = i0 + 1
            continue
        if _range_overlaps_spans(i0, i0 + len(old_parts[0]), spans):
            search_from = i0 + len(old_parts[0])
            continue

        pos = i0 + len(old_parts[0])
        found_positions: List[int] = [i0]
        ok = True
        for kw in old_parts[1:]:
            j = cur.find(kw, pos)
            if j < 0:
                ok = False
                break
            if not _is_valid_selector_kw_start(cur, j):
                pos = j + 1
                ok = False
                break
            if _range_overlaps_spans(j, j + len(kw), spans):
                pos = j + len(kw)
                ok = False
                break
            found_positions.append(j)
            pos = j + len(kw)
        if not ok or len(found_positions) != len(old_parts):
            search_from = i0 + 1
            continue

        parts: List[str] = []
        last = 0
        for k, p in enumerate(found_positions):
            old_kw = old_parts[k]
            new_kw = new_parts[k]
            parts.append(cur[last:p])
            parts.append(new_kw)
            last = p + len(old_kw)
        parts.append(cur[last:])
        cur = "".join(parts)
        total += 1
        search_from = i0 + len(new_parts[0])
    return cur, total


def _apply_chained_keywords_in_text(
    text: str,
    chained_rules: Sequence[Tuple[Tuple[str, ...], Tuple[str, ...]]],
    spans: Sequence[Tuple[int, int]],
) -> Tuple[str, int]:
    """
    文件级多段关键字链替换，支持跨行方法声明/调用。
    规则：在同一“语句窗口”内（到 ; / ] / { 为止）按完整链匹配并替换关键字标签。
    """
    cur = text
    total = 0
    # 语句窗口上限，防止跨越过大范围误匹配
    max_window = 2000

    for old_parts, new_parts in chained_rules:
        if len(old_parts) < 2 or len(old_parts) != len(new_parts):
            continue
        search_from = 0
        while True:
            i0 = cur.find(old_parts[0], search_from)
            if i0 < 0:
                break
            if not _is_valid_selector_kw_start(cur, i0):
                search_from = i0 + 1
                continue
            if _range_overlaps_spans(i0, i0 + len(old_parts[0]), spans):
                search_from = i0 + len(old_parts[0])
                continue

            # 只在同一语句窗口内找后续关键字。
            # 不能以 '{' 截断：block 参数常见 ^{ ... }，后续关键字会在 '}' 之后（如 xxxSuccess:... xxxFailure:...）。
            stmt_end = min(len(cur), i0 + max_window)

            pos = i0 + len(old_parts[0])
            found_positions: List[int] = [i0]
            ok = True
            for kw in old_parts[1:]:
                j = cur.find(kw, pos, stmt_end + 1)
                if j < 0:
                    ok = False
                    break
                if not _is_valid_selector_kw_start(cur, j):
                    pos = j + 1
                    ok = False
                    break
                if _range_overlaps_spans(j, j + len(kw), spans):
                    pos = j + len(kw)
                    ok = False
                    break
                found_positions.append(j)
                pos = j + len(kw)

            if not ok or len(found_positions) != len(old_parts):
                search_from = i0 + 1
                continue

            parts: List[str] = []
            last = 0
            for k, p in enumerate(found_positions):
                parts.append(cur[last:p])
                parts.append(new_parts[k])
                last = p + len(old_parts[k])
            parts.append(cur[last:])
            cur = "".join(parts)
            total += 1
            search_from = i0 + len(new_parts[0])

    return cur, total


def _method_scan_needles(method_map: Dict[str, str]) -> Set[str]:
    """用于快速判断一行是否可能含待替换方法（仅探测第一关键字）。"""
    s: Set[str] = set()
    for old_f in method_map:
        kws = _split_objc_selector_keywords(old_f)
        if kws:
            s.add(kws[0])
    return s


def _line_needs_method_rewrite(line: str, needles: Set[str]) -> bool:
    if "@selector" in line or "NSSelectorFromString" in line or "sel_registerName" in line:
        return True
    for n in needles:
        if n in line:
            return True
    return False


def _apply_method_plan(
    line: str,
    plan: MethodRewritePlan,
    import_spans: Sequence[Tuple[int, int]],
) -> Tuple[str, int]:
    cur = line
    total = 0
    for pat, nf in plan.at_selector:
        repl = "@selector(" + nf + ")"
        cur, c = _regex_subn_skip_spans_compiled(cur, pat, repl, import_spans)
        total += c
    for pat, lit in plan.nssel:
        cur, c = _regex_subn_skip_spans_compiled(cur, pat, lit, import_spans)
        total += c
    for pat, lit in plan.selreg:
        cur, c = _regex_subn_skip_spans_compiled(cur, pat, lit, import_spans)
        total += c
    for old_parts, new_parts in plan.chained_keywords:
        cur, c = _apply_chained_keywords_once(cur, old_parts, new_parts, import_spans)
        total += c
    for pat, new_kw in plan.keywords:
        cur, c = _regex_subn_skip_spans_compiled(cur, pat, new_kw, import_spans)
        total += c
    for pat, repl in plan.backing_ivars:
        cur, c = _regex_subn_skip_spans_compiled(cur, pat, repl, import_spans)
        total += c
    return cur, total


def _method_map_for_file_text(text: str, method_map: Dict[str, str]) -> Dict[str, str]:
    """仅保留在本文件文本中出现的 method 映射，减少无意义正则。"""
    out: Dict[str, str] = {}
    for old_full, new_full in method_map.items():
        if old_full in text or new_full in text:
            out[old_full] = new_full
            continue
        for kw in _split_objc_selector_keywords(old_full):
            if kw in text:
                out[old_full] = new_full
                break
    return out


def _symbol_keys_for_file_text(text: str, symbol_map: Dict[str, str], prop_names: Set[str]) -> List[str]:
    """仅处理本文件可能出现的符号；长名优先。"""
    keys: List[str] = []
    for old in symbol_map:
        if len(old) > 1:
            if old not in text:
                if old not in prop_names:
                    continue
                old_u = _upper_first(old)
                if f"_{old}" not in text and f"set{old_u}:" not in text:
                    continue
        else:
            if old not in text:
                continue
        keys.append(old)
    keys.sort(key=len, reverse=True)
    return keys


@dataclass
class SymbolFileOp:
    old: str
    new: str
    word_pat: Any
    ivar_pat: Optional[Any] = None
    setter_pat: Optional[Any] = None
    new_u: str = ""


def _build_symbol_ops_for_file(
    sym_keys: Sequence[str],
    symbol_map: Dict[str, str],
    prop_names: Set[str],
) -> List[SymbolFileOp]:
    ops: List[SymbolFileOp] = []
    for old in sym_keys:
        new = symbol_map[old]
        wp = re.compile(rf"\b{re.escape(old)}\b")
        if old in prop_names:
            old_u = _upper_first(old)
            new_u = _upper_first(new)
            ops.append(
                SymbolFileOp(
                    old=old,
                    new=new,
                    word_pat=wp,
                    ivar_pat=re.compile(rf"\b_{re.escape(old)}\b"),
                    setter_pat=re.compile(rf"\bset{re.escape(old_u)}\s*:"),
                    new_u=new_u,
                )
            )
        else:
            ops.append(SymbolFileOp(old=old, new=new, word_pat=wp))
    return ops


def fill_change_for_symbol_rows(
    rows: List[reader.MappingRow],
    *,
    class_words: Sequence[str],
    method_words: Sequence[str],
    property_words: Sequence[str],
    string_words: Sequence[str],
    prefix_filters: Optional[Sequence[str]] = None,
) -> Tuple[int, int]:
    """
    给 class/interface/category/method/property/protocol/enum/typedef/string 生成 change；
    前缀未命中的空项写 pass。
    返回：(generated_count, pass_count)
    """
    filters = [x.strip() for x in (prefix_filters or []) if x.strip()]
    used: Set[str] = {r.change for r in rows if (r.change or "").strip() and r.change.lower() != "pass"}
    generated = 0
    marked_pass = 0

    pools = {
        "class": iter(class_words),
        "interface": iter(class_words),
        "category": iter(class_words),
        "method": iter(method_words),
        "property": iter(property_words),
        "protocol": iter(class_words),
        "enum": iter(class_words),
        "typedef": iter(class_words),
        "string": iter(string_words),
    }

    def next_word(kind: str) -> str:
        it = pools[kind]
        for w in it:
            if w and w not in used:
                used.add(w)
                return w
        return ""

    for r in rows:
        if r.type not in {"class", "interface", "category", "method", "property", "protocol", "enum", "typedef", "string"}:
            continue
        if (r.change or "").strip():
            continue
        if filters and not _row_matches_prefix_filters(r, filters):
            r.change = "pass"
            marked_pass += 1
            continue
        nw = next_word(r.type)
        if nw:
            r.change = nw
            generated += 1
    return generated, marked_pass


def _row_matches_prefix_filters(r: reader.MappingRow, filters: Sequence[str]) -> bool:
    if not filters:
        return True
    name = r.name or ""
    if r.type == "method":
        kws = _split_objc_selector_keywords(name)
        first_kw = (kws[0].rstrip(":") if kws else name).strip()
        return any(first_kw.startswith(f) for f in filters)
    return any(name.startswith(f) for f in filters)


def build_symbol_map(
    rows: Sequence[reader.MappingRow],
    *,
    prefix_filters: Optional[Sequence[str]] = None,
) -> Dict[str, str]:
    """
    非 method 符号：class/interface/property/protocol/enum/typedef。
    method 使用 build_method_map + 正则按选择子替换，不放入本表。
    """
    filters = [x.strip() for x in (prefix_filters or []) if x.strip()]
    m: Dict[str, str] = {}
    for r in rows:
        ch = (r.change or "").strip()
        if r.type in {"class", "interface", "property", "protocol", "enum", "typedef"} and ch and ch.lower() != "pass":
            if not _row_matches_prefix_filters(r, filters):
                continue
            m[r.name] = ch
    return m


def _category_change_name(name: str, change: str) -> str:
    if "+" in change:
        return change.split("+", 1)[1]
    return change


def build_category_map(
    rows: Sequence[reader.MappingRow],
    *,
    prefix_filters: Optional[Sequence[str]] = None,
) -> Dict[str, str]:
    """
    收集 ObjC category 名替换。支持两类 row：
    - name=TaskReward, change=Foo
    - name=SAStreamContainerKit+TaskReward, change=NewClass+Foo
    """
    filters = [x.strip() for x in (prefix_filters or []) if x.strip()]
    m: Dict[str, str] = {}
    for r in rows:
        if r.type != "category":
            continue
        ch = (r.change or "").strip()
        if not ch or ch.lower() == "pass":
            continue
        if filters and not any(f in r.name for f in filters):
            continue
        old = r.name.split("+", 1)[1] if "+" in r.name else r.name
        new = _category_change_name(r.name, ch)
        if old and new:
            m.setdefault(old, new)
    return m


def build_method_map(
    rows: Sequence[reader.MappingRow],
    *,
    prefix_filters: Optional[Sequence[str]] = None,
) -> Dict[str, str]:
    """
    ObjC 方法：name/change 均为完整选择子，如 foo:bar:baz: 与 newA:newB:newC:。
    @property 对应的 setter 会被 reader 去重掉，这里从 property 映射派生 setOld: -> setNew:。
    """
    filters = [x.strip() for x in (prefix_filters or []) if x.strip()]
    m: Dict[str, str] = {}
    for r in rows:
        ch = (r.change or "").strip()
        if r.type != "method":
            continue
        if not ch or ch.lower() == "pass":
            continue
        if not _row_matches_prefix_filters(r, filters):
            continue
        ch = _normalize_method_change_for_old_selector(r.name, ch)
        # 保护：old/new 选择子参数段数不一致时跳过，避免生成非法混淆替换。
        if _selector_segment_count(r.name) != _selector_segment_count(ch):
            continue
        m[r.name] = ch
    for r in rows:
        ch = (r.change or "").strip()
        if r.type != "property":
            continue
        if not ch or ch.lower() == "pass":
            continue
        if not _row_matches_prefix_filters(r, filters):
            continue
        old_setter = f"set{_upper_first(r.name)}:"
        new_setter = f"set{_upper_first(ch)}:"
        if old_setter != new_setter:
            m.setdefault(old_setter, new_setter)
    return m


_SETTER_IMPL_RE = re.compile(
    r"(?m)[-+]\s*\([^)]*\)\s*set([A-Z][A-Za-z0-9_]*)\s*:\s*\([^)]*\)\s*([A-Za-z_]\w*)\s*\{(?P<body>.*?)(?=^\s*[-+]\s*\(|\Z)",
    re.S,
)


def _infer_setter_method_map_from_text(text: str) -> Dict[str, str]:
    """
    兜底识别已经半混淆的 setter：
    - (void)setOld:(T *)newName { _newName = newName; }
    这种状态通常来自旧 property 行已被替换，而 setter selector 仍残留旧名。
    """
    out: Dict[str, str] = {}
    for m in _SETTER_IMPL_RE.finditer(text):
        suffix = m.group(1)
        param = m.group(2)
        body = m.group("body") or ""
        if not param:
            continue
        assign_pat = re.compile(rf"\b_{re.escape(param)}\s*=\s*{re.escape(param)}\s*;")
        if not assign_pat.search(body):
            continue
        old_setter = f"set{suffix}:"
        new_setter = f"set{_upper_first(param)}:"
        if old_setter != new_setter:
            out.setdefault(old_setter, new_setter)
    return out


def build_property_name_set(
    rows: Sequence[reader.MappingRow],
    *,
    prefix_filters: Optional[Sequence[str]] = None,
) -> Set[str]:
    filters = [x.strip() for x in (prefix_filters or []) if x.strip()]
    out: Set[str] = set()
    for r in rows:
        if r.type != "property":
            continue
        ch = (r.change or "").strip()
        if ch and ch.lower() != "pass":
            if not _row_matches_prefix_filters(r, filters):
                continue
            out.add(r.name)
    return out


_NON_CLASS_TYPES_FOR_UNIFY = frozenset(
    {"method", "property", "protocol", "enum", "typedef", "string"}
)


def dedupe_non_class_rows_by_name(rows: List[reader.MappingRow]) -> int:
    """
    对 code 行按 name 去重（仅保留首条），但保留 type == \"class\" 的重复项。
    用于避免同名 method/property/protocol 等跨文件重复映射导致替换冲突。

    返回删除的重复条数。
    """
    seen: Set[str] = set()
    out: List[reader.MappingRow] = []
    removed = 0
    for r in rows:
        if r.type == "class":
            out.append(r)
            continue
        if r.name in seen:
            removed += 1
            continue
        seen.add(r.name)
        out.append(r)
    if removed:
        rows[:] = out
    return removed


def unify_non_class_mapping_changes_by_name(rows: List[reader.MappingRow]) -> int:
    """
    对 code.tab 中非 class/interface 行：若多条记录 name 相同，则将 change 统一为
    该组中首个非空且非 pass 的取值（避免同名 property 等映射到不同 change 时 _ivar 替换错乱）。
    返回被修改的 change 字段条数。
    """
    by_name: Dict[str, List[reader.MappingRow]] = {}
    for r in rows:
        if r.type not in _NON_CLASS_TYPES_FOR_UNIFY:
            continue
        by_name.setdefault(r.name, []).append(r)

    n = 0
    for _name, group in by_name.items():
        if len(group) < 2:
            continue
        canonical = ""
        for r in group:
            ch = (r.change or "").strip()
            if ch and ch.lower() != "pass":
                canonical = ch
                break
        if not canonical:
            continue
        for r in group:
            prev = (r.change or "").strip()
            if prev != canonical:
                r.change = canonical
                n += 1
    return n


def unify_class_interface_mapping_changes_by_name(rows: List[reader.MappingRow]) -> int:
    """
    同一个类名在 @interface / @implementation 中必须使用同一个 change。
    否则菜单 7 的类符号替换和菜单 8 的文件名替换可能拿到不同目标名。
    """
    by_name: Dict[str, List[reader.MappingRow]] = {}
    for r in rows:
        if r.type not in {"class", "interface"}:
            continue
        by_name.setdefault(r.name, []).append(r)

    n = 0
    for _name, group in by_name.items():
        if len(group) < 2:
            continue
        canonical = ""
        for r in group:
            ch = (r.change or "").strip()
            if ch and ch.lower() != "pass":
                canonical = ch
                break
        if not canonical:
            continue
        for r in group:
            prev = (r.change or "").strip()
            if prev != canonical:
                r.change = canonical
                n += 1
    return n


def build_string_map(
    rows: Sequence[reader.MappingRow],
    *,
    prefix_filters: Optional[Sequence[str]] = None,
) -> Dict[str, str]:
    """
    从 code.tab 收集 string 类型 name->change（供其它流程使用）。
    代码混淆 apply_symbol_replacements 不会对 string 做 @\"…\" 十六进制改写。
    """
    filters = [x.strip() for x in (prefix_filters or []) if x.strip()]
    m: Dict[str, str] = {}
    for r in rows:
        ch = (r.change or "").strip()
        if r.type == "string" and ch and ch.lower() != "pass":
            if not _row_matches_prefix_filters(r, filters):
                continue
            m[r.name] = ch
    return m


def apply_symbol_replacements(
    project_root: Path,
    symbol_map: Dict[str, str],
    *,
    method_map: Optional[Dict[str, str]] = None,
    category_map: Optional[Dict[str, str]] = None,
    property_names: Optional[Set[str]] = None,
    ignore_names: Optional[Set[str]] = None,
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
) -> List[ReplaceLog]:
    """
    执行代码符号替换（不含 code.tab string 类型的 @\"…\" 十六进制字面量改写）。
    - symbol_map: class/interface/property/protocol/enum/typedef（不含 method）
    - method_map: ObjC 完整选择子；先 @selector / NSSelectorFromString / sel_registerName，
      再按关键字片段正则替换（声明、调用、[obj a:b:] 等）
    - property_names: 仅这些属性名会附带替换 setX: 与 _x
    - 符号级 \\b 替换会跳过 #import / #include 双引号路径内的匹配，避免改写 import \"Class.h\"
    """
    root = project_root.resolve()
    files = collect_code_files(root, ignore_names=ignore_names)
    logs: List[ReplaceLog] = []
    prop_names = set(property_names or set())
    methods = dict(method_map or {})
    categories = dict(category_map or {})
    category_pat = re.compile(r"(@(?:interface|implementation)\s+[A-Za-z_]\w*\s*\(\s*)([A-Za-z_]\w*)(\s*\))")

    if files:
        for p in files:
            try:
                text = p.read_text(encoding="utf-8")
            except Exception:
                continue
            for old_setter, new_setter in _infer_setter_method_map_from_text(text).items():
                methods.setdefault(old_setter, new_setter)

    for idx, p in enumerate(files, start=1):
        rel = p.relative_to(root).as_posix()
        if progress_cb:
            progress_cb(idx, len(files), rel)
        try:
            full_text = p.read_text(encoding="utf-8")
        except Exception:
            continue
        methods_ff = _method_map_for_file_text(full_text, methods) if methods else {}
        method_plan = build_method_rewrite_plan(methods_ff) if methods_ff else None
        method_needles = _method_scan_needles(methods_ff) if methods_ff else set()
        changed = False
        if method_plan and method_plan.chained_keywords:
            full_text, tcnt = _apply_chained_keywords_in_text(full_text, method_plan.chained_keywords, [])
            if tcnt > 0:
                logs.append(
                    ReplaceLog(
                        rel,
                        1,
                        "method-objc-multiline",
                        "(method)",
                        "(method)",
                        "(multiline)",
                        "(multiline)",
                    )
                )
                changed = True
        lines = full_text.splitlines()

        sym_keys = _symbol_keys_for_file_text(full_text, symbol_map, prop_names)
        symbol_ops = _build_symbol_ops_for_file(sym_keys, symbol_map, prop_names)

        for ln, line in enumerate(lines, start=1):
            cur = line
            import_spans = _import_quoted_path_spans(cur)
            if categories and ("@interface" in cur or "@implementation" in cur):
                before_c = cur

                def repl_category(m: Any) -> str:
                    return f"{m.group(1)}{categories.get(m.group(2), m.group(2))}{m.group(3)}"

                cur, ccnt = category_pat.subn(repl_category, cur)
                if ccnt > 0 and cur != before_c:
                    logs.append(
                        ReplaceLog(
                            rel,
                            ln,
                            "category",
                            "(category)",
                            "(category)",
                            before_c.strip(),
                            cur.strip(),
                        )
                    )
                    changed = True
                    import_spans = _import_quoted_path_spans(cur)
            # --- ObjC 方法（仅本文件相关映射 + 行级快速跳过）---
            if method_plan and _line_needs_method_rewrite(cur, method_needles):
                before_m = cur
                cur, mcnt = _apply_method_plan(cur, method_plan, import_spans)
                if mcnt > 0:
                    logs.append(
                        ReplaceLog(
                            rel,
                            ln,
                            "method-objc",
                            "(method)",
                            "(method)",
                            before_m.strip(),
                            cur.strip(),
                        )
                    )
                    changed = True
                    import_spans = _import_quoted_path_spans(cur)
            # --- 类名等符号（预编译 + 仅本文件相关键）---
            for op in symbol_ops:
                nxt, cnt = _regex_subn_skip_spans_compiled(cur, op.word_pat, op.new, import_spans)
                if cnt > 0:
                    logs.append(
                        ReplaceLog(
                            rel,
                            ln,
                            "symbol",
                            op.old,
                            op.new,
                            cur.strip(),
                            nxt.strip(),
                        )
                    )
                    cur = nxt
                    changed = True
                    import_spans = _import_quoted_path_spans(cur)
                if op.ivar_pat is not None:
                    nxt, cnt = _regex_subn_skip_spans_compiled(
                        cur, op.ivar_pat, f"_{op.new}", import_spans
                    )
                    if cnt > 0:
                        logs.append(
                            ReplaceLog(
                                rel,
                                ln,
                                "property-ivar",
                                op.old,
                                op.new,
                                cur.strip(),
                                nxt.strip(),
                            )
                        )
                        cur = nxt
                        changed = True
                        import_spans = _import_quoted_path_spans(cur)
                if op.setter_pat is not None:
                    nxt, cnt = _regex_subn_skip_spans_compiled(
                        cur, op.setter_pat, f"set{op.new_u}:", import_spans
                    )
                    if cnt > 0:
                        logs.append(
                            ReplaceLog(
                                rel,
                                ln,
                                "property-setter",
                                op.old,
                                op.new,
                                cur.strip(),
                                nxt.strip(),
                            )
                        )
                        cur = nxt
                        changed = True
                        import_spans = _import_quoted_path_spans(cur)
            lines[ln - 1] = cur
        if changed:
            p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return logs


def plan_code_file_renames(
    rows: Sequence[reader.MappingRow],
    *,
    prefix_filters: Optional[Sequence[str]] = None,
) -> Dict[str, str]:
    """
    从 class/interface/category 映射拿文件名映射：OldClass -> NewClass（change）。
    """
    filters = [x.strip() for x in (prefix_filters or []) if x.strip()]
    generated_names = {
        (r.change or "").strip()
        for r in rows
        if (r.change or "").strip() and (r.change or "").strip().lower() != "pass"
    }
    out: Dict[str, str] = {}
    for r in rows:
        if r.type not in {"class", "interface", "category"}:
            continue
        if filters and not any(f in r.name for f in filters):
            continue
        # 已经是其它 mapping 生成出来的新名字时，不再作为 old name 参与下一轮改名。
        if r.name in generated_names:
            continue
        ch = (r.change or "").strip()
        if not ch or ch.lower() == "pass":
            continue
        out[r.name] = ch
    return out


def build_code_file_path_map(
    rows: Sequence[reader.MappingRow],
    file_map: Dict[str, str],
    *,
    prefix_filters: Optional[Sequence[str]] = None,
) -> Dict[str, Set[str]]:
    """
    根据 mapping.path 生成文件改名路径表。只有 path 的文件 stem 与 mapping.name 完全相同的行
    才能控制该文件名，避免同一文件里声明的辅助类把主文件改成自己的名字。
    """
    filters = [x.strip() for x in (prefix_filters or []) if x.strip()]
    out: Dict[str, Set[str]] = {}
    for r in rows:
        if r.type not in {"class", "interface", "category"}:
            continue
        if filters and not any(f in r.name for f in filters):
            continue
        if r.name not in file_map:
            continue
        if Path(r.path).stem != r.name:
            continue
        out.setdefault(r.name, set()).add(r.path)
    return out


def _replace_import_filename_refs_once(text: str, file_map: Dict[str, str]) -> Tuple[str, int]:
    if not file_map:
        return text, 0
    keys = sorted(file_map.keys(), key=len, reverse=True)
    pat = re.compile(r'(["<])(' + "|".join(re.escape(k) for k in keys) + r')(\.(?:h|m|mm))([">])')

    def repl(m: Any) -> str:
        return f"{m.group(1)}{file_map.get(m.group(2), m.group(2))}{m.group(3)}{m.group(4)}"

    return pat.subn(repl, text)


def _replace_pbxproj_filename_refs_once(text: str, file_map: Dict[str, str]) -> Tuple[str, int]:
    if not file_map:
        return text, 0
    keys = sorted(file_map.keys(), key=len, reverse=True)
    pat = re.compile(r'(?<![A-Za-z0-9_+])(' + "|".join(re.escape(k) for k in keys) + r')(\.(?:h|m|mm))(?![A-Za-z0-9_])')

    def repl(m: Any) -> str:
        return f"{file_map.get(m.group(1), m.group(1))}{m.group(2)}"

    return pat.subn(repl, text)


def apply_code_file_renames(
    project_root: Path,
    file_map: Dict[str, str],
    *,
    path_map: Optional[Dict[str, Set[str]]] = None,
    ignore_names: Optional[Set[str]] = None,
    progress_cb: Optional[Callable[[str], None]] = None,
) -> List[str]:
    """
    先替换代码中 import，再改文件名，最后改 project.pbxproj。
    返回日志文本列表。
    """
    root = project_root.resolve()
    logs: List[str] = []
    code_files = collect_code_files(root, ignore_names=ignore_names)

    # 1) import 替换
    for p in code_files:
        try:
            text = p.read_text(encoding="utf-8")
        except Exception:
            continue
        old_text = text
        text, _ = _replace_import_filename_refs_once(text, file_map)
        if text != old_text:
            p.write_text(text, encoding="utf-8")
            logs.append(f"import-updated: {p.relative_to(root).as_posix()}")
            if progress_cb:
                progress_cb(logs[-1])

    # 2) 文件改名
    renames: List[Tuple[Path, Path]] = []
    seen_old_paths: Set[Path] = set()
    for old, rels in (path_map or {}).items():
        new = file_map.get(old)
        if not new:
            continue
        for rel in rels:
            p = root / rel
            if p.suffix.lower() not in CODE_EXTS:
                continue
            if p in seen_old_paths:
                continue
            seen_old_paths.add(p)
            if not p.exists():
                logs.append(f"skip-missing-file: {rel}")
                if progress_cb:
                    progress_cb(logs[-1])
                continue
            renames.append((p, p.with_name(new + p.suffix)))

    for p in code_files:
        stem = p.stem
        if stem in file_map:
            if p in seen_old_paths:
                continue
            seen_old_paths.add(p)
            np = p.with_name(file_map[stem] + p.suffix)
            renames.append((p, np))
    # 先检查冲突
    for oldp, newp in renames:
        if newp.exists() and newp != oldp:
            logs.append(f"skip-target-exists: {oldp.relative_to(root).as_posix()} -> {newp.relative_to(root).as_posix()}")
            if progress_cb:
                progress_cb(logs[-1])
            continue
        try:
            oldp.rename(newp)
            logs.append(f"file-renamed: {oldp.relative_to(root).as_posix()} -> {newp.relative_to(root).as_posix()}")
        except OSError as e:
            logs.append(f"skip-rename-error: {oldp.relative_to(root).as_posix()} -> {newp.relative_to(root).as_posix()} ({e})")
        if progress_cb:
            progress_cb(logs[-1])

    # 3) pbxproj 替换
    pbx = next(root.glob("**/*.xcodeproj/project.pbxproj"), None)
    if pbx and pbx.is_file():
        try:
            text = pbx.read_text(encoding="utf-8")
            old_text = text
            text, _ = _replace_pbxproj_filename_refs_once(text, file_map)
            if text != old_text:
                pbx.write_text(text, encoding="utf-8")
                logs.append(f"pbxproj-updated: {pbx.relative_to(root).as_posix()}")
                if progress_cb:
                    progress_cb(logs[-1])
        except Exception:
            pass
    return logs


def clean_unwanted_bundle_resource_refs(
    project_root: Path,
    *,
    names: Optional[Set[str]] = None,
) -> List[str]:
    """
    从 Xcode 工程里移除不应进入 Copy Bundle Resources 的文件引用。
    默认只处理 README.md / Thumbs.db，不删除磁盘文件。
    """
    root = project_root.resolve()
    targets = set(names or {"README.md", "Thumbs.db"})
    logs: List[str] = []
    if not targets:
        return logs

    for pbx in root.glob("*.xcodeproj/project.pbxproj"):
        try:
            lines = pbx.read_text(encoding="utf-8").splitlines()
        except Exception:
            continue

        build_ids: Set[str] = set()
        file_ref_ids: Set[str] = set()
        file_ref_names: Dict[str, str] = {}
        for line in lines:
            m_build = re.match(
                r"\s*([A-F0-9]+)\s*/\*\s*(.*?)\s+in Resources\s*\*/\s*=\s*\{isa = PBXBuildFile; fileRef = ([A-F0-9]+)\s*/\*\s*(.*?)\s*\*/;",
                line,
            )
            if m_build and m_build.group(4) in targets:
                build_ids.add(m_build.group(1))
                file_ref_ids.add(m_build.group(3))
                file_ref_names[m_build.group(3)] = m_build.group(4)

        for line in lines:
            m_ref = re.match(r"\s*([A-F0-9]+)\s*/\*\s*(.*?)\s*\*/\s*=\s*\{isa = PBXFileReference;.*?path = (?:\"([^\"]+)\"|([^;]+));", line)
            if m_ref and m_ref.group(2) in targets:
                file_ref_ids.add(m_ref.group(1))
                file_ref_names[m_ref.group(1)] = m_ref.group(2)

        if not build_ids and not file_ref_ids:
            continue

        out: List[str] = []
        removed = 0
        for line in lines:
            m_id = re.match(r"\s*([A-F0-9]+)\s*/\*", line)
            cur_id = m_id.group(1) if m_id else ""
            if cur_id in build_ids and "PBXBuildFile" in line:
                removed += 1
                continue
            if cur_id in file_ref_ids and "PBXFileReference" in line:
                removed += 1
                continue
            if cur_id in build_ids and " in Resources */," in line:
                removed += 1
                continue
            if cur_id in file_ref_ids and " */," in line:
                removed += 1
                continue
            out.append(line)

        if removed:
            pbx.write_text("\n".join(out) + "\n", encoding="utf-8")
            names_str = ", ".join(sorted(set(file_ref_names.values()) or targets))
            logs.append(f"bundle-resource-cleaned: {pbx.relative_to(root).as_posix()} ({names_str}, removed {removed} refs)")
    return logs


_NSLOG_START = re.compile(r"\bNSLog\s*\(")


def _skip_oc_literal_string_or_comment(text: str, i: int) -> int:
    """若 i 位于 ObjC 字符串或 C 注释起始，返回跳过后的下标；否则返回 i。"""
    n = len(text)
    if i + 1 < n and text[i : i + 2] == "//":
        nl = text.find("\n", i + 2)
        return len(text) if nl < 0 else nl
    if i + 1 < n and text[i : i + 2] == "/*":
        j = text.find("*/", i + 2)
        return len(text) if j < 0 else j + 2
    if i < n and text[i] == "@" and i + 1 < n and text[i + 1] == '"':
        j = i + 2
        while j < n:
            if text[j] == "\\":
                j += 2
                continue
            if text[j] == '"':
                return j + 1
            j += 1
        return n
    if i < n and text[i] == '"':
        j = i + 1
        while j < n:
            if text[j] == "\\":
                j += 2
                continue
            if text[j] == '"':
                return j + 1
            j += 1
        return n
    if i < n and text[i] == "'":
        j = i + 1
        while j < n:
            if text[j] == "\\":
                j += 2
                continue
            if text[j] == "'":
                return j + 1
            j += 1
        return n
    return i


def _find_matching_paren_from(text: str, open_idx: int) -> int:
    """open_idx 为 '(' 的下标，返回与其匹配的 ')' 下标。"""
    n = len(text)
    depth = 0
    i = open_idx
    while i < n:
        j = _skip_oc_literal_string_or_comment(text, i)
        if j != i:
            i = j
            continue
        c = text[i]
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def strip_nslog_calls_in_text(text: str) -> Tuple[str, int]:
    """
    删除 NSLog(...) 调用（含末尾分号）。
    用正则定位 ``\\bNSLog\\s*\\(``，括号配对时在字符串与注释内不计深度。
    """
    removed = 0
    parts: List[str] = []
    pos = 0
    while True:
        m = _NSLOG_START.search(text, pos)
        if not m:
            parts.append(text[pos:])
            break
        parts.append(text[pos : m.start()])
        open_paren = m.end() - 1
        close_paren = _find_matching_paren_from(text, open_paren)
        if close_paren < 0:
            parts.append(text[m.start() : m.end()])
            pos = m.end()
            continue
        j = close_paren + 1
        while j < len(text) and text[j] in " \t\r":
            j += 1
        if j < len(text) and text[j] == ";":
            j += 1
        removed += 1
        pos = j
    return "".join(parts), removed


def strip_nslog_from_project(
    project_root: Path,
    *,
    ignore_names: Optional[Set[str]] = None,
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
) -> List[Tuple[str, int]]:
    """
    遍历工程内 .h/.m/.mm/.pch，删除所有 NSLog 语句。
    返回 [(相对路径, 本文件删除条数), ...]。
    """
    root = project_root.resolve()
    files = collect_code_files(project_root, ignore_names=ignore_names)
    total = len(files)
    out: List[Tuple[str, int]] = []
    for idx, p in enumerate(files, start=1):
        rel = p.relative_to(root).as_posix()
        if progress_cb:
            progress_cb(idx, total, rel)
        try:
            text = p.read_text(encoding="utf-8")
        except Exception:
            continue
        new_text, n = strip_nslog_calls_in_text(text)
        if n == 0:
            continue
        if new_text != text:
            p.write_text(new_text, encoding="utf-8")
            out.append((rel, n))
    return out
