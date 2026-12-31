"""page_kit: what the tabbed skills (upgrade-artifact, page-artifact) share on top of artifact_core.

A Checker for JSON data, sanitized inline SVG with unique ids, accessible tables, status marks, and TabbedSite:
the same header, tab bar, EN/TH toggle, diagram viewer and theme as the solution page.
"""
import math
import re
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import artifact_core as core
import timing
from artifact_core import Finding, esc

VIEWER_LABELS = ("zoom_in", "zoom_out", "fit", "close", "sync_zoom", "sync_pan", "layout", "layout_side", "layout_stack")
MAX_SVG_BYTES = 3_000_000
SECRET = re.compile(r"AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY|gh[pousr]_[A-Za-z0-9]{30,}|sk-[A-Za-z0-9_-]{20,}|xox[abp]-[A-Za-z0-9-]{10,}"
                    r"|://[^\s:/@]+:(?!\*\*|<|\$)[^\s@/]{3,}@|(?i:bearer)\s+[A-Za-z0-9._~+/-]{16,}|eyJ[\w-]{10,}\.[\w-]{5,}"
                    r"|(?i:password|passwd|secret|api[_-]?key|token)[\w-]*[\"']?\s*[:=]\s*[\"']?(?!\*\*|<|\$|redacted|xxx)(?=[^\s]*\d)[^\s\"',;]{8,}")
KIND_NAMES = {str: "text", dict: "an object", list: "a list", bool: "true or false", (int, float): "a number"}


class Checker:
    """Collects findings. get()/enum() return the value when it is usable, else None (after reporting why)."""

    def __init__(self, root):
        self.root, self.findings = Path(root), []

    def error(self, code, where, message):
        self.findings.append(Finding("error", code, where, message))

    def warn(self, code, where, message):
        self.findings.append(Finding("warning", code, where, message))

    def get(self, parent, key, where, kind=str, required=True):
        value = parent.get(key)
        if value is None:
            if required:
                self.error("missing-field", f"{where}.{key}", f"required. Add {KIND_NAMES[kind]}.")
            return None
        wrong = not isinstance(value, kind) or (isinstance(value, bool) and kind is not bool) or (kind is str and not value.strip())
        if wrong:
            self.error("bad-shape", f"{where}.{key}", f"must be {KIND_NAMES[kind]} and not blank, found {value!r:.60}.")
            return None
        return value

    def number(self, parent, key, where, required=True):
        """A finite number, zero or more."""
        value = self.get(parent, key, where, (int, float), required)
        if value is not None and not 0 <= value < float("inf"):
            self.error("bad-shape", f"{where}.{key}", "must be a normal number, zero or more.")
            return None
        return value

    def enum(self, parent, key, allowed, where, required=True):
        value = self.get(parent, key, where, required=required)
        if value is not None and value not in allowed:
            self.error("bad-value", f"{where}.{key}", f"'{value}' is not one of {', '.join(allowed)}.")
            return None
        return value

    def objects(self, parent, key, where, required=True, ident=None):
        """The list of objects under `key`; with `ident`, each needs a unique id in that field."""
        items, seen = self.get(parent, key, where, list, required) or [], set()
        good = []
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                self.error("bad-shape", f"{where}.{key}[{index}]", f"must be an object, found {item!r:.60}.")
                continue
            if ident:
                value = self.get(item, ident, f"{where}.{key}[{index}]")
                if value is None:
                    continue
                if value in seen or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", value):
                    self.error("bad-id", f"{where}.{key}[{index}].{ident}", f"'{value}' must be unique and use only letters, digits, - and _.")
                    continue
                seen.add(value)
            good.append(item)
        return good

    def refs(self, parent, key, known, where, required=True):
        """A list of ids that must all exist in `known`."""
        values = self.get(parent, key, where, list, required) or []
        if required and not values and isinstance(parent.get(key), list):
            self.error("missing-ref", f"{where}.{key}", "needs at least one id.")
        values = [v if isinstance(v, str) else repr(v) for v in values]
        for value in values:
            if value not in known:
                self.error("bad-ref", f"{where}.{key}", f"'{value}' does not exist. Known: {', '.join(sorted(known)) or 'none yet'}.")
        return [v for v in values if v in known]

    def diagrams(self, parent, key, where):
        items = self.objects(parent, key, where, required=False)
        for index, item in enumerate(items):
            self.get(item, "caption", f"{where}.{key}[{index}]")
            src = self.get(item, "src", f"{where}.{key}[{index}]")
            if src:
                svg, problem = read_svg(self.root, src)
                self.secrets(svg, src)
                if problem:
                    self.error("bad-diagram", f"{where}.{key}[{index}].src", f"{src}: {problem}")
        return items

    def secrets(self, value, where):
        """Evidence is pasted from real systems, so refuse anything that looks like a credential. Walks lists and objects."""
        if isinstance(value, (dict, list)):
            for key, item in value.items() if isinstance(value, dict) else enumerate(value):
                self.secrets(item, f"{where}.{key}")
            return
        match = SECRET.search(value) if isinstance(value, str) else None
        if match:
            self.error("secret", where, f"looks like a credential near '{match.group(0)[:6]}...'. Replace the value with *** before publishing.")


