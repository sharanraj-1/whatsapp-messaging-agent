"""Name and phone validation. Invalid input is flagged, never guessed."""

from __future__ import annotations

import re
from dataclasses import dataclass

import phonenumbers
from phonenumbers import NumberParseException, PhoneNumberFormat


@dataclass
class PhoneResult:
    ok: bool
    e164: str | None = None
    digits: str | None = None
    region: str | None = None
    error: str | None = None


_STRIP = re.compile(r"[\s\-(). ‎‏]")


def normalise_phone(raw: str | None, default_country_code: str | None = None) -> PhoneResult:
    s = _STRIP.sub("", (raw or "").strip())
    if not s:
        return PhoneResult(False, error="missing phone number")
    if s.startswith("00"):
        s = "+" + s[2:]
    if not s.startswith("+") and len(s) >= 11 and s[0] != "0" and s.isdigit():
        # e.g. 919876543210: long enough to already carry a country code. Accept only if it is a valid number that way.
        try:
            n = phonenumbers.parse("+" + s, None)
            if phonenumbers.is_valid_number(n):
                s = "+" + s
        except NumberParseException:
            pass
    if not s.startswith("+"):
        if not default_country_code:
            return PhoneResult(
                False,
                error=f"no country code in '{raw.strip()}' (write it as +<country code><number>, e.g. +91...)",
            )
        s = "+" + str(default_country_code).lstrip("+") + s.lstrip("0")
    if not re.fullmatch(r"\+\d{7,15}", s):
        return PhoneResult(False, error=f"'{raw.strip()}' is not a phone number (digits only, 7-15 long)")
    try:
        number = phonenumbers.parse(s, None)
    except NumberParseException as exc:
        return PhoneResult(False, error=f"'{raw.strip()}' could not be read: {exc}")
    region = phonenumbers.region_code_for_number(number) or phonenumbers.region_code_for_country_code(
        number.country_code
    )
    if not phonenumbers.is_valid_number(number):
        where = region if region and region != "ZZ" else f"+{number.country_code}"
        return PhoneResult(False, region=region, error=f"'{raw.strip()}' is not a valid {where} number (check the country code and length)")
    e164 = phonenumbers.format_number(number, PhoneNumberFormat.E164)
    return PhoneResult(True, e164=e164, digits=e164[1:], region=region)


def validate_name(raw: str | None) -> tuple[str | None, str | None]:
    """Return (clean_name, error)."""
    name = re.sub(r"\s+", " ", (raw or "").strip())
    if not name:
        return None, "missing name"
    if not re.search(r"[^\W\d_]", name):
        return None, f"name '{name}' has no letters"
    if re.search(r"[{}\[\]<>]", name):
        return None, f"name '{name}' contains placeholder characters"
    if len(name) > 60:
        return None, "name is longer than 60 characters"
    return name, None
