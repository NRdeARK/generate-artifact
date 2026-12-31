#!/usr/bin/env python3
"""page_sync: validate and render a general page (report, plan, comparison, dashboard) in the shared artifact style.

Stdlib only, no network. One page.json (schema page/1) made of tabs and blocks. See ../SKILL.md for the block types.

    page_sync.py validate  <page.json> [--strict]
    page_sync.py render    <page.json> [-o out.html] [--theme NAME|FILE.css] [--fonts local|google] [--dry-run]
    page_sync.py i18n-diff <page.json>

Exit codes: 0 ok; 1 findings; 2 unreadable data or missing shared/.
"""
import argparse
import json
import logging
import sys
from datetime import datetime
from pathlib import Path

if sys.version_info < (3, 9):
    sys.exit("page_sync needs Python 3.9 or newer. Run it with a newer interpreter.")

SKILL_DIR = Path(__file__).resolve().parent.parent
SHARED_DIR = SKILL_DIR.parent / "solution-artifact" / "shared"
if not (SHARED_DIR / "page_kit.py").is_file():
    sys.stderr.write(f"shared/ is missing: expected {SHARED_DIR / 'page_kit.py'}. Reinstall the generate-artifact plugin; shared/ comes inside skills/solution-artifact/.\n")
    sys.exit(2)
sys.path.insert(0, str(SHARED_DIR))
import artifact_core as core  # noqa: E402
import page_kit as kit  # noqa: E402
import timing  # noqa: E402
from artifact_core import DataError, esc  # noqa: E402

log = logging.getLogger("page_sync")

SCHEMA = "page/1"
KINDS = ("report", "plan", "comparison", "dashboard")
TONES = ("info", "good", "warn", "bad")
STEP_STATES = ("done", "doing", "todo")
CELL_STATES = ("ok", "warn", "bad")
TEXT_KEYS = {"title", "subtitle", "label", "body", "text", "caption", "source", "columns", "rows", "tag", "criterion", "values", "name", "why", "unit"}


# --------------------------------------------------------------------------- data

def flatten(obj, path="", key=None):
    """{dotted.path: text} for every string under a text key, including strings inside lists (table cells)."""
    if isinstance(obj, str):
        return {path: obj} if key in TEXT_KEYS else {}
    pairs = obj.items() if isinstance(obj, dict) else enumerate(obj) if isinstance(obj, list) else ()
    out = {}
    for name, value in pairs:
        out.update(flatten(value, f"{path}.{name}" if path else str(name), name if isinstance(obj, dict) else key))
    return out


def tabs_of(data):
    return [t for t in data.get("tabs") or [] if isinstance(t, dict) and isinstance(t.get("id"), str)] if isinstance(data.get("tabs"), list) else []


def build_entries(data):
    """One entry per block, so an edit makes only that block's Thai stale."""
    entries = {"page": flatten({k: data[k] for k in ("title", "subtitle") if k in data})}
    for tab in tabs_of(data):
        entries[f"tab.{tab['id']}"] = flatten({"label": tab.get("label")})
        for index, block in enumerate(tab.get("blocks") or []):
            entries[f"{tab['id']}.{index}"] = flatten(block)
    return {key: text for key, text in entries.items() if text}


def th_path(page_file):
    return page_file.with_name(f"{page_file.stem}.th.json")


# --------------------------------------------------------------------------- validation

def check_items(c, block, where, each):
    items = c.objects(block, "items", where)
    if not items:
        c.error("missing-field", f"{where}.items", "needs at least one item.")
    for index, item in enumerate(items):
        each(item, f"{where}.items[{index}]")


def need_source(c, block, where):
    if not c.get(block, "source", where, required=False):
        c.warn("no-source", f"{where}.source", "numbers need a source the reader can check: where they came from and the date.")


def check_text(c, block, where):
    c.get(block, "body", where)


def check_callout(c, block, where):
    c.enum(block, "tone", TONES, where)
    c.get(block, "body", where)


def check_stats(c, block, where):
    def each(item, at):
        c.get(item, "value", at)
        c.get(item, "label", at)
        c.enum(item, "tone", TONES, at, required=False)
    check_items(c, block, where, each)
    need_source(c, block, where)


