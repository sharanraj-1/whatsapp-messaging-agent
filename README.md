# WhatsApp Personalised Messaging Agent

Send one master message, personalised per contact, through **your own logged-in WhatsApp Web in Chrome**,
with a preview, an explicit approval step, per-recipient verification and a full execution log.

In Claude Code just say **"Start WhatsApp messaging"**. The skill (`SKILL.md`) runs the rest.

## Install

Needs [Claude Code](https://claude.com/claude-code), [uv](https://docs.astral.sh/uv/) and Google Chrome with WhatsApp Web logged in.

1. Unzip so the folder sits at `~/.claude/skills/whatsapp-messaging-agent`
   (Windows: `%USERPROFILE%\.claude\skills\whatsapp-messaging-agent`).
2. In that folder run `uv sync` (installs Python deps into `.venv`), then `uv run pytest -q` to check.
3. Do the one-time Chrome setup below, then `uv run wa check` should print `Ready`.
4. Optional: edit `config/settings.json` (e.g. `"default_country_code": "91"` to treat 10-digit numbers as Indian).

## How it reaches your WhatsApp

It uses [Browser Harness](https://github.com/browser-use/browser-harness), the browser layer of
[browser-use/jev-ultrafast](https://github.com/browser-use/jev-ultrafast) (pinned to the same version, 0.1.13).
Browser Harness attaches to the Chrome you already have open over the Chrome DevTools Protocol.
Nothing reads or copies cookies, passwords or profiles, and no new profile is created.

One-time Chrome setup (only you can do this):

1. In Chrome open `chrome://inspect/#remote-debugging`.
2. Tick **Allow remote debugging for this browser instance**.
3. When the agent connects, Chrome asks **"Allow remote debugging?"**. Click **Allow**. Chrome asks again after each restart.

The agent reuses your open WhatsApp Web tab (it opens one if there is none). Browser Harness telemetry
and tab-title markers are switched off (`BH_TELEMETRY=0`, `BH_TAB_MARKER=0`).

jev-ultrafast's own model loop (TypeSafe + an LLM choosing elements) is *not* used for sending: recipient
accuracy has to be deterministic. Its execution rules are kept: never retry a browser mutation, log an action
before observing its result, and verify the outcome independently.

## Commands

```powershell
$wa = "$env:USERPROFILE\.claude\skills\whatsapp-messaging-agent"
uv run --project $wa wa prepare --contacts contacts.txt --message message.txt   # preview + approval code
uv run --project $wa wa check                                                   # Chrome + WhatsApp ready? (sends nothing)
uv run --project $wa wa send <run_id> --dry-run                                 # open/verify/fill each chat, then clear; sends nothing
uv run --project $wa wa send <run_id> --approve <code>                          # send the approved batch
uv run --project $wa wa cancel <run_id>                                         # stop before the next message
uv run --project $wa wa status <run_id>                                         # results table + summary
uv run --project $wa wa inspect                                                 # what the agent reads from WhatsApp (debug)
```

Contacts: `Name | +919876543210` lines, `Name — +91 98765 43210`, or CSV `name,phone[,company,...]`.
Placeholders: `[Name]`, `{{name}}`, `{name}`, `{first_name}`, plus any extra CSV column (`{company}`).

## What happens per contact

1. Fresh navigation to `web.whatsapp.com/send?phone=<number>&text=<message>` (WhatsApp's official click-to-chat link).
   A token set on the old page must be gone, so the agent never acts on the previous chat.
2. **Recipient check:** the chat header must show the number (unsaved contacts), or the saved name must match the
   name you supplied (older WhatsApp builds also expose the number in message IDs, which is checked when present).
   Any mismatch → *Skipped*, and the input box is cleared and confirmed empty.
3. Skip if this exact message is already in the chat (protects against duplicates after a crash or rerun).
4. **Text check:** the input box must contain exactly the personalised message (emoji and line breaks included).
5. Mark the record *Uncertain* first, then press Send. If WhatsApp ignores a mouse click, it tries Enter, then a direct
   button click, but only after confirming the previous attempt did nothing (exact text still in the box, no new bubble),
   so it can't double-send. Then it waits for a **new** outgoing bubble with that text and a server tick
   (sent / delivered / read). Only then is it *Sent*. No tick → *Uncertain*, batch stops, nothing is resent.
6. Random pause (45–90 s by default) before the next contact.

Tested live on WhatsApp Web (Nov 2026): 27/27 messages sent and confirmed. WhatsApp changes its page markup from
time to time. If `wa send --dry-run` starts failing, run `wa inspect` and adjust the `PROBE` selectors in `src/wa_agent/whatsapp.py`.

## Statuses and stops

| Status | Meaning |
|---|---|
| Pending | Not attempted yet |
| Sent | WhatsApp showed the new message with a sent/delivered/read tick |
| Failed | Not sent (number not on WhatsApp, text mismatch, send click didn't register) |
| Skipped | Not attempted: invalid/duplicate input, recipient not verified, already sent |
| Uncertain | Send was clicked but WhatsApp never confirmed. Check that chat yourself. Never auto-resent |

The whole batch **stops** (instead of continuing blindly) on: logout/QR screen, "open in another window",
phone/computer not connected, any WhatsApp warning or restriction dialog, chat not loading, lost browser
connection, an unconfirmed send, or `wa cancel`. Rerunning `wa send` continues with the still-pending contacts only.

## Files

```
config/settings.json      pacing, batch limit (50), timeouts, default_country_code (null = require +CC), name-mismatch policy
src/wa_agent/             contacts, validation, personalisation, whatsapp, browser, logger, cli
data/                     sample contacts.csv; data/inbox/ holds inputs written by the skill
logs/runs/<run>.json      full run: inputs, approval code, every record and event
logs/execution-log.json   every contact across all runs: name, phone, message, status, timestamp, error
tests/                    offline tests (uv run pytest), no browser needed
```
