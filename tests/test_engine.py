from wa_agent.contacts import approval_code, build_batch, parse_contacts
from wa_agent.personalisation import check_template, render, contact_fields
from wa_agent.validation import normalise_phone
from wa_agent.whatsapp import bubble_matches, delivery_state, names_match, norm

SETTINGS = {"default_country_code": None, "max_recipients_per_batch": 50}
MSG = "Hi [Name], hope you're doing well! I wanted to reach out regarding an opportunity. Let me know when you are available."


def test_pipe_format_and_spec_example():
    raw = parse_contacts("Hari | +919876543210\nRahul | +919876543211\nPriya | +919876543212\n")
    batch = build_batch(raw, MSG, SETTINGS)
    msgs = [(r["name"], r["phone"], r["message"]) for r in batch["records"]]
    assert msgs == [
        ("Hari", "+919876543210", MSG.replace("[Name]", "Hari")),
        ("Rahul", "+919876543211", MSG.replace("[Name]", "Rahul")),
        ("Priya", "+919876543212", MSG.replace("[Name]", "Priya")),
    ]
    assert all(r["status"] == "Pending" for r in batch["records"])


def test_dash_bullets_spaces_header_and_reversed():
    raw = parse_contacts("Name | Phone Number\n- Hari — +91 98765 43210\n* Rahul, +91-98765-43211\n+919876543212 | Priya\n# comment\n")
    assert [(c.name, c.phone) for c in raw] == [
        ("Hari", "+91 98765 43210"),
        ("Rahul", "+91-98765-43211"),
        ("Priya", "+919876543212"),
    ]


def test_csv_with_extra_column_placeholder():
    raw = parse_contacts("name,phone,company\nHari,+919876543210,Mesa\nRahul,+919876543211,\n")
    batch = build_batch(raw, "Hey {{name}} from {company}!", SETTINGS)
    a, b = batch["records"]
    assert a["message"] == "Hey Hari from Mesa!" and a["status"] == "Pending"
    assert b["status"] == "Skipped" and "{company}" in b["error"]


def test_invalid_missing_and_duplicate_are_flagged_not_guessed():
    raw = parse_contacts("Hari | +919876543210\n | +919876543211\nRahul | 9876543212\nPriya | +91123\nHari again | +91 98765 43210\nNoNumber\n")
    recs = build_batch(raw, MSG, SETTINGS)["records"]
    st = [(r["status"], r["error"]) for r in recs]
    assert st[0] == ("Pending", None)
    assert "missing name" in st[1][1]
    assert "no country code" in st[2][1]
    assert "not a valid" in st[3][1] or "not a phone number" in st[3][1]
    assert "duplicate number (same as line 1)" in st[4][1]
    assert "missing phone number" in st[5][1]


def test_default_country_code_only_when_configured():
    assert normalise_phone("98765 43210", "91").e164 == "+919876543210"
    assert not normalise_phone("98765 43210", None).ok
    assert normalise_phone("0091 98765 43210").e164 == "+919876543210"
    assert normalise_phone("+1 (415) 555-2671").e164 == "+14155552671"
    # country code written without '+': accepted only when long enough and valid that way
    assert normalise_phone("919876500001").e164 == "+919876500001"
    assert not normalise_phone("9876500004").ok  # 10 digits: ambiguous, flagged


def test_tab_separated_with_header():
    raw = parse_contacts("full_name\tphone_number\nAsha Rao\t919876500001\nBina -\t918765400002\nChetan Das\t 917654300003\n")
    assert [(c.name, c.phone) for c in raw] == [("Asha Rao", "919876500001"), ("Bina", "918765400002"), ("Chetan Das", "917654300003")]


def test_placeholders_all_syntaxes_and_formatting_preserved():
    t = "Hey [Name],\n\nPrice: ₹4,999 on 12/01 — {{ name }} / {name} / {first_name}\nLink: https://x.co/a?b=[1]\n*bold* stays 🙂"
    out, err = render(t, contact_fields("Hari Kumar"))
    assert err is None
    assert out == "Hey Hari Kumar,\n\nPrice: ₹4,999 on 12/01 — Hari Kumar / Hari Kumar / Hari\nLink: https://x.co/a?b=[1]\n*bold* stays 🙂"


def test_template_checks():
    errors, warnings = check_template("Hi {company}", set())
    assert errors and "{company}" in errors[0]
    errors, warnings = check_template("Hi there [Team]", set())
    assert not errors and any("[Team]" in w for w in warnings) and any("no name placeholder" in w for w in warnings)


def test_approval_code_changes_with_any_recipient_or_text():
    raw = parse_contacts("Hari | +919876543210\nRahul | +919876543211")
    a = build_batch(raw, MSG, SETTINGS)
    b = build_batch(raw, MSG + "!", SETTINGS)
    assert a["approval_code"] != b["approval_code"]
    recs = a["records"]
    recs[1]["phone"] = "+919876543299"
    assert approval_code(recs) != a["approval_code"]


def test_batch_limit():
    raw = parse_contacts("\n".join(f"P{i} | +9198765432{i:02d}" for i in range(5)))
    assert build_batch(raw, MSG, {**SETTINGS, "max_recipients_per_batch": 3})["template_errors"]


def test_bubble_and_status_helpers():
    assert bubble_matches({"text": "Hi Hari, *great* news"}, "Hi Hari, *great* news")
    assert bubble_matches({"text": "Hi Hari, great news"}, "Hi Hari, *great* news")
    assert not bubble_matches({"text": "Hi Rahul, great news"}, "Hi Hari, great news")
    assert delivery_state("msg-time  Pending") == "pending"
    assert delivery_state("msg-check  Sent") == "sent"
    assert delivery_state("msg-dblcheck  Delivered") == "delivered"
    assert delivery_state("msg-dblcheck  Read") == "read"
    assert names_match("Hari Kumar (Mesa)", "Hari") and not names_match("Mom", "Priya")
    assert norm("a b  \n") == "a b"
