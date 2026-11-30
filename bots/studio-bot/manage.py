"""Локальные команды.

  python manage.py poll                  запуск long polling (для проверки на своём компьютере)
  python manage.py set-webhook <URL>     привязать бота к адресу облачной функции
  python manage.py delete-webhook        отвязать (нужно перед poll, poll делает это сам)
"""
import logging
import os
import sys

from bot.api import TelegramApi, TelegramError
from bot.config import Env, load_settings
from bot.core import StudioBot
from bot.store import make_store

ALLOWED = ["message", "callback_query"]


def load_dotenv(path=".env"):
    if not os.path.exists(path):
        return
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


def main(argv):
    load_dotenv()
    logging.basicConfig(level=logging.INFO)
    env = Env.from_environ()
    env.check()
    api = TelegramApi(env.token)
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "set-webhook" and len(argv) > 2:
        if not env.webhook_secret:
            sys.exit("Задайте WEBHOOK_SECRET")
        api.call("setWebhook", url=argv[2], secret_token=env.webhook_secret, allowed_updates=ALLOWED, max_connections=1)
        print("Webhook установлен")
    elif cmd == "delete-webhook":
        api.call("deleteWebhook")
        print("Webhook удалён")
    elif cmd == "poll":
        os.environ.setdefault("STORE", "memory")
        bot = StudioBot(api, make_store(), load_settings("settings.yaml"), env)
        api.call("deleteWebhook")
        print("Бот слушает. Остановить: Ctrl+C")
        offset = None
        while True:
            try:
                updates = api.call("getUpdates", _timeout=70, timeout=50, offset=offset, allowed_updates=ALLOWED)
            except TelegramError as e:
                logging.error("%s", e)
                continue
            for u in updates:
                offset = u["update_id"] + 1
                try:
                    bot.handle_update(u)
                except Exception:  # noqa: BLE001
                    logging.exception("ошибка обработки апдейта")
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv)