def read_svg(root, rel):
    """(clean_svg, problem). Confined to the artifact folder, sanitized, viewBox required, no inline styles or remote references."""
    target = core.resolve_rel_path(root, rel)
    if target is None or target.suffix.lower() != ".svg":
        return "", "use a relative path to an .svg inside the artifact folder."
    if not target.is_file():
        return "", "file not found. Draw it with the diagram-design skill; never hand-draw a placeholder."
    if target.stat().st_size > MAX_SVG_BYTES:
        return "", "larger than 3 MB."
    try:
        clean, problems = core.sanitize_svg(target.read_text(encoding="utf-8"))
    except UnicodeDecodeError:
        return "", "not UTF-8 text."
    if not clean:
        return "", "; ".join(problems)
    root_el = ET.fromstring(clean)
    try:
        box = [float(n) for n in re.split(r"[\s,]+", (root_el.get("viewBox") or "").strip())]
    except ValueError:
        box = []
    if len(box) != 4 or not all(math.isfinite(n) for n in box) or box[2] <= 0 or box[3] <= 0:
        return "", "needs a viewBox with four numbers, and a width and height above 0."
    if not len(root_el):
        return "", "draws nothing."
    for element in root_el.iter():
        for attr in list(element.attrib):
            if attr.split("}")[-1].lower() == "style":
                del element.attrib[attr]
    return ET.tostring(root_el, encoding="unicode"), ""


def prefix_ids(svg, prefix):
    """Many SVGs share one page: make every id, and every reference to it, unique."""
    svg = re.sub(r'(\sid=")', rf"\1{prefix}", svg)
    svg = re.sub(r"(url\(\s*['\"]?#)", rf"\1{prefix}", svg)
    svg = re.sub(r'(\bhref="#)', rf"\1{prefix}", svg)
    return re.sub(r'(aria-(?:labelledby|describedby)=")([^"]*)"',
                  lambda m: m.group(1) + " ".join(prefix + i for i in m.group(2).split()) + '"', svg)


