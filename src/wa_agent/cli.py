"""Command line: wa prepare | send | status | cancel | check | inspect."""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
from pathlib import Path

import phonenumbers

from . import ROOT
from . import logger as log
from .contacts import approval_code, build_batch, parse_contacts

for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8")
    except Exception:
        pass


def load_settings() -> dict:
    return json.loads((ROOT / "config" / "settings.json").read_text(encoding="utf-8-sig"))


def pretty(e164: str | None) -> str:
    if not e164:
        return "-"
    try:
        return phonenumbers.format_number(phonenumbers.parse(e164, None), phonenumbers.PhoneNumberFormat.INTERNATIONAL)
    except Exception:
        return e164


def read_input(path: str | None, text: str | None) -> str:
    if text is not None:
        return text
    if path == "-":
        return sys.stdin.read()
    return Path(path).read_text(encoding="utf-8-sig")


# ---------------------------------------------------------------- prepare
def cmd_prepare(a) -> int:
    settings = load_settings()
    contacts_text = read_input(a.contacts, a.contacts_text)
    template = read_input(a.message, a.message_text)
    batch = build_batch(parse_contacts(contacts_text), template, settings)
    run = {"run_id": log.new_run_id(), "created": log.now(), "state": "previewed", **batch, "events": []}
    log.save_run(run)
    preview = render_preview(run)
    (log.RUN_DIR / f"{run['run_id']}.preview.md").write_text(preview, encoding="utf-8")
    print(preview)
    return 1 if run["template_errors"] else 0


def render_preview(run: dict) -> str:
    recs = run["records"]
    send = [r for r in recs if r.get("eligible")]
    flagged = [r for r in recs if not r.get("eligible")]
    out = [f"## WhatsApp batch preview — run `{run['run_id']}`", ""]
    if run["template_errors"]:
        out += ["**Blocked — fix these first:**"] + [f"- {e}" for e in run["template_errors"]] + [""]
    for w in run["template_warnings"]:
        out.append(f"> Note: {w}")
    if run["template_warnings"]:
        out.append("")
    out += [f"**Recipients:** {len(send)}  ·  **Messages to send:** {len(send)}  ·  **Flagged (won't be sent):** {len(flagged)}", ""]
    for n, r in enumerate(send, 1):
        out.append(f"**{n}. {r['name']}** — {pretty(r['phone'])}")
        out.append("```")
        out.append(r["message"])
        out.append("```")
    if flagged:
        out += ["", "**Flagged — not included:**"]
        for r in flagged:
            out.append(f"- line {r['line']}: {r['name'] or '(no name)'} / {r['phone_input'] or '(no number)'} — {r['error']}")
    if send and not run["template_errors"]:
        out += ["", f"Approval code: `{run['approval_code']}`"]
    return "\n".join(out)


