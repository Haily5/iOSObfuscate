#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
start.py — Objective-C 混淆工具入口：交互式菜单 + 资源/代码扫描

交互约定：
- 根菜单：输入 1 / 2 进入子流程；输入 q 并回车退出程序。
- 子流程内任意提示处输入 q 并回车：放弃当前流程并返回根菜单（上一级）。
- 默认输出目录未填写时：使用「项目根目录 / obf_out」；映射表默认文件名含日期与时分秒。
- 写出 .tab 后同步 **mapping_cache**（内存 + SQLite）；混淆前可用菜单 3 选择最后一次缓存或指定文件。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import shutil
from typing import Dict, List, Optional, Sequence, Set, Tuple

from rich import box
from rich.align import Align
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn, TimeElapsedColumn
from rich.rule import Rule
from rich.table import Table

# 业务逻辑位于 reader 模块（文件枚举、libclang、TSV 写出）
import mapping_cache
import media_renamer
import code_obfuscator
import reader
import resource_mutator
import wordbank


# ---------------------------------------------------------------------------
# 全局控制台：统一配色与宽度
# ---------------------------------------------------------------------------

console = Console(highlight=False)
_LAST_PROJECT_ROOT: Optional[str] = None
_WORDBANK_PREFIX_META_KEYS = {
    "img": "wordbank_prefix_img",
    "class": "wordbank_prefix_class",
    "method": "wordbank_prefix_method",
    "property": "wordbank_prefix_property",
    "string": "wordbank_prefix_string",
}


# ---------------------------------------------------------------------------
# 输入辅助：q 返回上一级（本实现中即返回根菜单）
# ---------------------------------------------------------------------------


def normalize_path_string(s: str) -> str:
    """
    规范化用户粘贴的路径或文件名。

    终端里常把路径写成带引号的形式；若整段被一对 ASCII 单/双引号包裹，则去掉引号，
    避免出现 ``.../obfuscate/'/Users/.../App'`` 这种错误路径。
    """
    s = s.strip()
    while len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        s = s[1:-1].strip()
    return s


def read_line(prompt: str, default: Optional[str] = None) -> Optional[str]:
    """
    读取一行用户输入。

    :param prompt: 提示语（可含默认值说明）。
    :param default: 用户直接回车时采用的默认值；为 None 表示无默认、不得为空。
    :return: 有效字符串；若用户输入 q（不区分大小写）则返回 None，表示返回上一级。
    """
    hint = f" [默认: {default}]" if default is not None else ""
    raw = console.input(f"[bold cyan]{prompt}{hint}[/bold cyan] ").strip()
    if raw.lower() == "q":
        return None
    if raw == "" and default is not None:
        return default
    if raw == "" and default is None:
        console.print("[yellow]输入不能为空，或输入 q 返回上一级。[/yellow]")
        return read_line(prompt, default)
    return raw


def ask_project_root(prompt: str = "请输入项目根目录（绝对或相对路径）") -> Optional[Path]:
    """
    带“上次目录默认值”的项目目录输入：
    - 若已输入过项目目录，回车直接复用；
    - 输入新路径则覆盖上次记录。
    """
    global _LAST_PROJECT_ROOT
    root_s = read_line(prompt, default=_LAST_PROJECT_ROOT)
    if root_s is None:
        return None
    root_s = normalize_path_string(root_s)
    if root_s.lower() == "q":
        return None
    p = Path(root_s).expanduser().resolve()
    if p.is_dir():
        _LAST_PROJECT_ROOT = str(p)
    return p


def read_ignore_configuration() -> Optional[Set[str]]:
    """
    在「保存目录」之前收集忽略规则。

    - 支持同一行内用英文逗号 `,` 分隔多个名字；
    - 也支持多行输入，每行一个名字（或行内仍可用逗号分隔）；
    - **单独一行空行**表示输入结束；
    - 默认始终忽略 ``Pods``（在 reader 内强制合并），无需重复写；
    - 输入 ``q``：放弃整个子流程，返回主菜单。
    """
    console.print(
        "[bold]忽略配置[/bold]\n"
        "[dim]输入一个“忽略配置文件路径”或“忽略名字字符串”。[/dim]\n"
        "[dim]若是文件路径：文件每行一个忽略名；若不是路径：按逗号/空格分割。[/dim]\n"
        "[dim]默认仍忽略 Pods/txt/cer/*.framework/.txt/.cer。[/dim]"
    )
    raw = console.input("  [忽略配置输入] ").strip()
    if raw.lower() == "q":
        return None
    if raw == "":
        return set()

    p = Path(normalize_path_string(raw)).expanduser()
    if p.exists() and p.is_file():
        tokens: List[str] = []
        try:
            for ln in p.read_text(encoding="utf-8-sig").splitlines():
                s = ln.strip()
                if s and not s.startswith("#"):
                    tokens.append(s)
        except OSError:
            return set()
        return set(tokens)

    parts = raw.replace(",", " ").split()
    return {x.strip() for x in parts if x.strip()}


# ---------------------------------------------------------------------------
# 美化日志
# ---------------------------------------------------------------------------


def log_banner_sub(title: str) -> None:
    """子流程开始时的分隔标题。"""
    console.print(Rule(f"[bold magenta]{title}[/bold magenta]", style="magenta"))


def log_success(message: str, path: Path) -> None:
    """成功提示：绿色勾 + 面板展示输出路径。"""
    console.print(
        Panel.fit(
            f"[bold green]✔[/bold green] {message}\n[white]{path}[/white]",
            border_style="green",
            title="完成",
        )
    )


def log_error(message: str) -> None:
    """错误提示。"""
    console.print(Panel.fit(f"[bold red]{message}[/bold red]", border_style="red", title="错误"))


def show_root_help() -> None:
    """根菜单说明（Markdown 渲染）。"""
    md = Markdown(
        """
**操作说明**

| 按键 | 行为 |
|------|------|
| `0` | 清空缓存（删除 obf_out 与全部 sqlite） |
| `1` | 读取工程（一次性生成 media/string/code 与合并配置） |
| `2` | 加载配置（旧工程，读取后拆分为 media/string/code） |
| `3` | 生成混淆词库（img/class/method/property/string） |
| `4` | 资源指纹扰动（非代码文件：改 MD5 + 修改时间） |
| `5` | 图片音视频改名（含可选代码调用替换） |
| `6` | 文案字符串混淆（str.tab→代码明文替换 + .strings key） |
| `s` | 代码中全部 @\"…\" → \\xNN（或按 str.tab 映射）；已是纯 \\x 则跳过 |
| `7` | 代码混淆（class/interface/method/property/protocol/enum/typedef/string；字面量仅 @\"\"；不改 #import \"*.h\" 路径） |
| `8` | 代码文件名替换（import->文件名->pbxproj） |
| `9` | 一键替换（4/5/6/7/8） |
| `l` | 去除全部 NSLog（正则定位 + 括号配对） |
| `c` | mapping 查询（按混淆后名字反查原始信息） |
| `i` | 插入一条 code 映射（写入 code.tab + 数据库） |
| `r` | 删除 Assets.xcassets 下没有任何文件的空目录 |
| `q` | **退出**程序（仅在根菜单有效） |

在子流程中输入 `q` 可返回本菜单。
"""
    )
    console.print(Panel(md, title="帮助", border_style="blue", box=box.ROUNDED))


def draw_main_menu() -> None:
    """主菜单 ASCII / Table 展示。"""
    table = Table.grid(padding=(0, 2))
    table.add_column(style="bold white", justify="right")
    table.add_column(style="cyan")
    table.add_row("1", "读取工程  →  一次读取资源+代码，生成 media/string/code 与合并配置")
    table.add_row("2", "加载配置  →  读取旧配置并拆分成 media/string/code（供后续混淆）")
    table.add_row("3", "生成词库  →  输出 img/class/method/property/string 到 obf_out")
    table.add_row("4", "资源扰动  →  非代码文件改 MD5 + 修改时间（批量）")
    table.add_row("5", "资源改名  →  图片/音视频/json 改名 + 代码/storyboard/xib/json 引用替换")
    table.add_row("6", "文案字符串混淆 → str.tab(strings) 的 change 替换代码明文 + 回写 .strings key")
    table.add_row(
        "7",
        "代码混淆 → class/interface/method/property/protocol/enum/typedef/string + @\"\"字面量（跳过 #import \"…\" 路径）",
    )
    table.add_row("8", "文件名混淆 → import + 文件名 + project.pbxproj")
    table.add_row("9", "一键替换 → 依次执行 4/5/6/7/8")
    table.add_row("0", "清空缓存  →  删除 obf_out + 用户缓存 sqlite")
    table.add_row("s", "字符串→16进制 → 全部 @\"…\" 或仅 str.tab 映射；纯 \\x 则跳过")
    table.add_row("i", "插入映射 → 向 code.tab 增加一行（依次询问类型等字段）")
    table.add_row("r", "清理空资源目录 → 删除 Assets.xcassets 下无文件空文件夹")
    table.add_row("l", "去除 NSLog → 删除工程中全部 NSLog 调用")
    table.add_row("c", "mapping查询 → 输入混淆后名字，反查混淆前信息")
    table.add_row("h", "显示帮助")
    table.add_row("q", "退出交互式")
    console.print(
        Panel(
            Align.center(table),
            title="[bold white]Objective-C 混淆工具 · 主菜单[/bold white]",
            subtitle="输入序号后回车",
            border_style="bright_blue",
            box=box.DOUBLE,
        )
    )


# ---------------------------------------------------------------------------
# 子流程：1 — 读取资源
# ---------------------------------------------------------------------------


def _split_rows_for_tabs(rows: List[reader.MappingRow]):
    media_rows = [r for r in rows if r.source == "scan" and r.type != "strings"]
    string_rows = [r for r in rows if r.source == "scan" and r.type == "strings"]
    code_rows = [r for r in rows if r.source == "clang"]
    return media_rows, string_rows, code_rows


def _row_identity(r: reader.MappingRow) -> Tuple[str, str, str, str]:
    return (r.type, r.name, r.path, r.source)


def _build_change_indexes(rows: Sequence[reader.MappingRow]):
    exact: Dict[Tuple[str, str, str, str], str] = {}
    by_type_name: Dict[Tuple[str, str], str] = {}
    ambiguous: Set[Tuple[str, str]] = set()

    for r in rows:
        ch = (r.change or "").strip()
        if not ch:
            continue
        exact[_row_identity(r)] = ch
        loose_key = (r.type, r.name)
        if loose_key in by_type_name and by_type_name[loose_key] != ch:
            ambiguous.add(loose_key)
            continue
        if loose_key not in ambiguous:
            by_type_name[loose_key] = ch

    for key in ambiguous:
        by_type_name.pop(key, None)
    return exact, by_type_name


def _merge_changes_onto_current_rows(
    current_rows: List[reader.MappingRow],
    loaded_rows: Sequence[reader.MappingRow],
) -> Tuple[int, List[reader.MappingRow]]:
    """
    以当前扫描出的 rows 为底稿，把旧配置中已有的 change 合并进来。
    返回 (合并到的条数, 旧配置没有覆盖到的新增/空 change 行)。
    """
    exact, by_type_name = _build_change_indexes(loaded_rows)
    applied = 0
    new_missing: List[reader.MappingRow] = []

    for r in current_rows:
        ch = exact.get(_row_identity(r))
        if ch is None:
            ch = by_type_name.get((r.type, r.name))
        if ch is not None:
            if (r.change or "").strip() != ch:
                r.change = ch
            applied += 1
        elif not (r.change or "").strip():
            new_missing.append(r)

    return applied, new_missing


def _sync_string_changes_by_key(rows: List[reader.MappingRow], names: Optional[Set[str]] = None) -> int:
    """
    strings key 是全语言共享的一套 key；同名 key 必须使用同一个 change。
    返回被同步修改的行数。
    """
    chosen: Dict[str, str] = {}
    for r in rows:
        if r.type != "strings":
            continue
        if names is not None and r.name not in names:
            continue
        ch = (r.change or "").strip()
        if not ch:
            continue
        if r.name not in chosen:
            chosen[r.name] = ch
        elif chosen[r.name].lower() == "pass" and ch.lower() != "pass":
            chosen[r.name] = ch

    changed = 0
    for r in rows:
        if r.type != "strings":
            continue
        if names is not None and r.name not in names:
            continue
        ch = chosen.get(r.name)
        if ch is not None and (r.change or "").strip() != ch:
            r.change = ch
            changed += 1
    return changed


def _propagate_string_pass_by_key(rows: List[reader.MappingRow], names: Optional[Set[str]] = None) -> int:
    """若同名 strings key 任意一行被标记 pass，则所有语言对应 key 都标记 pass。"""
    pass_names: Set[str] = set()
    for r in rows:
        if r.type != "strings":
            continue
        if names is not None and r.name not in names:
            continue
        if (r.change or "").strip().lower() == "pass":
            pass_names.add(r.name)

    changed = 0
    for r in rows:
        if r.type != "strings" or r.name not in pass_names:
            continue
        if (r.change or "").strip().lower() != "pass":
            r.change = "pass"
            changed += 1
    return changed


def _print_new_mapping_rows(title: str, rows: Sequence[reader.MappingRow]) -> None:
    if not rows:
        return
    t = Table(title=title)
    t.add_column("#", justify="right", style="dim")
    t.add_column("type", style="cyan")
    t.add_column("name", style="yellow")
    t.add_column("path", style="dim")
    for idx, r in enumerate(rows[:300], start=1):
        t.add_row(str(idx), r.type, r.name, r.path)
    if len(rows) > 300:
        t.add_row("...", "...", f"... 共 {len(rows)} 条", "...")
    console.print(t)


