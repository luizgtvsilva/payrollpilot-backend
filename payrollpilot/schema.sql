-- Run as pp_owner. Rebuilds the application schema from scratch (no migrations in the POC).
drop schema if exists app cascade;
create schema app;
grant usage on schema app to pp_app;

drop schema if exists control cascade;
create schema control;
grant usage on schema control to pp_app;

-- Stands in for the regional control plane (design 5.6). Generic headers per country, decision 40.
create table control.header_dictionary (
    country char(2) not null,
    header text not null,  -- cleaned form (matching.clean_header)
    target text not null,
    primary key (country, header)
);
grant select on control.header_dictionary to pp_app;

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

-- Rule rows (design 7.2): values only, never logic. One row per version, never updated.
create table control.rules (
    rule_id uuid primary key,
    country char(2) not null,
    check_name text not null,
    params jsonb not null,
    scope jsonb,              -- null: every client of the country; {"client_id"} or {"collective_agreement", "level"}
    effective_from date not null,
    effective_to date,        -- exclusive; null: open
    created_by text not null references app.users,
    created_at timestamptz not null default now()
);
create table control.rule_approvals (
    rule_id uuid not null references control.rules,
    approved_by text not null references app.users,
    approved_at timestamptz not null default now(),
    primary key (rule_id, approved_by)
);
grant select on control.rules, control.rule_approvals to pp_app;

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

-- Directory: finds the client of an upload before a client context exists. IDs only.
create table app.upload_clients (
    upload_id uuid primary key,
    client_id text not null references app.clients,
    unique (upload_id, client_id)
);
grant select, insert on app.upload_clients to pp_app;

-- Every reference below carries client_id, so a row can never point at another client's row.
create table app.uploads (
    upload_id uuid primary key,
    client_id text not null,
    period date not null,
    uploaded_by text not null references app.users,
    created_at timestamptz not null default now(),
    unique (upload_id, client_id),
    foreign key (upload_id, client_id) references app.upload_clients (upload_id, client_id)
);
create table app.upload_rounds (
    upload_id uuid not null,
    round int not null check (round >= 1),
    client_id text not null,
    file_format text not null check (file_format in ('xlsx', 'csv')),
    sheet bytea,          -- Fernet token of the chosen sheet name, or null
    file bytea not null,  -- Fernet token of the raw file
    uploaded_by text not null references app.users,
    created_at timestamptz not null default now(),
    primary key (upload_id, round),
    unique (upload_id, round, client_id),
    foreign key (upload_id, client_id) references app.uploads (upload_id, client_id)
);
-- The status of a round is its latest event.
create table app.upload_events (
    upload_id uuid not null,
    round int not null,
    client_id text not null,
    status text not null check (status in
        ('received', 'unreadable', 'awaiting_header_row', 'header_row_chosen', 'awaiting_mapping', 'checking', 'in_review', 'check_failed',
         'signed_off')),
    created_at timestamptz not null default clock_timestamp(),
    foreign key (upload_id, round, client_id) references app.upload_rounds (upload_id, round, client_id)
);
create table app.header_row_choices (
    upload_id uuid not null,
    round int not null,
    client_id text not null,
    header_row int not null check (header_row >= 0),
    chosen_by text not null references app.users,
    created_at timestamptz not null default now(),
    primary key (upload_id, round),
    foreign key (upload_id, round, client_id) references app.upload_rounds (upload_id, round, client_id)
);
create table app.round_matches (
    upload_id uuid not null,
    round int not null,
    client_id text not null,
    tier text not null check (tier in ('exact', 'close', 'new')),
    mapping_id uuid,         -- exact: the applied mapping; close: the closest one; new: null
    mapping_version int,
    payload bytea not null,  -- Fernet token: header_row, proposals, missing
    created_at timestamptz not null default now(),
    primary key (upload_id, round),
    foreign key (upload_id, round, client_id) references app.upload_rounds (upload_id, round, client_id)
);
create table app.mapping_versions (
    mapping_id uuid not null,
    version int not null check (version >= 1),
    client_id text not null references app.clients,
    upload_id uuid not null,  -- the round whose confirmation created this version
    round int not null,
    confirmed_by text not null references app.users,
    payload bytea not null,   -- Fernet token: header_row and columns (entry -> target)
    created_at timestamptz not null default now(),
    primary key (mapping_id, version),
    unique (mapping_id, version, client_id),
    foreign key (upload_id, round, client_id) references app.upload_rounds (upload_id, round, client_id)
);
-- The mapping a round uses. A re-map adds a row; the latest by created_at counts.
create table app.round_mappings (
    upload_id uuid not null,
    round int not null,
    client_id text not null,
    mapping_id uuid not null,
    mapping_version int not null,
    created_at timestamptz not null default now(),
    primary key (upload_id, round, mapping_id, mapping_version),
    foreign key (upload_id, round, client_id) references app.upload_rounds (upload_id, round, client_id),
    foreign key (mapping_id, mapping_version, client_id)
        references app.mapping_versions (mapping_id, version, client_id)
);
-- Every model call (design 9.4). Its own key, so a repeated job adds a row and never collides. The user decision is
-- the mapping version confirmed for the same upload and round: pp_app cannot update this row.
create table app.model_calls (
    call_id uuid primary key,
    upload_id uuid not null,
    round int not null,
    client_id text not null,
    model text not null,     -- the model ID that the reply names; the requested ID when the call failed
    outcome text not null check (outcome in ('answered', 'invalid', 'failed')),
    payload bytea not null,  -- Fernet token: messages, raw answer, error type, validated answers, reasons
    created_at timestamptz not null default now(),
    foreign key (upload_id, round, client_id) references app.upload_rounds (upload_id, round, client_id)
);
-- The findings of one round under one mapping version (plan 4). No UPDATE: a repeated job inserts nothing.
create table app.round_checks (
    upload_id uuid not null,
    round int not null,
    client_id text not null,
    mapping_id uuid not null,
    mapping_version int not null,
    payload bytea not null,  -- Fernet token: findings (with ids), field headers, leaver lists, baseline period
    created_at timestamptz not null default now(),
    primary key (upload_id, round, mapping_id, mapping_version),
    foreign key (upload_id, round, client_id) references app.upload_rounds (upload_id, round, client_id),
    foreign key (mapping_id, mapping_version, client_id)
        references app.mapping_versions (mapping_id, version, client_id)
);
-- One row per highlighted or changed cell of a later round (design 6.6), stored per mapping version of the round:
-- a re-map adds a set. The job that writes the findings writes these too, so a repeated job inserts nothing.
create table app.corrections (
    correction_id uuid primary key,
    upload_id uuid not null,
    round int not null,
    client_id text not null,
    mapping_id uuid not null,
    mapping_version int not null,
    employee_id text not null,
    field text,                       -- null: the whole row (a kept or removed row)
    flagged_by_check text not null,   -- 'none' for a change outside the highlights
    outcome text not null check (outcome in ('fixed', 'kept', 'removed')),
    fix_kind text check (fix_kind in
        ('moved_column', 'scaled_power_of_10', 'digits_swapped', 'day_month_swapped', 'other')),  -- null: not fixed
    payload bytea not null,           -- Fernet token: original, new, reason, detail
    created_at timestamptz not null default now(),
    foreign key (upload_id, round, client_id) references app.upload_rounds (upload_id, round, client_id),
    foreign key (mapping_id, mapping_version, client_id)
        references app.mapping_versions (mapping_id, version, client_id)
);
-- The explicit sign-off of one round under one mapping version (design 7.5). One per upload: the key refuses a second.
create table app.sign_offs (
    upload_id uuid primary key,
    round int not null,
    client_id text not null,
    mapping_id uuid not null,
    mapping_version int not null,
    signed_by text not null references app.users,
    open_warnings int not null,
    kept_values int not null,
    change_set bytea not null,  -- Fernet token: period, round, events
    created_at timestamptz not null default now(),
    foreign key (upload_id, round, client_id) references app.upload_rounds (upload_id, round, client_id),
    foreign key (mapping_id, mapping_version, client_id)
        references app.mapping_versions (mapping_id, version, client_id)
);
grant select, insert on app.uploads, app.upload_rounds, app.upload_events, app.header_row_choices,
    app.round_matches, app.mapping_versions, app.round_mappings, app.model_calls, app.round_checks,
    app.corrections, app.sign_offs to pp_app;

