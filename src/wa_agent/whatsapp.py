"""WhatsApp Web driver: open a chat by number, verify, fill, send, confirm.

Every decision is made from one atomic DOM read (PROBE). Positions are read from the
live DOM right before each click, never hardcoded.
"""

from __future__ import annotations

import re
import secrets
import time
from urllib.parse import quote

from . import browser as b

PROBE = r"""
(() => {
  const q = s => document.querySelector(s);
  const vis = e => !!e && e.getClientRects().length > 0;
  const center = e => {
    if (!e) return null;
    const r = e.getBoundingClientRect();
    return r.width && r.height ? {x: r.x + r.width / 2, y: r.y + r.height / 2} : null;
  };
  // Text as typed: emoji <img alt>, <br> and paragraph breaks become characters again.
  const rich = el => {
    if (!el) return null;
    let out = '';
    const walk = n => {
      if (n.nodeType === 3) { out += n.data; return; }
      if (n.nodeType !== 1) return;
      const tag = n.tagName;
      if (tag === 'IMG') { out += n.getAttribute('alt') || ''; return; }
      if (tag === 'BR') { out += '\n'; return; }
      if ((tag === 'P' || tag === 'DIV') && out && !out.endsWith('\n')) out += '\n';
      for (const c of n.childNodes) walk(c);
    };
    for (const c of el.childNodes) walk(c);
    return out;
  };
  const body = (document.body && document.body.innerText) || '';
  const main = q('#main');
  const loggedIn = !!(q('#pane-side') || q('#side'));
  const header = main && main.querySelector('header');
  let headerText = null;
  if (header) {
    const c = [...header.querySelectorAll('span[dir="auto"], span[title], div[title]')]
      .filter(vis).map(e => (e.getAttribute('title') || e.innerText || '').trim()).filter(Boolean);
    headerText = c[0] || null;
  }
  const footer = main && main.querySelector('footer');
  const compose = footer && (footer.querySelector('div[contenteditable="true"][role="textbox"]')
    || footer.querySelector('div[contenteditable="true"]'));
  const sendIcon = footer && (footer.querySelector('button[aria-label="Send"]')
    || footer.querySelector('[data-icon="send"]') || footer.querySelector('[data-icon="wds-ic-send-filled"]'));
  const sendBtn = sendIcon && (sendIcon.closest('button,[role="button"]') || sendIcon);
  const dialogs = [...document.querySelectorAll('[role="dialog"], [data-animate-modal-popup="true"]')]
    .filter(vis).map(d => ({text: (d.innerText || '').trim().slice(0, 500),
      buttons: [...d.querySelectorAll('button')].filter(vis).map(x => ({label: (x.innerText || x.getAttribute('aria-label') || '').trim(), at: center(x)}))}));
  const jid = id => ((id || '').match(/^(?:true|false)_([^_]+)_/) || [])[1] || null;
  // Outgoing bubbles: older builds mark them .message-out; current builds label them "You:" (tail-out on the first of a group).
  const isOut = r => !!(r.querySelector('.message-out') || r.querySelector('[data-icon="tail-out"]')
    || [...r.querySelectorAll('[aria-label]')].some(e => /^\s*you:?\s*$/i.test(e.getAttribute('aria-label'))));
  const rows = main ? [...main.querySelectorAll('[role="row"]')] : [];
  const outgoing = rows.filter(isOut).slice(-25).map(m => {
    const holder = m.querySelector('[data-id]') || m.closest('[data-id]');
    const textEl = m.querySelector('span.selectable-text') || m.querySelector('.copyable-text');
    const marks = [...m.querySelectorAll('[data-icon], [aria-label]')].map(i =>
      `${i.getAttribute('data-icon') || ''} ${(i.getAttribute('aria-label') || '').trim()}`.trim())
      .filter(s => /time|pending|check|sent|delivered|read|error|fail/i.test(s) && !/^you:?$/i.test(s));
    return {id: holder ? holder.getAttribute('data-id') : null, text: rich(textEl), status: marks.join(' | '),
      readMore: /Read more/i.test(m.innerText || '')};
  });
  const jids = main ? [...new Set([...main.querySelectorAll('[data-id]')].map(e => jid(e.getAttribute('data-id'))).filter(Boolean))] : [];
  return {
    nav: window.__waAgentNav || null,
    url: location.href,
    loggedIn,
    qr: !loggedIn && (!!q('canvas[aria-label*="scan" i]') || /Steps to log in|Log in to WhatsApp|Log into WhatsApp|Scan the QR code|Link with phone number/i.test(body)),
    offline: loggedIn ? ((body.match(/Phone not connected|Computer not connected|Trying to reach phone|Reconnecting|You're offline/i) || [null])[0]) : null,
    otherWindow: /open in another window/i.test(body),
    chatOpen: !!main,
    header: headerText,
    headerAt: center(header),
    compose: compose ? rich(compose) : null,
    composeAt: center(compose),
    sendAt: center(sendBtn),
    dialogs, outgoing, jids,
  };
})()
"""

