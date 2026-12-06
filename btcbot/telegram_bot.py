"""Telegram bot with a button menu (long polling), for your own chat only.

/start or /menu shows four buttons; each button updates the message with the most recently computed data from the
database (same HTML formatting as the notifications), with the menu below it every time.

Security: only updates from BTCBOT_TELEGRAM_CHAT_ID are answered. Everything from other chats is ignored
without a reply and logged without id or content. The token never appears in the log.
"""
import argparse
import logging
import os
import signal
import sys
import time

import requests

from btcbot.alerts import Msg, _make
from btcbot.notify import load_env_file

log = logging.getLogger("btcbot.bot")

KEYBOARD = {"inline_keyboard": [
    [{"text": "📊 Live Status", "callback_data": "status"}, {"text": "🧭 Compass (4h/1d/1w)", "callback_data": "compass"}],
    [{"text": "⚡ Special Conditions", "callback_data": "conditions"}, {"text": "🩺 System & Data", "callback_data": "health"}],
]}
KINDS = ("status", "compass", "conditions", "health")
WELCOME = _make("👋 <b>BTC Market Monitor</b>\n\nChoose below what you want to see. All data comes from the monitor's "
                "latest calculation.\n\n<i>Descriptive, not trading advice.</i>")
HINT = _make("I don't know that command. Use /menu or pick an option below.")
ERROR = _make("Something went wrong while fetching the data. Please try again in a moment.")
POLL_TIMEOUT_S = 30