def _refresh_media_mapping_from_current_project(
    project_root: Path,
    rows: List[reader.MappingRow],
) -> Tuple[int, List[reader.MappingRow]]:
    """
    菜单 5 执行前轻量重扫资源，以当前工程文件为底稿，避免旧 mapping 漏掉新增/改名后的资源。
    """
    pfr = reader.ProjectFileReader(project_root)
    paths = pfr.collect_extensions(reader.RESOURCE_EXTS)
    scanned_rows = reader.build_resource_mapping_rows(pfr, paths)
    current_media, _current_string, _current_code = _split_rows_for_tabs(scanned_rows)
    applied, new_missing = _merge_changes_onto_current_rows(current_media, rows)
    rows[:] = current_media
    return applied, new_missing


def _fill_category_file_mapping_rows(
    project_root: Path,
    rows: List[reader.MappingRow],
    category_words: Sequence[str],
    *,
    prefix_filters: Optional[Sequence[str]] = None,
    ignore_names: Optional[Set[str]] = None,
) -> Tuple[int, int]:
    """
    菜单 8 专用：扫描 ``Class+Category.h/.m/.mm`` 文件，补齐文件名混淆 mapping。
    name/change 使用完整文件 stem，例如 ``Foo+Private -> Abc+Def``。
    """
    filters = [x.strip() for x in (prefix_filters or []) if x.strip()]
    code_suffixes = {".h", ".m", ".mm"}
    class_changes: Dict[str, str] = {}
    for r in rows:
        if r.type not in {"class", "interface"}:
            continue
        ch = (r.change or "").strip()
        if ch and ch.lower() != "pass":
            class_changes.setdefault(r.name, ch)

    existing: Dict[Tuple[str, str], reader.MappingRow] = {
        (r.name, r.path): r for r in rows if r.type == "category"
    }
    used = {r.change for r in rows if (r.change or "").strip() and r.change.lower() != "pass"}
    generated_names = set(used)
    it = iter(category_words)

    def next_word() -> str:
        for w in it:
            if w and w not in used:
                used.add(w)
                return w
        return ""

    added = 0
    filled = 0
    root = project_root.resolve()
    for p in code_obfuscator.collect_code_files(project_root, ignore_names=ignore_names):
        if p.suffix.lower() not in code_suffixes:
            continue
        stem = p.stem
        if "+" not in stem:
            continue
        if stem in generated_names:
            continue
        if filters and not any(f in stem for f in filters):
            continue
        class_name, category_name = stem.split("+", 1)
        if not class_name or not category_name:
            continue
        class_new = class_changes.get(class_name)
        if not class_new:
            continue
        try:
            rel = p.resolve().relative_to(root).as_posix()
        except ValueError:
            rel = p.as_posix()
        row = existing.get((stem, rel))
        if row is None:
            row = reader.MappingRow(name=stem, path=rel, type="category", source="scan")
            rows.append(row)
            existing[(stem, rel)] = row
            added += 1
        if (row.change or "").strip():
            continue
        category_new = next_word()
        if not category_new:
            continue
        row.change = f"{class_new}+{category_new}"
        filled += 1

    return added, filled


def flow_read_project() -> None:
    """
    菜单 1：读取工程（资源 + 代码）并一次生成四份文件：
    - *.media.tab
    - *.string.tab
    - *.code.tab
    - *.obf.*.tab（合并配置）
    """
    log_banner_sub("① 读取工程（资源 + 代码）")
    project_root = ask_project_root()
    if project_root is None:
        return
    if not project_root.is_dir():
        log_error(f"目录不存在或不是文件夹：{project_root}")
        return

    ignore = read_ignore_configuration()
    if ignore is None:
        return

    res_rows, _ = reader.scan_resources(project_root, console, ignore_names=ignore if ignore else None)
    console.input("[bold cyan]资源读取完成，回车继续读取代码（q取消）[/bold cyan] ")
    code_rows, _ = reader.scan_code(project_root, console, ignore_names=ignore if ignore else None)
    all_rows = res_rows + code_rows
    media_rows, string_rows, code_rows_only = _split_rows_for_tabs(all_rows)
    removed_dup = code_obfuscator.dedupe_non_class_rows_by_name(code_rows_only)
    if removed_dup > 0:
        console.print(f"[dim]code 去重：已移除 {removed_dup} 条非 class 重复 name 映射。[/dim]")
    all_rows = media_rows + string_rows + code_rows_only

    out_dir = reader.resolve_default_output_dir(project_root, None)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    default_base = f"{reader.project_folder_name(project_root)}.obf.{stamp}.tab"
    base_name = normalize_path_string(
        console.input(f"[bold cyan]合并配置文件名（回车默认: {default_base}）：[/bold cyan] ").strip()
    ) or default_base
    if not base_name.endswith(".tab"):
        base_name += ".tab"

    base_path = out_dir / base_name
    stem = base_path.name[:-4] if base_path.name.endswith(".tab") else base_path.name
    media_path = base_path.with_name(f"{stem}.media.tab")
    string_path = base_path.with_name(f"{stem}.string.tab")
    code_path = base_path.with_name(f"{stem}.code.tab")

    reader.write_mapping_tab(media_path, media_rows, title="Media mapping")
    reader.write_mapping_tab(string_path, string_rows, title="String mapping")
    reader.write_mapping_tab(code_path, code_rows_only, title="Code mapping")
    reader.write_mapping_tab(base_path, all_rows, title="Obfuscate merged config")

    mapping_cache.save(project_root, mapping_cache.KIND_MEDIA, media_rows, media_path, title="Media mapping")
    mapping_cache.save(project_root, mapping_cache.KIND_STRING, string_rows, string_path, title="String mapping")
    mapping_cache.save(project_root, mapping_cache.KIND_CODE, code_rows_only, code_path, title="Code mapping")
    mapping_cache.save(project_root, mapping_cache.KIND_CONFIG, all_rows, base_path, title="Obfuscate merged config")

    console.print(
        Panel.fit(
            f"[bold green]✔ 工程读取完成[/bold green]\n"
            f"media: {media_path}\nstring: {string_path}\ncode: {code_path}\nconfig: {base_path}",
            title="完成",
            border_style="green",
        )
    )


def flow_load_config() -> None:
    """
    菜单 2：加载旧工程配置（db/file），一次性拆分为 media/string/code 并写入缓存。
    """
    log_banner_sub("② 加载配置（旧工程）")
    project_root = ask_project_root()
    if project_root is None:
        return
    if not project_root.is_dir():
        log_error(f"目录不存在或不是文件夹：{project_root}")
        return

    source = console.input("[bold cyan]来源：1=数据库 2=文件（q退出）：[/bold cyan] ").strip().lower()
    if source == "q":
        return

    loaded = None
    if source == "1":
        snaps = mapping_cache.list_snapshots(project_root, mapping_cache.KIND_CONFIG)
        if not snaps:
            log_error("数据库无配置。")
            return
        t = Table(title="配置列表")
        t.add_column("#", justify="right", style="dim")
        t.add_column("id")
        t.add_column("title", style="green")
        t.add_column("updated_at", style="dim")
        t.add_column("tab_path", style="dim")
        for i, s in enumerate(snaps, start=1):
            t.add_row(str(i), str(s["id"]), s["title"], s["updated_at"], s["tab_path"])
        console.print(t)
        pick = console.input("[bold cyan]输入编号：[/bold cyan] ").strip()
        if not pick.isdigit() or not (1 <= int(pick) <= len(snaps)):
            log_error("编号无效。")
            return
        loaded = mapping_cache.load_snapshot_by_id(project_root, mapping_cache.KIND_CONFIG, snaps[int(pick)-1]["id"])
    elif source == "2":
        path_s = read_line("请输入合并配置.tab 路径")
        if path_s is None:
            return
        tab = Path(normalize_path_string(path_s)).expanduser().resolve()
        if not tab.is_file():
            log_error(f"文件不存在：{tab}")
            return
        rows, title = mapping_cache.load_from_tab_file_with_title(tab)
        loaded = (rows, tab, "", title or "Obfuscate merged config", any((r.change or "").strip() for r in rows))
    else:
        log_error("来源无效。")
        return

    if not loaded:
        log_error("加载失败。")
        return
    rows_all_loaded, tab_path, updated_at, title, _hc = loaded
    media_rows_loaded, string_rows_loaded, code_rows_loaded = _split_rows_for_tabs(rows_all_loaded)
    removed_dup = code_obfuscator.dedupe_non_class_rows_by_name(code_rows_loaded)
    if removed_dup > 0:
        console.print(f"[dim]code 去重：已移除 {removed_dup} 条非 class 重复 name 映射。[/dim]")
    stem = tab_path.name[:-4] if tab_path.name.endswith(".tab") else tab_path.name
    default_media_path = tab_path.with_name(f"{stem}.media.tab")
    default_string_path = tab_path.with_name(f"{stem}.string.tab")
    default_code_path = tab_path.with_name(f"{stem}.code.tab")

    current_media = mapping_cache.load(project_root, mapping_cache.KIND_MEDIA)
    current_string = mapping_cache.load(project_root, mapping_cache.KIND_STRING)
    current_code = mapping_cache.load(project_root, mapping_cache.KIND_CODE)
    has_current_scan = bool(current_media or current_string or current_code)

    media_rows = list(current_media[0]) if current_media else media_rows_loaded
    string_rows = list(current_string[0]) if current_string else string_rows_loaded
    code_rows = list(current_code[0]) if current_code else code_rows_loaded

    media_path = current_media[1] if current_media else default_media_path
    string_path = current_string[1] if current_string else default_string_path
    code_path = current_code[1] if current_code else default_code_path
    media_title = current_media[3] if current_media else f"{title}#media"
    string_title = current_string[3] if current_string else f"{title}#string"
    code_title = current_code[3] if current_code else f"{title}#code"

    media_applied = string_applied = code_applied = 0
    new_media: List[reader.MappingRow] = []
    new_string: List[reader.MappingRow] = []
    new_code: List[reader.MappingRow] = []
    if has_current_scan:
        media_applied, new_media = _merge_changes_onto_current_rows(media_rows, media_rows_loaded)
        string_applied, new_string = _merge_changes_onto_current_rows(string_rows, string_rows_loaded)
        code_applied, new_code = _merge_changes_onto_current_rows(code_rows, code_rows_loaded)
        media_need_value = {"imageset", "image", "mp3", "mp4", "json"}
        code_need_value = {"class", "interface", "method", "property", "protocol", "enum", "typedef", "string"}
        new_media = [r for r in new_media if r.type in media_need_value]
        new_string = [r for r in new_string if r.type == "strings"]
        new_code = [r for r in new_code if r.type in code_need_value]

    removed_current_dup = code_obfuscator.dedupe_non_class_rows_by_name(code_rows)
    if removed_current_dup > 0:
        console.print(f"[dim]当前 code 去重：已移除 {removed_current_dup} 条非 class 重复 name 映射。[/dim]")

    mapping_cache.save(project_root, mapping_cache.KIND_MEDIA, media_rows, media_path, title=media_title or f"{title}#media")
    mapping_cache.save(project_root, mapping_cache.KIND_STRING, string_rows, string_path, title=string_title or f"{title}#string")
    mapping_cache.save(project_root, mapping_cache.KIND_CODE, code_rows, code_path, title=code_title or f"{title}#code")
    _sync_config_from_split_mappings(project_root)
    merged_cfg = mapping_cache.load(project_root, mapping_cache.KIND_CONFIG)
    rows_all = list(media_rows) + list(string_rows) + list(code_rows)
    cfg_path = merged_cfg[1] if merged_cfg else tab_path

    console.print(
        Panel.fit(
            f"[bold green]配置加载完成[/bold green]\n"
            f"config: {cfg_path}\n"
            f"media: {len(media_rows)}\nstring: {len(string_rows)}\ncode: {len(code_rows)}\n"
            f"旧配置已合并: media {media_applied} / string {string_applied} / code {code_applied}\n"
            f"新增待补 value: media {len(new_media)} / string {len(new_string)} / code {len(new_code)}",
            title="完成",
            border_style="green",
        )
    )
    _print_new_mapping_rows("新增 media mapping（旧配置无 value，菜单 5 执行前会补齐）", new_media)
    _print_new_mapping_rows("新增 string mapping（旧配置无 value，菜单 6 执行前会补齐）", new_string)
    _print_new_mapping_rows("新增 code mapping（旧配置无 value，菜单 7/8 执行前会补齐）", new_code)
    # 按要求：加载完成后打印该配置的所有 mapping
    t_all = Table(title="已加载并合并后的全量 Mapping")
    t_all.add_column("#", justify="right", style="dim")
    t_all.add_column("name", style="yellow")
    t_all.add_column("path", style="dim")
    t_all.add_column("type", style="cyan")
    t_all.add_column("source")
    t_all.add_column("change", style="green")
    for idx, r in enumerate(rows_all, start=1):
        t_all.add_row(str(idx), r.name, r.path, r.type, r.source, r.change)
    console.print(t_all)


# ---------------------------------------------------------------------------
# 子流程：3 — 生成混淆词库
# ---------------------------------------------------------------------------


def _get_latest_config_tab_for_project(project_root: Path) -> Optional[Path]:
    loaded = mapping_cache.load(project_root, mapping_cache.KIND_CONFIG)
    if not loaded:
        return None
    return loaded[1]


def _load_wordbank_prefix_defaults(project_root: Path) -> Tuple[dict, Optional[Path]]:
    tab = _get_latest_config_tab_for_project(project_root)
    defaults = {k: "" for k in _WORDBANK_PREFIX_META_KEYS.keys()}
    if tab is None or not tab.is_file():
        return defaults, tab
    meta = reader.read_mapping_tab_meta(tab)
    for kind, mk in _WORDBANK_PREFIX_META_KEYS.items():
        defaults[kind] = (meta.get(mk, "") or "").strip()
    return defaults, tab


