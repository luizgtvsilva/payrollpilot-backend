-- Run as pp_owner. Rebuilds the application schema from scratch (no migrations in the POC).
drop schema if exists app cascade;
create schema app;
grant usage on schema app to pp_app;

-- Directory: read before a client context exists, so no row-level security. pp_app reads only.
create table app.clients (
    id text primary key,
    name text not null,
    country char(2) not null
);
create table app.users (
    id text primary key
);
create table app.user_clients (
    user_id text not null references app.users,
    client_id text not null references app.clients,
    primary key (user_id, client_id)
);
grant select on app.clients, app.users, app.user_clients to pp_app;

-- Client-owned: append-only for pp_app, isolated by client.
create table app.client_keys (
    client_id text primary key references app.clients,
    wrapped_key bytea not null,
    created_at timestamptz not null default now()
);
-- The last approved cycle, one row per employee. payload is a Fernet token of the row as JSON.
create table app.approved_cycle_rows (
    client_id text not null references app.clients,
    period date not null,
    employee_id text not null,
    payload bytea not null,
    created_at timestamptz not null default now(),
    primary key (client_id, period, employee_id)
);
grant select, insert on app.client_keys, app.approved_cycle_rows to pp_app;

alter table app.client_keys enable row level security;
create policy client_isolation on app.client_keys
    using (client_id = current_setting('pp.client_id', true))
    with check (client_id = current_setting('pp.client_id', true));

alter table app.approved_cycle_rows enable row level security;
create policy client_isolation on app.approved_cycle_rows
    using (client_id = current_setting('pp.client_id', true))
    with check (client_id = current_setting('pp.client_id', true));