alter table app.uploads enable row level security;
create policy client_isolation on app.uploads
    using (client_id = current_setting('pp.client_id', true))
    with check (client_id = current_setting('pp.client_id', true));

alter table app.upload_rounds enable row level security;
create policy client_isolation on app.upload_rounds
    using (client_id = current_setting('pp.client_id', true))
    with check (client_id = current_setting('pp.client_id', true));

alter table app.upload_events enable row level security;
create policy client_isolation on app.upload_events
    using (client_id = current_setting('pp.client_id', true))
    with check (client_id = current_setting('pp.client_id', true));

alter table app.header_row_choices enable row level security;
create policy client_isolation on app.header_row_choices
    using (client_id = current_setting('pp.client_id', true))
    with check (client_id = current_setting('pp.client_id', true));

alter table app.round_matches enable row level security;
create policy client_isolation on app.round_matches
    using (client_id = current_setting('pp.client_id', true))
    with check (client_id = current_setting('pp.client_id', true));

alter table app.mapping_versions enable row level security;
create policy client_isolation on app.mapping_versions
    using (client_id = current_setting('pp.client_id', true))
    with check (client_id = current_setting('pp.client_id', true));

alter table app.round_mappings enable row level security;
create policy client_isolation on app.round_mappings
    using (client_id = current_setting('pp.client_id', true))
    with check (client_id = current_setting('pp.client_id', true));

alter table app.model_calls enable row level security;
create policy client_isolation on app.model_calls
    using (client_id = current_setting('pp.client_id', true))
    with check (client_id = current_setting('pp.client_id', true));

alter table app.round_checks enable row level security;
create policy client_isolation on app.round_checks
    using (client_id = current_setting('pp.client_id', true))
    with check (client_id = current_setting('pp.client_id', true));

alter table app.corrections enable row level security;
create policy client_isolation on app.corrections
    using (client_id = current_setting('pp.client_id', true))
    with check (client_id = current_setting('pp.client_id', true));

alter table app.sign_offs enable row level security;
create policy client_isolation on app.sign_offs
    using (client_id = current_setting('pp.client_id', true))
    with check (client_id = current_setting('pp.client_id', true));