def _save_wordbank_prefix_defaults(project_root: Path, prefixes: dict) -> Optional[Path]:
    tab = _get_latest_config_tab_for_project(project_root)
    if tab is None or not tab.is_file():
        return None
    rows = reader.read_mapping_tab(tab)
    title = reader.read_mapping_tab_title(tab) or "Obfuscate merged config"
    meta = reader.read_mapping_tab_meta(tab)
    for kind, mk in _WORDBANK_PREFIX_META_KEYS.items():
        val = (prefixes.get(kind, "") or "").strip()
        if val:
            meta[mk] = val
        elif mk in meta:
            del meta[mk]
    reader.write_mapping_tab(tab, rows, title=title, extra_meta=meta)
    mapping_cache.save(project_root, mapping_cache.KIND_CONFIG, rows, tab, title=title)
    return tab


def _ask_word_prefix_for_kind(kind_label: str, default_prefix: str) -> str:
    """
    询问某类词库前缀：
    - 回车：沿用上次默认值
    - 输入值 == 上次默认值：视为“删除该前缀”（置空）
    - 其它输入：保存新值
    """
    d = (default_prefix or "").strip()
    if d:
        raw = console.input(
            f"[bold cyan]{kind_label} 前缀（回车=沿用 {d}；输入同值=删除）：[/bold cyan] "
        ).strip()
    else:
        raw = console.input(
            f"[bold cyan]{kind_label} 前缀（回车=不加）：[/bold cyan] "
        ).strip()
    if raw == "":
        return d
    if d and raw == d:
        return ""
    return raw


def flow_generate_wordbank() -> None:
    """
    生成混淆词库（每次执行都重新生成）。

    输出目录固定为：项目根/obf_out
    输出文件：
    - img_words.txt
    - class_words.txt
    - method_words.txt
    - property_words.txt
    - string_words.txt
    """
    log_banner_sub("④ 生成混淆词库")

    project_root = ask_project_root()
    if project_root is None:
        console.print("[dim]已返回主菜单。[/dim]")
        return
    if not project_root.is_dir():
        log_error(f"目录不存在或不是文件夹：{project_root}")
        return

    defaults, cfg_tab = _load_wordbank_prefix_defaults(project_root)
    if cfg_tab:
        console.print(f"[dim]前缀默认值来源：{cfg_tab}[/dim]")
    else:
        console.print("[dim]未找到 config.tab，当前前缀默认值为空。[/dim]")
    console.print("[dim]前缀规则：回车=沿用默认；输入与默认相同=删除；输入新值=更新。[/dim]")
    pfx_img = _ask_word_prefix_for_kind("img_words.txt（图片/媒体 · snake_case）", defaults["img"])
    pfx_class = _ask_word_prefix_for_kind("class_words.txt（类/文件名 · PascalCase）", defaults["class"])
    pfx_method = _ask_word_prefix_for_kind("method_words.txt（方法 · camelCase）", defaults["method"])
    pfx_property = _ask_word_prefix_for_kind("property_words.txt（属性 · camelCase）", defaults["property"])
    pfx_string = _ask_word_prefix_for_kind("string_words.txt（字符串键 · camelCase）", defaults["string"])

    prefix_payload = {
        "img": pfx_img,
        "class": pfx_class,
        "method": pfx_method,
        "property": pfx_property,
        "string": pfx_string,
    }
    saved_tab = _save_wordbank_prefix_defaults(project_root, prefix_payload)
    if saved_tab is not None:
        console.print(f"[dim]已保存前缀默认值到 config.tab：{saved_tab}[/dim]")
    else:
        console.print("[yellow]未找到可写的 config.tab，本次前缀仅用于当前生成。[/yellow]")

    out_dir = wordbank.generate_wordlists(
        project_root,
        prefix_img=pfx_img,
        prefix_class=pfx_class,
        prefix_method=pfx_method,
        prefix_property=pfx_property,
        prefix_string=pfx_string,
    )
    log_success("词库已生成到", out_dir)


def flow_mutate_resource_fingerprints() -> None:
    """
    菜单 5：对非代码资源批量修改 MD5 与修改时间。
    """
    log_banner_sub("⑤ 资源指纹扰动（MD5 + 修改时间）")

    project_root = ask_project_root()
    if project_root is None:
        console.print("[dim]已返回主菜单。[/dim]")
        return
    if not project_root.is_dir():
        log_error(f"目录不存在或不是文件夹：{project_root}")
        return

    console.print(
        "[yellow]注意：该操作会直接修改资源文件内容（以变更 MD5），请先自行备份。[/yellow]"
    )
    yes = console.input("[bold cyan]确认执行？输入 yes 继续，其它任意键取消：[/bold cyan] ").strip().lower()
    if yes != "yes":
        console.print("[dim]已取消操作。[/dim]")
        return

    result = resource_mutator.mutate_resources_md5_and_mtime(project_root)
    console.print(
        Panel.fit(
            f"[bold green]资源扰动完成[/bold green]\n"
            f"候选文件: [white]{result.total_candidates}[/white]\n"
            f"成功修改: [white]{len(result.changed)}[/white]\n"
            f"跳过/失败: [white]{result.skipped}[/white]",
            title="执行结果",
            border_style="green",
        )
    )


def _load_mapping_or_warn(project_root: Path, kind: str):
    loaded = mapping_cache.load(project_root, kind)  # (rows, path, updated, title, has_change)
    if loaded is None:
        return None
    return loaded


def _sync_config_from_split_mappings(project_root: Path) -> None:
    """
    将最新的 media/string/code 三类映射合并回 KIND_CONFIG。
    解决“子映射 change 已更新，但加载配置看到仍为空”的问题。
    """
    m = mapping_cache.load(project_root, mapping_cache.KIND_MEDIA)
    s = mapping_cache.load(project_root, mapping_cache.KIND_STRING)
    c = mapping_cache.load(project_root, mapping_cache.KIND_CODE)
    if not (m and s and c):
        return
    rows_all = list(m[0]) + list(s[0]) + list(c[0])
    existing_cfg = mapping_cache.load(project_root, mapping_cache.KIND_CONFIG)
    if existing_cfg:
        cfg_tab = existing_cfg[1]
        cfg_title = existing_cfg[3] or "Obfuscate merged config"
    else:
        out_dir = reader.resolve_default_output_dir(project_root, None)
        cfg_tab = reader.resolve_output_file(
            out_dir,
            None,
            ".obf.tab",
            project_root,
        )
        cfg_title = "Obfuscate merged config"
    reader.write_mapping_tab(cfg_tab, rows_all, title=cfg_title)
    mapping_cache.save(project_root, mapping_cache.KIND_CONFIG, rows_all, cfg_tab, title=cfg_title)


def _preview_and_prune_mapping_rows(
    project_root: Path,
    *,
    kind: str,
    rows: List[reader.MappingRow],
    tab_path: Path,
    title: str,
    target_types: Set[str],
    table_title: str,
    show_hex_preview: bool = False,
    prefix_filters: Optional[Sequence[str]] = None,
    hex_preview_types: Optional[Set[str]] = None,
) -> bool:
    """
    统一预览与手工删除（删除=change置pass）。
    返回 True 表示继续执行，False 表示退出当前流程。

    :param prefix_filters: 非空时仅展示 name 命中任一子串的条目（与各流程前缀过滤一致）。
    :param hex_preview_types: 若设置则增加 hex 列，仅对这些 type 填 hex 预览；与 show_hex_preview 互斥时以本参数为准。
    """
    filters = [x.strip() for x in (prefix_filters or []) if x.strip()]
    while True:
        candidates = [
            r
            for r in rows
            if r.type in target_types
            and (r.change or "").strip()
            and (r.change or "").strip().lower() != "pass"
            and (not filters or any(f in r.name for f in filters))
        ]
        if not candidates:
            log_error("无可替换项（可能都为 pass 或 change 为空）。")
            return False
        t = Table(title=table_title)
        t.add_column("#", justify="right", style="dim")
        t.add_column("type", style="cyan")
        t.add_column("name", style="yellow")
        t.add_column("change", style="green")
        t.add_column("path", style="dim")
        use_hex_col = show_hex_preview or (hex_preview_types is not None)
        if use_hex_col:
            t.add_column("hex预览", style="magenta")
        for idx, r in enumerate(candidates, start=1):
            row = [str(idx), r.type, r.name, r.change, r.path]
            if use_hex_col:
                if hex_preview_types is not None:
                    pv = (
                        media_renamer.objc_hex_escape(r.change)
                        if r.type in hex_preview_types
                        else ""
                    )
                else:
                    pv = media_renamer.objc_hex_escape(r.change)
                row.append(pv)
            t.add_row(*row)
        console.print(t)
        act = console.input(
            "[bold cyan]输入 yes 执行；输入 del 编号(空格/逗号分隔) 删除预览项；输入 q 退出：[/bold cyan] "
        ).strip().lower()
        if act == "q":
            return False
        if act == "yes":
            return True
        if act.startswith("del"):
            removed = 0
            for tk in act[3:].replace(",", " ").split():
                if not tk.isdigit():
                    continue
                n = int(tk)
                if 1 <= n <= len(candidates):
                    candidates[n - 1].change = "pass"
                    removed += 1
            if removed > 0:
                reader.write_mapping_tab(tab_path, rows, title=title or "Mapping")
                mapping_cache.save(project_root, kind, rows, tab_path, title=title or "Mapping")
                if kind in {mapping_cache.KIND_MEDIA, mapping_cache.KIND_STRING, mapping_cache.KIND_CODE}:
                    _sync_config_from_split_mappings(project_root)
                console.print(f"[yellow]已删除 {removed} 条（change -> pass）。[/yellow]")
            else:
                console.print("[yellow]未识别到有效编号。[/yellow]")
            continue
        console.print("[yellow]请输入 yes / del ... / q。[/yellow]")


