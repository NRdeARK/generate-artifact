# Theme fonts

Subset woff2 files (Latin and Thai subsets for Mitr 500 and Anuphan 400-600), all SIL OFL 1.1 (`OFL.txt`).
They are a one-time dev artifact; `artifact_sync.py` only reads them (stdlib), never downloads or subsets.

Rebuild: fetch the woff2 subsets from Google Fonts (`Mitr:wght@500` and `Anuphan:wght@400..600`, `latin` and `thai` ranges) and copy their OFL 1.1 texts from `https://github.com/google/fonts/tree/main/ofl/<family>` (`mitr`, `anuphan`) into `OFL.txt`.

## How the page uses them
`themes/anthropic.css` has two marked blocks and `render --fonts <mode>` keeps one:
- `google` (claude-ai adapter): `@import` of `fonts.googleapis.com`, same families and weights, nothing embedded.
- `local` (local adapter, default): `@font-face` rules with `url(fonts/<file>.woff2)` (with Thai `unicode-range` on the Thai subsets); render inlines each file into the one HTML file as a `data:font/woff2;base64,...` URI.

Every `url(` / `@import` in a theme must be `fonts/<file>.woff2` directly inside this folder (it must exist) or an https `fonts.googleapis.com` / `fonts.gstatic.com` URL; anything else makes `render` fail.
Fallbacks: in `google` mode, offline or Google blocked shows the system stacks (Leelawadee UI / Tahoma / Segoe UI); because those system faces have no weight 500 cut, headings fall back to Regular weight rather than raising CSS to 600 and faux-bolding Mitr. `local` mode needs no network and no files beside the page.
