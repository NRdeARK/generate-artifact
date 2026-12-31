"""artifact_core: the core shared by every generate-artifact skill.

Stdlib only. Holds what the solution, sign-off and skill-eval skills all need: JSON loading, findings,
link/path/SVG safety, theme loading, EN/TH helpers, translation diff, responsive table sets and the
template renderer (including the standalone single-page shell). Skills locate this folder through
`Path(__file__).resolve()`, so it works behind symlinks (see `locate_shared`).

Assets live next to this file: themes/ (anthropic.css + fonts/), templates/ (_standalone.html, _parts.html,
base.css, base.js) and i18n/ (en.json, th.json).
"""
import base64
import hashlib
import html
import json
import logging
import re
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

SHARED_DIR = Path(__file__).resolve().parent
TEMPLATES = SHARED_DIR / "templates"
THEMES = SHARED_DIR / "themes"
I18N = SHARED_DIR / "i18n"
DEFAULT_THEME = "anthropic"
FONT_MODES = ("local", "google")
REQUIRED_ASSETS = ("themes/anthropic.css", "templates/_standalone.html", "templates/_parts.html",
                   "templates/_tabs.html", "templates/base.css", "templates/kit.css", "templates/base.js", "i18n/en.json", "i18n/th.json")

log = logging.getLogger("artifact_core")
esc = html.escape


class DataError(Exception):
    """A data file, theme or shared asset is unreadable or invalid. The message says what to fix. Callers exit 2."""


def locate_shared(script_file):
    """The `shared/` folder for a skill script: skills/<skill>/scripts/<file> -> skills/solution-artifact/shared.
    Resolves symlinks first, so a skill symlinked into ~/.codex/skills still finds the real plugin. None if absent."""
    shared = Path(script_file).resolve().parent.parent.parent / "solution-artifact" / "shared"
    return shared if (shared / "artifact_core.py").is_file() else None