def flow_rename_media_assets() -> None:
    """
    菜单 6：图片/音视频改名。
    """
    log_banner_sub("⑥ 图片音视频改名")
    project_root = ask_project_root()
    if project_root is None:
        console.print("[dim]已返回主菜单。[/dim]")
        return
    if not project_root.is_dir():
        log_error(f"目录不存在或不是文件夹：{project_root}")
        return

    # 需先有资源与代码映射
    str_loaded = _load_mapping_or_warn(project_root, mapping_cache.KIND_MEDIA)
    if not str_loaded:
        log_error("未读取/加载到媒体映射（media.tab）。请先执行菜单 1 或菜单 2 加载配置。")
        return
    code_loaded = _load_mapping_or_warn(project_root, mapping_cache.KIND_CODE)
    if not code_loaded:
        log_error("未读取/加载到代码映射（code.tab）。请先执行菜单 2 或菜单 3 加载代码映射。")
        return
    str_rows, str_tab, _str_updated, str_title, _str_has_change = str_loaded
    code_rows, code_tab, _code_updated, code_title, _code_has_change = code_loaded

    media_applied, new_media_rows = _refresh_media_mapping_from_current_project(project_root, str_rows)
    reader.write_mapping_tab(str_tab, str_rows, title=str_title or "Resource mapping")
    mapping_cache.save(project_root, mapping_cache.KIND_MEDIA, str_rows, str_tab, title=str_title or "Resource mapping")
    _sync_config_from_split_mappings(project_root)
    if new_media_rows:
        console.print(
            f"[dim]已重扫当前资源并合并旧 change：命中 {media_applied} 条，新增/缺 value {len(new_media_rows)} 条。[/dim]"
        )
        _print_new_mapping_rows("当前工程新增/缺少 value 的 media mapping（菜单 5 执行前会补齐）", new_media_rows)

    prefix_input = normalize_path_string(
        console.input(
            "[bold cyan]可选：仅改包含这些前缀的名字（空格分割，留空=全部）：[/bold cyan] "
        ).strip()
    )
    if prefix_input.lower() == "q":
        return
    prefix_filters = [x for x in prefix_input.split() if x]

    media_types = {"imageset", "image", "mp3", "mp4", "json"}
    media_targets = [r for r in str_rows if r.type in media_types]
    matched_targets = [
        r
        for r in media_targets
        if not prefix_filters or any(f in r.name for f in prefix_filters)
    ]
    if prefix_filters and not matched_targets:
        sample_names = ", ".join(r.name for r in media_targets[:10]) or "无媒体资源"
        log_error(
            "前缀过滤后没有命中任何媒体资源，已停止且未修改 mapping。\n"
            f"输入前缀: {' '.join(prefix_filters)}\n"
            f"媒体资源总数: {len(media_targets)}\n"
            f"示例资源名: {sample_names}"
        )
        return

    # 前缀过滤导致未参与本轮的空 change，自动写为 pass（显式跳过）。
    # 必须先确认本轮至少命中资源，避免输错前缀时把整份 mapping 意外标记为 pass。
    pass_marked = 0
    if prefix_filters:
        for r in str_rows:
            if r.type not in media_types:
                continue
            if (r.change or "").strip():
                continue
            if any(f in r.name for f in prefix_filters):
                continue
            r.change = "pass"
            pass_marked += 1
        if pass_marked > 0:
            reader.write_mapping_tab(str_tab, str_rows, title=str_title or "Resource mapping")
            mapping_cache.save(
                project_root,
                mapping_cache.KIND_MEDIA,
                str_rows,
                str_tab,
                title=str_title or "Resource mapping",
            )
            _sync_config_from_split_mappings(project_root)
            console.print(f"[dim]已将 {pass_marked} 条未命中前缀且空 change 的资源标记为 pass。[/dim]")

    # 直接从 tab/db 读取的 change 构建改名计划（稳定可复现）。
    plan, missing = media_renamer.build_media_rename_plan_from_change(
        str_rows, prefix_filters=prefix_filters
    )
    if missing:
        tt_missing = Table(title="新增/缺少 value 的媒体 mapping（执行前需补齐）")
        tt_missing.add_column("type", style="cyan")
        tt_missing.add_column("name", style="yellow")
        tt_missing.add_column("path", style="dim")
        for r in missing[:300]:
            tt_missing.add_row(r.type, r.name, r.path)
        if len(missing) > 300:
            tt_missing.add_row("...", f"... 共 {len(missing)} 条", "...")
        console.print(tt_missing)

        # 现场生成 change：仅允许填充空 change，不修改已有 change
        opt = console.input(
            "[bold cyan]change 为空。回车/g=生成缺失, r=重新生成(仅当全部为空), s=单个生成, q=退出：[/bold cyan] "
        ).strip().lower()
        if opt == "":
            opt = "g"
        if opt == "q":
            return

        # 词库
        wb_file = project_root / "obf_out" / "img_words.txt"
        if not wb_file.is_file():
            ans = console.input(
                "[bold cyan]未找到词库。回车=立即生成；输入词库目录或 img_words.txt 路径：[/bold cyan] "
            ).strip()
            ans = normalize_path_string(ans)
            if ans == "":
                wordbank.generate_wordlists(project_root)
            else:
                p = Path(ans).expanduser().resolve()
                wb_file = p / "img_words.txt" if p.is_dir() else p
        if not wb_file.is_file():
            log_error(f"词库不存在：{wb_file}")
            return
        words = media_renamer.load_words_file(wb_file)
        it_words = iter(words)

        def _next_word() -> str:
            for w in it_words:
                if w:
                    return w
            return ""

        targets = matched_targets
        have_change = [r for r in targets if (r.change or "").strip()]
        miss_change = [r for r in targets if not (r.change or "").strip()]

        if opt == "r":
            if have_change:
                log_error("存在已生成 change，禁止重新生成覆盖。可用 g/s 仅填充空项，或去菜单c手工改。")
                return
            miss_change = targets
        elif opt == "s":
            t1 = Table(title="可单个生成的空change条目")
            t1.add_column("#", justify="right", style="dim")
            t1.add_column("type", style="cyan")
            t1.add_column("name", style="yellow")
            t1.add_column("path", style="dim")
            for i, r in enumerate(miss_change, start=1):
                t1.add_row(str(i), r.type, r.name, r.path)
            console.print(t1)
            pick = console.input("[bold cyan]输入编号：[/bold cyan] ").strip()
            if not pick.isdigit() or not (1 <= int(pick) <= len(miss_change)):
                log_error("编号无效。")
                return
            miss_change = [miss_change[int(pick) - 1]]
        elif opt != "g":
            log_error("无效选项。")
            return

        for r in miss_change:
            w = _next_word()
            if not w:
                log_error("词库不足，无法生成更多 change。")
                return
            if r.type == "imageset":
                r.change = w
            else:
                r.change = w

        # 回写 tab + sql
        reader.write_mapping_tab(str_tab, str_rows, title=str_title or "Resource mapping")
        mapping_cache.save(project_root, mapping_cache.KIND_MEDIA, str_rows, str_tab, title=str_title or "Resource mapping")
        _sync_config_from_split_mappings(project_root)
        console.print("[green]已生成并回写 change。[/green]")
        # 重新计算计划
        plan, missing = media_renamer.build_media_rename_plan_from_change(
            str_rows, prefix_filters=prefix_filters
        )
        if missing:
            log_error("仍有空 change，请先补齐。")
            return
    if not plan:
        active_targets = matched_targets
        changed_count = sum(
            1
            for r in active_targets
            if (r.change or "").strip() and (r.change or "").strip().lower() != "pass"
        )
        pass_count = sum(1 for r in active_targets if (r.change or "").strip().lower() == "pass")
        empty_count = sum(1 for r in active_targets if not (r.change or "").strip())
        sample_names = ", ".join(r.name for r in active_targets[:10]) or "无媒体资源"
        log_error(
            "未生成改名计划。\n"
            f"媒体资源总数: {len(media_targets)}\n"
            f"本轮命中资源数: {len(active_targets)}\n"
            f"可改名 change 数: {changed_count}\n"
            f"pass 数: {pass_count}\n"
            f"空 change 数: {empty_count}\n"
            f"示例资源名: {sample_names}\n"
            "请确认已加载带 change 的配置，或不要输入不匹配的前缀。"
        )
        return

    # 全量预览 -> 可手工删除 mapping（change=pass）-> 再执行
    if not _preview_and_prune_mapping_rows(
        project_root,
        kind=mapping_cache.KIND_MEDIA,
        rows=str_rows,
        tab_path=str_tab,
        title=str_title or "Resource mapping",
        target_types={"imageset", "image", "mp3", "mp4", "json"},
        table_title="资源改名预览（可删除条目）",
        show_hex_preview=False,
        prefix_filters=prefix_filters,
    ):
        return
    plan, missing = media_renamer.build_media_rename_plan_from_change(
        str_rows, prefix_filters=prefix_filters
    )
    if missing:
        log_error("存在空 change，请先补齐后再执行。")
        return
    if not plan:
        log_error("无可执行改名项（可能都被设为 pass）。")
        return

    non_json_plan = [it for it in plan if it.typ != "json"]
    json_plan = [it for it in plan if it.typ == "json"]

    rename_logs = media_renamer.apply_media_renames(project_root, non_json_plan)
    for lg in rename_logs:
        if lg.startswith("skip-"):
            console.print(f"[yellow]{lg}[/yellow]")
        else:
            console.print(f"[dim]{lg}[/dim]")
    skipped = sum(1 for lg in rename_logs if lg.startswith("skip-"))
    non_json_done_plan = _filter_plan_by_rename_logs(project_root, non_json_plan, rename_logs)
    console.print(
        f"[green]图片/音视频资源改名完成，计划 {len(non_json_plan)} 条，跳过 {skipped} 条，可替换引用 {len(non_json_done_plan)} 条。[/green]"
    )
    pbx_media_logs = media_renamer.replace_xcode_resource_file_refs(project_root, non_json_done_plan)
    for lg in pbx_media_logs:
        console.print(f"[dim]{lg}[/dim]")

    # 先替换图片/音视频资源名：落到代码、storyboard/xib、json。
    symbol_map_all = media_renamer.build_resource_reference_map(non_json_done_plan)
    symbol_map_image_calls = media_renamer.build_resource_reference_map(
        [it for it in non_json_done_plan if it.typ in {"imageset", "image"}]
    )

    ib_files_total = len(media_renamer.collect_interface_builder_files(project_root))
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TextColumn("{task.completed}/{task.total}"),
        TimeElapsedColumn(),
        console=console,
        transient=False,
    ) as progress:
        t_ib = progress.add_task("替换 storyboard/xib 资源引用", total=max(1, ib_files_total))

        def _ib_progress_cb(stage: str, cur: int, total: int, rel: str) -> None:
            if stage == "replace-ib":
                progress.update(
                    t_ib,
                    total=max(1, total),
                    completed=cur,
                    description="替换 storyboard/xib 资源引用",
                )

        ib_logs = media_renamer.replace_interface_builder_resource_refs(
            project_root,
            non_json_done_plan,
            progress_cb=_ib_progress_cb,
        )
    for i, lg in enumerate(ib_logs[:300], start=1):
        console.print(
            f"[dim][{i}/{len(ib_logs)}][/dim] [cyan]{lg.rule}[/cyan] "
            f"[white]{lg.file}:{lg.line}[/white] [yellow]{lg.old_name}[/yellow] -> [green]{lg.new_name}[/green]"
        )
    if len(ib_logs) > 300:
        console.print(f"[dim]storyboard/xib 资源引用替换日志过多，仅展示前 300 条，共 {len(ib_logs)} 条。[/dim]")
    console.print(f"[green]storyboard/xib 资源引用替换完成：{len(ib_logs)} 条。[/green]")

    json_files_total = len(media_renamer.collect_json_files(project_root))
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TextColumn("{task.completed}/{task.total}"),
        TimeElapsedColumn(),
        console=console,
        transient=False,
    ) as progress:
        t_json_refs = progress.add_task("替换 json 内图片/资源引用", total=max(1, json_files_total))

        def _json_progress_cb(stage: str, cur: int, total: int, rel: str) -> None:
            if stage == "replace-json":
                progress.update(
                    t_json_refs,
                    total=max(1, total),
                    completed=cur,
                    description="替换 json 内图片/资源引用",
                )

        json_ref_logs = media_renamer.replace_json_resource_refs(
            project_root,
            non_json_done_plan,
            progress_cb=_json_progress_cb,
        )
    for i, lg in enumerate(json_ref_logs[:300], start=1):
        console.print(
            f"[dim][{i}/{len(json_ref_logs)}][/dim] [cyan]{lg.rule}[/cyan] "
            f"[white]{lg.file}:{lg.line}[/white] [yellow]{lg.old_name}[/yellow] -> [green]{lg.new_name}[/green]"
        )
    if len(json_ref_logs) > 300:
        console.print(f"[dim]json 资源引用替换日志过多，仅展示前 300 条，共 {len(json_ref_logs)} 条。[/dim]")
    console.print(f"[green]json 内图片/资源引用替换完成：{len(json_ref_logs)} 条。[/green]")

    # 可选代码替换
    yes_code = console.input("[bold cyan]是否继续修改代码中的资源/json调用？(yes/no)：[/bold cyan] ").strip().lower()
    if yes_code != "yes":
        return

    extra = normalize_path_string(
        console.input(
            "[bold cyan]可选输入自定义宏（逗号分隔），如 Novela_Image,MyImage；留空仅使用 imageNamed：[/bold cyan] "
        ).strip()
    )
    extra_macros = [x.strip() for x in extra.split(",") if x.strip()] if extra else []

    code_files_total = len(media_renamer.collect_code_files(project_root))
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TextColumn("{task.completed}/{task.total}"),
        TimeElapsedColumn(),
        console=console,
        transient=False,
    ) as progress:
        t_combined = progress.add_task("合并替换资源代码引用", total=max(1, code_files_total))

        def _progress_cb(stage: str, cur: int, total: int, rel: str) -> None:
            if stage == "replace-combined":
                progress.update(
                    t_combined,
                    total=max(1, total),
                    completed=cur,
                    description="合并替换资源代码引用",
                )

        method_logs, plain_logs = media_renamer.replace_media_code_refs_combined(
            project_root,
            symbol_map_image_calls=symbol_map_image_calls,
            symbol_map_all=symbol_map_all,
            extra_macros=extra_macros,
            progress_cb=_progress_cb,
        )

    # 逐条炫酷日志（核心）
    all_logs = method_logs + plain_logs
    for i, lg in enumerate(all_logs, start=1):
        console.print(
            f"[dim][{i:>4}/{len(all_logs)}][/dim] "
            f"[cyan]{lg.rule}[/cyan] "
            f"[white]{lg.file}:{lg.line}[/white] "
            f"[yellow]{lg.old_name}[/yellow] -> [green]{lg.new_name}[/green]"
        )

    # 保留汇总表风格（与原展示类似）
    if all_logs:
        tt = Table(title="已自动替换的同名字符串/调用")
        tt.add_column("file", style="dim")
        tt.add_column("line", justify="right")
        tt.add_column("rule", style="cyan")
        tt.add_column("old", style="yellow")
        tt.add_column("new", style="green")
        tt.add_column("before", style="white")
        for lg in all_logs[:400]:
            tt.add_row(lg.file, str(lg.line), lg.rule, lg.old_name, lg.new_name, lg.before)
        if len(all_logs) > 400:
            tt.add_row("...", "...", "...", "...", "...", f"... 共 {len(all_logs)} 条")
        console.print(tt)

    console.print(f"[green]代码替换完成：调用替换 {len(method_logs)} 条，普通字符串替换 {len(plain_logs)} 条。[/green]")

    if json_plan:
        json_code_map = {it.old_name: it.new_name for it in json_plan}
        for it in json_plan:
            old_stem = Path(it.old_name).stem
            new_stem = Path(it.new_name).stem
            if old_stem and new_stem:
                json_code_map.setdefault(old_stem, new_stem)
        json_rename_logs = media_renamer.apply_media_renames(project_root, json_plan)
        for lg in json_rename_logs:
            if lg.startswith("skip-"):
                console.print(f"[yellow]{lg}[/yellow]")
            else:
                console.print(f"[dim]{lg}[/dim]")
        json_done_plan = _filter_plan_by_rename_logs(project_root, json_plan, json_rename_logs)
        pbx_json_logs = media_renamer.replace_xcode_resource_file_refs(project_root, json_done_plan)
        for lg in pbx_json_logs:
            console.print(f"[dim]{lg}[/dim]")
        json_code_map = {it.old_name: it.new_name for it in json_done_plan}
        for it in json_done_plan:
            old_stem = Path(it.old_name).stem
            new_stem = Path(it.new_name).stem
            if old_stem and new_stem:
                json_code_map.setdefault(old_stem, new_stem)
        code_files_total = len(media_renamer.collect_code_files(project_root))
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            TextColumn("{task.completed}/{task.total}"),
            TimeElapsedColumn(),
            console=console,
            transient=False,
        ) as progress:
            t_json_code = progress.add_task("替换代码中的 json 文件名引用", total=max(1, code_files_total))

            def _json_code_progress_cb(stage: str, cur: int, total: int, rel: str) -> None:
                if stage == "replace-combined":
                    progress.update(
                        t_json_code,
                        total=max(1, total),
                        completed=cur,
                        description="替换代码中的 json 文件名引用",
                    )

            _json_method_logs, json_plain_logs = media_renamer.replace_media_code_refs_combined(
                project_root,
                symbol_map_image_calls={},
                symbol_map_all=json_code_map,
                extra_macros=[],
                progress_cb=_json_code_progress_cb,
            )
        for i, lg in enumerate(json_plain_logs[:300], start=1):
            console.print(
                f"[dim][{i}/{len(json_plain_logs)}][/dim] [cyan]{lg.rule}[/cyan] "
                f"[white]{lg.file}:{lg.line}[/white] [yellow]{lg.old_name}[/yellow] -> [green]{lg.new_name}[/green]"
            )
        if len(json_plain_logs) > 300:
            console.print(f"[dim]json 文件名代码引用替换日志过多，仅展示前 300 条，共 {len(json_plain_logs)} 条。[/dim]")
        skipped_json = sum(1 for lg in json_rename_logs if lg.startswith("skip-"))
        console.print(
            f"[green]json 文件改名完成：计划 {len(json_plan)} 条，跳过 {skipped_json} 条；代码引用替换 {len(json_plain_logs)} 条。[/green]"
        )