def check_cards(c, block, where):
    check_items(c, block, where, lambda item, at: [c.get(item, key, at, required=key != "tag") for key in ("title", "body", "tag")])


def check_cells(c, row, columns, where):
    if not isinstance(row, list) or len(row) != len(columns):
        c.error("bad-shape", where, f"must be a list of {len(columns)} cells, one per column.")
        return
    for index, cell in enumerate(row):
        if isinstance(cell, dict):
            c.get(cell, "text", f"{where}[{index}]")
            c.enum(cell, "status", CELL_STATES, f"{where}[{index}]")
        elif not isinstance(cell, str):
            c.error("bad-shape", f"{where}[{index}]", "must be text, or {text, status}.")


def check_table(c, block, where):
    c.get(block, "caption", where)
    columns, rows = c.get(block, "columns", where, list) or [], c.get(block, "rows", where, list) or []
    if not columns or any(not isinstance(x, str) for x in columns) or not rows:
        c.error("bad-shape", where, "a table needs text columns and at least one row.")
    for index, row in enumerate(rows):
        check_cells(c, row, columns, f"{where}.rows[{index}]")


def check_bars(c, block, where):
    c.get(block, "caption", where)
    c.get(block, "unit", where, required=False)
    check_items(c, block, where, lambda item, at: (c.get(item, "label", at), c.number(item, "value", at)))
    need_source(c, block, where)


def check_steps(c, block, where):
    def each(item, at):
        c.get(item, "title", at)
        c.get(item, "body", at, required=False)
        c.enum(item, "status", STEP_STATES, at, required=False)
    check_items(c, block, where, each)


def check_compare(c, block, where):
    c.get(block, "caption", where)
    options = c.objects(block, "options", where)
    if len(options) < 2:
        c.error("bad-shape", f"{where}.options", "a comparison needs at least two options.")
    for index, option in enumerate(options):
        for key in ("name", "why"):
            c.get(option, key, f"{where}.options[{index}]")
        c.get(option, "chosen", f"{where}.options[{index}]", bool, required=False)
    if sum(1 for o in options if o.get("chosen") is True) > 1:
        c.error("bad-shape", f"{where}.options", "only one option can be chosen.")
    for index, row in enumerate(c.objects(block, "criteria", where)):
        c.get(row, "criterion", f"{where}.criteria[{index}]")
        check_cells(c, row.get("values"), options, f"{where}.criteria[{index}].values")


def check_diagram(c, block, where):
    c.diagrams({"diagram": [block]}, "diagram", where)


CHECKS = {"text": check_text, "callout": check_callout, "stats": check_stats, "cards": check_cards, "table": check_table, "bars": check_bars,
          "steps": check_steps, "compare": check_compare, "diagram": check_diagram}


def validate(data, th, root):
    c = kit.Checker(root)
    if data.get("schema") != SCHEMA:
        c.error("bad-schema", "page.schema", f"must be '{SCHEMA}', found {data.get('schema')!r:.40}.")
    c.enum(data, "kind", KINDS, "page")
    c.get(data, "title", "page")
    c.get(data, "subtitle", "page")
    tabs = c.objects(data, "tabs", "page", ident="id")
    if not tabs:
        c.error("missing-field", "page.tabs", "needs at least one tab.")
    for tab in tabs:
        if tab["id"] == "tab":
            c.error("bad-id", "page.tabs", "'tab' is reserved. Give this tab another id.")
        c.get(tab, "label", tab["id"])
        blocks = c.objects(tab, "blocks", tab["id"])
        if not blocks:
            c.error("missing-field", f"{tab['id']}.blocks", "a tab needs at least one block.")
        for index, block in enumerate(blocks):
            where = f"{tab['id']}.{index}"
            c.get(block, "title", where, required=False)
            c.get(block, "source", where, required=False)
            kind = c.enum(block, "type", tuple(CHECKS), where)
            if kind:
                CHECKS[kind](c, block, where)
    c.secrets(data, "page")
    c.secrets(th, "page.th.json")
    if not any(f.severity == "error" for f in c.findings):
        for key, status, _ in core.i18n_diff(build_entries(data), th):
            c.warn(f"th-{status}", key, f"Thai is {status}; the page shows English there.")
    return c.findings


