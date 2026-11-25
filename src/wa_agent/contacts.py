"""Read contact lists and turn them into a checked batch of (name, number, message)."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from dataclasses import dataclass, field

from .personalisation import check_template, contact_fields, field_key, render
from .validation import normalise_phone, validate_name

PHONE_KEYS = {"phone", "phonenumber", "number", "mobile", "mobilenumber", "whatsapp", "whatsappnumber", "contact"}
SEP = r"[\s|,;:\t—–-]"
PHONE_CHUNK = r"\+?\d(?:[\d\s\-(). ]*\d)?"  # any number-like chunk; validation decides if it's real
NAME_THEN_PHONE = re.compile(rf"^(?P<name>.*?){SEP}+(?P<phone>{PHONE_CHUNK})\s*$")
PHONE_THEN_NAME = re.compile(rf"^(?P<phone>{PHONE_CHUNK}){SEP}+(?P<name>.+)$")
BULLET = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")


@dataclass
class RawContact:
    line: int
    name: str
    phone: str
    extra: dict[str, str] = field(default_factory=dict)


def parse_contacts(text: str) -> list[RawContact]:
    text = text.replace("\r\n", "\n").lstrip("﻿")
    lines = [l for l in text.split("\n")]
    first = next((l for l in lines if l.strip() and not l.strip().startswith("#")), "")
    header = [field_key(h) for h in next(csv.reader([first]))] if "," in first else []
    if "name" in header and PHONE_KEYS & set(header):
        return _parse_csv(text)
    return _parse_lines(lines)


def _parse_csv(text: str) -> list[RawContact]:
    reader = csv.DictReader(io.StringIO(text))
    out = []
    for i, row in enumerate(reader, start=2):
        if not any((v or "").strip() for v in row.values()):
            continue
        keyed = {field_key(k): (v or "").strip() for k, v in row.items() if k}
        phone_key = next((k for k in keyed if k in PHONE_KEYS), None)
        extra = {k: v for k, v in keyed.items() if k not in ("name", phone_key)}
        out.append(RawContact(i, keyed.get("name", ""), keyed.get(phone_key, "") if phone_key else "", extra))
    return out


def _parse_lines(lines: list[str]) -> list[RawContact]:
    out = []
    for i, line in enumerate(lines, start=1):
        s = BULLET.sub("", line).strip()
        if not s or s.startswith("#"):
            continue
        if not re.search(r"\d", s) and re.search(r"name", s, re.I) and re.search(r"phone|number|mobile", s, re.I):
            continue  # header row like "Name | Phone Number"
        m = NAME_THEN_PHONE.match(s) or PHONE_THEN_NAME.match(s)
        if m:
            name = re.sub(rf"^{SEP}+|{SEP}+$", "", m.group("name")).strip()
            out.append(RawContact(i, name, m.group("phone").strip()))
        else:
            out.append(RawContact(i, s.strip(" |,;\t"), ""))
    return out


def build_batch(raw: list[RawContact], template: str, settings: dict) -> dict:
    """Validate, de-duplicate and personalise. Returns the batch dict (no I/O)."""
    template = template.replace("\r\n", "\n")
    extra_keys = {k for c in raw for k in c.extra}
    t_errors, t_warnings = check_template(template, extra_keys)
    records, seen = [], {}
    for c in raw:
        rec = {
            "line": c.line,
            "name": c.name.strip(),
            "phone_input": c.phone,
            "phone": None,
            "message": None,
            "status": "Pending",
            "error": None,
            "timestamp": None,
            "duplicate_of_line": None,
            "delivery": None,
            "verified_by": None,
        }
        name, name_err = validate_name(c.name)
        phone = normalise_phone(c.phone, settings.get("default_country_code"))
        problems = [e for e in (name_err, phone.error) if e]
        if phone.ok:
            rec["phone"] = phone.e164
            if phone.e164 in seen:
                rec["duplicate_of_line"] = seen[phone.e164]
                problems.append(f"duplicate number (same as line {seen[phone.e164]})")
            else:
                seen[phone.e164] = c.line
        if name and not t_errors:
            message, render_err = render(template, contact_fields(name, c.extra))
            if render_err:
                problems.append(render_err)
            rec["message"] = message
        if name:
            rec["name"] = name
        if problems or t_errors:
            rec["status"] = "Skipped"
            rec["error"] = "; ".join(problems) if problems else "message template has errors"
        rec["eligible"] = rec["status"] == "Pending"
        records.append(rec)

    pending = [r for r in records if r["status"] == "Pending"]
    limit = int(settings.get("max_recipients_per_batch") or 0)
    errors = list(t_errors)
    if limit and len(pending) > limit:
        errors.append(f"{len(pending)} valid recipients exceeds max_recipients_per_batch={limit}; split the list")
    if not pending and not errors:
        errors.append("no valid recipients to send to")
    return {
        "template": template,
        "template_errors": errors,
        "template_warnings": t_warnings,
        "records": records,
        "approval_code": approval_code(records),
    }


def approval_code(records: list[dict]) -> str:
    """Fingerprint of exactly who gets exactly what. Changing any recipient or message changes it."""
    payload = [[r["name"], r["phone"], r["message"]] for r in records if r.get("eligible")]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()[:8]