def flow_obfuscate_string_resources() -> None:
    """
    菜单 6：文案字符串混淆（str.tab 的 strings 映射 → 回写 .strings key，代码中 @\"key\" → @\"change\" 明文）。
    """
    log_banner_sub("⑥ 文案字符串混淆")
    project_root = ask_project_root()
    if project_root is None:
        return
    if not project_root.is_dir():
        log_error(f"目录不存在或不是文件夹：{project_root}")
        return

    str_loaded = _load_mapping_or_warn(project_root, mapping_cache.KIND_STRING)
    if not str_loaded:
        log_error("未读取/加载到字符串映射（string.tab）。请先执行菜单 1 或菜单 2 加载配置。")
        return
    code_loaded = _load_mapping_or_warn(project_root, mapping_cache.KIND_CODE)
    if not code_loaded:
        log_error("未读取/加载到代码映射（code.tab）。请先执行菜单 2 或菜单 3 加载代码映射。")
        return
    str_rows, str_tab, _u1, str_title, _hc = str_loaded

    prefix_input = normalize_path_string(
        console.input("[bold cyan]可选：仅改包含这些前缀的字符串key（空格分割，留空=全部）：[/bold cyan] ").strip()
    )
    if prefix_input.lower() == "q":
        return
    prefix_filters = [x for x in prefix_input.split() if x]

    string_targets = [r for r in str_rows if r.type == "strings"]
    matched_targets = [
        r
        for r in string_targets
        if not prefix_filters or any(f in r.name for f in prefix_filters)
    ]
    if prefix_filters and not matched_targets:
        sample_names = ", ".join(r.name for r in string_targets[:10]) or "无字符串 key"
        log_error(
            "前缀过滤后没有命中任何字符串 key，已停止且未修改 mapping。\n"
            f"输入前缀: {' '.join(prefix_filters)}\n"
            f"字符串 key 总数: {len(string_targets)}\n"
            f"示例 key: {sample_names}"
        )
        return
    matched_names = {r.name for r in matched_targets}
    synced = _sync_string_changes_by_key(str_rows, matched_names)
    if synced:
        reader.write_mapping_tab(str_tab, str_rows, title=str_title or "String mapping")
        mapping_cache.save(project_root, mapping_cache.KIND_STRING, str_rows, str_tab, title=str_title or "String mapping")
        _sync_config_from_split_mappings(project_root)
        console.print(f"[dim]已按 strings key 同步 {synced} 条多语言重复 mapping 的 change。[/dim]")

    # 前缀过滤未命中的空 change 自动标记 pass，确保一次后不再为空
    pass_marked = 0
    if prefix_filters:
        for r in str_rows:
            if r.type != "strings":
                continue
            if (r.change or "").strip():
                continue
            if any(f in r.name for f in prefix_filters):
                continue
            r.change = "pass"
            pass_marked += 1
        if pass_marked:
            reader.write_mapping_tab(str_tab, str_rows, title=str_title or "Resource mapping")
            mapping_cache.save(project_root, mapping_cache.KIND_STRING, str_rows, str_tab, title=str_title or "Resource mapping")
            _sync_config_from_split_mappings(project_root)
            console.print(f"[dim]已将 {pass_marked} 条未命中前缀且空 change 的字符串映射标记为 pass。[/dim]")

    # 构建字符串映射（只读 str.tab，不用 code.tab 的 string）
    targets = matched_targets
    missing = [r for r in targets if not (r.change or "").strip()]
    if missing:
        tmis = Table(title="新增/缺少 value 的 strings mapping（执行前需补齐）")
        tmis.add_column("name", style="yellow")
        tmis.add_column("path", style="dim")
        for r in missing[:300]:
            tmis.add_row(r.name, r.path)
        if len(missing) > 300:
            tmis.add_row("...", f"... 共 {len(missing)} 条")
        console.print(tmis)
        opt = console.input(
            "[bold cyan]change 为空。回车/g=生成缺失, r=重新生成(仅当全部为空), s=单个生成, q=退出：[/bold cyan] "
        ).strip().lower()
        if opt == "":
            opt = "g"
        if opt == "q":
            return

        wb_file = project_root / "obf_out" / "string_words.txt"
        if not wb_file.is_file():
            ans = console.input(
                "[bold cyan]未找到词库。回车=立即生成；输入词库目录或 string_words.txt 路径：[/bold cyan] "
            ).strip()
            ans = normalize_path_string(ans)
            if ans == "":
                wordbank.generate_wordlists(project_root)
            else:
                p = Path(ans).expanduser().resolve()
                wb_file = p / "string_words.txt" if p.is_dir() else p
        if not wb_file.is_file():
            log_error(f"词库不存在：{wb_file}")
            return
        words = media_renamer.load_words_file(wb_file)
        it_words = iter(words)

        def _next_word() -> str:
            for w in it_words:
                if w:
                    return w
            return ""

        by_name_first: Dict[str, reader.MappingRow] = {}
        for r in targets:
            by_name_first.setdefault(r.name, r)
        have_change_names = {
            r.name for r in targets if (r.change or "").strip()
        }
        miss_change_names = [
            name for name, r in by_name_first.items() if not (r.change or "").strip()
        ]
        if opt == "r":
            if have_change_names:
                log_error("存在已生成 change，禁止重新生成覆盖。可用 g/s 仅填充空项，或去菜单c手工改。")
                return
            miss_change_names = list(by_name_first.keys())
        elif opt == "s":
            t1 = Table(title="可单个生成的空change条目(strings)")
            t1.add_column("#", justify="right", style="dim")
            t1.add_column("name", style="yellow")
            t1.add_column("path", style="dim")
            miss_rows = [by_name_first[name] for name in miss_change_names]
            for i, r in enumerate(miss_rows, start=1):
                t1.add_row(str(i), r.name, r.path)
            console.print(t1)
            pick = console.input("[bold cyan]输入编号：[/bold cyan] ").strip()
            if not pick.isdigit() or not (1 <= int(pick) <= len(miss_rows)):
                log_error("编号无效。")
                return
            miss_change_names = [miss_rows[int(pick) - 1].name]
        elif opt != "g":
            log_error("无效选项。")
            return

        for name in miss_change_names:
            w = _next_word()
            if not w:
                log_error("词库不足，无法生成更多 change。")
                return
            for r in str_rows:
                if r.type == "strings" and r.name == name:
                    r.change = w
        reader.write_mapping_tab(str_tab, str_rows, title=str_title or "Resource mapping")
        mapping_cache.save(project_root, mapping_cache.KIND_STRING, str_rows, str_tab, title=str_title or "Resource mapping")
        _sync_config_from_split_mappings(project_root)
        console.print("[green]已生成并回写 strings 的 change。[/green]")
        targets = matched_targets

    # 全量预览 -> 可手工删除 mapping（change=pass）-> 再执行
    if not _preview_and_prune_mapping_rows(
        project_root,
        kind=mapping_cache.KIND_STRING,
        rows=str_rows,
        tab_path=str_tab,
        title=str_title or "String mapping",
        target_types={"strings"},
        table_title="文案字符串混淆预览（可删除条目，change 将以明文写入代码）",
        show_hex_preview=False,
        prefix_filters=prefix_filters,
    ):
        return
    pass_synced = _propagate_string_pass_by_key(str_rows, matched_names)
    change_synced = _sync_string_changes_by_key(str_rows, matched_names)
    if pass_synced or change_synced:
        reader.write_mapping_tab(str_tab, str_rows, title=str_title or "String mapping")
        mapping_cache.save(project_root, mapping_cache.KIND_STRING, str_rows, str_tab, title=str_title or "String mapping")
        _sync_config_from_split_mappings(project_root)
        console.print(
            f"[dim]已按 strings key 同步多语言 mapping：pass {pass_synced} 条，change {change_synced} 条。[/dim]"
        )
    targets = matched_targets
    symbol_map = {r.name: r.change for r in targets if (r.change or "").strip().lower() != "pass"}
    if not symbol_map:
        pass_count = sum(1 for r in targets if (r.change or "").strip().lower() == "pass")
        empty_count = sum(1 for r in targets if not (r.change or "").strip())
        log_error(
            "无可替换项。\n"
            f"字符串 key 总数: {len(string_targets)}\n"
            f"本轮命中 key 数: {len(targets)}\n"
            f"pass 数: {pass_count}\n"
            f"空 change 数: {empty_count}\n"
            "请确认已加载带 change 的配置，或不要输入不匹配的前缀。"
        )
        return

    # 先回写原始 .strings 文件 key
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TextColumn("{task.completed}/{task.total}"),
        TimeElapsedColumn(),
        console=console,
        transient=False,
    ) as p0:
        t_strings = p0.add_task("回写 .strings key", total=max(1, len({r.path for r in targets})))

        def _cb_strings(stage: str, cur: int, total: int, rel: str) -> None:
            if stage == "replace-strings-file":
                p0.update(t_strings, total=max(1, total), completed=cur, description="回写 .strings key")

        strings_logs = media_renamer.replace_strings_file_keys(project_root, targets, progress_cb=_cb_strings)
    console.print(f"[green].strings 文件回写完成：{len(strings_logs)} 条。[/green]")

    code_files_total = len(media_renamer.collect_code_files(project_root))
    console.print(
        "[bold]扫描代码中的 @\"…\" 命中（边扫描边输出，[dim]编号用于下面「跳过」[/dim]）[/bold]"
    )
    console.print(
        "[dim]# │ 文件:行 │ key │ change │ 整行原文[/dim]"
    )

    def _on_stream_hit(h: media_renamer.LeftoverHit, n: int) -> None:
        ch = symbol_map.get(h.old_name, "")
        line_body = h.text.replace("\t", " ")
        console.print(
            f"[dim]{n:>6}[/dim] │ [dim]{h.file}[/dim]:[cyan]{h.line}[/cyan] │ "
            f"[yellow]{h.old_name}[/yellow] │ [green]{ch}[/green]"
        )
        console.print(f"       [white]{line_body}[/white]")

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TextColumn("{task.completed}/{task.total}"),
        TimeElapsedColumn(),
        console=console,
        transient=False,
    ) as progress:
        t_scan = progress.add_task("扫描重名字符串", total=max(1, code_files_total))

        def _cb_scan(stage: str, cur: int, total: int, rel: str) -> None:
            if stage == "scan-plain":
                progress.update(
                    t_scan,
                    total=max(1, total),
                    completed=cur,
                    description="扫描重名字符串",
                )

        leftovers = media_renamer.find_leftover_plain_strings(
            project_root,
            symbol_map.keys(),
            progress_cb=_cb_scan,
            on_hit=_on_stream_hit,
        )

    if not leftovers:
        console.print("[yellow]未找到可替换字符串。[/yellow]")
        return

    console.print(f"[dim]扫描结束，共 [bold]{len(leftovers)}[/bold] 条候选（已全部列出）。[/dim]")

    choice = console.input(
        "[bold cyan]输入 yes=全部替换；输入编号(空格/逗号分隔)=按上表序号跳过；输入 all=全部不替换：[/bold cyan] "
    ).strip().lower()
    if choice == "all":
        console.print("[dim]已选择全部不替换。[/dim]")
        return
    skip_keys = set()
    if choice != "yes":
        for tk in choice.replace(",", " ").split():
            if tk.isdigit():
                n = int(tk)
                if 1 <= n <= len(leftovers):
                    h = leftovers[n - 1]
                    skip_keys.add((h.file, h.line, h.old_name))

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TextColumn("{task.completed}/{task.total}"),
        TimeElapsedColumn(),
        console=console,
        transient=False,
    ) as p2:
        unique_files = len({h.file for h in leftovers})
        t_replace = p2.add_task("替换重名字符串(明文)", total=max(1, unique_files))

        def _cb_replace(stage: str, cur: int, total: int, rel: str) -> None:
            if stage == "replace-plain":
                p2.update(t_replace, total=max(1, total), completed=cur, description="替换重名字符串(明文)")

        logs = media_renamer.replace_plain_string_literals_by_hits(
            project_root, leftovers, symbol_map, skip_keys=skip_keys, progress_cb=_cb_replace
        )

    for i, lg in enumerate(logs, start=1):
        console.print(
            f"[dim][{i:>4}/{len(logs)}][/dim] [cyan]{lg.rule}[/cyan] [white]{lg.file}:{lg.line}[/white] "
            f"[yellow]{lg.old_name}[/yellow] -> [green]{lg.new_name}[/green]"
        )
    console.print(f"[green]文案字符串混淆完成：共替换 {len(logs)} 条。[/green]")


