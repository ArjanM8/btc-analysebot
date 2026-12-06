"""Send notifications via Telegram and/or a generic webhook (Discord, Home Assistant, Slack, ...).

Configured through environment variables (see README and .env.example):
  BTCBOT_TELEGRAM_TOKEN + BTCBOT_TELEGRAM_CHAT_ID   -> Telegram Bot API
  BTCBOT_WEBHOOK_URL                                  -> JSON POST {"text": ...} (Discord URL: {"content": ...})

Webhooks get plain text; Telegram gets HTML when provided, with an automatic plain-text fallback. Tokens and
URLs are never logged; on a failure we only log the HTTP status or the name of the exception.
"""
import logging
import os
import sys

import requests

log = logging.getLogger("btcbot.notify")
TIMEOUT_S = 10


def load_env_file(path: str, environ=None) -> dict:
    """Reads KEY=VALUE lines (with # comments and optional quotes) into `environ`.

    A variable that is already in the environment wins (as with systemd EnvironmentFile).
    Returns the lines from the file; a missing file is not an error.
    """
    environ = os.environ if environ is None else environ
    loaded: dict[str, str] = {}
    try:
        lines = open(path, encoding="utf-8").read().splitlines()
    except OSError:
        return loaded
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        loaded[key] = value
        environ.setdefault(key, value)
    return loaded


class Notifier:
    def __init__(self, env=None, session=None):
        env = os.environ if env is None else env
        self._token = env.get("BTCBOT_TELEGRAM_TOKEN", "").strip()
        self._chat = env.get("BTCBOT_TELEGRAM_CHAT_ID", "").strip()
        self._webhook = env.get("BTCBOT_WEBHOOK_URL", "").strip()
        self._session = session or requests

    def _channels(self) -> list[tuple[str, str, callable]]:
        """(name, url, builder). The builder makes the JSON body (plain text, html or None)."""
        out = []
        if self._token and self._chat:
            def telegram(text, html):
                body = {"chat_id": self._chat, "text": html or text, "disable_web_page_preview": True}
                if html:
                    body["parse_mode"] = "HTML"
                return body
            out.append(("telegram", f"https://api.telegram.org/bot{self._token}/sendMessage", telegram))
        if self._webhook:
            key = "content" if "discord.com/api/webhooks" in self._webhook else "text"
            out.append(("webhook", self._webhook, lambda text, html, key=key: {key: text}))   # webhooks: always plain text
        return out

    @property
    def enabled(self) -> bool:
        return bool(self._channels())

    def send(self, text: str, html: str | None = None) -> bool:
        """Sends a message. Telegram gets `html` (parse_mode HTML) when provided, other channels get `text`.

        If Telegram rejects the formatting (HTTP 400, e.g. because of an invalid tag), the same message is
        sent again as plain text, so a notification is never lost because of formatting.
        True if at least one channel delivered the message; False on failure or without a channel.
        """
        delivered = False
        for name, url, build in self._channels():
            try:
                resp = self._session.post(url, json=build(text, html), timeout=TIMEOUT_S)
                if resp.status_code == 400 and html and name == "telegram":
                    log.warning("telegram rejected the formatting (HTTP 400); retrying as plain text")
                    resp = self._session.post(url, json=build(text, None), timeout=TIMEOUT_S)
                if resp.status_code >= 400:
                    log.error("notification via %s failed: HTTP %s", name, resp.status_code)
                else:
                    delivered = True
            except Exception as e:  # noqa: BLE001 - never log str(e): it may contain the URL with the secret
                log.error("notification via %s failed: %s", name, type(e).__name__)
        return delivered


def main() -> None:
    """python -m btcbot.notify  ->  sends a test message to the configured channels."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    load_env_file(os.environ.get("BTCBOT_ENV_FILE", "/opt/btcbot/.env"))
    n = Notifier()
    if not n.enabled:
        print("No channel configured: set BTCBOT_TELEGRAM_TOKEN + BTCBOT_TELEGRAM_CHAT_ID and/or BTCBOT_WEBHOOK_URL in .env")
        sys.exit(1)
    ok = n.send("Bitcoin monitor: this is a test message. If you can read this, notifications work.")
    print("Sent." if ok else "Sending failed (see the log line above).")
    sys.exit(0 if ok else 2)


if __name__ == "__main__":
    main()
