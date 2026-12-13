import psycopg
import pytest

from payrollpilot.db import app_connect, client_transaction, owner_connect

# `control` arrives with the shared rule tables (plan 4). They have no client policy by design (section 9.4).
SCHEMAS = ["app", "control"]
# Read before a client context exists, to check access. They hold no personal values.
DIRECTORY_TABLES = {"app.clients", "app.users", "app.user_clients", "app.upload_clients"}
CLIENT_POLICY = "(client_id = current_setting('pp.client_id'::text, true))"
# Plain (not encrypted) columns: IDs, codes, dates, statuses and company names only. Add a new plain column here
# on purpose; a personal value goes inside an encrypted payload instead (design 5.6).
PLAIN_COLUMNS = {
    "app.clients.id", "app.clients.name", "app.clients.country",
    "app.users.id",
    "app.user_clients.user_id", "app.user_clients.client_id",
    "app.client_keys.client_id", "app.client_keys.created_at",
    "app.approved_cycle_rows.client_id", "app.approved_cycle_rows.period",
    "app.approved_cycle_rows.employee_id", "app.approved_cycle_rows.created_at",
    # Plan 2: uploads, rounds, status events and mappings. The file, the sheet name and every payload are bytea.
    "app.upload_clients.upload_id", "app.upload_clients.client_id",
    "app.uploads.upload_id", "app.uploads.client_id", "app.uploads.period", "app.uploads.uploaded_by",
    "app.uploads.created_at",
    "app.upload_rounds.upload_id", "app.upload_rounds.round", "app.upload_rounds.client_id",
    "app.upload_rounds.file_format", "app.upload_rounds.uploaded_by", "app.upload_rounds.created_at",
    "app.upload_events.upload_id", "app.upload_events.round", "app.upload_events.client_id",
    "app.upload_events.status", "app.upload_events.created_at",
    "app.header_row_choices.upload_id", "app.header_row_choices.round", "app.header_row_choices.client_id",
    "app.header_row_choices.header_row", "app.header_row_choices.chosen_by", "app.header_row_choices.created_at",
    "app.round_matches.upload_id", "app.round_matches.round", "app.round_matches.client_id",
    "app.round_matches.tier", "app.round_matches.mapping_id", "app.round_matches.mapping_version",
    "app.round_matches.created_at",
    "app.mapping_versions.mapping_id", "app.mapping_versions.version", "app.mapping_versions.client_id",
    "app.mapping_versions.upload_id", "app.mapping_versions.round", "app.mapping_versions.confirmed_by",
    "app.mapping_versions.created_at",
    "app.round_mappings.upload_id", "app.round_mappings.round", "app.round_mappings.client_id",
    "app.round_mappings.mapping_id", "app.round_mappings.mapping_version", "app.round_mappings.created_at",
    # Plan 3: model calls. The messages and answers are in the payload.
    "app.model_calls.call_id", "app.model_calls.upload_id", "app.model_calls.round", "app.model_calls.client_id",
    "app.model_calls.model", "app.model_calls.outcome", "app.model_calls.created_at",
    # Plan 4: stored findings. The findings and the field headers are in the payload.
    "app.round_checks.upload_id", "app.round_checks.round", "app.round_checks.client_id",
    "app.round_checks.mapping_id", "app.round_checks.mapping_version", "app.round_checks.created_at",
    # Plan 5: corrections. Values, reasons and details are in the payload.
    "app.corrections.correction_id", "app.corrections.upload_id", "app.corrections.round",
    "app.corrections.client_id", "app.corrections.mapping_id", "app.corrections.mapping_version",
    "app.corrections.employee_id", "app.corrections.field", "app.corrections.flagged_by_check",
    "app.corrections.outcome", "app.corrections.fix_kind", "app.corrections.created_at",
    # Plan 5: sign-offs. The change-set is in the payload.
    "app.sign_offs.upload_id", "app.sign_offs.round", "app.sign_offs.client_id", "app.sign_offs.mapping_id",
    "app.sign_offs.mapping_version", "app.sign_offs.signed_by", "app.sign_offs.open_warnings",
    "app.sign_offs.kept_values", "app.sign_offs.created_at",
}


