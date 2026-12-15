# PayrollPilot backend

## What we are building
This repo supports the TMF Group FDE solution design challenge (`FDE_SOLUTION_CHALLENGE_PAYROLL.html`). The challenge is
a 60-minute "present and defend" session. The panel scores judgment and scoping first, then applied-AI design.

The mission: turn a client's raw, inconsistent payroll inputs into a validated, review-ready change-set. A payroll
specialist approves the change-set and feeds it to the existing payroll engine. We do not build gross-to-net, tax
calculation, payslips or bank files, and we do not replace the specialist.

Deliverables:

1. **Architecture (no code):** an end-to-end system design, from client input to the hand-off to the payroll engine.
   It covers scale (thousands of clients), the month-end peak, observability, PII storage and where AI fits.
2. **POC (this repo, backend only):** a user uploads a spreadsheet or CSV for a client. The system maps the columns,
   flags what is wrong and returns a highlighted copy. The user fixes the file in Excel and uploads it again, then
   signs off explicitly. A small frontend comes later, in a separate repo.

POC scope decisions:

- Input is spreadsheet/CSV only, and every file is a full snapshot. Free-text email, PDF, scans and OCR are out of
  scope for now.
- Deterministic code decides what is wrong. AI runs only when a code signal starts it (design section 8). It proposes;
  a person decides. The model sees masked data only.
- Mappings are saved per client and matched by fingerprint (exact, close or new). The user always confirms changed
  columns.
- Colombia and Italy. Jurisdiction rules are rule rows with start dates, read by a small check library in code.
- One user in the POC flow: upload, highlighted copy, fix in Excel, upload again, explicit sign-off.
- Synthetic data only. No real personal data in this repo.

## Where the docs live

The design, the system design, the plans and the project log live in the Obsidian vault, not in `docs/`:
`~/Documents/Obsidian Vault/02 Projects/PayrollPilot/`. Start from `MOC - PayrollPilot.md`.

- `Design - PayrollPilot.md` is the spec. Read the sections that a task touches before you change code.
- Plans are `Plan - PayrollPilot N <name>.md`. Execute one plan at a time.
- Update this file whenever the architecture or the stack changes.

## Stack

- Python 3.12, managed with `uv`. FastAPI for the API. Celery with Redis for background work.
- Postgres through `psycopg`. `payrollpilot/schema.sql` rebuilds the database at start-up: no ORM, no migrations.
- Rule rows live in `control.rules`, read-only for `pp_app`. The seed writes them, and the read path uses only rows
  approved by a second user.
- `cryptography` (Fernet) for a data key per client. `openpyxl` and `csv` for files. Pydantic for model answers.
- Model port with an OpenRouter adapter through the `openai` SDK (`payrollpilot/openrouter.py`). No LangChain in the
  pipeline. The fast model comes from `OPENROUTER_FAST_MODEL`; `OPENROUTER_STRONG_MODEL` waits for escalation (plan 7).
- OpenTelemetry (`payrollpilot/telemetry.py`) to the `lgtm` service (`grafana/otel-lgtm`), with the dashboards in
  `grafana/`. Docker Compose runs everything: `docker compose up` starts `postgres`, `redis`, the one-shot `rebuild`,
  `api`, `worker` and `lgtm`.
- `defusedxml` must stay installed: openpyxl uses it to parse untrusted workbooks safely.
- Tests: `uv run --env-file .env pytest`, with the `postgres` service running (`docker compose up -d postgres`).

## Security rules for code

- The API and the workers connect as `pp_app`. It is not a superuser, owns no table and cannot bypass row-level
  security. Only `pp_owner` runs `schema.sql`.
- `pp_app` gets `SELECT` and `INSERT` only, never `UPDATE`, `DELETE` or `TRUNCATE`. State changes are new event rows.
- Every client-owned table has a row-level security policy on `client_id`. Client queries run inside
  `client_transaction(client_id)`, which sets the client for one transaction.
