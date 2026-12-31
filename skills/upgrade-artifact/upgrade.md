# Upgrade data reference

Every top-level file has `"schema": "upgrade/1"`; round files do not. Ids use letters, digits, `-` and `_`. English is the source; Thai is keyed by item id in `i18n/th.json`. Copy shapes from `examples/sample-upgrade/docs/upgrade/postgres-17/`.

## goal.json
- `title`, `what`, `why`
- `success[]`: `id`, `metric`, `type`, `now` (warning when missing), `target`, `how` (where to look or what to run)

| type | use when | needs |
|---|---|---|
| `number` (default) | it can be counted or timed | a number in `target` |
| `state` | it is either true or not | `now` and `target` as sentences someone can observe, and `question`: a yes/no question that settles it |
| `level` | it improves in steps | `levels[] {name, means}`, lowest first; `now` and `target` are level names |

  - prefer a number when a real one exists; never invent a score to get one. "Better" or "easier" is not a target
- `out_of_scope[]`: `{what}` · `diagrams[]`: `{src, caption}`

## current.json
- `summary`, `as_of` (YYYY-MM-DD), `diagrams[]`
- `map`: `{component id: [column, row]}`, counted from 0 up to 9. Places every part on the clickable map; the arrows are drawn for you. Follow the architecture diagram, left to right. Leave a cell empty where an arrow has to pass
- `components[]`: `id`, `name`, `role`, `kind`, `specs[]`, `depends_on[]` (the connections, below), `not_applicable[] {area, reason}`, `issues[] {what}`
  - `kind`: app, service, database, storage, queue, infrastructure, tool, external (all eight areas required); process, team (access, operations, cost required)
- `short`: name in the box on the clickable map, at most 22 characters; needed only when `name` is longer
- `depends_on[]`: one entry per arrow. Always `id` (unique on the page), `to`, `flow` (one sentence), `short` (the words on the map's arrow, at most 16 characters) and `status` with its proof; `label` when the arrow has words in the diagram. Mark `critical` only when a mistake there would break the plan: that arrow is opened in full and also needs `carries`, `trigger` (when it happens), `relies_on` (names, paths, versions or logins that must stay the same), `if_it_fails`. Set `moves` to `in` when things come from `to` into this part (a download, a read), so the page reads in the same direction as the arrow in the diagram. `flow` is the heading: say what happens, in everyday words. Every field is one short sentence; `carries` groups similar things and has at most about four rows. Paths, versions and exact commands go in `checked.evidence`. For any other arrow leave those out, or add only the one that says something surprising. `status`, `source`, `checked`, `to_find_out`, `accepted` follow the same rules as a fact
  - `carries[] {name, detail}`: on a critical arrow, every single thing that goes through, by name. "Sends notifications" is not enough: list each notification, what it says and who gets it. The same for pages, files, commands, tables and events. Read the list from the code or the running system
- `specs[].plain`: the fact in one everyday sentence, translated. Write it for every critical fact: it is what the reader sees first, while `value` stays exact and sits in the full table
- `specs[]`: `id`, `area`, `name`, `status`, `critical`, plus:

| status | needs |
|---|---|
| `verified` | `value`, `source {type, ref}` with type `command`, `file` or `console`, and `checked {at, evidence}` |
| `assumed` | `value`, `source` (may be `doc` or `person`), `to_find_out` |
| `unknown` | `to_find_out`, and no `value` |

  - areas: version, config, capacity, data, interfaces, access, operations, cost
  - a `file` ref is `path:line` from the repo root, the line must exist, and each line of `checked.evidence` must appear in the file next to it
  - `accepted {by, at, reason}`: the user's own decision to go on with a critical fact that is not verified
- `surroundings[]`: one `{area, finding, components[]}` for each of architecture, data, integrations, infrastructure, tooling, security, process, people, cost

At least one fact must be `critical`; a system part without one gives a warning. A critical fact that is not verified or accepted is a warning on its own, blocks `approve current`, and is an error once `gap.json` exists.

## gap.json
- `summary`, `diagram_before`, `diagram_after` (`{src, caption}`)
- `changes[]`: `id`, `component`, `change` (added, changed, removed, kept)
  - added / changed / removed: `why`, `risk` (low, medium, high), `goals[]`; also `after` unless removed; `name` when added
  - `spec`: id of the fact that changes. The "before" value is then read from the current page; do not copy it. Without `spec`, write `before`
  - kept: `keeps_working_check`
- `links[]`: ids of the connections this entry covers. Every connection must be named in at least one entry, kept ones included
- Every component needs an entry, and every goal needs a change that moves it.

## work.json
- `tasks[]`: one block per step, listed in the side index. Every change that is not `kept` needs a task
  - `id`, `title`, `detail` (one sentence: why this step exists), `changes[]`, `needs[]`, `done_when`
  - `do[] {what}`: the actions in order, enough for someone else to carry them out. Name the files, settings and versions
  - `reach`: `separate` (nothing in use is touched) or `real`; `real` needs `go_back`, how to undo this step
  - `asks`: only when the user must agree before it starts; say why
  - `phase`: the same shape for every upgrade, each with at least one task. `prepare`: what must exist first. `rehearse`: one task per scenario to practise, including going back; `do` is what to try and `done_when` is when it passes. `before`, `during`, `after`: going live (pre-deploy, deploy, post-deploy). A task cannot need one from a later phase
  - Stay at overview level for `rehearse` and going live: environments, commands and times belong in `rehearsals/` and `deploy.json`
- `decisions[]`: `title`, `chosen`, `why`, `rejected[] {option, why_not}`

## rehearsals/
- `plan.json` `rounds[]`: `id`, `kind` (dry-run, partial, full, rollback), `environment`, `goal`, `pass_when`
- `NN.json`: `id` (from the plan), `date`, `kind`, `environment`, `data`, `differs_from_real`, `decision`
  - `steps[]`: `step` (deploy or rollback step id), `result` (pass, fail, skipped), `seconds`, `evidence` (pass and fail), `note` (fail and skipped)
  - `plan` is written by the `stamp` command; never write it by hand
  - `problems[]`: `what`, `status` (open, fixed), `fix`
- A `dry-run` round never counts as proof or as a time estimate.
- File names are numbers only (`01.json`). Rounds are ordered by `date`, then number.
- Times are compared only between rounds with the same `kind`, `environment` and `data` text. Deploy estimates come only from `full` rounds.

## deploy.json
- `draft`: true while only the step list exists (the tab stays disabled); remove it for the full plan
- `window`; `before[]`, `during[]`, `after[]`: `id`, `do`, `check`, `command`, `minutes` (a guess, used only until a rehearsal has timed the step), `tasks[]`
  - during: `irreversible`, `not_rehearsed {reason}`
  - after: `kind` (test, run, setup, check), `goals[]`. Every goal must be measured by at least one step
- `rollback`: `trigger`, `steps[] {id, do, check, command}`

## timing.json
Written only by `shared/timing.py`. Never edit it or fill in times afterwards; a stage that was not timed shows "no data".
