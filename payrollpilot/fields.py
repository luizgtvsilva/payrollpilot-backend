# The change-set fields: the targets a column can map to.
FIELDS = (
    "employee_id", "first_name", "last_name", "national_id", "start_date", "base_salary", "weekly_hours",
    "bank_account", "bank_code", "bank_account_type", "collective_agreement", "level",
    "bonus", "overtime", "expenses", "effective_date",
)
IGNORE = "ignore"  # a column the change-set does not use; the only target that may repeat
TARGETS = FIELDS + (IGNORE,)
REQUIRED = ("employee_id",)  # without it the snapshot has no key; country rule rows add more in plan 4

# The column kinds (masking.cell_kind) each target accepts. They validate model answers (catalogue row 6);
# `FIELD_TYPES` drives the value checks (plan 4).
KINDS = ("empty", "number", "date", "text")
TEXT = frozenset({"text"})
TEXT_OR_NUMBER = frozenset({"text", "number"})
DATE = frozenset({"date"})
NUMBER = frozenset({"number"})
ACCEPTS = {
    "employee_id": TEXT_OR_NUMBER, "first_name": TEXT, "last_name": TEXT, "national_id": TEXT_OR_NUMBER,
    "start_date": DATE, "base_salary": NUMBER, "weekly_hours": NUMBER, "bank_account": TEXT_OR_NUMBER,
    "bank_code": TEXT_OR_NUMBER, "bank_account_type": TEXT, "collective_agreement": TEXT, "level": TEXT_OR_NUMBER,
    "bonus": NUMBER, "overtime": NUMBER, "expenses": NUMBER, "effective_date": DATE,
    IGNORE: frozenset(KINDS),
}

FIELD_TYPES = {
    "employee_id": "id", "national_id": "id", "bank_account": "id", "bank_code": "id",
    "first_name": "text", "last_name": "text", "bank_account_type": "text", "collective_agreement": "text",
    "level": "text", "start_date": "date", "effective_date": "date",
    "base_salary": "money", "bonus": "money", "overtime": "money", "expenses": "money", "weekly_hours": "hours",
}
NUMERIC_FIELDS = tuple(f for f in FIELDS if FIELD_TYPES.get(f) in ("money", "hours"))  # the history fields
THIS_CYCLE = frozenset({"bonus", "overtime", "expenses"})
STANDING = frozenset(FIELDS) - THIS_CYCLE - {"employee_id", "effective_date"}
STANDING_NUMERIC = frozenset({"base_salary", "weekly_hours"})

# What the model reads about each target.
DESCRIPTIONS = {
    "employee_id": "The client's identifier for the employee; one per row.",
    "first_name": "Given name or names of the employee.",
    "last_name": "Family name or names of the employee.",
    "national_id": "National identity or tax number, for example the cédula (Colombia) or the codice fiscale (Italy).",
    "start_date": "Date the employee joined the company.",
    "base_salary": "Contractual gross base pay per month.",
    "weekly_hours": "Contractual working hours per week.",
    "bank_account": "Bank account number or IBAN for the salary payment.",
    "bank_code": "Code of the employee's bank.",
    "bank_account_type": "Type of bank account, for example savings or current.",
    "collective_agreement": "Collective labour agreement that applies, for example a CCNL in Italy.",
    "level": "Grade or level inside the collective agreement.",
    "bonus": "Bonus amount paid this cycle.",
    "overtime": "Overtime amount paid this cycle.",
    "expenses": "Expense refund paid this cycle.",
    "effective_date": "Date from which a change in this row applies.",
    IGNORE: "Not needed for payroll changes, for example notes or totals. Several columns may use it.",
}


def fits(target: str, kind: str) -> bool:
    """Whether a column of this kind can map to the target. An empty column cannot be checked, so it fits."""
    return kind == "empty" or kind in ACCEPTS[target]
