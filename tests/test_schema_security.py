import psycopg
import pytest

from payrollpilot.db import app_connect, client_transaction, owner_connect

# `control` arrives with the shared rule tables (plan 4). They have no client policy by design (section 9.4).
SCHEMAS = ["app", "control"]
# Read before a client context exists, to check access. They hold no personal values.
DIRECTORY_TABLES = {"app.clients", "app.users", "app.user_clients"}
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