- Every personal value is stored encrypted with the client's data key. Plain columns hold IDs, dates and statuses only.
- Logs, traces and model requests carry IDs, never personal values.
- Telemetry carries IDs, statuses and counts only: no prompt, no answer, no header and no cell value. Metric attributes
  never carry an ID. Our spans record an error as its type (`telemetry.span`). The ready-made FastAPI, Celery and
  psycopg instrumentation can still record the message of an unexpected exception (known limit, design 5.7), so code
  must keep cell values out of exception messages.
- A foreign key between two tables that both have `client_id` includes `client_id`.
- A new table in `app` gets the client policy, or a place in `DIRECTORY_TABLES` (IDs only). A new plain column goes into
  `PLAIN_COLUMNS`. Both lists live in `tests/test_schema_security.py`; a change to them is a deliberate, reviewed step.
- Enqueue a job only after the transaction that wrote its data has committed. Queue messages carry IDs only.
- Only the one-shot `rebuild` service holds the owner credential. `api` and `worker` connect as `pp_app`.
- Uploaded files are untrusted. Read them only through `tables.read_rows`, `tables.sheet_names`, `tables.read_notes` and
  `tables.copy_marker`: they cap the size, and every parse failure becomes `UnreadableFile` with the error type only,
  because library messages can quote cells.
- The highlighted copy is built from `read_rows` values. Every text cell is written as text, never as a formula.
- Every model call goes through `gateway.resolve_with_model`. It sends headers, code profiles and masked values
  (`masking.mask_cell`) only. Headers are not masked (design 5.6).
- No model call inside a transaction or under the round lock: the matching job calls the model between its two
  transactions.
- Checks never change a value. The check job logs counts only, never a value, a header or a message.
- A suggestion never changes a value.
- Tests never call OpenRouter: `tests/conftest.py` replaces `gateway.complete_json` with a fake and removes the key.
  Only the `worker` service holds `OPENROUTER_API_KEY`.

## Working with the developer

- **Challenge designs before agreeing.** Before agreeing with a design (the developer's or your own), list the
  strongest objections and the assumptions it depends on. Do not change your position without new evidence; pushback
  alone is not evidence. State the disagreement plainly, then do what the developer decides.
- **Evidence before claims.** Never say "done", "fixed" or "passing" without running the check and quoting the result.
  Report failing tests verbatim, including ones that also fail on `main`.
- **You do not commit, push, rebase, reset or delete files.** The developer does. `.claude/settings.json` denies those
  commands; do not work around the denial and do not put commit/push steps in plans.
- **Smallest correct change.** See *Clean code and YAGNI* below; it applies to tests and plans too.
- **Scope formatters to your files**: `pre-commit run --files <paths>`. Never `--all-files`; autoflake/isort rewrite
  unrelated tracked files.

### Clean code and YAGNI

- Build what the ticket needs today. No speculative flexibility, feature flags, config knobs or "for later"
  scaffolding; later can scaffold for itself.
- No abstraction with one implementation: no base class, interface, factory or registry for a single product; no helper
  for a single call site unless it names a domain concept.
- Prefer the stdlib and already-installed dependencies. A new dependency needs a stated reason in the plan.
- Deletion over addition. When a change makes code dead (functions, imports, settings, fixtures, comments), remove it in
  the same change. Never leave commented-out code.
- A function's name covers everything it does. If it does a second thing, split it or rename it; hidden second writes
  are how silent failures start.
- Boring over clever: explicit queries, flat control flow, no metaprogramming to save lines. Endpoints and tasks
  orchestrate; plain functions with explicit SQL do the work.
- Comments say why, not what. A deliberate shortcut gets a comment naming its ceiling and the upgrade path.
- Nothing temporary lands in the repo: scratch scripts, dumps, notebooks, probe tests and unpacked archives belong in
  the session scratchpad.

## Writing style

Write prose (answers, plans, PR descriptions, vault notes, explanations) in STE-inspired English (ASD-STE100 rules, not
strict dictionary compliance):

- One instruction per sentence; use the imperative for steps; use numbered lists for procedures.
- Active voice. Max ~20 words per sentence, max 6 sentences per paragraph.
- Use the same term for the same thing every time. No idioms, slang or phrasal verbs ("kick off", "blow up").
- Put WARNING/CAUTION before the step it applies to.
- Keep explicit confidence statements ("I did not verify X").
- Do not apply to code, identifiers, commands, quoted errors or logs.
