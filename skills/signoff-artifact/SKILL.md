---
name: signoff-artifact
description: Validate and render a dev-flow sign-off (`signoff.json`, schema `signoff/1`) into one self-contained EN/TH HTML page - verdict, five review lenses, use cases with tests, multi-repo commits, review rounds, a dedicated "inconclusive" section, open items, out-of-scope items and an optional skill-eval card. Use only when asked for a sign-off page/artifact, or when the dev-flow Sign-off stage needs `signoff.json` checked or rendered, or on /signoff-artifact. Not for solution or intent pages (use solution-artifact).
---

# signoff-artifact

Reads one `signoff.json`, checks it, and writes `<stem>.html`. Stdlib only, no network. It needs the plugin-root `shared/` folder (a missing one exits 2 with a clear message). If you symlink the skill, keep the plugin layout so `shared/` stays next to `skills/`.

## Commands

Run from the plugin root. Set `PYTHONIOENCODING=utf-8` on Windows.

```sh
python skills/signoff-artifact/scripts/signoff_sync.py validate  <signoff.json> [--strict]
python skills/signoff-artifact/scripts/signoff_sync.py render    <signoff.json> [-o <out.html>] [--theme NAME|FILE.css] [--fonts local|google] [--dry-run]
python skills/signoff-artifact/scripts/signoff_sync.py i18n-diff <signoff.json>
```

- `validate`: exit 0 ok; 1 errors (or warnings with `--strict`); 2 bad JSON, missing file, missing `shared/`.
- `render`: runs validation first and refuses on errors. Warnings are logged and the page is still written. Fonts are copied to `fonts/` next to the page. Use `--dry-run` to see what would be written.
- `i18n-diff`: lists the entries whose Thai in the sibling `<stem>.th.json` is missing or stale, as JSON `{key, status, source_hash, text}`.

## Workflow

1. Read `signoff.md` for the schema, the enums and the rules.
2. Write `signoff.json` from the evidence you have. Do not invent results: a check that could not run goes in `inconclusive_checks[]`, never in a passed test.
3. `validate --strict`. Fix every error. Read every warning; ship a warning only on purpose, and log why.
4. Thai (optional): run `i18n-diff`, write the Thai into `<stem>.th.json` as `{key: {source_hash, text}}`, run `validate` again. English-only gives one `th-missing` warning.
5. `render`, then open the HTML and look at it.

## Files

- `signoff.md`: schema and rules.
- `templates/signoff.html`: page template (own styles, print rules).
- `examples/sample-signoff/`: a valid fixture with Thai (`signoff.json`, `signoff.th.json`).
- UI strings are the `so_*` keys in `shared/i18n/{en,th}.json`.
