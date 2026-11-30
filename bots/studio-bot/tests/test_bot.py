import base64
import json
import os

import pytest

import handler as handler_mod
from bot.api import TelegramError
from bot.config import Env, load_settings
from bot.core import StudioBot
from bot.store import MemoryStore

ADMIN = -1001
CHANNEL = -1002
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class FakeApi:
    def __init__(self):
        self.calls = []
        self.fail = set()

    def call(self, method, **params):
        self.calls.append((method, params))
        if method in self.fail or (method, params.get("chat_id")) in self.fail:
            raise TelegramError(f"{method}: fail")
        return {"message_id": 1}

    def sent(self, chat_id, method="sendMessage"):
        return [p for m, p in self.calls if m == method and p.get("chat_id") == chat_id]

    def last(self, chat_id):
        return self.sent(chat_id)[-1]


@pytest.fixture
def settings():
    return load_settings(os.path.join(HERE, "settings.yaml"))


@pytest.fixture
def api():
    return FakeApi()


@pytest.fixture
def bot(api, settings):
    env = Env(token="t", admin_chat_id=ADMIN, reviews_channel_id=CHANNEL,
              reviews_channel_url="https://t.me/reviews", privacy_url="https://example.ru/privacy")
    return StudioBot(api, MemoryStore(), settings, env, now=lambda: 1000)


USER = {"id": 7, "first_name": "Иван", "last_name": "Петров", "username": "ivan"}
mid = iter(range(100, 10000))


def msg(text=None, user=USER, **extra):
    m = {"message_id": next(mid), "from": user, "chat": {"id": user["id"], "type": "private"}}
    if text is not None:
        m["text"] = text
    m.update(extra)
    return {"message": m}


def cb(data, user=USER, chat=None, message_id=5, text="x"):
    chat = chat or {"id": user["id"], "type": "private"}
    return {"callback_query": {"id": "q", "from": user, "data": data,
                               "message": {"message_id": message_id, "chat": chat, "text": text}}}


def buttons(payload):
    return [b for row in payload["reply_markup"]["inline_keyboard"] for b in row]


def press(bot, kind):
    """Нажать актуальную кнопку skip/back/send: номер берётся из состояния, как в кнопке, которую видит человек."""
    st = bot.store.get("u:7")
    n = sum(len(a["files"]) for a in st.get("answers", [])) if kind == "send" else st["i"]
    bot.handle_update(cb(f"{kind}:{n}"))


def api_last(bot):
    return bot.api.last(7)


def onboard(bot, param=""):
    bot.handle_update(msg("/start " + param if param else "/start"))
    agree = buttons(api_last(bot))[0]["callback_data"]
    bot.handle_update(cb(agree))


def test_start_asks_consent_with_policy_link(bot, api):
    bot.handle_update(msg("/start"))
    b = buttons(api.last(7))
    assert [x["text"] for x in b] == ["Даю согласие", "Политика конфиденциальности"]
    assert b[1]["url"] == "https://example.ru/privacy"


def test_no_orders_without_consent(bot, api):
    bot.handle_update(cb("order"))
    assert "Без согласия" in api.last(7)["text"]
    bot.handle_update(msg("привет"))
    assert "Без согласия" in api.last(7)["text"]
    assert not api.sent(ADMIN)


def test_consent_opens_menu_with_four_buttons(bot, api):
    onboard(bot)
    assert [b["text"] for b in buttons(api.last(7))] == ["Заказать", "Оставить отзыв", "Показать отзывы", "Связаться"]
    assert bot.store.get("u:7")["consent"] is True


def test_group_messages_ignored(bot, api):
    bot.handle_update({"message": {"message_id": 1, "text": "/start", "from": USER,
                                   "chat": {"id": -5, "type": "group"}}})
    assert not api.calls


def test_contact_and_reviews_link(bot, api):
    onboard(bot)
    bot.handle_update(cb("contact"))
    assert "Контакты" in api.last(7)["text"]
    bot.handle_update(cb("reviews"))
    assert buttons(api.last(7))[0]["url"] == "https://t.me/reviews"


def full_order(bot, svc="vizitka"):
    bot.handle_update(cb("order"))
    bot.handle_update(cb("svc:" + svc))


