# payrollpilot-backend

POC backend for PayrollPilot: client payroll files become validated, signed-off change-sets. Synthetic data only.
The design and the plans live outside this repository (see `CLAUDE.md`, "Where the docs live"). The UI is in the
separate repository `payrollpilot-frontend`.

## What you need

- Docker with Docker Compose.
- [uv](https://docs.astral.sh/uv/). It installs Python 3.12 for the project.
- An OpenRouter API key. The worker calls the model only for a column header that the client's saved mapping and the
  seeded header list do not know. With the example files, that is the first file of each client.
  - To be provided by the developer

## Run

1. Copy `.env.example` to `.env`. The passwords in it are development values.
2. Generate a master key and put it in `PP_MASTER_KEY` in `.env`:
   `uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
3. Put your OpenRouter key in `OPENROUTER_API_KEY`. Put the model that proposes mappings in `OPENROUTER_FAST_MODEL`,
   for example `anthropic/claude-haiku-5.5`.
4. Start everything: `docker compose up -d --build`. This starts `postgres`, `redis`, `rebuild`, `api`, `worker`
   and `lgtm`. The one-shot `rebuild` service recreates the database with synthetic data on every start.
5. Check that the API answers. Open http://localhost:8000/docs, or run:
   `curl -s -H 'X-User-Id: ana' localhost:8000/clients`. The answer lists `co-andes` and `it-lumen`.

There is no login. Every request sends the header `X-User-Id`: `ana` has access to both clients, `bruno` to
`co-andes` only. The seed approves June to November 2026 for both clients, so December 2026 is the first open
period. This history comes with step 4: no other step is necessary.

## Try it

- **With the UI:** start the frontend (see the README of `payrollpilot-frontend`) and open http://localhost:5173.
- **With the example files:** `examples/` holds six December files. Each one tests a different set of checks.
  `examples/README.md` gives the expected findings of each file.
- **With curl:** follow "API walk-through" below.

## Reset the data

CAUTION: This deletes every upload, every sign-off and the telemetry.

1. Stop and remove the services: `docker compose down`.
2. Start them again: `docker compose up -d`. The `rebuild` service seeds the database again.

Reset after a sign-off if you want to test December again: a sign-off closes the period for that client.

## API walk-through

1. Write the demo files (see "Demo files" below): `uv run python -m payrollpilot.demo_files demo-files`.
2. Upload one, then poll `GET /uploads/<upload_id>` until the status changes:
   `curl -s -H 'X-User-Id: ana' -F period=2026-12 -F file=@demo-files/it-lumen-2026-12.xlsx localhost:8000/clients/it-lumen/uploads`
3. Read the proposals at `GET /uploads/<upload_id>/mapping`, then confirm the changed columns at
   `POST /uploads/<upload_id>/mapping/confirm`. The status then goes to `checking`, and ends as `in_review`
   (findings stored) or `check_failed` (the check job failed).
4. Read the findings: `GET /uploads/<upload_id>/findings`.
5. Download the highlighted copy: `GET /uploads/<upload_id>/review-copy`.
6. Fix the copy in Excel, keep values with a reason after `Reason:`, and delete the added-back row of a person who
   left. Upload it: `POST /uploads/<upload_id>/rounds`.
7. Read the round summary at `GET /uploads/<upload_id>/corrections`.
8. Re-map a column: `POST /uploads/<upload_id>/mapping/remap`.
9. Read the sign-off screen at `GET /uploads/<upload_id>/sign-off`, then sign off the round and mapping version that
   it shows: `POST /uploads/<upload_id>/sign-off`.
10. Read the change-set: `GET /uploads/<upload_id>/change-set`.
11. Measure the mapping on the test set of header variants (calls the real model):
    `uv run --env-file .env python -m payrollpilot.mapping_measures`

## Telemetry

Grafana runs at http://localhost:3000 (the `lgtm` service). Open the dashboards "PayrollPilot · AI" (model calls,
tokens, cost, latency) and "PayrollPilot · Uploads" (statuses, time to the first screen, tiers, findings, recent
uploads and logs). Each upload request is one trace in Tempo. `lgtm` has no volume: `docker compose down` deletes the
telemetry.

## Demo files

The co-andes files follow the demo script: December (round 1 has the mistakes), January and February (renamed
header). The January file assumes the round 2 edits of the script.

## Test

The tests need `.env` (steps 1 and 2 of "Run") and the `postgres` service. They use the separate `payrollpilot_test`
database, so they do not change the data of the running app. They never call OpenRouter: a fake replaces the model.

1. Start Postgres: `docker compose up -d --wait postgres`.
2. Run all tests: `uv run --env-file .env pytest`.
3. Run one file: `uv run --env-file .env pytest tests/test_demo_cycles.py`.
