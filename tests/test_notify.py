import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from btcbot.notify import Notifier, load_env_file

TOKEN = "123456:SECRET-TOKEN"
HOOK = "https://hooks.example.test/webhook/SECRET-PATH"


class Resp:
    def __init__(self, status=200):
        self.status_code = status


class Rec:
    """Fake session instead of requests: records every POST."""

    def __init__(self, statuses=None, boom=None):
        self.calls, self.statuses, self.boom = [], list(statuses or []), boom

    def post(self, url, json=None, timeout=None):
        self.calls.append((url, json, timeout))
        if self.boom:
            raise self.boom(f"connection to {url} failed")
        return Resp(self.statuses.pop(0) if self.statuses else 200)


def test_no_channel_means_disabled_and_send_returns_false():
    n = Notifier({}, Rec())
    assert n.enabled is False and n.send("hallo") is False


def test_telegram_needs_both_token_and_chat_id():
    assert Notifier({"BTCBOT_TELEGRAM_TOKEN": TOKEN}, Rec()).enabled is False
    assert Notifier({"BTCBOT_TELEGRAM_CHAT_ID": "42"}, Rec()).enabled is False
    assert Notifier({"BTCBOT_TELEGRAM_TOKEN": TOKEN, "BTCBOT_TELEGRAM_CHAT_ID": "42"}, Rec()).enabled is True


def test_telegram_message_is_plain_text_without_markdown_parse_mode():
    s = Rec()
    n = Notifier({"BTCBOT_TELEGRAM_TOKEN": TOKEN, "BTCBOT_TELEGRAM_CHAT_ID": "42"}, s)
    assert n.send("Trend_slaat *om*") is True
    url, payload, timeout = s.calls[0]
    assert url == f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    assert payload["chat_id"] == "42" and payload["text"] == "Trend_slaat *om*"
    assert "parse_mode" not in payload and timeout


def test_telegram_gets_the_html_version_with_parse_mode_while_a_webhook_gets_plain_text():
    s = Rec()
    n = Notifier({"BTCBOT_TELEGRAM_TOKEN": TOKEN, "BTCBOT_TELEGRAM_CHAT_ID": "42", "BTCBOT_WEBHOOK_URL": HOOK}, s)
    assert n.send("Kop gewoon", html="<b>Kop</b> <i>schuin</i>") is True
    tg = next(p for u, p, t in s.calls if "telegram" in u)
    wh = next(p for u, p, t in s.calls if u == HOOK)
    assert tg["text"] == "<b>Kop</b> <i>schuin</i>" and tg["parse_mode"] == "HTML" and tg["chat_id"] == "42"
    assert wh == {"text": "Kop gewoon"}


def test_telegram_html_rejected_with_400_is_resent_as_plain_text_so_nothing_is_lost():
    s = Rec(statuses=[400, 200])
    n = Notifier({"BTCBOT_TELEGRAM_TOKEN": TOKEN, "BTCBOT_TELEGRAM_CHAT_ID": "42"}, s)
    assert n.send("Kop gewoon", html="<b>kapot") is True
    assert len(s.calls) == 2
    assert s.calls[0][1]["parse_mode"] == "HTML"
    assert s.calls[1][1]["text"] == "Kop gewoon" and "parse_mode" not in s.calls[1][1]


def test_a_400_on_a_plain_message_is_not_retried():
    s = Rec(statuses=[400])
    assert Notifier({"BTCBOT_TELEGRAM_TOKEN": TOKEN, "BTCBOT_TELEGRAM_CHAT_ID": "42"}, s).send("x") is False
    assert len(s.calls) == 1


def test_generic_webhook_gets_text_field_and_discord_gets_content_field():
    s = Rec()
    Notifier({"BTCBOT_WEBHOOK_URL": HOOK}, s).send("hoi")
    assert s.calls[0][1] == {"text": "hoi"}
    d = Rec()
    Notifier({"BTCBOT_WEBHOOK_URL": "https://discord.com/api/webhooks/1/abc"}, d).send("hoi")
    assert d.calls[0][1] == {"content": "hoi"}


def test_http_error_returns_false_and_never_logs_secrets(caplog):
    n = Notifier({"BTCBOT_TELEGRAM_TOKEN": TOKEN, "BTCBOT_TELEGRAM_CHAT_ID": "42"}, Rec(statuses=[500]))
    with caplog.at_level(logging.ERROR, logger="btcbot.notify"):
        assert n.send("x") is False
    assert caplog.records and TOKEN not in caplog.text and "SECRET" not in caplog.text


def test_exception_returns_false_and_never_logs_url_with_secret(caplog):
    n = Notifier({"BTCBOT_WEBHOOK_URL": HOOK}, Rec(boom=ConnectionError))
    with caplog.at_level(logging.ERROR, logger="btcbot.notify"):
        assert n.send("x") is False
    assert caplog.records and "SECRET" not in caplog.text and "ConnectionError" in caplog.text


def test_one_failing_channel_does_not_block_the_other():
    s = Rec(statuses=[500, 200])
    n = Notifier({"BTCBOT_TELEGRAM_TOKEN": TOKEN, "BTCBOT_TELEGRAM_CHAT_ID": "42", "BTCBOT_WEBHOOK_URL": HOOK}, s)
    assert n.send("x") is True and len(s.calls) == 2


def test_webhook_delivery_against_a_real_local_http_server():
    got = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        n = Notifier({"BTCBOT_WEBHOOK_URL": f"http://127.0.0.1:{srv.server_address[1]}/hook"})
        assert n.send("Bitcoin monitor test") is True
    finally:
        srv.shutdown()
    assert got == [{"text": "Bitcoin monitor test"}]


def test_load_env_file_parses_comments_quotes_and_does_not_override(tmp_path):
    f = tmp_path / ".env"
    f.write_text('# comment\n\nBTCBOT_WEBHOOK_URL="https://x.test/h"\nBTCBOT_TELEGRAM_CHAT_ID=42\n'
                 "BTCBOT_TELEGRAM_TOKEN='abc:def'\nONGELDIG\n", encoding="utf-8")
    env = {"BTCBOT_TELEGRAM_CHAT_ID": "already-set"}
    loaded = load_env_file(str(f), env)
    assert env["BTCBOT_WEBHOOK_URL"] == "https://x.test/h" and env["BTCBOT_TELEGRAM_TOKEN"] == "abc:def"
    assert env["BTCBOT_TELEGRAM_CHAT_ID"] == "already-set"            # existing environment wins
    assert "ONGELDIG" not in loaded


def test_load_env_file_missing_file_is_fine(tmp_path):
    assert load_env_file(str(tmp_path / "nope.env"), {}) == {}
