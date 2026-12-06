import logging

import pytest

from btcbot.alerts import Msg
from btcbot.telegram_bot import KEYBOARD, TelegramBot

TOKEN = "123456:SECRET-TOKEN"
ME = 5299565114
OTHER = 777000111


class Resp:
    def __init__(self, status=200, data=None):
        self.status_code, self._data = status, data if data is not None else {"ok": True, "result": []}

    def json(self):
        return self._data


class Api:
    """Fake Telegram: records every call and returns scripted answers per method."""

    def __init__(self, script=None, boom=None):
        self.calls, self.script, self.boom = [], {k: list(v) for k, v in (script or {}).items()}, boom

    def post(self, url, json=None, timeout=None):
        method = url.rsplit("/", 1)[1]
        self.calls.append((method, json or {}))
        if self.boom:
            raise self.boom(f"connection to {url} failed")
        queue = self.script.get(method)
        return queue.pop(0) if queue else Resp()

    def of(self, method):
        return [p for m, p in self.calls if m == method]


def render_stub(kind):
    return Msg(html=f"<b>answer {kind}</b>", plain=f"answer {kind}")


def make_bot(api=None, render=render_stub):
    api = api or Api()
    return TelegramBot(TOKEN, str(ME), render, session=api), api


def message(text, chat=ME, update_id=1):
    return {"update_id": update_id, "message": {"message_id": 10, "chat": {"id": chat}, "from": {"id": chat}, "text": text}}


def press(data, chat=ME, update_id=2, message_id=55):
    return {"update_id": update_id, "callback_query": {
        "id": "cb-1", "from": {"id": chat}, "data": data,
        "message": {"message_id": message_id, "chat": {"id": chat}}}}


# ---------- keyboard ----------
def test_keyboard_is_a_two_by_two_grid_with_the_four_requested_buttons():
    rows = KEYBOARD["inline_keyboard"]
    assert [len(r) for r in rows] == [2, 2]
    flat = [(b["text"], b["callback_data"]) for r in rows for b in r]
    assert flat == [("📊 Live Status", "status"), ("🧭 Compass (4h/1d/1w)", "compass"),
                    ("⚡ Special Conditions", "conditions"), ("🩺 System & Data", "health")]


# ---------- /start en /menu ----------
@pytest.mark.parametrize("text", ["/start", "/menu", "/MENU", "/menu@my_btc_bot", "/start  extra"])
def test_start_and_menu_answer_with_a_welcome_and_the_keyboard(text):
    bot, api = make_bot()
    bot.handle_update(message(text))
    sent = api.of("sendMessage")
    assert len(sent) == 1
    assert sent[0]["chat_id"] == str(ME) and sent[0]["parse_mode"] == "HTML"
    assert sent[0]["reply_markup"] == KEYBOARD
    assert "BTC Market Monitor" in sent[0]["text"] and "not trading advice" in sent[0]["text"]


def test_unknown_text_gets_a_hint_with_the_menu():
    bot, api = make_bot()
    bot.handle_update(message("hello"))
    sent = api.of("sendMessage")
    assert len(sent) == 1 and sent[0]["reply_markup"] == KEYBOARD and "/menu" in sent[0]["text"]


# ---------- security ----------
def test_messages_from_other_chats_are_ignored_completely():
    bot, api = make_bot()
    for text in ("/start", "/menu", "status", "hello"):
        bot.handle_update(message(text, chat=OTHER))
    assert api.calls == []                                           # no answer, no API call at all


def test_button_presses_from_other_chats_are_ignored_completely():
    bot, api = make_bot()
    for data in ("status", "compass", "conditions", "health"):
        bot.handle_update(press(data, chat=OTHER))
    assert api.calls == []                                           # not even answerCallbackQuery


def test_ignored_updates_are_logged_without_ids_or_content(caplog):
    bot, _ = make_bot()
    with caplog.at_level(logging.DEBUG, logger="btcbot.bot"):
        bot.handle_update(message("secret message", chat=OTHER))
    assert caplog.records and str(OTHER) not in caplog.text and "secret message" not in caplog.text and TOKEN not in caplog.text


def test_a_callback_whose_message_is_in_another_chat_is_ignored_even_if_the_presser_is_me():
    bot, api = make_bot()
    upd = press("status", chat=OTHER)
    upd["callback_query"]["from"]["id"] = ME
    bot.handle_update(upd)
    assert api.calls == []


def test_updates_without_message_or_callback_are_ignored():
    bot, api = make_bot()
    bot.handle_update({"update_id": 3, "edited_message": {"chat": {"id": ME}, "text": "/menu"}})
    bot.handle_update({"update_id": 4, "inline_query": {"id": "x"}})
    assert api.calls == []


def test_the_bot_refuses_to_run_without_a_chat_id():
    with pytest.raises(ValueError):
        TelegramBot(TOKEN, "", render_stub, session=Api())


# ---------- buttons ----------
@pytest.mark.parametrize("kind", ["status", "compass", "conditions", "health"])
def test_each_button_edits_the_message_and_keeps_the_menu_underneath(kind):
    bot, api = make_bot()
    bot.handle_update(press(kind))
    edits = api.of("editMessageText")
    assert len(edits) == 1
    e = edits[0]
    assert e["chat_id"] == str(ME) and e["message_id"] == 55 and e["parse_mode"] == "HTML"
    assert e["text"] == f"<b>answer {kind}</b>" and e["reply_markup"] == KEYBOARD
    assert api.of("answerCallbackQuery") == [{"callback_query_id": "cb-1"}]       # the spinner always stops