RESTRICTION = re.compile(
    r"banned|restricted|temporarily|unusual activity|too many|suspicious|spam|verify your|can.t send|cannot send|limit|blocked",
    re.I,
)
INVALID_NUMBER = re.compile(r"invalid|isn.t on WhatsApp|not on WhatsApp|not a WhatsApp", re.I)
TRANSIENT_DIALOG = re.compile(r"^\s*(starting chat|loading|opening)", re.I)


def norm(s: str | None) -> str:
    s = (s or "").replace("\r\n", "\n").replace(" ", " ").replace("‎", "").replace("‏", "")
    return "\n".join(line.rstrip() for line in s.split("\n")).strip()


def loose(s: str | None) -> str:
    """Comparison form for sent bubbles: WhatsApp renders *bold*/_italic_ without the markers."""
    return re.sub(r"\s+", " ", re.sub(r"[*_~`]", "", norm(s))).strip()


def bubble_matches(bubble: dict, message: str) -> bool:
    got, want = loose(bubble.get("text")), loose(message)
    if not got:
        return False
    if got == want:
        return True
    return bool(bubble.get("readMore")) and len(got) >= 80 and want.startswith(got.rstrip(". …"))


def delivery_state(status: str) -> str:
    s = (status or "").lower()
    if re.search(r"error|fail|not sent", s):
        return "failed"
    if re.search(r"time|pending|clock", s):
        return "pending"
    if re.search(r"read", s):
        return "read"
    if re.search(r"dblcheck|double|delivered", s):
        return "delivered"
    if re.search(r"check|sent", s):
        return "sent"
    return "unknown"


def names_match(header: str, name: str) -> bool:
    words = lambda s: {w for w in re.findall(r"[^\W\d_]+", s.lower()) if len(w) > 1}  # noqa: E731
    a, b_ = words(header), words(name)
    return bool(a & b_) or any(x.startswith(y) or y.startswith(x) for x in a for y in b_)


class Halt(Exception):
    """Stop the whole batch: the problem is not specific to one contact."""

    def __init__(self, reason: str, after_send: bool = False):
        super().__init__(reason)
        self.after_send = after_send


