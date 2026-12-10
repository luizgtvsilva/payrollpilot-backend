# The change-set fields: the targets a column can map to. Kinds and types arrive with the checks (plan 4).
FIELDS = (
    "employee_id", "first_name", "last_name", "national_id", "start_date", "base_salary", "weekly_hours",
    "bank_account", "bank_code", "bank_account_type", "collective_agreement", "level",
    "bonus", "overtime", "expenses", "effective_date",
)
IGNORE = "ignore"  # a column the change-set does not use; the only target that may repeat
TARGETS = FIELDS + (IGNORE,)
REQUIRED = ("employee_id",)  # without it the snapshot has no key; country rule rows add more in plan 4
