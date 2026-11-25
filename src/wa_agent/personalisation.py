"""Placeholder substitution. Only placeholders change; every other character is kept as written."""

from __future__ import annotations

import re
from dataclasses import dataclass

# {{name}}  {name}  [Name]  — spaces allowed inside, e.g. {{ first name }}
PLACEHOLDER = re.compile(
    r"\{\{\s*(?P<double>[A-Za-z_][\w ]{0,30}?)\s*\}\}"
    r"|\{\s*(?P<single>[A-Za-z_][\w ]{0,30}?)\s*\}"
    r"|\[\s*(?P<bracket>[A-Za-z_][\w ]{0,30}?)\s*\]"
)

ALIASES = {"firstname": "first_name", "fname": "first_name", "name": "name", "fullname": "name"}


def field_key(label: str) -> str:
    compact = re.sub(r"[\s_]+", "", label.strip().lower())
    return ALIASES.get(compact, compact)


@dataclass
class Placeholder:
    raw: str
    key: str
    kind: str  # double | single | bracket


def find_placeholders(template: str) -> list[Placeholder]:
    out = []
    for m in PLACEHOLDER.finditer(template):
        kind = m.lastgroup
        out.append(Placeholder(m.group(0), field_key(m.group(kind)), kind))
    return out


def check_template(template: str, available_keys: set[str]) -> tuple[list[str], list[str]]:
    """Return (errors, warnings) for the master message."""
    errors, warnings = [], []
    if not template.strip():
        errors.append("the message is empty")
        return errors, warnings
    found = find_placeholders(template)
    keys = available_keys | {"name", "first_name"}
    for p in found:
        if p.key in keys:
            continue
        if p.kind == "bracket":
            warnings.append(f"{p.raw} is not a known field, so it will be sent exactly as written")
        else:
            errors.append(f"{p.raw} is not a known field (available: {', '.join(sorted(keys))})")
    if not any(p.key in ("name", "first_name") for p in found):
        warnings.append("no name placeholder ([Name], {{name}} or {name}) — every contact gets the identical message")
    return errors, warnings


def render(template: str, fields: dict[str, str]) -> tuple[str | None, str | None]:
    """Return (message, error). Unknown [Bracket] text is left untouched."""
    missing: list[str] = []

    def sub(m: re.Match) -> str:
        kind = m.lastgroup
        key = field_key(m.group(kind))
        if key in fields:
            value = (fields[key] or "").strip()
            if not value:
                missing.append(m.group(0))
                return m.group(0)
            return value
        return m.group(0)  # unknown bracket text (template check already rejected unknown {..})

    message = PLACEHOLDER.sub(sub, template)
    if missing:
        return None, f"no value for {', '.join(dict.fromkeys(missing))}"
    return message, None


def contact_fields(name: str, extra: dict[str, str] | None = None) -> dict[str, str]:
    fields = {field_key(k): v for k, v in (extra or {}).items()}
    fields["name"] = name
    fields["first_name"] = name.split(" ")[0]
    return fields