def test_full_order_with_source_skip_back_files(bot, api):
    onboard(bot, "channel")
    full_order(bot)
    n = len(bot.services["vizitka"]["questions"])
    assert "Вопрос 1 из " in api.last(7)["text"]
    bot.handle_update(msg("Барбер"))
    bot.handle_update(msg("Москва"))
    press(bot, "back")          # вернулись к вопросу про город
    assert "Вопрос 2 из " in api.last(7)["text"]
    bot.handle_update(msg("Казань"))
    photo = msg(None, photo=[{"file_id": "f"}], caption="прайс на фото")
    bot.handle_update(photo)
    press(bot, "skip")          # сроки
    press(bot, "skip")          # бюджет
    bot.handle_update(msg("+7 000"))
    summary = api.last(7)
    assert "Ниша: Барбер" in summary["text"] and "Город: Казань" in summary["text"]
    assert "Сроки: пропущено" in summary["text"] and "(файлов: 1)" in summary["text"]
    assert [b["text"] for b in buttons(summary)] == ["Отправить", "Назад", "Отмена"]

    press(bot, "send")
    head = api.sent(ADMIN)[0]
    assert head["parse_mode"] == "HTML"
    assert "@ivan" in head["text"] and "tg://user?id=7" in head["text"] and "Канал студии" in head["text"]
    assert "Ниша: Барбер" in api.sent(ADMIN)[1]["text"]
    fwd = api.sent(ADMIN, "forwardMessage")
    assert len(fwd) == 1 and fwd[0]["message_id"] == photo["message"]["message_id"] and fwd[0]["from_chat_id"] == 7
    assert "Заявка принята, ответим в течение дня." in api.last(7)["text"]
    st = bot.store.get("u:7")
    assert st == {"consent": True, "consent_at": 1000, "source": "channel"}
    assert n == 6


def test_back_from_first_question_returns_to_services(bot, api):
    onboard(bot)
    full_order(bot)
    press(bot, "back")
    assert "Что хотите заказать" in api.last(7)["text"]


def test_back_from_summary_reopens_last_question(bot, api):
    onboard(bot)
    full_order(bot, "support")
    for _ in range(4):
        bot.handle_update(msg("ок"))
    assert "Проверьте заявку" in api.last(7)["text"]
    press(bot, "back")
    assert "Вопрос 4 из 4" in api.last(7)["text"]


def test_album_goes_to_one_answer(bot, api):
    onboard(bot)
    full_order(bot)
    bot.handle_update(msg("Барбер"))
    bot.handle_update(msg("Москва"))
    for i in range(2):
        bot.handle_update(msg(None, photo=[{"file_id": str(i)}], media_group_id="g1"))
    st = bot.store.get("u:7")
    assert st["i"] == 3 and len(st["answers"][2]["files"]) == 2
    assert "Вопрос 4 из " in api.last(7)["text"]


def test_file_limit(bot, api, settings):
    bot.s["max_files"] = 1
    onboard(bot)
    full_order(bot)
    bot.handle_update(msg(None, document={"file_id": "a"}))
    bot.handle_update(msg(None, document={"file_id": "b"}))
    assert "Больше 1 файлов" in api.last(7)["text"]
    assert bot.store.get("u:7")["i"] == 1


def test_empty_message_does_not_advance(bot, api):
    onboard(bot)
    full_order(bot)
    bot.handle_update(msg(None, sticker={"file_id": "s"}))
    assert bot.store.get("u:7")["i"] == 0
    assert "Пришлите текст" in api.last(7)["text"]


def test_cancel_clears_order(bot, api):
    onboard(bot)
    full_order(bot)
    bot.handle_update(msg("/cancel"))
    assert bot.store.get("u:7") == {"consent": True, "consent_at": 1000}


def test_admin_failure_keeps_order(bot, api):
    onboard(bot)
    full_order(bot, "support")
    for _ in range(4):
        bot.handle_update(msg("ок"))
    api.fail.add(("sendMessage", ADMIN))
    press(bot, "send")
    assert "не отправилась" in api.last(7)["text"]
    assert bot.store.get("u:7")["mode"] == "confirm"


def review(bot, text="Всё быстро"):
    bot.handle_update(cb("review"))
    bot.handle_update(cb("rate:5"))
    bot.handle_update(msg(text))


def test_review_publish(bot, api):
    onboard(bot)
    review(bot)
    admin = api.last(ADMIN)
    assert "Оценка: 5 из 5" in admin["text"] and "Всё быстро" in admin["text"] and "@ivan" in admin["text"]
    pub, rej = buttons(admin)
    assert (pub["text"], rej["text"]) == ("Опубликовать", "Отклонить")
    assert "на проверку" in api.last(7)["text"]

    bot.handle_update(cb(pub["callback_data"], chat={"id": ADMIN, "type": "supergroup"}, text=admin["text"]))
    post = api.last(CHANNEL)
    assert post["text"] == "Оценка: 5 из 5\n\nВсё быстро" and "Иван" not in post["text"]
    edit = api.sent(ADMIN, "editMessageText")[0]
    assert edit["text"].endswith("Опубликовано.")
    # повторное нажатие
    bot.handle_update(cb(pub["callback_data"], chat={"id": ADMIN, "type": "supergroup"}))
    assert len(api.sent(CHANNEL)) == 1
    assert api.calls[-1][1]["show_alert"] is True