class TelegramBot:
    def __init__(self, token: str, chat_id: str, render, session=None):
        if not str(chat_id).strip():
            raise ValueError("BTCBOT_TELEGRAM_CHAT_ID is missing: the bot refuses to run without an owner")
        self._base = f"https://api.telegram.org/bot{token}"      # contains the token: never log it
        self.chat_id = str(chat_id).strip()
        self.render = render                                     # render(kind) -> Msg
        self.session = session or requests
        self.offset: int | None = None
        self.errors = 0

    # ---------- transport ----------
    def _call(self, method: str, payload: dict | None = None, timeout: int = 15):
        """(status, json) or None on a network error. Logs only the name of the error, never the url or token."""
        try:
            r = self.session.post(f"{self._base}/{method}", json=payload or {}, timeout=timeout)
        except Exception as e:  # noqa: BLE001
            log.error("telegram %s failed: %s", method, type(e).__name__)
            return None
        try:
            data = r.json()
        except Exception:  # noqa: BLE001
            data = {}
        return r.status_code, data

    @staticmethod
    def _desc(res) -> str:
        return ((res[1] or {}).get("description") or "").lower() if res else ""

    def _body(self, msg: Msg, html: bool, **extra) -> dict:
        body = {"chat_id": self.chat_id, "text": msg.html if html else msg.plain,
                "disable_web_page_preview": True, "reply_markup": KEYBOARD, **extra}
        if html:
            body["parse_mode"] = "HTML"
        return body

    def _send(self, msg: Msg) -> None:
        res = self._call("sendMessage", self._body(msg, True))
        if res and res[0] == 400 and "parse" in self._desc(res):     # formatting rejected: plain text, never lost
            log.warning("telegram rejected the formatting; retrying as plain text")
            self._call("sendMessage", self._body(msg, False))

    def _edit(self, message_id, msg: Msg) -> None:
        if message_id is None:
            return self._send(msg)
        res = self._call("editMessageText", self._body(msg, True, message_id=message_id))
        if res is None or (res[0] == 200 and (res[1] or {}).get("ok")):
            return
        desc = self._desc(res)
        if "not modified" in desc:                                   # same button twice: nothing to do
            return
        if "parse" in desc:
            res2 = self._call("editMessageText", self._body(msg, False, message_id=message_id))
            if res2 and (res2[0] == 200 or "not modified" in self._desc(res2)):
                return
        self._send(msg)                                              # message cannot be edited: send a new one

    # ---------- security and handling ----------
    def _allowed(self, chat_id) -> bool:
        return chat_id is not None and str(chat_id) == self.chat_id

    def _answer(self, kind: str) -> Msg:
        try:
            return self.render(kind)
        except Exception as e:  # noqa: BLE001
            log.error("answer for %s failed: %s", kind, type(e).__name__)
            return ERROR

    def handle_update(self, upd: dict) -> None:
        if "callback_query" in upd:
            cq = upd["callback_query"]
            msg = cq.get("message") or {}
            if not self._allowed((msg.get("chat") or {}).get("id")):
                log.info("button press from unknown chat ignored")
                return
            kind = cq.get("data")
            if kind in KINDS:
                self._edit(msg.get("message_id"), self._answer(kind))
            self._call("answerCallbackQuery", {"callback_query_id": cq.get("id")})   # stop the spinner on the button
        elif "message" in upd:
            msg = upd["message"]
            if not self._allowed((msg.get("chat") or {}).get("id")):
                log.info("message from unknown chat ignored")
                return
            text = (msg.get("text") or "").strip()
            if not text:
                return
            command = text.split()[0].split("@")[0].lower()
            self._send(WELCOME if command in ("/start", "/menu") else HINT)

    # ---------- long polling ----------
    def poll_once(self, timeout: int = POLL_TIMEOUT_S) -> int:
        """Fetches updates and handles them. Returns the number of updates handled, -1 on an error."""
        payload = {"timeout": timeout, "allowed_updates": ["message", "callback_query"]}
        if self.offset is not None:
            payload["offset"] = self.offset
        res = self._call("getUpdates", payload, timeout=timeout + 10)
        if res is None or res[0] != 200 or not (res[1] or {}).get("ok"):
            if res is not None:
                hint = " (is another listener running, or is a webhook set?)" if res[0] == 409 else ""
                log.error("getUpdates returned HTTP %s%s", res[0], hint)
            self.errors += 1
            return -1
        self.errors = 0
        updates = res[1].get("result") or []
        for upd in updates:
            self.offset = upd["update_id"] + 1                       # acknowledge first: a broken update blocks nothing
            try:
                self.handle_update(upd)
            except Exception as e:  # noqa: BLE001
                log.error("update not processed: %s", type(e).__name__)
        return len(updates)

    def backoff_seconds(self) -> int:
        return 0 if self.errors == 0 else min(60, 2 ** self.errors)

    def drop_pending(self) -> None:
        """Skips updates that piled up during downtime (no flood of old answers after a restart)."""
        res = self._call("getUpdates", {"offset": -1, "timeout": 0})
        result = (res[1] or {}).get("result") if res and res[0] == 200 else None
        if result:
            self.offset = result[-1]["update_id"] + 1

    def setup(self) -> None:
        me = self._call("getMe")
        if me and me[0] == 200:
            log.info("bot started as @%s", ((me[1] or {}).get("result") or {}).get("username", "?"))
        self._call("setMyCommands", {"commands": [{"command": "menu", "description": "Show the menu"},
                                                  {"command": "start", "description": "Show the menu"}]})
        self.drop_pending()

    def run_forever(self, stop=lambda: False) -> None:
        self.setup()
        while not stop():
            if self.poll_once() < 0:
                time.sleep(self.backoff_seconds())


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Telegram bot with a button menu (own chat only)")
    parser.add_argument("--check", action="store_true", help="check the token and webhook and exit (sends nothing)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    load_env_file(os.environ.get("BTCBOT_ENV_FILE", "/opt/btcbot/.env"))
    token = os.environ.get("BTCBOT_TELEGRAM_TOKEN", "").strip()
    chat = os.environ.get("BTCBOT_TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        print("BTCBOT_TELEGRAM_TOKEN and BTCBOT_TELEGRAM_CHAT_ID must be set in .env; the bot does not run without them.")
        return 0   # not an error: the service then stays off instead of restarting endlessly

    from btcbot.botmsgs import render
    from btcbot.db import connect

    def render_kind(kind: str) -> Msg:
        con = connect(os.environ.get("BTCBOT_DB", "data/btc.db"))
        try:
            return render(kind, con, int(time.time() * 1000))
        finally:
            con.close()

    bot = TelegramBot(token, chat, render_kind)
    if args.check:
        me, hook = bot._call("getMe"), bot._call("getWebhookInfo")
        name = ((me[1] or {}).get("result") or {}).get("username") if me and me[0] == 200 else None
        url = ((hook[1] or {}).get("result") or {}).get("url") if hook and hook[0] == 200 else None
        print(f"Token: {'ok, bot @' + name if name else 'NO VALID RESPONSE'}")
        print(f"Webhook: {'ACTIVE (getUpdates will not work): ' + url if url else 'none (good)'}")
        return 0 if name and not url else 2
    stop = {"flag": False}
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.update(flag=True))
    log.info("bot listening (configured chat only); stop with SIGTERM")
    bot.run_forever(stop=lambda: stop["flag"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