# ---------------------------------------------------------------- send
def cmd_send(a) -> int:
    from .browser import BrowserError
    from .whatsapp import Halt, WhatsApp, bubble_matches, norm  # noqa: F401

    run = log.load_run(a.run)
    rid = run["run_id"]
    if run["template_errors"]:
        print("This batch has blocking errors; prepare a corrected one.")
        return 2
    if approval_code(run["records"]) != run["approval_code"]:
        print("The run file was changed after the preview. Prepare and approve a new batch.")
        return 2
    if not a.dry_run and a.approve != run["approval_code"]:
        print(f"Approval code doesn't match this batch (expected the code shown in the preview of run {rid}). Nothing sent.")
        return 2
    settings = load_settings()
    stop_file = log.stop_path(rid)
    stop_file.unlink(missing_ok=True)

    todo = [i for i, r in enumerate(run["records"]) if r.get("eligible") and r["status"] == "Pending"]
    if a.limit:
        todo = todo[: a.limit]
    if not todo:
        print("Nothing pending in this run.")
        print_summary(run)
        return 0

    mode = "DRY RUN (nothing will be sent)" if a.dry_run else "SENDING"
    print(f"{mode} — run {rid}: {len(todo)} contact(s). Cancel any time: wa cancel {rid}", flush=True)
    if not a.dry_run:
        run["state"] = "sending"
        run["approved_at"] = run.get("approved_at") or log.now()
        log.event(run, None, "batch_approved", f"approval code {a.approve}")
        log.save_run(run)

    wa = WhatsApp(settings)
    try:
        print(f"Connecting to Chrome… {wa.connect()}", flush=True)
        wa.wait_ready(settings.get("chat_load_timeout_seconds", 60))
        print("WhatsApp Web is logged in and connected.", flush=True)
    except BrowserError as exc:
        print(f"STOPPED before any message: {exc}")
        return 3
    except Halt as exc:
        print(f"STOPPED before any message: {exc}")
        return 3

    halted = None
    try:
        for n, i in enumerate(todo, 1):
            if stop_file.exists():
                halted = "cancelled by you"
                break
            rec = run["records"][i]
            tag = f"[{n}/{len(todo)}] {rec['name']} {pretty(rec['phone'])}"
            print(f"{tag} …", flush=True)
            result = process_contact(wa, run, i, settings, a, stop_file)
            print(f"{tag} → {result['label']}", flush=True)
            if result.get("halt"):
                halted = result["halt"]
                break
            if n < len(todo):
                d = settings.get("delay_between_messages_seconds", {"min": 12, "max": 25})
                pause = random.uniform(d["min"], d["max"]) if result.get("sent") else 2
                end = time.time() + pause
                while time.time() < end:
                    if stop_file.exists():
                        break
                    time.sleep(0.5)
    except KeyboardInterrupt:
        halted = "cancelled by you (Ctrl+C)"
    except BrowserError as exc:
        halted = f"browser connection lost: {exc}"

    if a.dry_run:
        run["state"] = "previewed"
    else:
        run["state"] = "stopped" if halted else "finished"
    if halted:
        log.event(run, None, "batch_halted", halted)
        print(f"\nSTOPPED: {halted}")
    log.save_run(run)
    print_summary(run, dry_run=a.dry_run)
    return 4 if halted else 0