def test_review_reject(bot, api):
    onboard(bot)
    review(bot)
    rej = buttons(api.last(ADMIN))[1]
    bot.handle_update(cb(rej["callback_data"], chat={"id": ADMIN, "type": "supergroup"}))
    assert not api.sent(CHANNEL)
    assert api.sent(ADMIN, "editMessageText")[0]["text"].endswith("Отклонено.")


def test_review_buttons_ignored_outside_admin_chat(bot, api):
    onboard(bot)
    review(bot)
    pub = buttons(api.last(ADMIN))[0]
    bot.handle_update(cb(pub["callback_data"]))      # нажал сам клиент в личке
    assert not api.sent(CHANNEL)


def test_review_needs_text_and_rating_buttons(bot, api):
    onboard(bot)
    bot.handle_update(cb("review"))
    assert [b["text"] for b in buttons(api.last(7))][:5] == ["1", "2", "3", "4", "5"]
    bot.handle_update(cb("rate:9"))
    assert bot.store.get("u:7")["mode"] == "rev_rating"
    bot.handle_update(cb("rate:4"))
    bot.handle_update(msg(None, photo=[{"file_id": "x"}]))
    assert "Нужен текст" in api.last(7)["text"]
    assert not api.sent(ADMIN)


def test_new_source_replaces_old_and_invalid_ignored(bot, api):
    onboard(bot, "channel")
    bot.handle_update(msg("/start bad param!"))
    assert bot.store.get("u:7")["source"] == "channel"
    bot.handle_update(msg("/start vk"))
    assert bot.store.get("u:7")["source"] == "vk"


def test_shipped_settings_valid_and_no_prices(settings):
    assert len(settings["services"]) == 7
    blob = json.dumps(settings, ensure_ascii=False)
    assert "₽" not in blob and "руб" not in blob


def test_bad_settings_explain_problem(tmp_path):
    p = tmp_path / "s.yaml"
    p.write_text("texts: {}\nservices: []\n", encoding="utf-8")
    with pytest.raises(ValueError, match="texts.welcome"):
        load_settings(str(p))


# ---------- webhook ----------

class Recorder:
    def __init__(self):
        self.updates = []

    def handle_update(self, u):
        self.updates.append(u)


def test_webhook_checks_secret_and_decodes_body(monkeypatch):
    monkeypatch.setenv("WEBHOOK_SECRET", "s3")
    rec = Recorder()
    body = json.dumps({"update_id": 1})
    ok = handler_mod.handler({"headers": {"X-Telegram-Bot-Api-Secret-Token": "s3"}, "body": body}, None, bot=rec)
    assert ok["statusCode"] == 200 and rec.updates == [{"update_id": 1}]
    b64 = base64.b64encode(body.encode()).decode()
    handler_mod.handler({"headers": {"x-telegram-bot-api-secret-token": "s3"}, "body": b64,
                         "isBase64Encoded": True}, None, bot=rec)
    assert len(rec.updates) == 2
    bad = handler_mod.handler({"headers": {"x-telegram-bot-api-secret-token": "no"}, "body": body}, None, bot=rec)
    assert bad["statusCode"] == 403 and len(rec.updates) == 2


def test_webhook_refuses_without_configured_secret(monkeypatch):
    monkeypatch.delenv("WEBHOOK_SECRET", raising=False)
    assert handler_mod.handler({"headers": {}, "body": "{}"}, None, bot=Recorder())["statusCode"] == 500


def test_webhook_swallows_handler_errors(monkeypatch):
    monkeypatch.setenv("WEBHOOK_SECRET", "s3")

    class Boom:
        def handle_update(self, u):
            raise RuntimeError("x")

    r = handler_mod.handler({"headers": {"x-telegram-bot-api-secret-token": "s3"}, "body": "{}"}, None, bot=Boom())
    assert r["statusCode"] == 200


# ---------- правки после проверки ----------

def test_nothing_saved_before_consent_and_source_rides_in_button(bot, api):
    bot.handle_update(msg("/start channel"))
    assert bot.store.get("u:7") is None
    agree = buttons(api.last(7))[0]
    assert agree["callback_data"] == "agree:channel"
    bot.handle_update(msg("/menu"))
    bot.handle_update(cb("order"))
    assert bot.store.get("u:7") is None
    bot.handle_update(cb(agree["callback_data"]))
    assert bot.store.get("u:7") == {"consent": True, "consent_at": 1000, "source": "channel"}


