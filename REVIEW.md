# REVIEW.md

What the automated reviewer (`.github/workflows/claude-review.yml`) checks on
every pull request, and how it reports. Keep it short: every line here is read
on every review.

## What a failure is

- A bug the change introduces: wrong result, data loss, a crash, a broken
  caller elsewhere in the tree, a fix that treats the symptom and not the root
  cause.
- A security problem: secrets, injection, an auth gate bypassed, untrusted
  input reaching a shell, SQL or the filesystem.
- A broken invariant from the list below. Those produce code that **works** —
  every test passes — which is why they are read rather than run.
- Docs that lie: a comment, docstring or page that the change makes false.

## How to report

- One inline comment per finding, on the exact file and line of the diff. Never
  guess a filename: if you cannot point at a line, you have no finding.
- Start each comment with its severity:
  - **Important** — a failure above, introduced by this PR. Only this blocks.
  - **Pre-existing** — a real bug the PR did not introduce. Never blocks.
  - **Nit** — at most three per review, and only when cheap and clearly
    better. No style, formatting or naming opinions: the linters own those.
- Name the class of the bug, so the author fixes every instance, not one line.
- Never report again what an earlier review already reported.
- The summary starts with the count per severity, or says plainly
  "No issues found."

## Ignore

- `uv.lock`, `**/pnpm-lock.yaml`, `CHANGELOG.md`, `version.txt`,
  `.release-please-manifest.json` (release-please owns them).
- `src/web/src/i18n/*.json` other than `en.json`, and `website/i18n/fr/` (Crowdin
  owns them).
- Generated files and snapshots.

## Invariants

Each one is a refusal, not a suggestion.

### `**/*.py`

Check these invariants. Each one is a refusal, not a suggestion.

ONE CLOCK, AND IT IS UTC.
- No `datetime.today()`, `datetime.utcnow()`, `time.localtime()`, nor
  a bare `datetime.now()` with no timezone. Every read of the clock is
  UTC-qualified.
- No `datetime.fromtimestamp(...)` without an explicit timezone.
- `packages/core/src/application/instants.py` holds the only repair of an instant:
  `utc` normalizes one, `iso` serializes one and leaves a calendar day
  a day. Flag any private re-implementation elsewhere, whatever it is
  named (`_utc`, `_iso`, `_stamp_value`, `_normalise`, ...). There are
  eight already; a ninth is the defect.

ONE DOOR TO THE MARKET.
- `import yfinance` appears in `packages/market/src/application/market.py` and nowhere
  else, tests included.
- Reading a key of Yahoo's payload happens in `market_info.py` alone.
- `region` is not a key of this payload anybody may read. Yahoo answers
  `'US'` on `AI.PA` as on every other symbol — it is yfinance's own
  locale echoed back, not a fact about the instrument. Flag any reach
  for it: `country` is the fact, and the wrong key returns a plausible
  answer rather than an error (#964).
- No sentinel is written for a field the payload does not carry. The
  string `'undefined'` must not appear anywhere in `packages/`, `src/`
  or `tests/`, fixtures included: a fixture naming it re-teaches the
  belief that produced the defect.

ONE WRITER PER TABLE. These lists are closed. A new file appearing in
one of them is the finding, not the new file's quality.
- `event` is written (INSERT / UPDATE / DELETE) by
  `packages/app/src/application/entries.py` and `packages/app/src/application/reassignment.py`, and by
  nothing else. `reassignment.py` is the named exception because it
  rewrites the `account` column in bulk and addresses no row by key.
- `position` and `account_state` are written by
  `packages/core/src/application/positions.py` alone.
- `taxation_model` and `account_fact` are written by
  `packages/app/src/application/accounts.py` alone.
- A declared fact and a derived one never share a row. Flag a column
  added to a table whose writer is a job. The **backfill anchors**
  (`symbol_quote.oldest_window_tried` / `newest_window_tried`) are the
  one named exception (#703, #854): a watermark is derived because it
  recomputes itself from the rows, which is exactly what a symbol with
  no rows cannot do — so those two are stored, on the row the module
  that owns them already writes. `symbol_quote.backward_failed_at`
  (#1460) belongs with them: it describes the backward pass of a
  symbol that may have no rows, and the anchor's write clears it in
  the same transaction.

THE SCHEMA MOVES IN ONE PLACE.
- `ALTER TABLE` appears in `packages/store/src/application/store_steps.py` and nowhere else. A
  schema change outside it is one no store records having run.
- The DDL is `IF NOT EXISTS` and stays the first answer. Dropping a
  column, renaming one and adding one to a table that already exists
  are the three gestures it cannot express — the DDL only builds a
  table it does not find — and they are appended to
  `packages/app/src/application/schema_steps.py`'s `STEPS`, forward only: that is the
  list `main.py` hands `store.open_store`, and `store_steps.STEPS` is closed
  (a step added there runs out of order on a new file). Flag a column
  added to the DDL with no step beside it: a new file gets it, every
  store in circulation raises a Binder Error, and CI creates only new
  files.
- A step's name is its identity forever. Flag any edit or rename of a
  step that has already been released: the stores that ran it will not
  run it again.

ONE ALLOCATOR.
- `max(id)` appears in `packages/store/src/application/store.py` alone; keys come from
  `Store.reserve`. A key allocated anywhere else can be handed out
  twice.

### `packages/core/src/application/instants.py`

This module imports the standard library and nothing else — `datetime`
and `typing`. It is imported by pure view modules, so a single import
of the project from here makes those modules impure. Flag any import
that is not stdlib.

### `tests/test_layers.py`

`BELOW` and `HEAVY` are the workspace's boundary (#1199): what each
member may import. A member gaining an edge there is a rule being
dropped: say so out loud rather than reviewing it as a table edit.