def all_tables(conn, schemas: list[str]) -> list[str]:
    # pg_class, not information_schema: information_schema hides tables without grants.
    rows = conn.execute(
        "select n.nspname || '.' || c.relname from pg_class c"
        " join pg_namespace n on n.oid = c.relnamespace"
        " where c.relkind = 'r' and n.nspname = any(%s)",
        (schemas,),
    ).fetchall()
    return [name for (name,) in rows]


def test_app_role_is_not_privileged():
    with app_connect() as conn:
        assert conn.execute(
            "select rolsuper, rolbypassrls from pg_roles where rolname = current_user"
        ).fetchone() == (False, False)
        assert conn.execute(
            "select count(*) from pg_tables where schemaname = any(%s) and tableowner = current_user",
            (SCHEMAS,),
        ).fetchone() == (0,)


@pytest.mark.parametrize("privilege", ["UPDATE", "DELETE", "TRUNCATE"])
def test_app_role_cannot_change_history(privilege):
    with owner_connect() as conn:
        tables = all_tables(conn, SCHEMAS)
        allowed = [
            t for t in tables
            if conn.execute("select has_table_privilege('pp_app', %s, %s)", (t, privilege)).fetchone()[0]
        ]
    assert tables
    assert allowed == []


def test_update_on_history_fails_with_permission_denied():
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with client_transaction("co-andes") as conn:
            conn.execute("update app.approved_cycle_rows set payload = payload")


def test_every_app_table_has_the_client_policy():
    # Fails closed: a new table in `app` needs exactly this one policy, or an explicit place in DIRECTORY_TABLES.
    # Any second permissive policy would widen access (policies are OR-ed), so the list must match exactly.
    expected = [("*", True, CLIENT_POLICY, CLIENT_POLICY)]
    with owner_connect() as conn:
        tables = all_tables(conn, ["app"])
        unprotected = []
        for t in tables:
            if t in DIRECTORY_TABLES:
                continue
            rls_on = conn.execute("select relrowsecurity from pg_class where oid = %s::regclass", (t,)).fetchone()[0]
            policies = conn.execute(
                "select polcmd, polpermissive, pg_get_expr(polqual, polrelid), pg_get_expr(polwithcheck, polrelid)"
                " from pg_policy where polrelid = %s::regclass",
                (t,),
            ).fetchall()
            if not rls_on or policies != expected:
                unprotected.append(t)
    assert set(tables) > DIRECTORY_TABLES
    assert unprotected == []


def test_references_between_client_tables_carry_the_client_id():
    # Fails closed: a foreign key between two tables that both have client_id must include it.
    with owner_connect() as conn:
        rows = conn.execute(
            "select con.conname,"
            " exists (select 1 from pg_attribute a where a.attrelid = con.conrelid and a.attname = 'client_id'),"
            " exists (select 1 from pg_attribute a where a.attrelid = con.confrelid and a.attname = 'client_id'),"
            " exists (select 1 from pg_attribute a where a.attrelid = con.conrelid and a.attname = 'client_id'"
            "         and a.attnum = any(con.conkey))"
            " from pg_constraint con join pg_namespace n on n.oid = con.connamespace"
            " where con.contype = 'f' and n.nspname = 'app'"
        ).fetchall()
    loose = [name for name, here, there, included in rows if here and there and not included]
    assert loose == []


def test_plain_columns_hold_no_personal_values():
    with owner_connect() as conn:
        plain = {
            name for (name,) in conn.execute(
                "select n.nspname || '.' || c.relname || '.' || a.attname from pg_attribute a"
                " join pg_class c on c.oid = a.attrelid join pg_namespace n on n.oid = c.relnamespace"
                " where c.relkind = 'r' and n.nspname = 'app' and a.attnum > 0 and not a.attisdropped"
                " and a.atttypid <> 'bytea'::regtype"
            )
        }
    assert sorted(plain - PLAIN_COLUMNS) == []