# --------------------------------------------------------------------------- rendering

class PageSite(kit.TabbedSite):
    def __init__(self, data, th, root, totals=None, **kwargs):
        super().__init__(root, build_entries(data), th, totals, **kwargs)
        self.data = data

    def cell(self, key, path, value):
        if isinstance(value, dict):
            return f'<span class="mark mark-{value["status"]}">{self.tx(key, path + ".text")}</span>'
        return self.tx(key, path)

    def block_text(self, key, block):
        return f'<div class="kit-body">{self.tx_block(key, "body")}</div>'

    def block_callout(self, key, block):
        tone = {"warn": ""}.get(block["tone"], block["tone"])
        return f'<div class="kit-callout {tone}"><strong>{self.ui("pg_tone_" + block["tone"])}</strong> {self.tx(key, "body")}</div>'

    def block_stats(self, key, block):
        return self.stats([(esc(item["value"]), self.tx(key, f"items.{i}.label"), "" if item.get("tone") == "info" else item.get("tone", "")) for i, item in enumerate(block["items"])])

    def block_cards(self, key, block):
        cards = []
        for i, item in enumerate(block["items"]):
            tag = f' <span class="pill">{self.tx(key, f"items.{i}.tag")}</span>' if item.get("tag") else ""
            cards.append(f'<article class="card"><h3>{self.tx(key, f"items.{i}.title")}</h3>{tag}{self.tx_block(key, f"items.{i}.body")}</article>')
        return f'<div class="grid2">{"".join(cards)}</div>'

    def block_table(self, key, block):
        rows = [[self.cell(key, f"rows.{i}.{j}", value) for j, value in enumerate(row)] for i, row in enumerate(block["rows"])]
        return self.caption(key) + self.table(block["caption"], [self.tx(key, f"columns.{i}") for i in range(len(block["columns"]))], rows)

    def block_bars(self, key, block):
        """One series, so one hue and no legend. Every bar carries its value, so the list is also the table view."""
        top, unit = max(item["value"] for item in block["items"]) or 1, f' {self.tx(key, "unit")}' if block.get("unit") else ""
        rows = "".join(f'<li><span class="pg-bar-label">{self.tx(key, f"items.{i}.label")}</span><span class="pg-bar-track" aria-hidden="true"><span class="pg-bar" style="width:{item["value"] / top * 100:.2f}%"></span></span>'
                       f'<span class="pg-bar-value">{item["value"]:,}{unit}</span></li>' for i, item in enumerate(block["items"]))
        return self.caption(key) + f'<ul class="pg-bars">{rows}</ul>'

    def block_steps(self, key, block):
        rows = []
        for i, item in enumerate(block["items"]):
            state = self.mark({"done": "ok", "doing": "warn", "todo": "draft"}[item["status"]], f"pg_{item['status']}") if item.get("status") else ""
            rows.append(f'<li class="kit-step"><span class="kit-step-num">{i + 1}</span><div><div class="kit-step-do">{self.tx(key, f"items.{i}.title")}</div>{self.tx_block(key, f"items.{i}.body")}</div><div class="kit-step-time">{state}</div></li>')
        return f'<ol class="kit-steps">{"".join(rows)}</ol>'

    def block_compare(self, key, block):
        options = block["options"]
        heads = [self.ui("pg_criterion")] + [self.tx(key, f"options.{i}.name") + (f'<br>{self.mark("ok", "pg_chosen")}' if o.get("chosen") else "") for i, o in enumerate(options)]
        rows = [[self.tx(key, f"criteria.{i}.criterion")] + [self.cell(key, f"criteria.{i}.values.{j}", v) for j, v in enumerate(row["values"])] for i, row in enumerate(block["criteria"])]
        rows.append([f'<strong>{self.ui("pg_why")}</strong>'] + [self.tx(key, f"options.{i}.why") for i in range(len(options))])
        return self.caption(key) + self.table(block["caption"], heads, rows)

    def block_diagram(self, key, block):
        return self.figure(block, key, "caption")

    def caption(self, key):
        return f'<p class="kit-note">{self.tx(key, "caption")}</p>'

    def block(self, tab, index, block):
        key = f"{tab['id']}.{index}"
        title = f"<h2>{self.tx(key, 'title')}</h2>" if block.get("title") else ""
        source = f'<p class="muted">{self.ui("pg_source")}: {self.tx(key, "source")}</p>' if block.get("source") else ""
        return f'<section class="kit-section">{title}{getattr(self, "block_" + block["type"])(key, block)}{source}</section>'

    def render(self):
        tabs = []
        for number, tab in enumerate(self.data["tabs"]):
            hero = self.lead(f"pg_kind_{self.data['kind']}", self.tx("page", "title"), f'<p class="kit-lead">{self.tx("page", "subtitle")}</p>') if number == 0 else \
                self.lead(f"pg_kind_{self.data['kind']}", self.tx(f"tab.{tab['id']}", "label"))
            tabs.append((tab["id"], self.tx(f"tab.{tab['id']}", "label"), hero + "".join(self.block(tab, i, b) for i, b in enumerate(tab["blocks"]))))
        css = (SKILL_DIR / "templates" / "page.css").read_text(encoding="utf-8")
        return self.page(title=self.data["title"], brand=self.tx("page", "title"), nav_label="Page tabs", tabs=tabs, page_css=css, footer=self.ui(f"pg_kind_{self.data['kind']}"))