def flow_string_literals_to_hex() -> None:
    """
    菜单 s：将代码中 @\"…\" 转为 \\xNN。
    - 全部模式：不依赖 str.tab，逐字面量 UTF-8 转 hex（已是纯 \\x 则跳过）。
    - 映射模式：按 str.tab 中 strings 的 name/change（与旧版一致）。
    """
    log_banner_sub("s 文案字符串→16进制")
    project_root = ask_project_root()
    if project_root is None:
        return
    if not project_root.is_dir():
        log_error(f"目录不存在或不是文件夹：{project_root}")
        return
    ignore = read_ignore_configuration()
    if ignore is None:
        return

    mode = console.input(
        "[bold cyan]模式：回车/a=【全部】@\"字面量 转十六进制（无需 str.tab）；m=仅按 str.tab 映射：[/bold cyan] "
    ).strip().lower()
    if mode in ("q",):
        return
    all_mode = mode in ("", "a", "all", "y", "1")

    if all_mode:
        code_files_total = len(media_renamer.collect_code_files(project_root, ignore_names=ignore if ignore else None))
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            TextColumn("{task.completed}/{task.total}"),
            TimeElapsedColumn(),
            console=console,
            transient=False,
        ) as progress:
            t_hex = progress.add_task("全部字面量→16进制", total=max(1, code_files_total))

            def _cb_all(stage: str, cur: int, total: int, rel: str) -> None:
                if stage == "replace-all-str-hex":
                    progress.update(t_hex, total=max(1, total), completed=cur, description="全部 @\"…\"→16进制")

            logs = media_renamer.replace_all_objc_string_literals_to_hex(
                project_root,
                ignore_names=ignore if ignore else None,
                progress_cb=_cb_all,
            )
        for i, lg in enumerate(logs, start=1):
            console.print(
                f"[dim][{i:>4}/{len(logs)}][/dim] [cyan]{lg.rule}[/cyan] [white]{lg.file}:{lg.line}[/white] "
                f"[yellow]{lg.old_name[:120]}[/yellow] -> [green]{lg.new_name[:120]}[/green]"
            )
        console.print(f"[green]全部字面量 16 进制替换完成：共 {len(logs)} 处。[/green]")
        return

    str_loaded = _load_mapping_or_warn(project_root, mapping_cache.KIND_STRING)
    if not str_loaded:
        log_error("未读取/加载到字符串映射（string.tab）。请先执行菜单 1 或菜单 2 加载配置。")
        return
    str_rows, str_tab, _u1, str_title, _hc = str_loaded

    prefix_input = normalize_path_string(
        console.input("[bold cyan]可选：仅处理包含这些前缀的 key（空格分割，留空=全部）：[/bold cyan] ").strip()
    )
    if prefix_input.lower() == "q":
        return
    prefix_filters = [x for x in prefix_input.split() if x]

    string_targets = [r for r in str_rows if r.type == "strings"]
    matched_targets = [
        r
        for r in string_targets
        if not prefix_filters or any(f in r.name for f in prefix_filters)
    ]
    if prefix_filters and not matched_targets:
        sample_names = ", ".join(r.name for r in string_targets[:10]) or "无字符串 key"
        log_error(
            "前缀过滤后没有命中任何字符串 key，已停止且未修改 mapping。\n"
            f"输入前缀: {' '.join(prefix_filters)}\n"
            f"字符串 key 总数: {len(string_targets)}\n"
            f"示例 key: {sample_names}"
        )
        return

    pass_marked = 0
    if prefix_filters:
        for r in str_rows:
            if r.type != "strings":
                continue
            if (r.change or "").strip():
                continue
            if any(f in r.name for f in prefix_filters):
                continue
            r.change = "pass"
            pass_marked += 1
        if pass_marked:
            reader.write_mapping_tab(str_tab, str_rows, title=str_title or "Resource mapping")
            mapping_cache.save(project_root, mapping_cache.KIND_STRING, str_rows, str_tab, title=str_title or "Resource mapping")
            _sync_config_from_split_mappings(project_root)
            console.print(f"[dim]已将 {pass_marked} 条未命中前缀且空 change 的字符串映射标记为 pass。[/dim]")

    targets = matched_targets
    missing = [r for r in targets if not (r.change or "").strip()]
    if missing:
        log_error("存在 change 为空的 strings 项。请先在菜单 6 或菜单 c 中补齐 change。")
        return

    if not _preview_and_prune_mapping_rows(
        project_root,
        kind=mapping_cache.KIND_STRING,
        rows=str_rows,
        tab_path=str_tab,
        title=str_title or "String mapping",
        target_types={"strings"},
        table_title="文案→16进制预览（可删除条目；仅处理代码字面量）",
        show_hex_preview=True,
        prefix_filters=prefix_filters,
    ):
        return
    targets = matched_targets
    symbol_map = {r.name: r.change for r in targets if (r.change or "").strip().lower() != "pass"}
    if not symbol_map:
        pass_count = sum(1 for r in targets if (r.change or "").strip().lower() == "pass")
        empty_count = sum(1 for r in targets if not (r.change or "").strip())
        log_error(
            "无可处理项。\n"
            f"字符串 key 总数: {len(string_targets)}\n"
            f"本轮命中 key 数: {len(targets)}\n"
            f"pass 数: {pass_count}\n"
            f"空 change 数: {empty_count}\n"
            "请确认已加载带 change 的配置，或不要输入不匹配的前缀。"
        )
        return

    code_files_total = len(media_renamer.collect_code_files(project_root))
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TextColumn("{task.completed}/{task.total}"),
        TimeElapsedColumn(),
        console=console,
        transient=False,
    ) as progress:
        t_hex = progress.add_task("代码字面量→16进制", total=max(1, code_files_total))

        def _cb_hex(stage: str, cur: int, total: int, rel: str) -> None:
            if stage == "replace-str-hex":
                progress.update(t_hex, total=max(1, total), completed=cur, description="代码字面量→16进制")

        logs = media_renamer.replace_string_literals_hex_one_pass(
            project_root,
            symbol_map,
            ignore_names=ignore if ignore else None,
            progress_cb=_cb_hex,
        )

    for i, lg in enumerate(logs, start=1):
        console.print(
            f"[dim][{i:>4}/{len(logs)}][/dim] [cyan]{lg.rule}[/cyan] [white]{lg.file}:{lg.line}[/white] "
            f"[yellow]{lg.old_name}[/yellow] -> [green]{lg.new_name}[/green]"
        )
    console.print(f"[green]16进制字面量替换完成：共 {len(logs)} 条。[/green]")


_CODE_INSERT_TYPES = (
    "class",
    "interface",
    "method",
    "property",
    "protocol",
    "enum",
    "typedef",
    "string",
    "category",
)


def flow_insert_code_mapping_row() -> None:
    """
    菜单 i：向 code.tab 追加一行映射（依次询问 type / name / path / change / source）。
    """
    log_banner_sub("i 插入 code 映射")
    project_root = ask_project_root()
    if project_root is None:
        return
    if not project_root.is_dir():
        log_error(f"目录不存在或不是文件夹：{project_root}")
        return

    code_loaded = mapping_cache.load(project_root, mapping_cache.KIND_CODE)
    if code_loaded:
        rows, code_tab, _u, title, _hc = code_loaded
    else:
        out_dir = reader.resolve_default_output_dir(project_root, None)
        default_tab = out_dir / f"{reader.project_folder_name(project_root)}.code.tab"
        p = normalize_path_string(
            console.input(
                f"[bold cyan]未在缓存中加载 code 映射。请输入 code.tab 路径（回车={default_tab}）：[/bold cyan] "
            ).strip()
        )
        if p.lower() == "q":
            return
        code_tab = Path(p).expanduser().resolve() if p else default_tab
        code_tab.parent.mkdir(parents=True, exist_ok=True)
        if code_tab.is_file():
            rows = reader.read_mapping_tab(code_tab)
            title = reader.read_mapping_tab_title(code_tab)
        else:
            rows = []
            title = "Code mapping"

    console.print(f"[dim]类型可选：{', '.join(_CODE_INSERT_TYPES)}[/dim]")
    typ = normalize_path_string(console.input("[bold cyan]type（类型）：[/bold cyan] ").strip())
    if typ.lower() == "q":
        return
    if typ not in _CODE_INSERT_TYPES:
        log_error(f"类型必须是以下之一：{', '.join(_CODE_INSERT_TYPES)}")
        return
    name = normalize_path_string(console.input("[bold cyan]name（原始符号）：[/bold cyan] ").strip())
    if not name:
        log_error("name 不能为空。")
        return
    path = normalize_path_string(console.input("[bold cyan]path（相对项目根，可留空）：[/bold cyan] ").strip())
    change = console.input("[bold cyan]change（混淆目标，可留空）：[/bold cyan] ").strip()
    src = console.input("[bold cyan]source（回车=manual）：[/bold cyan] ").strip() or "manual"

    rows.append(reader.MappingRow(name=name, path=path, type=typ, source=src, change=change))
    reader.write_mapping_tab(code_tab, rows, title=title or "Code mapping")
    mapping_cache.save(project_root, mapping_cache.KIND_CODE, rows, code_tab, title=title or "Code mapping")
    _sync_config_from_split_mappings(project_root)
    console.print(f"[green]已追加一行并写回 {code_tab} 与数据库。[/green]")


def flow_strip_nslog() -> None:
    """菜单 log：用正则定位 NSLog(，配对删除整句调用。"""
    log_banner_sub("log 去除 NSLog")
    project_root = ask_project_root()
    if project_root is None:
        return
    if not project_root.is_dir():
        log_error(f"目录不存在或不是文件夹：{project_root}")
        return
    ignore = read_ignore_configuration()
    if ignore is None:
        return
    ans = console.input("[bold cyan]确认删除工程中全部 NSLog？(yes/no)：[/bold cyan] ").strip().lower()
    if ans != "yes":
        console.print("[dim]已取消。[/dim]")
        return

    code_files_total = len(code_obfuscator.collect_code_files(project_root, ignore_names=ignore if ignore else None))
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TextColumn("{task.completed}/{task.total}"),
        TimeElapsedColumn(),
        console=console,
        transient=False,
    ) as progress:
        task = progress.add_task("扫描并删除 NSLog", total=max(1, code_files_total))

        def _cb(cur: int, total: int, rel: str) -> None:
            progress.update(task, total=max(1, total), completed=cur, description=f"NSLog: {rel}")

        rows = code_obfuscator.strip_nslog_from_project(
            project_root, ignore_names=ignore if ignore else None, progress_cb=_cb
        )

    if not rows:
        console.print("[yellow]未发现可删除的 NSLog。[/yellow]")
        return
    tot = sum(n for _f, n in rows)
    t = Table(title="已处理文件")
    t.add_column("file", style="dim")
    t.add_column("条数", justify="right")
    for rel, n in rows[:500]:
        t.add_row(rel, str(n))
    if len(rows) > 500:
        t.add_row("...", f"... 共 {len(rows)} 个文件")
    console.print(t)
    console.print(f"[green]已删除 NSLog 共 {tot} 处（{len(rows)} 个文件）。[/green]")


def _load_wordbank_triplet(project_root: Path) -> Tuple[List[str], List[str], List[str], List[str]]:
    wb_dir = project_root / "obf_out"
    class_f = wb_dir / "class_words.txt"
    method_f = wb_dir / "method_words.txt"
    prop_f = wb_dir / "property_words.txt"
    string_f = wb_dir / "string_words.txt"
    if not (class_f.is_file() and method_f.is_file() and prop_f.is_file() and string_f.is_file()):
        wordbank.generate_wordlists(project_root)
    return (
        media_renamer.load_words_file(class_f),
        media_renamer.load_words_file(method_f),
        media_renamer.load_words_file(prop_f),
        media_renamer.load_words_file(string_f),
    )


def _filter_plan_by_rename_logs(
    project_root: Path,
    plan: Sequence[media_renamer.RenamePlan],
    logs: Sequence[str],
) -> List[media_renamer.RenamePlan]:
    """
    只保留实际已经改名成功、或目标文件已存在的计划，避免源文件缺失时先把代码引用改走。
    """
    root = project_root.resolve()
    ok_new_rels: Set[str] = set()
    ok_new_names: Set[str] = set()
    for lg in logs:
        if not (lg.startswith("renamed: ") or lg.startswith("skip-target-exists: ")):
            continue
        if " -> " not in lg:
            continue
        new_rel = lg.rsplit(" -> ", 1)[1].strip()
        ok_new_rels.add(new_rel)
        ok_new_names.add(Path(new_rel).name)

    out: List[media_renamer.RenamePlan] = []
    for it in plan:
        old_path = root / it.rel_path
        if it.typ == "imageset":
            new_path = old_path.parent.with_name(f"{it.new_name}.imageset")
        else:
            new_path = old_path.with_name(it.new_name)
        new_rel = new_path.relative_to(root).as_posix()
        ok_names = {it.new_name, new_path.name}
        if new_rel in ok_new_rels or ok_names.intersection(ok_new_names) or new_path.exists():
            out.append(it)
    return out


