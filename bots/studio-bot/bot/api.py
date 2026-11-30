"""Тонкий клиент Telegram Bot API. Токен нигде не попадает в сообщения об ошибках."""
import requests


class TelegramError(Exception):
    pass


class TelegramApi:
    def __init__(self, token, session=None, base="https://api.telegram.org"):
        self._token = token
        self._base = base
        self._session = session or requests.Session()

    def call(self, method, _timeout=30, **params):
        url = f"{self._base}/bot{self._token}/{method}"
        try:
            r = self._session.post(url, json=params, timeout=_timeout)
        except requests.RequestException as e:
            # у requests в тексте ошибки бывает URL с токеном, поэтому берём только тип
            raise TelegramError(f"{method}: сеть недоступна ({type(e).__name__})") from None
        try:
            data = r.json()
        except ValueError:
            raise TelegramError(f"{method}: ответ не JSON, HTTP {r.status_code}") from None
        if not data.get("ok"):
            raise TelegramError(f"{method}: {data.get('description')}")
        return data["result"]