# --------------------------------------------------------------------------- commands

def load(args):
    path = Path(args.page)
    if not path.is_file():
        raise DataError(f"{path} not found. Write the page data first (see SKILL.md).")
    return path, core.read_json(path), core.read_json(th_path(path))


def all_findings(path, data, th):
    found = validate(data, th, path.parent)
    if any(f.severity == "error" for f in found):  # the tab ids may be unusable; report the time once the data is sound
        return found
    return found + timing.check(path, [tab["id"] for tab in data["tabs"]], "error")


def report(command, ok):
    log.info("Summary [%s] %s: processed=1 succeeded=%d failed=%d skipped=0", command, datetime.now().isoformat(timespec="seconds"), int(ok), int(not ok))


def cmd_validate(args):
    path, data, th = load(args)
    findings = all_findings(path, data, th)
    for finding in findings:
        print(finding)
    bad = any(f.severity == "error" or args.strict for f in findings)
    report("validate", not bad)
    return int(bad)


def cmd_render(args):
    path, data, th = load(args)
    findings = all_findings(path, data, th)
    for finding in findings:
        (log.error if finding.severity == "error" else log.warning)("%s", finding)
    if any(f.severity == "error" for f in findings):
        log.error("FAIL   not rendered: fix the errors first.")
        report("render", False)
        return 1
    totals = timing.page_totals(path)
    page = PageSite(data, th, path.parent, totals, theme=args.theme, fonts=args.fonts).render()
    target = Path(args.output) if args.output else path.parent / "build" / f"{path.stem}.html"
    if not args.dry_run:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(page, encoding="utf-8")
    log.info("%s %s (%d bytes)", "would write" if args.dry_run else "wrote ", target, len(page.encode("utf-8")))
    report("render", True)
    return 0


def cmd_i18n_diff(args):
    _, data, th = load(args)
    todo = [{"key": k, "status": s, "source_hash": core.source_hash(t), "text": t} for k, s, t in core.i18n_diff(build_entries(data), th)]
    log.info("%d entries need Thai.", len(todo))
    print(json.dumps(todo, ensure_ascii=False, indent=2))
    return 0


def main(argv=None):
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name, handler in (("validate", cmd_validate), ("render", cmd_render), ("i18n-diff", cmd_i18n_diff)):
        cmd = sub.add_parser(name)
        cmd.add_argument("page", help="the page data file, e.g. docs/pages/weekly/page.json")
        cmd.set_defaults(handler=handler)
        if name == "validate":
            cmd.add_argument("--strict", action="store_true", help="treat warnings as errors")
        if name == "render":
            cmd.add_argument("-o", "--output")
            cmd.add_argument("--theme", default=core.DEFAULT_THEME)
            cmd.add_argument("--fonts", choices=core.FONT_MODES, default="local")
            cmd.add_argument("--dry-run", action="store_true", help="log what would be written; write nothing")
    args = parser.parse_args(argv)
    try:
        core.ensure()
        return args.handler(args)
    except DataError as exc:
        log.error("%s", exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
