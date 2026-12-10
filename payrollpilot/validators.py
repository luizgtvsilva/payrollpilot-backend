# Values of the characters at odd positions (1st, 3rd, ...) of a Codice fiscale.
ODD = dict(zip(
    "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ",
    [1, 0, 5, 7, 9, 13, 15, 17, 19, 21,
     1, 0, 5, 7, 9, 13, 15, 17, 19, 21, 2, 4, 18, 20, 11, 3, 6, 8, 12, 14, 16, 10, 22, 25, 24, 23],
))


def codice_fiscale_check_char(first15: str) -> str:
    """The 16th character of an Italian Codice fiscale, computed from the first 15."""
    total = sum(
        ODD[c] if i % 2 == 0 else (int(c) if c.isdigit() else ord(c) - ord("A"))
        for i, c in enumerate(first15)
    )
    return chr(ord("A") + total % 26)


def iban_check_digits(country: str, bban: str) -> str:
    """The two IBAN check digits (ISO 7064, mod 97) for a country and its BBAN."""
    n = int("".join(str(int(c, 36)) for c in bban + country + "00"))
    return f"{98 - n % 97:02d}"