def flow_obfuscate_code_symbols() -> None:
    """
    菜单 7：代码混淆（mapping 中 class/interface/method/property/protocol/enum/typedef/string 全类型；
    string 类型不在此做 @\"…\" 十六进制改写；符号替换不修改 #import \"*.h\" 双引号路径。
    """
    log_banner_sub("⑦ 代码混淆（全类型符号）")
    project_root = ask_project_root()
    if project_root is None or not project_root.is_dir():
        return
    code_loaded = _load_mapping_or_warn(project_root, mapping_cache.KIND_CODE)
    if not code_loaded:
        log_error("未读取/加载到代码映射（code.tab）。请先执行菜单1或2。")
        return
    rows, code_tab, _u, title, _hc = code_loaded
    removed_dup = code_obfuscator.dedupe_non_class_rows_by_name(rows)
    if removed_dup > 0:
        reader.write_mapping_tab(code_tab, rows, title=title or "Code mapping")
        mapping_cache.save(project_root, mapping_cache.KIND_CODE, rows, code_tab, title=title or "Code mapping")
        _sync_config_from_split_mappings(project_root)
        console.print(f"[dim]code 去重：已移除 {removed_dup} 条非 class 重复 name 映射（已同步）。[/dim]")
    prefix_filters = [x for x in normalize_path_string(console.input("[bold cyan]可选前缀过滤（空格分隔，留空=全部）：[/bold cyan] ").strip()).split() if x]
    ignore = read_ignore_configuration()
    if ignore is None:
        return

    code_target_types = {
        "class",
        "interface",
        "category",
        "method",
        "property",
        "protocol",
        "enum",
        "typedef",
        "string",
    }
    code_targets = [r for r in rows if r.type in code_target_types]
    matched_targets = [
        r
        for r in code_targets
        if not prefix_filters or code_obfuscator._row_matches_prefix_filters(r, prefix_filters)
    ]
    if prefix_filters and not matched_targets:
        sample_names = ", ".join(r.name for r in code_targets[:10]) or "无代码符号"
        log_error(
            "前缀过滤后没有命中任何代码符号，已停止且未修改 mapping。\n"
            f"输入前缀: {' '.join(prefix_filters)}\n"
            f"代码符号总数: {len(code_targets)}\n"
            f"示例符号: {sample_names}"
        )
        return

    missing_before_fill = [r for r in matched_targets if not (r.change or "").strip()]
    _print_new_mapping_rows(
        "新增/缺少 value 的 code mapping（执行前将自动补齐）",
        missing_before_fill,
    )

    class_words, method_words, prop_words, string_words = _load_wordbank_triplet(project_root)
    generated, marked_pass = code_obfuscator.fill_change_for_symbol_rows(
        rows,
        class_words=class_words,
        method_words=method_words,
        property_words=prop_words,
        string_words=string_words,
        prefix_filters=prefix_filters,
    )
    if generated or marked_pass:
        reader.write_mapping_tab(code_tab, rows, title=title or "Code mapping")
        mapping_cache.save(project_root, mapping_cache.KIND_CODE, rows, code_tab, title=title or "Code mapping")
        _sync_config_from_split_mappings(project_root)
        if generated:
            console.print(f"[dim]已在执行前自动补齐 {generated} 条 code mapping 的 value。[/dim]")

    unified_class = code_obfuscator.unify_class_interface_mapping_changes_by_name(rows)
    if unified_class > 0:
        reader.write_mapping_tab(code_tab, rows, title=title or "Code mapping")
        mapping_cache.save(project_root, mapping_cache.KIND_CODE, rows, code_tab, title=title or "Code mapping")
        _sync_config_from_split_mappings(project_root)
        console.print(f"[dim]已统一 {unified_class} 条 class/interface 映射的 value（并写回 code.tab）。[/dim]")

    unified = code_obfuscator.unify_non_class_mapping_changes_by_name(rows)
    if unified > 0:
        reader.write_mapping_tab(code_tab, rows, title=title or "Code mapping")
        mapping_cache.save(project_root, mapping_cache.KIND_CODE, rows, code_tab, title=title or "Code mapping")
        _sync_config_from_split_mappings(project_root)
        console.print(f"[dim]已统一 {unified} 条同名非类映射的 change（并写回 code.tab）。[/dim]")

    if not _preview_and_prune_mapping_rows(
        project_root,
        kind=mapping_cache.KIND_CODE,
        rows=rows,
        tab_path=code_tab,
        title=title or "Code mapping",
        target_types=code_target_types,
        table_title="代码混淆预览（class/interface/category/method/property/protocol/enum/typedef/string，可删除条目）",
        show_hex_preview=False,
        prefix_filters=prefix_filters,
        hex_preview_types={"string"},
    ):
        return

    symbol_map = code_obfuscator.build_symbol_map(rows, prefix_filters=prefix_filters)
    method_map = code_obfuscator.build_method_map(rows, prefix_filters=prefix_filters)
    category_map = code_obfuscator.build_category_map(rows, prefix_filters=prefix_filters)
    property_names = code_obfuscator.build_property_name_set(rows, prefix_filters=prefix_filters)

    files = code_obfuscator.collect_code_files(project_root, ignore_names=ignore if ignore else None)
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TextColumn("{task.completed}/{task.total}"),
        TimeElapsedColumn(),
        console=console,
        transient=False,
    ) as pr:
        task = pr.add_task("代码混淆", total=max(1, len(files)))

        def cb(i: int, total: int, rel: str) -> None:
            pr.update(task, completed=i, total=max(1, total), description="代码混淆")

        logs = code_obfuscator.apply_symbol_replacements(
            project_root,
            symbol_map,
            method_map=method_map,
            category_map=category_map,
            property_names=property_names,
            ignore_names=ignore if ignore else None,
            progress_cb=cb,
        )
    for i, lg in enumerate(logs[:800], start=1):
        console.print(f"[dim][{i}/{len(logs)}][/dim] [cyan]{lg.rule}[/cyan] {lg.file}:{lg.line} [yellow]{lg.old}[/yellow] -> [green]{lg.new}[/green]")
    console.print(f"[green]代码混淆完成：{len(logs)} 条。[/green]")
    reader.write_mapping_tab(code_tab, rows, title=title or "Code mapping")
    mapping_cache.save(project_root, mapping_cache.KIND_CODE, rows, code_tab, title=title or "Code mapping")
    _sync_config_from_split_mappings(project_root)
    console.print("[dim]已同步当前 mapping（change）到 code.tab 与数据库。[/dim]")


def flow_rename_code_files() -> None:
    """
    菜单 8：代码文件名替换（import -> 文件名 -> pbxproj）。
    """
    log_banner_sub("⑧ 代码文件名替换")
    project_root = ask_project_root()
    if project_root is None or not project_root.is_dir():
        return
    code_loaded = _load_mapping_or_warn(project_root, mapping_cache.KIND_CODE)
    if not code_loaded:
        log_error("未读取/加载到代码映射（code.tab）。请先执行菜单1或2。")
        return
    rows, code_tab, _u, title, _hc = code_loaded
    prefix_filters = [x for x in normalize_path_string(console.input("[bold cyan]可选前缀过滤（空格分隔，留空=全部）：[/bold cyan] ").strip()).split() if x]
    ignore = read_ignore_configuration()
    if ignore is None:
        return

    class_targets = [r for r in rows if r.type in {"class", "interface"}]
    matched_targets = [
        r
        for r in class_targets
        if not prefix_filters or any(f in r.name for f in prefix_filters)
    ]
    if prefix_filters and not matched_targets:
        sample_names = ", ".join(r.name for r in class_targets[:10]) or "无 class/interface"
        log_error(
            "前缀过滤后没有命中任何 class/interface，已停止且未修改 mapping。\n"
            f"输入前缀: {' '.join(prefix_filters)}\n"
            f"class/interface 总数: {len(class_targets)}\n"
            f"示例名称: {sample_names}"
        )
        return

    missing_before_fill = [r for r in matched_targets if not (r.change or "").strip()]
    _print_new_mapping_rows(
        "新增/缺少 value 的 class/interface mapping（执行前将自动补齐）",
        missing_before_fill,
    )

    class_words, _, _, _ = _load_wordbank_triplet(project_root)
    # 填充 class/interface 的空 change
    dummy_rows = class_targets
    used = {r.change for r in rows if (r.change or "").strip() and r.change.lower() != "pass"}
    it = iter(class_words)
    filled_count = 0
    for r in dummy_rows:
        if (r.change or "").strip():
            continue
        if prefix_filters and not any(f in r.name for f in prefix_filters):
            r.change = "pass"
            continue
        for w in it:
            if w and w not in used:
                used.add(w)
                r.change = w
                filled_count += 1
                break
    reader.write_mapping_tab(code_tab, rows, title=title or "Code mapping")
    mapping_cache.save(project_root, mapping_cache.KIND_CODE, rows, code_tab, title=title or "Code mapping")
    _sync_config_from_split_mappings(project_root)
    if filled_count:
        console.print(f"[dim]已在执行前自动补齐 {filled_count} 条 class/interface mapping 的 value。[/dim]")

    unified_class = code_obfuscator.unify_class_interface_mapping_changes_by_name(rows)
    if unified_class > 0:
        reader.write_mapping_tab(code_tab, rows, title=title or "Code mapping")
        mapping_cache.save(project_root, mapping_cache.KIND_CODE, rows, code_tab, title=title or "Code mapping")
        _sync_config_from_split_mappings(project_root)
        console.print(f"[dim]已统一 {unified_class} 条 class/interface 映射的 value（并写回 code.tab）。[/dim]")

    category_added, category_filled = _fill_category_file_mapping_rows(
        project_root,
        rows,
        class_words,
        prefix_filters=prefix_filters,
        ignore_names=ignore if ignore else None,
    )
    if category_added or category_filled:
        reader.write_mapping_tab(code_tab, rows, title=title or "Code mapping")
        mapping_cache.save(project_root, mapping_cache.KIND_CODE, rows, code_tab, title=title or "Code mapping")
        _sync_config_from_split_mappings(project_root)
        console.print(
            f"[dim]已补齐 category 文件名 mapping：新增 {category_added} 条，生成 value {category_filled} 条。[/dim]"
        )

    if not _preview_and_prune_mapping_rows(
        project_root,
        kind=mapping_cache.KIND_CODE,
        rows=rows,
        tab_path=code_tab,
        title=title or "Code mapping",
        target_types={"class", "interface", "category"},
        table_title="代码文件名替换预览（class/interface/category，可删除条目）",
        show_hex_preview=False,
        prefix_filters=prefix_filters,
    ):
        return

    file_map = code_obfuscator.plan_code_file_renames(rows, prefix_filters=prefix_filters)
    if not file_map:
        pass_count = sum(1 for r in matched_targets if (r.change or "").strip().lower() == "pass")
        empty_count = sum(1 for r in matched_targets if not (r.change or "").strip())
        log_error(
            "无可替换文件名。\n"
            f"class/interface 总数: {len(class_targets)}\n"
            f"本轮命中数: {len(matched_targets)}\n"
            f"pass 数: {pass_count}\n"
            f"空 change 数: {empty_count}\n"
            "请确认已加载带 change 的配置，或不要输入不匹配的前缀。"
        )
        return

    path_map = code_obfuscator.build_code_file_path_map(
        rows,
        file_map,
        prefix_filters=prefix_filters,
    )

    logs = code_obfuscator.apply_code_file_renames(
        project_root,
        file_map,
        path_map=path_map,
        ignore_names=ignore if ignore else None,
    )
    for i, lg in enumerate(logs[:800], start=1):
        console.print(f"[dim][{i}/{len(logs)}][/dim] [cyan]rename[/cyan] {lg}")
    console.print(f"[green]代码文件名替换完成：{len(logs)} 条日志。[/green]")

    clean_logs = code_obfuscator.clean_unwanted_bundle_resource_refs(project_root)
    for i, lg in enumerate(clean_logs, start=1):
        console.print(f"[dim][clean {i}/{len(clean_logs)}][/dim] [cyan]resource-clean[/cyan] {lg}")
    if clean_logs:
        console.print(f"[green]已清理 README.md / Thumbs.db 的资源引用：{len(clean_logs)} 条。[/green]")

    # 支持“生成新 code.tab”命名
    out_dir = reader.resolve_default_output_dir(project_root, None)
    default_name = f"{reader.project_folder_name(project_root)}.code.{datetime.now().strftime('%Y%m%d_%H%M%S')}.tab"
    name = normalize_path_string(console.input(f"[bold cyan]可选输出新的code.tab（回车默认 {default_name}）：[/bold cyan] ").strip()) or default_name
    out_tab = out_dir / name
    reader.write_mapping_tab(out_tab, rows, title=title or "Code mapping")
    mapping_cache.save(project_root, mapping_cache.KIND_CODE, rows, out_tab, title=title or "Code mapping")
    _sync_config_from_split_mappings(project_root)
    console.print(f"[green]已写出新的 code.tab：{out_tab}[/green]")


