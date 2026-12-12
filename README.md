# payrollpilot-backend

POC backend for PayrollPilot: client payroll files become validated, signed-off change-sets. Synthetic data only.
The design and the plans live outside this repository (see `CLAUDE.md`, "Where the docs live").

## Run

1. Copy `.env.example` to `.env`.
2. Generate a master key and put it in `PP_MASTER_KEY` in `.env`:
   `uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
   Put an OpenRouter key in `OPENROUTER_API_KEY`. `OPENROUTER_FAST_MODEL` names the model that proposes mappings.
3. Start everything: `docker compose up --build`. The `rebuild` service recreates the database with synthetic data
   on every start, then the API starts on http://localhost:8000/docs.
4. Send the header `X-User-Id: ana` (access to both clients) or `X-User-Id: bruno` (access to `co-andes` only).
5. Write demo files for both clients and two periods: `uv run python -m payrollpilot.demo_files demo-files`.
6. Upload one, then poll `GET /uploads/<upload_id>` until the status changes:
   `curl -s -H 'X-User-Id: ana' -F period=2026-12 -F file=@demo-files/it-lumen-2026-12.xlsx localhost:8000/clients/it-lumen/uploads`
7. Read the proposals at `GET /uploads/<upload_id>/mapping`, then confirm the changed columns at
   `POST /uploads/<upload_id>/mapping/confirm`. The status then goes to `checking`, and ends as `in_review`
   (findings stored) or `check_failed` (the check job failed).
8. Read the findings: `GET /uploads/<upload_id>/findings`.
9. Measure the mapping on the test set of header variants (calls the real model):
   `uv run --env-file .env python -m payrollpilot.mapping_measures`

## Test

1. Start Postgres: `docker compose up -d --wait postgres`.
2. Run the tests: `uv run --env-file .env pytest`. They use the separate `payrollpilot_test` database. They never
   call OpenRouter: a fake replaces the model.
