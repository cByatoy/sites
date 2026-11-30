"""Точка входа для Yandex Cloud Functions: handler.handler (webhook Telegram)."""
import base64
import hmac
import json
import logging
import os

from bot.api import TelegramApi
from bot.config import Env, load_settings
from bot.core import StudioBot
from bot.store import make_store

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("studio_bot")

_bot = None


def build_bot(environ=None):
    environ = os.environ if environ is None else environ
    env = Env.from_environ(environ)
    env.check()
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "settings.yaml")
    return StudioBot(TelegramApi(env.token), make_store(environ), load_settings(path), env)


def handler(event, context=None, bot=None):
    global _bot
    secret = os.environ.get("WEBHOOK_SECRET", "")
    if not secret:
        return {"statusCode": 500, "body": "WEBHOOK_SECRET is not set"}
    headers = {str(k).lower(): v for k, v in (event.get("headers") or {}).items()}
    got = str(headers.get("x-telegram-bot-api-secret-token", ""))
    if not hmac.compare_digest(got.encode(), secret.encode()):
        return {"statusCode": 403, "body": "forbidden"}
    body = event.get("body") or "{}"
    if event.get("isBase64Encoded"):
        body = base64.b64decode(body).decode("utf-8")
    try:
        update = json.loads(body)
        if bot is None:
            _bot = _bot or build_bot()
            bot = _bot
        bot.handle_update(update)
    except Exception:  # noqa: BLE001  Telegram не должен получать ошибку и слать апдейт повторно
        log.exception("ошибка обработки апдейта")
    return {"statusCode": 200, "body": "ok"}