def process_contact(wa, run: dict, i: int, settings: dict, a, stop_file: Path) -> dict:
    from .whatsapp import Halt, norm

    rec = run["records"][i]
    digits, message = rec["phone"][1:], rec["message"]

    def finish(status, label, error=None, **extra):
        if a.dry_run:
            rec["dry_run"] = {"ok": status == "ok", "detail": error or label, "ts": log.now()}
            log.save_run(run)
        else:
            log.update_record(run, i, status=status, error=error, **{k: v for k, v in extra.items() if k not in ("halt", "sent")})
        return {"label": label, **{k: v for k, v in extra.items() if k in ("halt", "sent")}}

    if not a.dry_run and not a.allow_resend:
        prev = log.previously_sent(rec["phone"], message, run["run_id"])
        if prev:
            return finish("Skipped", "Skipped (already sent in an earlier run)", f"identical message already sent on {prev['timestamp']} (run {prev['run_id']})")

    try:
        log.event(run, i, "open_chat", f"+{digits}")
        opened = wa.open_chat(digits, message, settings.get("chat_load_timeout_seconds", 60))
        p = opened["probe"]
        if opened["result"] == "invalid_number":
            wa.dismiss_dialog(p)
            return finish("Failed", "Failed (number not on WhatsApp)", f"WhatsApp: {opened['detail']}")
        if opened["result"] == "timeout":
            log.event(run, i, "chat_timeout", None)
            if not a.dry_run:
                rec["error"] = "chat did not open in time (not sent); batch stopped"
                log.save_run(run)
            return {"label": "Not sent — chat didn't open in time", "halt": "chat didn't load; WhatsApp or the network may be slow or offline"}

        ok, verified_by, problem = wa.verify_recipient(p, rec["name"], digits)
        if not ok:
            wa.clear_input()
            return finish("Skipped", f"Skipped (recipient not verified: {problem})", f"recipient not verified: {problem}")
        log.event(run, i, "recipient_verified", verified_by)

        if settings.get("skip_if_already_in_chat", True) and not a.allow_resend and wa.already_in_chat(p, message):
            wa.clear_input()
            return finish("Skipped", "Skipped (this exact message is already in the chat)", "identical message already in this chat", verified_by=verified_by)

        ok, problem = wa.ensure_text(p, message)
        if not ok:
            wa.clear_input()
            return finish("Failed", f"Failed ({problem})", problem, verified_by=verified_by)
        log.event(run, i, "text_verified", None)

        if a.dry_run:
            try:
                wa.locate_send()
            except Halt:
                wa.clear_input()
                return finish("fail", "Dry run FAILED — send button not found")
            if not wa.clear_input():
                left = norm(wa.probe().get("compose"))
                return {"label": f"Dry run FAILED — input box not cleared ({left[:40]!r})", "halt": "could not clear the input box; stopping so no drafts pile up"}
            return finish("ok", f"Dry run OK — {verified_by}; text verified; send button found; input cleared")

        if stop_file.exists():
            wa.clear_input()
            return {"label": "Not sent (cancelled)", "halt": "cancelled by you"}

        # Record the attempt BEFORE observing the result: a crash here leaves "Uncertain", never a silent resend.
        before = wa.locate_send()  # raises Halt (nothing sent) if the button isn't there
        log.event(run, i, "send_clicked", None)
        log.update_record(run, i, status="Uncertain", error="send clicked; waiting for WhatsApp to confirm", verified_by=verified_by)
        method = wa.click_send(message, before)
        log.event(run, i, "send_method", method or "none took effect")
        if method is None:
            log.update_record(run, i, status="Failed", error="send didn't register with any method (message still in the input box, nothing sent)", verified_by=verified_by)
            return {"label": "Failed — send didn't register (nothing sent)", "halt": "WhatsApp didn't accept the send; nothing was sent. Check the WhatsApp tab."}
        outcome = wa.confirm_sent(message, before, settings.get("send_confirm_timeout_seconds", 45))
        if outcome["status"] == "Sent":
            log.event(run, i, "confirmed", outcome["delivery"])
            return finish("Sent", f"Sent ✓ ({outcome['delivery']})", None, delivery=outcome["delivery"], verified_by=verified_by, sent=True)
        log.event(run, i, "confirm_failed", outcome["error"])
        halt = outcome["error"] if outcome.get("halt") else None
        return finish(outcome["status"], f"{outcome['status']} — {outcome['error']}", outcome["error"], verified_by=verified_by, **({"halt": halt} if halt else {}))
    except Halt as exc:
        log.event(run, i, "halt", str(exc))
        if not a.dry_run and rec["status"] == "Pending":
            rec["error"] = f"not sent: {exc}"
            log.save_run(run)
        return {"label": f"Not sent — {exc}", "halt": str(exc)}


def print_summary(run: dict, dry_run: bool = False) -> None:
    if dry_run:
        recs = [r for r in run["records"] if r.get("dry_run")]
        ok = sum(1 for r in recs if r["dry_run"]["ok"])
        print(f"\nDry run: {ok}/{len(recs)} contacts verified end to end (chat opened, recipient verified, text verified). Nothing was sent.")
        for r in recs:
            if not r["dry_run"]["ok"]:
                print(f"  - {r['name']} {pretty(r['phone'])}: {r['dry_run']['detail']}")
        return
    s = log.summary(run)
    print(
        f"\nRun {run['run_id']}: {s['total_supplied']} supplied · {s['sent']} sent · {s['failed']} failed · "
        f"{s['skipped']} skipped · {s['uncertain']} uncertain · {s['pending']} pending · {s['duplicates_detected']} duplicate numbers"
    )
    if s["needs_manual_attention"]:
        print("Needs your attention:")
        for r in s["needs_manual_attention"]:
            print(f"  - line {r['line']} {r['name']} {r['phone']}: {r['status']} — {r['reason']}")
    print(f"Log: {log.run_path(run['run_id'])}")


