# Example files

Six Excel files for manual tests. All data is synthetic. Each file is a December 2026 payroll of a seeded client.
The seed approves June to November 2026, so every file is checked against that history and against the November
employees.

## How to use them

1. Start the stack: `docker compose up -d`.
2. Upload a file as `ana` (access to both clients), in the frontend or with curl:
   `curl -s -H 'X-User-Id: ana' -F period=2026-12 -F file=@examples/02-co-andes-2026-12-pay-checks.xlsx localhost:8000/clients/co-andes/uploads`
   Use `/clients/it-lumen/uploads` for file 06.
3. The first file of a client is a new file, so you confirm every column. Map "Ret. mensual" (co-andes) and
   "Retribuzione lorda" (it-lumen) to `base_salary`. The real model can propose `ignore` for "Ret. mensual".
4. After that first confirmation, the other files of the same client match the saved mapping exactly. They go
   directly to review.

CAUTION: A sign-off approves December for that client. After it, the API refuses every other December file of that
client (period already approved). Sign off only the last file that you test, or reset the database first.

To reset the database to the seed, run `docker compose run --rm rebuild`. I did not test this command while the API
runs.

## What each file tests

The results below come from a run of each file on a fresh database, with every column confirmed to its usual field.

| File | What is in it | Expected after the checks | Sign-off |
|------|---------------|---------------------------|----------|
| `01-co-andes-2026-12-clean.xlsx` | December as the seed has it. No change in standing data | No finding | Allowed |
| `02-co-andes-2026-12-pay-checks.xlsx` | EMP0003 salary ×10. EMP0004 raise of 30%. EMP0014 salary 1,700,000. EMP0008 works 24 hours, same salary | Warnings: `change_above` EMP0003 and EMP0004; `outside_history` EMP0003; `below_minimum` EMP0014. Nothing for EMP0008 | Allowed (warnings only) |
| `03-co-andes-2026-12-identity-and-bank.xlsx` | EMP0007 new bank account. EMP0002 new bank code. EMP0009 account `5414-455A`. EMP0016 cédula `0123`. EMP0018 no account. EMP0011 salary `pendiente` | Blocking: `invalid_bank_account` EMP0009; `invalid_national_id` EMP0016; `required_value` EMP0018; `type_format` EMP0011. Awaiting approval: `critical_change` EMP0007 (account) and EMP0002 (bank code) | Refused: 4 blocking, 2 critical changes |
| `04-co-andes-2026-12-joiners-and-leavers.xlsx` | EMP0010 and EMP0013 missing. Joiners EMP0021 (complete), EMP0022 (no start date), EMP0023 (cédula of EMP0006). EMP0005 twice | Blocking: `duplicate_row` EMP0005; `joiner_id_clash` EMP0023; `joiner_incomplete` EMP0022. Warnings: `new_joiner` EMP0021; `possible_leaver` EMP0010 and EMP0013 | Refused: 3 blocking |
| `05-co-andes-2026-12-shifted-columns.xlsx` | Salary and weekly hours swapped in every row | Two column warnings (`column_range`): "The columns may be shifted". The row checks of these columns are silenced | Allowed (warnings only) |
| `06-it-lumen-2026-12-italy.xlsx` | Title rows above the header. M00005 salary 1,600.00 (level 4). M00012 raise to 5,100.00. M00003 IBAN with one wrong digit. M00008 new valid IBAN. M00017 wrong codice fiscale check letter. M00014 missing. Joiner M00021 with no CCNL and no level | Header row 3 is found. Blocking: `invalid_bank_account` M00003; `invalid_national_id` M00017; `joiner_incomplete` M00021 (CCNL and level). Awaiting approval: `critical_change` M00008. Warnings: `change_above` and `outside_history` M00012; `below_minimum` M00005; `possible_leaver` M00014 | Refused: 4 blocking, 1 critical change |

## Things to try

- Files 03, 04 and 06: download the highlighted copy, fix the cells in Excel, and upload it as the next round. A
  next round of file 03 with the content of file 01 ends with no finding, and sign-off is allowed. The same is true
  for file 06 with the seeded December of it-lumen.
- Files 03 and 06: the POC has no route that approves a critical change. Sign-off stays refused until the next round
  removes the change.
- File 05: re-map the two columns ("Ret. mensual" to `weekly_hours`, "Horas semanales" to `base_salary`). The
  warnings close, and sign-off is allowed.

CAUTION: A re-map saves a new mapping version for the client. After the re-map of file 05, the next co-andes file
uses the swapped mapping: file 01 then gets the two column warnings. Test the re-map of file 05 last, or reset the
database after it.