def use_utf8():
    """Thai and arrows must print on a Windows console too."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")


def ensure():
    """Raise DataError naming every missing shared asset (a clear message instead of a raw FileNotFoundError)."""
    missing = [rel for rel in REQUIRED_ASSETS if not (SHARED_DIR / rel).is_file()]
    if missing:
        raise DataError(f"shared assets missing under {SHARED_DIR}: {', '.join(missing)}. "
                        "Reinstall the generate-artifact plugin; shared/ comes inside skills/solution-artifact/.")


# --------------------------------------------------------------------------- data

def read_json(path, list_keys=()):
    """Read a JSON object. list_keys must hold lists of objects (null becomes []); other shapes raise DataError."""
    path = Path(path)
    if not path.is_file():
        return {key: [] for key in list_keys}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise DataError(f"{path}: invalid JSON (line {exc.lineno}, col {exc.colno}: {exc.msg}). "
                        "Fix the file and re-run.") from exc
    except UnicodeDecodeError as exc:
        raise DataError(f"{path}: not UTF-8 text. Save it as UTF-8 and re-run.") from exc
    if not isinstance(data, dict):
        raise DataError(f"{path}: top level must be a JSON object, found {type(data).__name__}. Wrap the content in an object.")
    for key in list_keys:
        value = data.get(key)
        if value is None:
            data[key] = []
        elif not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
            raise DataError(f"{path}: '{key}' must be a list of objects. Fix the field and re-run.")
    return data


@dataclass
class Finding:
    severity: str  # error | warning | info (shown, never counted)
    code: str
    where: str
    message: str

    def __str__(self):
        return f"[{self.severity.upper()}] {self.code:<20} {self.where}: {self.message}"


# --------------------------------------------------------------------------- links, paths, svg

def safe_url(url, hosts=("claude.ai",)):
    """True only for https://<host>/... URLs on an allowed host. Rejects anything that parsers could read differently:
    backslashes, control characters, surrounding spaces, credentials, ports, other hosts. Never raises."""
    if not isinstance(url, str) or url != url.strip() or "\\" in url or any(ord(c) < 32 or ord(c) == 127 for c in url):
        return False
    try:
        parts = urlparse(url)
        parts.port  # noqa: B018 - raises ValueError on a malformed port
    except ValueError:
        return False
    return parts.scheme == "https" and parts.netloc in tuple(hosts)


_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*:")


def resolve_rel_path(root, rel):
    """Resolve `rel` inside the workspace `root`, or return None. Refuses (never raises): non-strings, blanks, control
    characters, backslashes, absolute paths, drive letters and URL schemes (javascript:, file:, https:), any `..`
    segment, and anything whose real path (symlinks followed) leaves `root`. The target need not exist."""
    if not isinstance(rel, str) or not rel.strip() or rel != rel.strip():
        return None
    if "\\" in rel or any(ord(c) < 32 or ord(c) == 127 for c in rel) or rel.startswith(("/", "~")) or _SCHEME.match(rel):
        return None
    if rel.startswith("//") or any(part == ".." for part in rel.split("/")):
        return None
    try:
        base = Path(root).resolve()
        target = (base / rel).resolve()
        target.relative_to(base)
    except (ValueError, OSError, RuntimeError):  # RuntimeError: symlink loop on Python < 3.13
        return None
    return target


SVG_NS = "http://www.w3.org/2000/svg"
SVG_TAGS = {"svg", "g", "defs", "title", "desc", "rect", "circle", "ellipse", "line", "polyline", "polygon", "path", "text", "tspan", "marker"}
ET.register_namespace("", SVG_NS)


def sanitize_svg(text):
    """(clean_svg, problems). Keeps drawing elements only: strips scripts, foreignObject, style elements,
    event handlers and external references. An empty clean_svg means the file is unusable."""
    if re.search(r"<!\s*(DOCTYPE|ENTITY)", text, re.I):
        return "", ["DOCTYPE or ENTITY declarations are not allowed"]
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        return "", [f"not valid XML ({exc})"]
    if root.tag != f"{{{SVG_NS}}}svg":
        return "", ["the root element is not <svg>"]
    problems = []

    def clean(element):
        for child in list(element):
            name = child.tag.split("}")[-1] if isinstance(child.tag, str) else ""
            if name not in SVG_TAGS:
                element.remove(child)
                problems.append(f"element <{name or 'unknown'}> is not allowed")
                continue
            clean(child)
        for attr in list(element.attrib):
            local, value = attr.split("}")[-1].lower(), element.attrib[attr]
            external = any(not inner.strip("'\" \t\r\n").startswith("#") for inner in re.findall(r"url\(([^)]*)\)?", value, re.I)) or (local == "href" and not value.startswith("#"))
            if local.startswith("on") or "javascript:" in value.lower() or external:
                del element.attrib[attr]
                problems.append(f"attribute {local} is not allowed")

    clean(root)
    return ET.tostring(root, encoding="unicode"), problems


# --------------------------------------------------------------------------- themes

FONT_BLOCK = re.compile(r"/\* fonts:(google|local) \*/.*?/\* /fonts:(?:google|local) \*/", re.DOTALL)
CSS_REF = re.compile(r"""url\(\s*["']?([^"')\s]+)["']?\s*\)|@import\s+["']([^"']+)["']""", re.I)
REMOTE_FONT_HOSTS = ("fonts.googleapis.com", "fonts.gstatic.com")


def check_theme_refs(css, theme_dir):
    """Check every url()/@import in a theme.
    Allowed: fonts/<file>.woff2 that exists directly inside <theme_dir>/fonts, or an https Google Fonts URL. Anything else is an error."""
    fonts_dir = (Path(theme_dir) / "fonts").resolve()
    for match in CSS_REF.finditer(css):
        ref = match.group(1) or match.group(2)
        if ref.startswith("https://") and urlparse(ref).hostname in REMOTE_FONT_HOSTS:
            continue
        target = (Path(theme_dir) / ref).resolve()
        if not (ref.startswith("fonts/") and ref.endswith(".woff2") and target.parent == fonts_dir):
            raise DataError(f"theme reference {ref!r} is not allowed. Use fonts/<file>.woff2 inside {fonts_dir}, "
                            f"or an https URL on {' / '.join(REMOTE_FONT_HOSTS)}.")
        if not target.is_file():
            raise DataError(f"theme font {target} not found (referenced as {ref!r}). Add the woff2 file or remove the @font-face.")


def inline_fonts(css, theme_dir):
    """Replace every local font reference with a data: URI, so the page needs no file beside it."""
    theme_dir = Path(theme_dir)
    def inline(match):
        ref = match.group(1) or match.group(2)
        if ref.startswith("https://"):
            return match.group(0)
        data = base64.b64encode((theme_dir / ref).read_bytes()).decode("ascii")
        return match.group(0).replace(ref, f"data:font/woff2;base64,{data}")
    return CSS_REF.sub(inline, css)


def load_theme(name, fonts="local"):
    """CSS for a theme: a path to a .css file, or the name of a file in shared/themes/.
    A custom .css REPLACES the selected stylesheet; it is never merged with the default theme.
    The theme keeps one `fonts:google` block (Google Fonts import) and one `fonts:local` block (@font-face on fonts/*.woff2);
    only the block for `fonts` stays, and any local font it refers to is inlined.
    An unknown theme raises DataError (callers exit 2)."""
    if fonts not in FONT_MODES:
        raise DataError(f"fonts mode '{fonts}' is not one of {', '.join(FONT_MODES)}.")
    path = Path(name)
    if not path.is_file():
        path = THEMES / f"{name}.css"
    if not path.is_file():
        available = ", ".join(sorted(p.stem for p in THEMES.glob("*.css")))
        raise DataError(f"theme '{name}' not found. Available: {available}. Or pass the path to a .css file.")
    css = path.read_text(encoding="utf-8")
    check_theme_refs(css, path.parent)  # reject bad references whichever mode is used
    css = FONT_BLOCK.sub(lambda m: m.group(0) if m.group(1) == fonts else "", css)
    return inline_fonts(css, path.parent)


# --------------------------------------------------------------------------- text in both languages

def bi(en, th, block=False, fmt=esc):
    """Both languages side by side; CSS shows the active one. Missing Thai falls back to English."""
    tag = "div" if block else "span"
    return f'<{tag} data-l="en">{fmt(en)}</{tag}><{tag} data-l="th">{fmt(th or en)}</{tag}>'


def ui(ui_en, ui_th, key):
    """A UI string from the catalogs in both languages."""
    if key not in ui_en:
        raise DataError(f"UI string '{key}' is missing from shared/i18n/en.json. Add it (and its Thai in th.json).")
    return bi(ui_en[key], ui_th.get(key))


def tx(entries, th, key, path, block=False, fmt=esc):
    """Project content in both languages; empty string if the field is absent. entries = {key: {path: english}},
    th = {key: {"text": {path: thai}}}."""
    en = entries.get(key, {}).get(path)
    if en is None:
        return ""
    entry = th.get(key)
    text = entry.get("text") if isinstance(entry, dict) else None
    thai = text.get(path) if isinstance(text, dict) else None
    return bi(en, thai if th_usable(thai) else None, block=block, fmt=fmt)


def md_lite(text):
    """Paragraphs and '- ' bullets to HTML. Input is escaped."""
    out, items = [], []

    def flush():
        if items:
            out.append("<ul>" + "".join(f"<li>{esc(i)}</li>" for i in items) + "</ul>")
            items.clear()

    for raw in text.split("\n"):
        line = raw.strip()
        if line.startswith(("- ", "* ")):
            items.append(line[2:])
        else:
            flush()
            if line:
                out.append(f"<p>{esc(line)}</p>")
    flush()
    return "".join(out)


# --------------------------------------------------------------------------- translation diff

def flatten_text(obj, text_keys, non_translatable=(), path="", prune=None):
    """Collect translatable strings as {dotted.path: text}. Only `text_keys` hold prose; `non_translatable` keys are
    skipped with everything under them. prune(key, value) may replace a value before descending."""
    out = {}
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key in non_translatable:
                continue
            if prune:
                value = prune(key, value)
            sub = f"{path}.{key}" if path else key
            if isinstance(value, str):
                if key in text_keys:
                    out[sub] = value
            else:
                out.update(flatten_text(value, text_keys, non_translatable, sub, prune))
    elif isinstance(obj, list):
        for index, value in enumerate(obj):
            out.update(flatten_text(value, text_keys, non_translatable, f"{path}.{index}" if path else str(index), prune))
    return out


def source_hash(text):
    return hashlib.sha1(json.dumps(text, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:12]


def th_usable(value):
    """A Thai value counts only if it is a non-blank string."""
    return isinstance(value, str) and bool(value.strip())


def i18n_diff(entries, th):
    """[(key, 'missing'|'stale', english_text)] for entries whose Thai is absent, blank, or out of date.
    entries = {key: {path: english}}; th = {key: {"source_hash": ..., "text": {path: thai}}}. Blank English needs no Thai."""
    result = []
    for key, text in entries.items():
        entry = th.get(key)
        th_text = entry.get("text") if isinstance(entry, dict) else None
        if not isinstance(th_text, dict) or any(en.strip() and not th_usable(th_text.get(path)) for path, en in text.items()):
            result.append((key, "missing", text))
        elif entry.get("source_hash") != source_hash(text):
            result.append((key, "stale", text))
    return result


# --------------------------------------------------------------------------- template renderer

PLACEHOLDER = re.compile(r"\{\{([A-Za-z0-9_.:]+)\}\}")
PART = re.compile(r"<!--part:(\w+)-->(.*?)<!--/part-->", re.DOTALL)


class Renderer:
    """Fills `{{slot}}` / `{{ui:key}}` templates and `<!--part:name-->` blocks. Templates are looked up in `template_dirs`
    in order (a skill's own templates/ first, then shared/templates/). Subclasses set `entries` and `th_text` for tx()."""

    def __init__(self, template_dirs=(), theme=DEFAULT_THEME, fonts="local", lang="en"):
        ensure()
        self.template_dirs = [Path(d) for d in template_dirs] + [TEMPLATES]
        self.lang = lang
        self.theme_css = load_theme(theme, fonts)
        self.ui_en = read_json(I18N / "en.json")
        self.ui_th = read_json(I18N / "th.json")
        self.entries, self.th_text = {}, {}
        self.parts = {}
        self._load_parts("_parts.html")

    # --- templates
    def read_template(self, filename):
        for directory in self.template_dirs:
            if (directory / filename).is_file():
                return (directory / filename).read_text(encoding="utf-8")
        raise DataError(f"template {filename} not found in {', '.join(str(d) for d in self.template_dirs)}.")

    def _load_parts(self, filename):
        self.parts.update({m.group(1): m.group(2).strip() for m in PART.finditer(self.read_template(filename))})

    def template(self, filename):
        """Template body without its <!--part--> blocks; the parts are registered for part()."""
        text = self.read_template(filename)
        self._load_parts(filename)
        return PART.sub("", text)

    def fill(self, template_text, /, **slots):
        def sub(match):
            name = match.group(1)
            if name.startswith("ui:"):
                return self.ui(name[3:])
            if name not in slots:
                raise DataError(f"template placeholder {{{{{name}}}}} has no value. Add it in the sync script or remove it from the template.")
            return str(slots[name])
        return PLACEHOLDER.sub(sub, template_text)

    def part(self, name, /, **slots):
        return self.fill(self.parts[name], **slots)

    # --- text in both languages
    def bi(self, en, th, block=False, fmt=esc):
        return bi(en, th, block=block, fmt=fmt)

    def ui(self, key):
        return ui(self.ui_en, self.ui_th, key)

    def ui_plain(self, key):
        return f"{self.ui_en[key]} / {self.ui_th.get(key, self.ui_en[key])}"

    def ui_fmt(self, key, **values):
        return bi(self.ui_en[key].format(**values), self.ui_th.get(key, self.ui_en[key]).format(**values))

    def tx(self, key, path, block=False, fmt=esc):
        return tx(self.entries, self.th_text, key, path, block=block, fmt=fmt)

    def tx_block(self, key, path):
        return self.tx(key, path, block=True, fmt=md_lite)

    # --- shared assets
    @property
    def base_css(self):
        return (TEMPLATES / "base.css").read_text(encoding="utf-8")

    @property
    def base_js(self):
        return (TEMPLATES / "base.js").read_text(encoding="utf-8")

    def standalone_page(self, *, title, content, heading="", heading_html="", subtitle="", links="", footer=""):
        """A single standalone page (no tab bar): clean header with the EN/TH toggle, optional links, content, footer.
        title/heading/subtitle are plain text (escaped here); heading_html (two languages), links, content and footer are trusted HTML."""
        return self.fill(self.template("_standalone.html"), lang=self.lang, title=esc(title), heading=heading_html or esc(heading),
                         subtitle=esc(subtitle), links=links, content=content, footer=footer,
                         theme_css=self.theme_css, base_css=self.base_css, base_js=self.base_js)

    # --- responsive tables
    def table_set(self, cls, columns, rows, first_cell_attrs=""):
        """One set of rows, three renderings: a normal table (wide screens), a flipped table (item per column) and
        compact item cards (narrow screens). CSS picks one; all are plain HTML.
        Each row: cells (per column; a cell may be (html, css_class)), title, meta (badges next to the name), badge (card only),
        body [(label_key|None, html[, css_class])], footer (html), flip [(label_key, html[, css_class])]."""
        def split(cell):
            return cell if isinstance(cell, tuple) else (cell, "")

        def td(j, cell):
            html_, css = split(cell)
            cls_attr = f' class="{css}"' if css else ""
            return f"<td{first_cell_attrs if j == 0 else ''}{cls_attr}>{html_}</td>"

        def flip_value(row, key):
            entry = next((e for e in row["flip"] if e[0] == key), None)
            return (entry[1], entry[2] if len(entry) > 2 else "") if entry else ("", "")

        head = "".join(f"<th>{self.ui(key)}</th>" for key in columns)
        normal = "".join("<tr>" + "".join(td(j, c) for j, c in enumerate(r["cells"])) + "</tr>" for r in rows)
        flip_head = "".join(self.part("flip_title", title=r["title"], meta=r.get("meta", "")) for r in rows)
        keys = list(dict.fromkeys(entry[0] for r in rows for entry in r["flip"]))
        flip_rows = "".join(self.part("flip_row", label=self.ui(key), cells="".join(
            self.part("flip_cell", attrs=f' class="{css}"' if css else "", content=html_) for html_, css in (flip_value(r, key) for r in rows))) for key in keys)

        def line(entry):
            key, html_ = entry[0], entry[1]
            css = f" {entry[2]}" if len(entry) > 2 else ""
            return f'<div class="item-body{css}">{html_}</div>' if key is None else f'<div class="item-line{css}"><span class="item-label">{self.ui(key)}</span> {html_}</div>'

        cards = "".join(self.part(
            "item_card", title=r["title"], meta=r.get("meta", ""), badge=r.get("badge", ""),
            body="".join(line(e) for e in r.get("body", []) if e[1]),
            footer=f'<footer class="item-foot">{r["footer"]}</footer>' if r.get("footer") else "") for r in rows)
        return self.part("tblset", cls=cls, set=cls or "plain", head=head, rows=normal, flip_head=flip_head, flip_rows=flip_rows, cards=cards,
                         label_view=esc(self.ui_plain("tbl.view"), quote=True))