def test_an_unknown_button_is_only_acknowledged():
    bot, api = make_bot()
    bot.handle_update(press("nonsense"))
    assert [m for m, _ in api.calls] == ["answerCallbackQuery"]


def test_pressing_the_same_button_twice_is_not_an_error_when_telegram_says_not_modified():
    api = Api({"editMessageText": [Resp(400, {"ok": False, "description": "Bad Request: message is not modified"})]})
    bot, _ = make_bot(api)
    bot.handle_update(press("status"))
    assert api.of("sendMessage") == []                                            # no superfluous second message
    assert api.of("answerCallbackQuery")


def test_an_edit_that_fails_for_another_reason_falls_back_to_a_new_message_with_the_menu():
    api = Api({"editMessageText": [Resp(400, {"ok": False, "description": "Bad Request: message to edit not found"})]})
    bot, _ = make_bot(api)
    bot.handle_update(press("compass"))
    sent = api.of("sendMessage")
    assert len(sent) == 1 and sent[0]["text"] == "<b>answer compass</b>" and sent[0]["reply_markup"] == KEYBOARD


def test_html_rejected_by_telegram_is_resent_as_plain_text_with_the_menu():
    api = Api({"sendMessage": [Resp(400, {"ok": False, "description": "Bad Request: can't parse entities: ..."})]})
    bot, _ = make_bot(api)
    bot.handle_update(message("/menu"))
    first, second = api.of("sendMessage")
    assert first["parse_mode"] == "HTML" and "parse_mode" not in second and second["reply_markup"] == KEYBOARD
    assert "<b>" not in second["text"]


def test_html_rejected_on_edit_is_resent_as_a_plain_edit():
    api = Api({"editMessageText": [Resp(400, {"ok": False, "description": "Bad Request: can't parse entities: x"})]})
    bot, _ = make_bot(api)
    bot.handle_update(press("health"))
    first, second = api.of("editMessageText")
    assert first["parse_mode"] == "HTML" and "parse_mode" not in second and second["text"] == "answer health"


def test_an_error_while_building_the_answer_is_reported_and_the_bot_survives(caplog):
    def broken(kind):
        raise RuntimeError(f"db broken with {TOKEN}")

    bot, api = make_bot(render=broken)
    with caplog.at_level(logging.ERROR, logger="btcbot.bot"):
        bot.handle_update(press("status"))
    e = api.of("editMessageText")[0]
    assert "wrong" in e["text"].lower() and e["reply_markup"] == KEYBOARD
    assert api.of("answerCallbackQuery")
    assert TOKEN not in caplog.text and "RuntimeError" in caplog.text


# ---------- long polling ----------
def test_poll_once_asks_for_messages_and_button_presses_only_and_advances_the_offset():
    api = Api({"getUpdates": [Resp(200, {"ok": True, "result": [message("/menu", update_id=41), press("status", update_id=42)]})]})
    bot, _ = make_bot(api)
    assert bot.poll_once(timeout=25) == 2
    first = api.of("getUpdates")[0]
    assert first["timeout"] == 25 and first["allowed_updates"] == ["message", "callback_query"] and "offset" not in first
    assert bot.offset == 43
    bot.poll_once(timeout=25)
    assert api.of("getUpdates")[1]["offset"] == 43                              # acknowledges what was already processed


def test_poll_once_survives_a_failing_handler_and_still_advances():
    def broken(kind):
        raise RuntimeError("x")

    api = Api({"getUpdates": [Resp(200, {"ok": True, "result": [press("status", update_id=7)]})]})
    bot, _ = make_bot(api, render=broken)
    assert bot.poll_once(timeout=1) == 1 and bot.offset == 8


@pytest.mark.parametrize("resp", [Resp(409, {"ok": False, "description": "Conflict"}), Resp(500, {}), Resp(200, {"ok": False})])
def test_poll_once_returns_minus_one_on_api_errors_without_raising(resp):
    api = Api({"getUpdates": [resp]})
    bot, _ = make_bot(api)
    assert bot.poll_once(timeout=1) == -1 and bot.offset is None


def test_poll_once_returns_minus_one_on_network_errors_and_never_logs_the_token(caplog):
    bot, _ = make_bot(Api(boom=ConnectionError))
    with caplog.at_level(logging.DEBUG, logger="btcbot.bot"):
        assert bot.poll_once(timeout=1) == -1
    assert TOKEN not in caplog.text and "SECRET" not in caplog.text and "ConnectionError" in caplog.text


def test_backoff_grows_on_repeated_errors_and_resets_after_success():
    bot, _ = make_bot(Api(boom=ConnectionError))
    waits = []
    for _ in range(5):
        bot.poll_once(timeout=1)
        waits.append(bot.backoff_seconds())
    assert waits == sorted(waits) and waits[-1] > waits[0] and waits[-1] <= 60
    bot.session = Api()
    bot.poll_once(timeout=1)
    assert bot.backoff_seconds() == 0


def test_stale_updates_from_before_a_restart_are_dropped_not_answered():
    api = Api({"getUpdates": [Resp(200, {"ok": True, "result": [press("status", update_id=99)]})]})
    bot, _ = make_bot(api)
    bot.drop_pending()
    assert bot.offset == 100
    assert api.of("getUpdates")[0]["offset"] == -1
    assert [m for m, _ in api.calls] == ["getUpdates"]                           # nothing answered


def test_setup_registers_the_menu_command_list():
    bot, api = make_bot()
    bot.setup()
    cmds = api.of("setMyCommands")[0]["commands"]
    assert {c["command"] for c in cmds} == {"menu", "start"}