def flow_one_click_all() -> None:
    """
    菜单 9：一键执行 4/5/6/7/8（要求映射 change 已准备好）。
    """
    log_banner_sub("⑨ 一键替换")
    project_root = ask_project_root()
    if project_root is None or not project_root.is_dir():
        return
    media_loaded = _load_mapping_or_warn(project_root, mapping_cache.KIND_MEDIA)
    string_loaded = _load_mapping_or_warn(project_root, mapping_cache.KIND_STRING)
    code_loaded = _load_mapping_or_warn(project_root, mapping_cache.KIND_CODE)
    if not (media_loaded and string_loaded and code_loaded):
        log_error("缺少 media/string/code 映射，请先执行菜单1或2。")
        return
    media_rows = media_loaded[0]
    string_rows = string_loaded[0]
    code_rows = code_loaded[0]
    unified_code = code_obfuscator.unify_non_class_mapping_changes_by_name(code_rows)
    if unified_code > 0:
        reader.write_mapping_tab(code_loaded[1], code_rows, title=code_loaded[3] or "Code mapping")
        mapping_cache.save(
            project_root, mapping_cache.KIND_CODE, code_rows, code_loaded[1], title=code_loaded[3] or "Code mapping"
        )
        _sync_config_from_split_mappings(project_root)
        console.print(f"[dim]已统一 {unified_code} 条同名非类映射的 change（并写回 code.tab）。[/dim]")
    unified_string = _sync_string_changes_by_key(string_rows)
    if unified_string > 0:
        reader.write_mapping_tab(string_loaded[1], string_rows, title=string_loaded[3] or "String mapping")
        mapping_cache.save(
            project_root, mapping_cache.KIND_STRING, string_rows, string_loaded[1], title=string_loaded[3] or "String mapping"
        )
        _sync_config_from_split_mappings(project_root)
        console.print(f"[dim]已按 strings key 统一 {unified_string} 条多语言 mapping 的 change。[/dim]")

    # 一键执行前：统一全量预览，可手工删项（change -> pass）
    if not _preview_and_prune_mapping_rows(
        project_root,
        kind=mapping_cache.KIND_MEDIA,
        rows=media_rows,
        tab_path=media_loaded[1],
        title=media_loaded[3] or "Media mapping",
        target_types={"imageset", "image", "mp3", "mp4", "json"},
        table_title="一键前预览：media（可删除条目）",
        show_hex_preview=False,
    ):
        return
    if not _preview_and_prune_mapping_rows(
        project_root,
        kind=mapping_cache.KIND_STRING,
        rows=string_rows,
        tab_path=string_loaded[1],
        title=string_loaded[3] or "String mapping",
        target_types={"strings"},
        table_title="一键前预览：string（可删除条目）",
        show_hex_preview=False,
    ):
        return
    pass_synced = _propagate_string_pass_by_key(string_rows)
    change_synced = _sync_string_changes_by_key(string_rows)
    if pass_synced or change_synced:
        reader.write_mapping_tab(string_loaded[1], string_rows, title=string_loaded[3] or "String mapping")
        mapping_cache.save(
            project_root, mapping_cache.KIND_STRING, string_rows, string_loaded[1], title=string_loaded[3] or "String mapping"
        )
        _sync_config_from_split_mappings(project_root)
        console.print(
            f"[dim]已按 strings key 同步一键 string mapping：pass {pass_synced} 条，change {change_synced} 条。[/dim]"
        )
    if not _preview_and_prune_mapping_rows(
        project_root,
        kind=mapping_cache.KIND_CODE,
        rows=code_rows,
        tab_path=code_loaded[1],
        title=code_loaded[3] or "Code mapping",
        target_types={"class", "interface", "method", "property", "protocol", "enum", "typedef", "string"},
        table_title="一键前预览：code（可删除条目）",
        show_hex_preview=False,
        hex_preview_types={"string"},
    ):
        return

    def _has_empty(rows, types):
        for r in rows:
            if r.type in types and not (r.change or "").strip():
                return True
        return False

    if _has_empty(media_rows, {"imageset", "image", "mp3", "mp4", "json"}) or _has_empty(string_rows, {"strings"}) or _has_empty(code_rows, {"class", "interface", "method", "property", "protocol", "enum", "typedef", "string"}):
        log_error("存在空 change，无法一键替换。请先补齐 change（可用菜单5/6/7/8/c）。")
        return

    # 4
    resource_mutator.mutate_resources_md5_and_mtime(project_root)
    # 5
    plan, _ = media_renamer.build_media_rename_plan_from_change(media_rows)
    non_json_plan = [it for it in plan if it.typ != "json"]
    json_plan = [it for it in plan if it.typ == "json"]
    non_json_logs = media_renamer.apply_media_renames(project_root, non_json_plan)
    non_json_done_plan = _filter_plan_by_rename_logs(project_root, non_json_plan, non_json_logs)
    media_renamer.replace_xcode_resource_file_refs(project_root, non_json_done_plan)
    media_renamer.replace_interface_builder_resource_refs(project_root, non_json_done_plan)
    media_renamer.replace_json_resource_refs(project_root, non_json_done_plan)
    media_renamer.replace_media_code_refs_combined(
        project_root,
        symbol_map_image_calls=media_renamer.build_resource_reference_map(
            [it for it in non_json_done_plan if it.typ in {"imageset", "image"}]
        ),
        symbol_map_all=media_renamer.build_resource_reference_map(non_json_done_plan),
        extra_macros=[],
    )
    json_rename_logs = media_renamer.apply_media_renames(project_root, json_plan)
    json_done_plan = _filter_plan_by_rename_logs(project_root, json_plan, json_rename_logs)
    media_renamer.replace_xcode_resource_file_refs(project_root, json_done_plan)
    json_code_map = {it.old_name: it.new_name for it in json_done_plan}
    for it in json_done_plan:
        old_stem = Path(it.old_name).stem
        new_stem = Path(it.new_name).stem
        if old_stem and new_stem:
            json_code_map.setdefault(old_stem, new_stem)
    media_renamer.replace_media_code_refs_combined(
        project_root,
        symbol_map_image_calls={},
        symbol_map_all=json_code_map,
        extra_macros=[],
    )
    # 6（文案明文；16 进制请主菜单 s 单独执行）
    sm = {r.name: r.change for r in string_rows if r.type == "strings" and (r.change or "").strip().lower() != "pass"}
    media_renamer.replace_strings_file_keys(project_root, string_rows)
    media_renamer.replace_plain_string_literals_one_pass(project_root, sm)
    # 7
    sym = code_obfuscator.build_symbol_map(code_rows)
    meth = code_obfuscator.build_method_map(code_rows)
    prop_names = code_obfuscator.build_property_name_set(code_rows)
    code_obfuscator.apply_symbol_replacements(project_root, sym, method_map=meth, property_names=prop_names)
    # 8
    fmap = code_obfuscator.plan_code_file_renames(code_rows)
    code_obfuscator.apply_code_file_renames(project_root, fmap)
    code_obfuscator.clean_unwanted_bundle_resource_refs(project_root)

    console.print(
        "[bold green]一键替换执行完成（4/5/6/7/8）。"
        "[/bold green]\n[dim]若需将文案字面量改为 16 进制，请再执行主菜单 s。[/dim]"
    )


def flow_query_mapping() -> None:
    """
    菜单 c：按原始名字或混淆后名字查询。
    """
    log_banner_sub("ⓒ mapping 查询")
    project_root = ask_project_root()
    if project_root is None:
        return
    if not project_root.is_dir():
        log_error(f"目录不存在或不是文件夹：{project_root}")
        return

    while True:
        q = normalize_path_string(
            console.input("[bold cyan]输入原始名字或混淆后名字进行查询（q 退出）：[/bold cyan] ").strip()
        )
        if q.lower() == "q":
            break
        results = mapping_cache.query_by_name_or_change(project_root, q)
        if not results:
            console.print("[yellow]未查询到结果。[/yellow]")
            continue
        t = Table(title=f"查询结果：{q}")
        t.add_column("#", justify="right", style="dim")
        t.add_column("match", style="cyan")
        t.add_column("kind", style="cyan")
        t.add_column("title", style="green")
        t.add_column("tab", style="dim")
        t.add_column("type")
        t.add_column("name(原始)")
        t.add_column("path")
        t.add_column("change(混淆后)", style="yellow")
        for idx, item in enumerate(results, start=1):
            r = item["row"]
            t.add_row(
                str(idx),
                item.get("matched_by", ""),
                item["kind"],
                item.get("title", ""),
                item.get("tab_path", ""),
                r.type,
                r.name,
                r.path,
                r.change,
            )
        console.print(t)

        ans = console.input(
            "[bold cyan]是否要修改这些 mapping 的 change？(yes/no, q退出)：[/bold cyan] "
        ).strip().lower()
        if ans == "q":
            break
        if ans != "yes":
            continue

        target = console.input(
            "[bold cyan]输入要修改的编号（空格/逗号分隔），或 all：[/bold cyan] "
        ).strip().lower()
        if target == "q":
            break
        if target == "all":
            ids = list(range(1, len(results) + 1))
        else:
            ids = []
            for tk in target.replace(",", " ").split():
                if tk.isdigit():
                    n = int(tk)
                    if 1 <= n <= len(results):
                        ids.append(n)
            ids = sorted(set(ids))
        if not ids:
            console.print("[yellow]未选择有效编号。[/yellow]")
            continue

        # 按 kind 分组回写到各自 tab + sqlite
        grouped = {}
        for i in ids:
            it = results[i - 1]
            grouped.setdefault(it["kind"], []).append(it)

        for kind, items in grouped.items():
            loaded = mapping_cache.load(project_root, kind)
            if loaded is None:
                continue
            rows_loaded, tab_path, _updated, title, _has_change = loaded
            idx_by_key = {(r.type, r.name, r.path): r for r in rows_loaded}
            for it in items:
                rr = it["row"]
                key = (rr.type, rr.name, rr.path)
                if key not in idx_by_key:
                    continue
                new_change = normalize_path_string(
                    console.input(
                        f"[bold cyan]编号 {results.index(it)+1} 新 change（当前: {idx_by_key[key].change}）：[/bold cyan] "
                    ).strip()
                )
                if new_change.lower() == "q":
                    continue
                idx_by_key[key].change = new_change

            reader.write_mapping_tab(tab_path, rows_loaded, title=title or "Mapping")
            mapping_cache.save(project_root, kind, rows_loaded, tab_path, title=title)
            if kind in {mapping_cache.KIND_MEDIA, mapping_cache.KIND_STRING, mapping_cache.KIND_CODE}:
                _sync_config_from_split_mappings(project_root)
            console.print(f"[green]已回写 {kind} mapping：{tab_path}[/green]")


def flow_clear_all_outputs_and_sqlite() -> None:
    """
    菜单 0：清空 obf_out 与全部 sqlite 缓存文件。
    """
    log_banner_sub("⓪ 清空缓存与输出")
    project_root = ask_project_root()
    if project_root is None:
        console.print("[dim]已返回主菜单。[/dim]")
        return
    if not project_root.is_dir():
        log_error(f"目录不存在或不是文件夹：{project_root}")
        return

    removed = 0
    obf_out = project_root / "obf_out"
    if obf_out.exists():
        shutil.rmtree(obf_out, ignore_errors=True)
        removed += 1

    # mapping_cache 的 sqlite
    removed += mapping_cache.clear_all_cache_files()

    # 词库 sqlite 也清理（含旧版工具目录 .cache 与新版用户缓存目录）
    removed += wordbank.clear_all_cache_files()

    console.print(
        Panel.fit(
            f"[bold green]已清空完成[/bold green]\n"
            f"项目输出目录: [dim]{obf_out}[/dim]\n"
            f"清理文件数量: [white]{removed}[/white]",
            title="清理结果",
            border_style="green",
        )
    )


def flow_remove_empty_asset_dirs() -> None:
    """
    菜单 r：删除 *.xcassets 下没有任何文件的空目录。
    """
    log_banner_sub("ⓡ 清理空资源目录")
    project_root = ask_project_root()
    if project_root is None:
        console.print("[dim]已返回主菜单。[/dim]")
        return
    if not project_root.is_dir():
        log_error(f"目录不存在或不是文件夹：{project_root}")
        return

    asset_roots = sorted(p for p in project_root.rglob("*.xcassets") if p.is_dir())
    if not asset_roots:
        log_error("未找到 *.xcassets 目录。")
        return

    removed: List[Path] = []
    errors: List[Tuple[Path, str]] = []
    for asset_root in asset_roots:
        dirs = sorted(
            (p for p in asset_root.rglob("*") if p.is_dir()),
            key=lambda p: len(p.parts),
            reverse=True,
        )
        for d in dirs:
            try:
                if any(d.iterdir()):
                    continue
                d.rmdir()
                removed.append(d)
            except OSError as e:
                errors.append((d, str(e)))

    if removed:
        table = Table(title="已删除的空资源目录")
        table.add_column("#", justify="right", style="dim")
        table.add_column("path", style="yellow")
        for idx, p in enumerate(removed[:300], start=1):
            table.add_row(str(idx), p.relative_to(project_root).as_posix())
        if len(removed) > 300:
            table.add_row("...", f"... 共 {len(removed)} 条，仅展示前 300 条")
        console.print(table)

    if errors:
        table = Table(title="删除失败的空资源目录")
        table.add_column("path", style="yellow")
        table.add_column("error", style="red")
        for p, err in errors[:100]:
            table.add_row(p.relative_to(project_root).as_posix(), err)
        if len(errors) > 100:
            table.add_row("...", f"... 共 {len(errors)} 条")
        console.print(table)

    console.print(
        Panel.fit(
            f"[bold green]空资源目录清理完成[/bold green]\n"
            f"扫描 xcassets: [white]{len(asset_roots)}[/white]\n"
            f"删除目录: [white]{len(removed)}[/white]\n"
            f"失败目录: [white]{len(errors)}[/white]",
            title="清理结果",
            border_style="green",
        )
    )


# ---------------------------------------------------------------------------
# 根菜单循环
# ---------------------------------------------------------------------------


def menu_root() -> None:
    """根菜单：直到用户输入 q 退出。"""
    while True:
        draw_main_menu()
        choice = console.input(
            "[bold green]请选择 [0/1/2/3/4/5/6/s/7/8/9/i/r/l/c/h/q][/bold green] "
        ).strip().lower()

        if choice == "q":
            console.print(Panel.fit("[bold]再见。[/bold]", style="cyan", border_style="cyan"))
            break
        if choice == "h":
            show_root_help()
            continue
        if choice == "0":
            flow_clear_all_outputs_and_sqlite()
            continue
        if choice == "1":
            flow_read_project()
            continue
        if choice == "2":
            flow_load_config()
            continue
        if choice == "3":
            flow_generate_wordbank()
            continue
        if choice == "4":
            flow_mutate_resource_fingerprints()
            continue
        if choice == "5":
            flow_rename_media_assets()
            continue
        if choice == "6":
            flow_obfuscate_string_resources()
            continue
        if choice == "s":
            flow_string_literals_to_hex()
            continue
        if choice == "7":
            flow_obfuscate_code_symbols()
            continue
        if choice == "8":
            flow_rename_code_files()
            continue
        if choice == "9":
            flow_one_click_all()
            continue
        if choice == "l":
            flow_strip_nslog()
            continue
        if choice == "c":
            flow_query_mapping()
            continue
        if choice == "i":
            flow_insert_code_mapping_row()
            continue
        if choice == "r":
            flow_remove_empty_asset_dirs()
            continue

        console.print("[yellow]无效输入，请输入 0、1、2、3、4、5、6、s、7、8、9、i、r、l、c、h 或 q。[/yellow]")


def main() -> None:
    """程序入口：打印欢迎信息并进入交互式根菜单。"""
    console.print(
        Panel.fit(
            "[bold white]Objective-C 混淆 · 映射表生成[/bold white]\n"
            "[dim]资源 scan / 代码 libclang · 缓存 SQLite + 内存 · 输出列 name, path, type, source, change[/dim]",
            border_style="bright_white",
        )
    )
    menu_root()


if __name__ == "__main__":
    main()