# ---------------------------------------------------------------- status / cancel / check / inspect
def cmd_status(a) -> int:
    run = log.load_run(a.run)
    print(f"Run {run['run_id']} — state: {run.get('state')}")
    for r in run["records"]:
        extra = f" — {r['error']}" if r.get("error") else ""
        dr = f" [dry run: {'ok' if r['dry_run']['ok'] else r['dry_run']['detail']}]" if r.get("dry_run") else ""
        print(f"  line {r['line']:>3}  {r['status']:<9} {r['name']:<20} {pretty(r['phone']) if r['phone'] else r['phone_input']}{extra}{dr}")
    print_summary(run)
    return 0


def cmd_cancel(a) -> int:
    run = log.load_run(a.run)
    log.stop_path(run["run_id"]).write_text(log.now(), encoding="utf-8")
    print(f"Cancel requested for run {run['run_id']}. It stops before the next message.")
    return 0


def cmd_check(a) -> int:
    from .browser import BrowserError
    from .whatsapp import Halt, WhatsApp

    wa = WhatsApp(load_settings())
    try:
        print(f"Chrome: connected — {wa.connect()}")
        p = wa.probe()
        print(f"WhatsApp tab: {p.get('url')}")
        if p.get("qr"):
            print("WhatsApp: LOGGED OUT (QR / link screen)")
            return 3
        wa.wait_ready(30)
        print("WhatsApp: logged in and connected. Ready.")
        return 0
    except (BrowserError, Halt) as exc:
        print(f"Not ready: {exc}")
        return 3


def cmd_inspect(a) -> int:
    from .whatsapp import WhatsApp

    wa = WhatsApp(load_settings())
    wa.connect()
    print(json.dumps(wa.probe(), ensure_ascii=False, indent=2))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="wa", description="Personalised WhatsApp Web messaging with preview, approval and verification.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("prepare", help="validate contacts, personalise, write a preview + approval code")
    p.add_argument("--contacts", help="file with 'Name | +number' lines or a CSV with name,phone columns ('-' = stdin)")
    p.add_argument("--contacts-text")
    p.add_argument("--message", help="file with the master message")
    p.add_argument("--message-text")
    p.set_defaults(fn=cmd_prepare)

    s = sub.add_parser("send", help="execute an approved batch")
    s.add_argument("run", nargs="?", default="latest")
    s.add_argument("--approve", help="approval code from the preview (required unless --dry-run)")
    s.add_argument("--dry-run", action="store_true", help="open, verify and fill each chat, then clear it; send nothing")
    s.add_argument("--limit", type=int, help="only process the first N pending contacts")
    s.add_argument("--allow-resend", action="store_true", help="send even if the identical message was already sent")
    s.set_defaults(fn=cmd_send)

    for name, fn, help_ in (("status", cmd_status, "show a run's results"), ("cancel", cmd_cancel, "stop a running batch before the next message")):
        c = sub.add_parser(name, help=help_)
        c.add_argument("run", nargs="?", default="latest")
        c.set_defaults(fn=fn)
    sub.add_parser("check", help="check Chrome connection and WhatsApp login (sends nothing)").set_defaults(fn=cmd_check)
    sub.add_parser("inspect", help="dump what the agent reads from WhatsApp Web (debugging)").set_defaults(fn=cmd_inspect)

    a = ap.parse_args(argv)
    if a.cmd == "prepare" and (a.contacts is None) == (a.contacts_text is None):
        ap.error("give exactly one of --contacts / --contacts-text")
    if a.cmd == "prepare" and (a.message is None) == (a.message_text is None):
        ap.error("give exactly one of --message / --message-text")
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