def test_long_source_fits_callback_limit(bot, api):
    bot.handle_update(msg("/start " + "a" * 50))
    assert len(buttons(api.last(7))[0]["callback_data"].encode()) <= 64
    bot.handle_update(msg("/start " + "a" * 51))
    assert buttons(api.last(7))[0]["callback_data"] == "agree"


def test_old_skip_and_back_buttons_are_ignored(bot, api):
    onboard(bot)
    full_order(bot)
    bot.handle_update(msg("Барбер"))            # теперь вопрос 2
    n = len(api.calls)
    bot.handle_update(cb("skip:0"))              # кнопка от вопроса 1
    bot.handle_update(cb("back:0"))
    assert bot.store.get("u:7")["i"] == 1
    assert not [c for c in api.calls[n:] if c[0] == "sendMessage"]
    bot.handle_update(cb("skip:1"))
    assert bot.store.get("u:7")["i"] == 2


def test_album_on_last_question_does_not_lose_files(bot, api):
    onboard(bot)
    full_order(bot, "support")
    for _ in range(3):
        bot.handle_update(msg("ок"))
    first = msg(None, photo=[{"file_id": "1"}], media_group_id="g")
    bot.handle_update(first)                     # итог показан после первого фото
    assert "(файлов: 1)" in api.last(7)["text"]
    old_send = buttons(api.last(7))[0]["callback_data"]
    bot.handle_update(msg(None, photo=[{"file_id": "2"}], media_group_id="g"))
    bot.handle_update(msg(None, photo=[{"file_id": "3"}], media_group_id="g"))
    bot.handle_update(cb(old_send))              # нажали на устаревший итог
    assert not api.sent(ADMIN)
    assert "(файлов: 3)" in api.last(7)["text"]
    bot.handle_update(cb(buttons(api.last(7))[0]["callback_data"]))
    assert len(api.sent(ADMIN, "forwardMessage")) == 3


def test_duplicate_update_is_ignored(bot, api):
    onboard(bot)
    full_order(bot, "support")
    for _ in range(4):
        bot.handle_update(msg("ок"))
    send = cb("send:0")
    send["update_id"] = 500
    bot.handle_update(send)
    bot.handle_update(send)                      # Telegram повторил апдейт после таймаута
    assert len(api.sent(ADMIN)) == 2             # шапка и ответы, один раз
    older = cb("send:0")
    older["update_id"] = 499
    bot.handle_update(older)
    assert len(api.sent(ADMIN)) == 2


def test_admin_chat_compare_tolerates_string(bot, api):
    onboard(bot)
    review(bot)
    pub = buttons(api.last(ADMIN))[0]
    bot.env.admin_chat_id = str(ADMIN)
    bot.handle_update(cb(pub["callback_data"], chat={"id": ADMIN, "type": "supergroup"}))
    assert api.sent(CHANNEL)


def test_admin_chat_id_must_be_number():
    with pytest.raises(RuntimeError, match="числом"):
        Env(token="t", admin_chat_id="@group").check()


def test_set_webhook_limits_connections(monkeypatch):
    import manage

    calls = []

    class Api:
        def __init__(self, token):
            pass

        def call(self, method, **params):
            calls.append((method, params))

    monkeypatch.setattr(manage, "TelegramApi", Api)
    for k, v in (("BOT_TOKEN", "t"), ("ADMIN_CHAT_ID", "-1"), ("WEBHOOK_SECRET", "s")):
        monkeypatch.setenv(k, v)
    manage.main(["manage.py", "set-webhook", "https://example.ru/f"])
    method, params = calls[0]
    assert method == "setWebhook" and params["max_connections"] == 1
    assert params["secret_token"] == "s"


def test_update_id_reset_after_long_silence_is_not_dropped(bot, api):
    t = [1000]
    bot._now = lambda: t[0]
    first = msg("/start")
    first["update_id"] = 900000
    bot.handle_update(first)
    n = len(api.calls)
    t[0] += 3600                                  # тот же час: меньший номер считаем повтором
    low = msg("/start")
    low["update_id"] = 5
    bot.handle_update(low)
    assert len(api.calls) == n
    t[0] += 8 * 86400                             # неделя тишины, Telegram начал нумерацию заново
    bot.handle_update(low)
    assert len(api.calls) > n
    assert bot.store.get("last_update")["id"] == 5
