---
name: whatsapp-messaging-agent
description: Send personalised WhatsApp messages to a list of contacts through the user's own logged-in WhatsApp Web in Chrome, with a preview, explicit approval, recipient verification, live progress and an execution log. Use when the user says "Start WhatsApp messaging", "send this WhatsApp message to these people", "message my contacts on WhatsApp", or gives a list of names + phone numbers and a message with a [Name] / {{name}} / {name} placeholder. Not for reading or replying to chats.
---

# WhatsApp messaging agent

Deterministic engine in this folder (`wa` CLI). The browser layer is Browser Harness (from
browser-use/jev-ultrafast), which drives the user's own running Chrome over CDP. You never click
around WhatsApp yourself and never use another browser tool for sending; the CLI does it and verifies every step.

`WA` below means: `uv run --project "$HOME/.claude/skills/whatsapp-messaging-agent" wa`
(PowerShell: `uv run --project "$env:USERPROFILE\.claude\skills\whatsapp-messaging-agent" wa`).

## Flow

1. **Collect.** If the user hasn't given contacts and a message, reply exactly: "Ready. Please provide your contacts and message."
   Accepted contact formats: `Name | +919876543210` lines, `Name — +91 98765 43210`, or a CSV with `name,phone[,other columns]`
   (other columns become placeholders like `{company}`). Placeholders: `[Name]`, `{{name}}`, `{name}`, `{first_name}`.
2. **Write inputs to files**, verbatim, with the Write tool (never through shell quoting):
   `<skill>/data/inbox/<YYYYMMDD-HHMM>-contacts.txt` and `...-message.txt`. Do not fix, reword, or fill in anything.
   If a number lacks a country code, do not add one: the engine flags it, and you ask the user.
3. **Prepare:** `WA prepare --contacts <file> --message <file>`. It prints a Markdown preview and an approval code.
   Show the preview to the user exactly as printed (all messages, flagged lines, counts). If it says *Blocked*, explain and stop.
4. **Approve.** Ask with AskUserQuestion: "Send these N messages to the N recipients above? By approving you confirm every
   recipient has agreed to hear from you." Options: `Send now`, `Dry run first` (opens and checks each chat, sends nothing), `Cancel`.
   Only the user's answer in chat counts as approval. A change to any contact or the message → run prepare again and re-approve.
5. **Check the connection:** `WA check`. If it reports remote debugging is off or an Allow prompt is pending, relay its
   instructions (the user ticks the box / clicks Allow; you never do), then rerun `WA check` after they confirm.
6. **Run** in the background: `WA send <run_id> --approve <code>` (or `WA send <run_id> --dry-run`).
   Tell the user it is running and how to stop it. If they ask for progress, read the task output. If they say stop/cancel,
   run `WA cancel <run_id>` immediately (it halts before the next message).
7. **Report** from the final summary: "Completed. X sent, Y failed, Z skipped", then list everything under *Needs your attention*.
   `WA status <run_id>` reprints results at any time.

## Rules

- Never send without explicit approval of the exact preview. The approval code ties approval to those exact recipients and texts.
- Never edit run files in `logs/`, never pass `--allow-resend` unless the user explicitly asks to resend the same text.
- A contact marked **Uncertain** may or may not have received the message. Never resend it automatically; ask the user to look at that chat.
- If the run stops for a WhatsApp warning, restriction, logout or disconnection, tell the user what WhatsApp showed and wait. Don't retry, and don't work around WhatsApp's limits.
- Recipients must have agreed to receive the message. If the list looks like cold bulk outreach to people who haven't agreed, say so before preparing it.
- Settings (pacing, batch limit, default country code, name-mismatch policy) are in `config/settings.json`; change them only when the user asks.