class WhatsApp:
    def __init__(self, settings: dict):
        self.settings = settings
        self.base = settings.get("whatsapp_url", "https://web.whatsapp.com").rstrip("/")

    # ---------- session ----------
    def connect(self) -> str:
        b.connect()
        tabs = b.tabs_matching(self.base)
        if tabs:
            # Several WhatsApp tabs: prefer one that is visible in a normal (not minimised) window.
            def score(t):
                b.attach(t["targetId"], activate=False)
                s = b.js("({v: document.visibilityState === 'visible', w: outerWidth, x: screenX})") or {}
                return (2 if s.get("v") else 0) + (1 if s.get("w", 0) > 400 and s.get("x", 0) > -10000 else 0)

            tab = max(tabs, key=score)["targetId"] if len(tabs) > 1 else tabs[0]["targetId"]
        else:
            tab = b.open_tab(self.base)
        b.attach(tab, activate=bool(self.settings.get("activate_whatsapp_tab", True)))
        self.tab = tab
        return f"{len(tabs)} WhatsApp tab(s) found" if tabs else "opened a new WhatsApp Web tab"

    def probe(self) -> dict:
        return b.js(PROBE) or {}

    def health(self, p: dict) -> None:
        if p.get("qr"):
            raise Halt("WhatsApp Web is logged out (QR / link screen showing). Link it again on your phone, then rerun send; already-sent contacts are skipped.")
        if p.get("otherWindow"):
            raise Halt("WhatsApp says it is open in another window. Close the other WhatsApp Web window/tab, then rerun send.")
        for d in p.get("dialogs", []):
            if RESTRICTION.search(d["text"]) and not INVALID_NUMBER.search(d["text"]):
                raise Halt(f"WhatsApp showed a warning, pausing: \"{d['text'][:200]}\"")

    def wait_ready(self, timeout: float = 60) -> dict:
        deadline = time.time() + timeout
        p = {}
        while time.time() < deadline:
            p = self.probe()
            self.health(p)
            if p.get("loggedIn") and not p.get("offline"):
                return p
            time.sleep(1)
        if p.get("offline"):
            raise Halt(f"WhatsApp Web is not connected ('{p['offline']}'). Check the phone/internet, then rerun send.")
        raise Halt("WhatsApp Web did not finish loading. Open the WhatsApp tab and check it, then rerun send.")

    # ---------- per contact ----------
    def open_chat(self, digits: str, message: str, timeout: float) -> dict:
        """Fresh navigation to the click-to-chat URL for exactly this number, prefilled with the message."""
        token = secrets.token_hex(6)
        b.js(f"window.__waAgentNav = '{token}'")
        b.navigate(f"{self.base}/send?phone={digits}&text={quote(message, safe='')}")
        deadline = time.time() + timeout
        chat_seen_at = None
        p = {}
        while time.time() < deadline:
            time.sleep(0.7)
            try:
                p = self.probe()
            except Exception:
                continue  # document swapping during navigation
            if p.get("nav") == token:
                continue  # still the previous page: never act on it
            self.health(p)
            for d in p.get("dialogs", []):
                if INVALID_NUMBER.search(d["text"]):
                    return {"result": "invalid_number", "probe": p, "detail": d["text"][:200]}
            if p.get("chatOpen") and p.get("composeAt"):
                if norm(p.get("compose")):
                    return {"result": "ready", "probe": p}
                chat_seen_at = chat_seen_at or time.time()
                if time.time() - chat_seen_at > 5:
                    return {"result": "ready", "probe": p}
        if p.get("offline"):
            raise Halt(f"WhatsApp Web is not connected ('{p['offline']}').")
        return {"result": "timeout", "probe": p}

    def verify_recipient(self, p: dict, name: str, digits: str) -> tuple[bool, str | None, str | None]:
        """(ok, verified_by, problem). The number is what must match; the name is a cross-check."""
        header = (p.get("header") or "").strip()
        phone_jids = [j for j in p.get("jids", []) if j.endswith("@c.us") or j.endswith("@s.whatsapp.net")]
        wrong = [j for j in phone_jids if j.split("@")[0] != digits]
        if wrong:
            return False, None, f"open chat belongs to {wrong[0].split('@')[0]}, not {digits}"
        if phone_jids:
            return True, f"chat id matches +{digits}" + (f" (saved as '{header}')" if header else ""), None
        if not header:
            return False, None, "chat header is empty; can't confirm who this is"
        if re.fullmatch(r"[+\d\s\-()]+", header):
            hd = re.sub(r"\D", "", header)
            if hd == digits:
                return True, "header shows the number", None
            return False, None, f"chat header shows {header}, not +{digits}"
        if re.search(r"\(you\)|^you$|message yourself", header, re.I):
            return True, "your own chat (Message yourself)", None
        if names_match(header, name):
            return True, f"opened by number; saved name '{header}' matches", None
        if self.settings.get("on_saved_name_mismatch", "skip") == "send":
            return True, f"opened by number; saved as '{header}' (name mismatch allowed by settings)", None
        return False, None, f"this number is saved in your WhatsApp as '{header}', not '{name}'"

    def already_in_chat(self, p: dict, message: str) -> bool:
        return any(bubble_matches(m, message) for m in p.get("outgoing", []))

    def ensure_text(self, p: dict, message: str) -> tuple[bool, str | None]:
        """Make the input box hold exactly `message`. Returns (ok, problem)."""
        if norm(p.get("compose")) == norm(message):
            return True, None
        if norm(p.get("compose")):
            return False, f"input box holds different text: {norm(p.get('compose'))[:80]!r}"
        # Prefill didn't land: type it. Shift+Enter keeps line breaks without sending.
        b.click(p["composeAt"]["x"], p["composeAt"]["y"])
        lines = message.replace("\r\n", "\n").split("\n")
        for i, line in enumerate(lines):
            if line:
                b.insert_text(line)
            if i < len(lines) - 1:
                b.press("Enter", 8)
        time.sleep(0.6)
        got = self.probe().get("compose")
        if norm(got) == norm(message):
            return True, None
        return False, f"typed text doesn't match the message (box shows {norm(got)[:80]!r})"

    def clear_input(self) -> bool:
        """Empty the input box and confirm it's empty (WhatsApp's editor needs a moment on long text)."""
        for _ in range(3):
            p = self.probe()
            if not norm(p.get("compose")):
                return True
            if not p.get("composeAt"):
                return False
            b.click(p["composeAt"]["x"], p["composeAt"]["y"])
            time.sleep(0.4)
            b.select_all()
            time.sleep(0.3)
            b.press("Backspace")
            deadline = time.time() + 3
            while time.time() < deadline:
                time.sleep(0.5)
                if not norm(self.probe().get("compose")):
                    return True
        return False

    def dismiss_dialog(self, p: dict) -> None:
        for d in p.get("dialogs", []):
            for btn in d.get("buttons", []):
                if btn.get("at") and re.fullmatch(r"ok|close|got it", btn["label"], re.I):
                    b.click(btn["at"]["x"], btn["at"]["y"])
                    time.sleep(0.5)
                    return

    def locate_send(self) -> dict:
        p = self.probe()
        if not p.get("sendAt"):
            raise Halt("send button not found next to the input box; nothing was sent")
        return {"before_ids": {m.get("id") for m in p.get("outgoing", [])}, "at": p["sendAt"]}

    def _left_box(self, message: str, before: dict) -> bool:
        """True once the send took effect: the box no longer holds the message, or a new bubble appeared."""
        p = self.probe()
        if norm(p.get("compose")) != norm(message):
            return True
        return any(m.get("id") not in before["before_ids"] for m in p.get("outgoing", []))

    def click_send(self, message: str, before: dict) -> str | None:
        """Press send using one method at a time. A next method is tried only after confirming the
        previous one did nothing (box still holds the exact text, no new bubble), so it can't double-send."""
        def mouse():
            x, y = before["at"]["x"], before["at"]["y"]
            b.h.cdp("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)
            time.sleep(0.15)
            b.click(x, y)

        def enter():
            p = self.probe()
            b.click(p["composeAt"]["x"], p["composeAt"]["y"])
            time.sleep(0.3)
            b.press("Enter")

        def dom_click():
            b.js("(() => { const f = document.querySelector('#main footer'); const s = f && f.querySelector('button[aria-label=\"Send\"]'); if (s) s.click(); return !!s; })()")

        for name, attempt in (("mouse click", mouse), ("Enter key", enter), ("button click", dom_click)):
            if self._left_box(message, before):
                return name
            attempt()
            deadline = time.time() + 5
            while time.time() < deadline:
                time.sleep(0.5)
                if self._left_box(message, before):
                    return name
        return None

    def confirm_sent(self, message: str, before: dict, timeout: float) -> dict:
        """Wait for a NEW outgoing bubble with this text and a server tick. Never re-sends."""
        deadline = time.time() + timeout
        last_state, p = None, {}
        while time.time() < deadline:
            time.sleep(1)
            p = self.probe()
            fresh = [m for m in p.get("outgoing", []) if m.get("id") not in before["before_ids"] or m.get("id") is None]
            match = next((m for m in reversed(fresh) if bubble_matches(m, message)), None)
            if match:
                last_state = delivery_state(match.get("status"))
                if last_state in ("sent", "delivered", "read"):
                    return {"status": "Sent", "delivery": last_state}
                if last_state == "failed":
                    return {"status": "Failed", "error": "WhatsApp marked the message as not sent"}
        if last_state is None:
            if norm(p.get("compose")) == norm(message):
                return {"status": "Failed", "error": "send click didn't register (message still in the input box, nothing sent)", "halt": True}
            return {"status": "Uncertain", "error": "message left the input box but never appeared in the chat; check this chat manually", "halt": True}
        return {"status": "Uncertain", "error": f"message shows in chat but WhatsApp hasn't confirmed it (state: {last_state}); check manually", "halt": True}