def git_updated(root):
    """'2026-12-28 · abc1234' for the last commit touching `root`, or '' outside git / before the first commit."""
    try:
        done = subprocess.run(["git", "log", "-1", "--format=%cs · %h", "--", "."], cwd=root, capture_output=True, text=True, encoding="utf-8", timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


class TabbedSite(core.Renderer):
    """A single self-contained page with the shared tab bar. Subclasses provide the tab contents."""

    def __init__(self, root, entries, th, totals=None, **kwargs):
        super().__init__(**kwargs)
        self.root, self.entries, self.th_text, self.totals = Path(root), entries, th, {} if totals is None else totals
        self.svg_count = 0

    # --- pieces
    def mark(self, state, label_key=None):
        """A status chip: colour, border style and symbol all differ, so colour is never the only cue."""
        return f'<span class="mark mark-{state}">{self.ui(label_key or "kit_" + state)}</span>'

    def lead(self, eyebrow_key, title_html, body=""):
        return f'<section class="kit-hero"><span class="lbl">{self.ui(eyebrow_key)}</span><h1>{title_html}</h1>{body}</section>'

    def section(self, title_key, body, note_key=None, ident=""):
        note = f'<p class="kit-note">{self.ui(note_key)}</p>' if note_key else ""
        attr = f' id="{esc(ident, quote=True)}"' if ident else ""
        return f'<section class="kit-section"{attr}><h2>{self.ui(title_key)}</h2>{note}{body}</section>'

    def stats(self, items):
        """[(value_html, label_html[, state])]: headline numbers."""
        cells = "".join(f'<div class="kit-stat{" " + item[2] if len(item) > 2 and item[2] else ""}"><strong>{item[0]}</strong><span>{item[1]}</span></div>' for item in items)
        return f'<div class="kit-stats">{cells}</div>'

    def table(self, label_text, heads, rows, cls=""):
        """rows = lists of cell HTML; the first cell is the row header. Scrolls inside its own keyboard-focusable region."""
        head = "".join(f'<th scope="col">{h}</th>' for h in heads)
        body = "".join("<tr>" + "".join(f'<th scope="row">{c}</th>' if i == 0 else f"<td>{c}</td>" for i, c in enumerate(row)) + "</tr>" for row in rows)
        return (f'<div class="table-wrap kit-table {cls}" role="region" tabindex="0" aria-label="{esc(label_text, quote=True)}">'
                f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>")

    def empty(self, key="kit_none"):
        return f'<p class="kit-empty">{self.ui(key)}</p>'

    def figure(self, item, key, path):
        """A sanitized inline SVG that opens in the shared zoom viewer, with its caption."""
        svg, problem = read_svg(self.root, item["src"])
        if not svg:
            return self.part("diagram_missing", file=esc(f'{item["src"]}: {problem}'))
        self.svg_count += 1
        svg = prefix_ids(svg, f"k{self.svg_count}-")
        width = float(re.split(r"[\s,]+", ET.fromstring(svg).get("viewBox").strip())[2])
        end = svg.index(">")
        svg = re.sub(r'\s(?:width|height)="[^"]*"', "", svg[:end]) + svg[end:]
        if "<title" not in svg:
            svg = svg.replace(">", f"><title>{esc(item['caption'])}</title>", 1)
        frame = self.part("diagram", maxw=int(min(width, 1240)), svg=svg, expand=self.part("expand_button", label=esc(self.ui_plain("diagram.expand"), quote=True)))
        return f'<div class="kit-figure">{frame}<p class="muted">{self.tx(key, path)}</p></div>'

    def figures(self, items, key, base):
        return "".join(self.figure(item, key, f"{base}.{i}.caption") for i, item in enumerate(items or []))

    # --- page
    def page(self, *, title, nav_label, tabs, page_css="", footer="", brand=""):
        """title is the plain browser-tab title; brand is its two-language HTML for the top bar. tabs = [(id, label_html, content_html | None)]. None shows the tab disabled, never hidden."""
        nav, sections, first = [], [], True
        for number, (ident, label, content) in enumerate(tabs, 1):
            if content is None:
                nav.append(self.part("nav_disabled", num=number, label=label, tooltip=esc(self.ui_plain("nav.disabled"), quote=True)))
                continue
            nav.append(self.part("nav_link", tab=ident, num=number, label=label))
            sections.append(self.part("tab_section", tab=ident, active=" active" if first else "", content=content + timing.section_line(self, self.totals, ident)))
            first = False
        labels = {f"label_{k}": esc(self.ui_plain(f"viewer.{k}"), quote=True) for k in VIEWER_LABELS}
        updated = git_updated(self.root)
        foot = " &middot; ".join(x for x in (footer, f'{self.ui("footer.updated")} {esc(updated)}' if updated else "", timing.total_line(self, self.totals, [ident for ident, _, content in tabs if content is not None])) if x)
        kit_css = (core.TEMPLATES / "kit.css").read_text(encoding="utf-8")
        return self.fill(self.template("_tabs.html"), lang=self.lang, title=esc(title), project=brand or esc(title), nav_label=esc(nav_label, quote=True), nav="".join(nav) if len(tabs) > 1 else "",
                         content="".join(sections), footer=foot, theme_css=self.theme_css, base_css=self.base_css, page_css=kit_css + page_css, base_js=self.base_js, **labels)
