# Postgres init script: runs once, as the superuser, when the data directory is empty.
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" <<SQL
create role pp_owner login password '$PP_OWNER_PASSWORD';
create role pp_app login password '$PP_APP_PASSWORD' nosuperuser nobypassrls;
create database payrollpilot owner pp_owner;
create database payrollpilot_test owner pp_owner;
SQL
