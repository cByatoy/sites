"""Переменные окружения и файл настроек settings.yaml."""
import os
import re
from dataclasses import dataclass

import yaml

# Все тексты, которые бот берёт из settings.yaml. Если какого-то нет, бот не стартует и говорит, какого.
REQUIRED_TEXTS = [
    "welcome", "consent_button", "policy_button", "consent_ok", "consent_required",
    "menu", "btn_order", "btn_review", "btn_reviews", "btn_contact", "btn_menu",
    "choose_service", "btn_back", "btn_skip", "btn_send", "btn_cancel",
    "order_hint", "question", "need_content", "files_limit",
    "summary_title", "summary_skipped", "summary_files", "confirm_hint",
    "order_sent", "order_failed", "order_cancelled",
    "review_rate", "review_text", "review_need_text", "review_sent", "review_failed",
    "reviews_open", "btn_reviews_open", "reviews_missing", "contact", "unknown",
    "admin_order_title", "admin_service", "admin_from", "admin_profile", "admin_profile_link",
    "admin_source", "admin_source_none", "admin_files",
    "admin_review_title", "admin_review_rating", "admin_review_from",
    "btn_publish", "btn_reject", "status_published", "status_rejected",
    "already_done", "channel_missing", "channel_failed", "review_channel_post",
]


def _chat_id(value):
    value = (value or "").strip()
    if not value:
        return None
    return int(value) if value.lstrip("-").isdigit() else value


@dataclass
class Env:
    token: str = ""
    admin_chat_id: object = None
    reviews_channel_id: object = None
    reviews_channel_url: str = ""
    privacy_url: str = ""
    webhook_secret: str = ""

    @classmethod
    def from_environ(cls, environ=None):
        e = os.environ if environ is None else environ
        return cls(
            token=e.get("BOT_TOKEN", "").strip(),
            admin_chat_id=_chat_id(e.get("ADMIN_CHAT_ID")),
            reviews_channel_id=_chat_id(e.get("REVIEWS_CHANNEL_ID")),
            reviews_channel_url=e.get("REVIEWS_CHANNEL_URL", "").strip(),
            privacy_url=e.get("PRIVACY_URL", "").strip(),
            webhook_secret=e.get("WEBHOOK_SECRET", "").strip(),
        )

    def check(self):
        missing = [n for n, v in (("BOT_TOKEN", self.token), ("ADMIN_CHAT_ID", self.admin_chat_id)) if not v]
        if missing:
            raise RuntimeError("Не заданы переменные окружения: " + ", ".join(missing))
        if not isinstance(self.admin_chat_id, int):
            raise RuntimeError("ADMIN_CHAT_ID должен быть числом (у группы оно со знаком минус), а не @username")


def load_settings(path):
    with open(path, encoding="utf-8") as f:
        s = yaml.safe_load(f) or {}
    texts = s.get("texts") or {}
    for key in REQUIRED_TEXTS:
        if not isinstance(texts.get(key), str) or not texts[key].strip():
            raise ValueError(f"settings.yaml: нет текста texts.{key}")
    s.setdefault("studio_name", "STUDIO_NAME")
    s["sources"] = s.get("sources") or {}
    s["max_files"] = int(s.get("max_files", 10))
    services = s.get("services")
    if not isinstance(services, list) or not services:
        raise ValueError("settings.yaml: список services пуст")
    seen = set()
    for svc in services:
        sid = svc.get("id")
        if not isinstance(sid, str) or not re.fullmatch(r"[a-z0-9_]{1,20}", sid):
            raise ValueError(f"settings.yaml: id услуги {sid!r} должен быть латиницей, цифрами или _, до 20 знаков")
        if sid in seen:
            raise ValueError(f"settings.yaml: id услуги {sid!r} повторяется")
        seen.add(sid)
        if not svc.get("title"):
            raise ValueError(f"settings.yaml: у услуги {sid} нет title")
        qs = svc.get("questions")
        if not isinstance(qs, list) or not qs:
            raise ValueError(f"settings.yaml: у услуги {sid} нет вопросов")
        for q in qs:
            if not q.get("ask"):
                raise ValueError(f"settings.yaml: у вопроса услуги {sid} нет текста ask")
            q.setdefault("label", q["ask"][:40])
    return s
