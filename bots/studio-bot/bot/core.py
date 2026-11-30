"""Сценарий бота: согласие, меню, заявка, отзывы. Telegram и хранилище подставляются снаружи."""
import html
import logging
import re
import time
import uuid

from .api import TelegramError

log = logging.getLogger("studio_bot")

SOURCE_RE = re.compile(r"^[A-Za-z0-9_-]{1,50}$")
FILE_KINDS = ("photo", "document", "video", "audio", "voice", "video_note")
KEEP = ("consent", "consent_at", "source")  # что остаётся в состоянии после завершения сценария
MAX_TEXT = 2000
CHUNK = 4000


def btn(label, data=None, url=None):
    b = {"text": label}
    if url:
        b["url"] = url
    else:
        b["callback_data"] = data
    return b


class StudioBot:
    def __init__(self, api, store, settings, env, now=None):
        self.api = api
        self.store = store
        self.s = settings
        self.env = env
        self.texts = settings["texts"]
        self.services = {s["id"]: s for s in settings["services"]}
        self._now = now or time.time

    # ---------- вспомогательное ----------

    def t(self, key, **kw):
        text = self.texts[key].replace("{studio_name}", self.s["studio_name"])
        for k, v in kw.items():
            text = text.replace("{" + k + "}", str(v))
        return text.strip()

    def send(self, chat_id, text, rows=None, parse_mode=None):
        p = {"chat_id": chat_id, "text": text}
        if rows:
            p["reply_markup"] = {"inline_keyboard": rows}
        if parse_mode:
            p["parse_mode"] = parse_mode
        return self.api.call("sendMessage", **p)

    def _load(self, uid):
        return self.store.get(f"u:{uid}") or {}

    def _save(self, uid, state):
        self.store.set(f"u:{uid}", state)

    @staticmethod
    def _reset(state):
        return {k: state[k] for k in KEEP if k in state}

    def _menu(self, chat_id, text=None):
        rows = [
            [btn(self.t("btn_order"), "order"), btn(self.t("btn_review"), "review")],
            [btn(self.t("btn_reviews"), "reviews"), btn(self.t("btn_contact"), "contact")],
        ]
        self.send(chat_id, text or self.t("menu"), rows)

    def _ask_consent(self, chat_id, text=None, source=None):
        # до согласия ничего не сохраняем, источник едет в самой кнопке
        data = "agree:" + source if source else "agree"
        rows = [[btn(self.t("consent_button"), data)]]
        if self.env.privacy_url:
            rows.append([btn(self.t("policy_button"), url=self.env.privacy_url)])
        self.send(chat_id, text or self.t("welcome"), rows)

    @staticmethod
    def _who(user):
        name = " ".join(x for x in (user.get("first_name"), user.get("last_name")) if x) or "без имени"
        return name, user.get("username")

    # ---------- вход ----------

    def handle_update(self, update):
        # повтор того же апдейта (Telegram шлёт его снова, если не дождался ответа) не обрабатываем
        uid = update.get("update_id")
        if isinstance(uid, int):
            now = self._now()
            last = self.store.get("last_update")
            # после недели тишины Telegram может выбрать новый update_id меньше прежнего,
            # поэтому «старым» считаем только номер не больше последнего и не старше суток
            if last and uid <= last["id"] and now - last.get("ts", 0) < 86400:
                return
            self.store.set("last_update", {"id": uid, "ts": now})
        if "callback_query" in update:
            self._on_callback(update["callback_query"])
        elif "message" in update:
            self._on_message(update["message"])

    def _on_message(self, m):
        chat = m.get("chat") or {}
        user = m.get("from") or {}
        if chat.get("type") != "private" or not user.get("id"):
            return
        uid, chat_id = user["id"], chat["id"]
        text = (m.get("text") or m.get("caption") or "").strip()

        if text.startswith("/start"):
            parts = text.split(maxsplit=1)
            return self._start(uid, chat_id, parts[1].strip() if len(parts) > 1 else "")
        state = self._load(uid)
        if text in ("/menu", "/cancel"):
            if not state.get("consent"):
                return self._ask_consent(chat_id)
            self._save(uid, self._reset(state))
            return self._menu(chat_id)
        if not state.get("consent"):
            return self._ask_consent(chat_id, self.t("consent_required"))

        mode = state.get("mode")
        if mode in ("order", "confirm"):
            self._order_answer(uid, chat_id, m, text, state)
        elif mode == "rev_text":
            self._review_text(uid, chat_id, m, text, state)
        elif mode == "rev_rating":
            self._rating_prompt(chat_id)
        else:
            self._menu(chat_id, self.t("unknown"))

    def _start(self, uid, chat_id, param):
        state = self._load(uid)
        source = param if param and SOURCE_RE.match(param) else None
        if not state.get("consent"):
            return self._ask_consent(chat_id, source=source)
        if source:
            state["source"] = source
        self._save(uid, self._reset(state))
        self._menu(chat_id)

    def _on_callback(self, cq):
        data = cq.get("data") or ""
        msg = cq.get("message") or {}
        chat = msg.get("chat") or {}
        user = cq.get("from") or {}
        chat_id = chat.get("id")
        if data.startswith(("pub:", "rej:")):
            return self._moderate(cq, data, msg, chat_id)
        self._answer(cq)
        if chat.get("type") != "private" or not user.get("id"):
            return
        uid = user["id"]
        state = self._load(uid)
        # убрать кнопки у нажатого сообщения, чтобы на них не нажимали второй раз
        try:
            self.api.call("editMessageReplyMarkup", chat_id=chat_id, message_id=msg.get("message_id"),
                          reply_markup={"inline_keyboard": []})
        except TelegramError:
            pass

        if data == "agree" or data.startswith("agree:"):
            if data.startswith("agree:") and SOURCE_RE.match(data[6:]):
                state["source"] = data[6:]
            state["consent"] = True
            state["consent_at"] = int(self._now())
            self._save(uid, state)
            return self._menu(chat_id, self.t("consent_ok") + "\n\n" + self.t("menu"))
        if not state.get("consent"):
            return self._ask_consent(chat_id, self.t("consent_required"))

        mode = state.get("mode")
        if data == "menu":
            self._save(uid, self._reset(state))
            self._menu(chat_id)
        elif data == "order":
            self._choose_service(uid, chat_id, state)
        elif data.startswith("svc:") and data[4:] in self.services:
            state = self._reset(state)
            state.update(mode="order", svc=data[4:], i=0, answers=[], last_group=None)
            self._save(uid, state)
            self.send(chat_id, self.t("order_hint"))
            self._ask(chat_id, state)
        elif data.startswith(("skip:", "back:", "send:")) and not self._fresh(data, state, chat_id):
            pass  # кнопка от прошлого вопроса или прошлой версии итога
        elif data.startswith("skip:") and mode == "order":
            state["answers"].append({"text": None, "files": []})
            state["i"] += 1
            state["last_group"] = None
            self._save(uid, state)
            self._ask(chat_id, state)
        elif data.startswith("back:") and mode in ("order", "confirm"):
            if state["i"] == 0:
                self._choose_service(uid, chat_id, state)
            else:
                state["answers"].pop()
                state["i"] -= 1
                state["mode"] = "order"
                state["last_group"] = None
                self._save(uid, state)
                self._ask(chat_id, state)
        elif data.startswith("send:") and mode == "confirm":
            self._submit_order(uid, chat_id, user, state)
        elif data == "cancel":
            self._save(uid, self._reset(state))
            self._menu(chat_id, self.t("order_cancelled"))
        elif data == "review":
            self._save(uid, {**self._reset(state), "mode": "rev_rating"})
            self._rating_prompt(chat_id)
        elif data.startswith("rate:") and mode == "rev_rating" and data[5:] in "12345" and len(data) == 6:
            self._save(uid, {**self._reset(state), "mode": "rev_text", "rating": int(data[5:])})
            self.send(chat_id, self.t("review_text"))
        elif data == "reviews":
            if self.env.reviews_channel_url:
                self.send(chat_id, self.t("reviews_open"),
                          [[btn(self.t("btn_reviews_open"), url=self.env.reviews_channel_url)],
                           [btn(self.t("btn_menu"), "menu")]])
            else:
                self.send(chat_id, self.t("reviews_missing"), [[btn(self.t("btn_menu"), "menu")]])
        elif data == "contact":
            self.send(chat_id, self.t("contact"), [[btn(self.t("btn_menu"), "menu")]])

    def _fresh(self, data, state, chat_id):
        """Кнопка актуальна, если номер в ней совпадает с текущим вопросом (для send: с числом файлов)."""
        kind, _, num = data.partition(":")
        if kind == "send":
            ok = num == str(self._file_count(state))
            if not ok and state.get("mode") == "confirm":
                # файлы альбома дошли после итога: показываем итог заново, уже с правильным числом
                self._confirm(chat_id, state)
            return ok
        return num == str(state.get("i"))

    def _answer(self, cq, text=None, alert=False):
        try:
            p = {"callback_query_id": cq.get("id")}
            if text:
                p.update(text=text, show_alert=alert)
            self.api.call("answerCallbackQuery", **p)
        except TelegramError:
            pass

    # ---------- заявка ----------

    def _choose_service(self, uid, chat_id, state):
        self._save(uid, {**self._reset(state), "mode": "choose_service"})
        rows = [[btn(svc["title"], "svc:" + sid)] for sid, svc in self.services.items()]
        rows.append([btn(self.t("btn_menu"), "menu")])
        self.send(chat_id, self.t("choose_service"), rows)

    def _ask(self, chat_id, state):
        qs = self.services[state["svc"]]["questions"]
        i = state["i"]
        if i >= len(qs):
            return self._confirm(chat_id, state)
        text = self.t("question", n=i + 1, total=len(qs), ask=qs[i]["ask"])
        self.send(chat_id, text, [[btn(self.t("btn_back"), f"back:{i}"), btn(self.t("btn_skip"), f"skip:{i}")]])

    def _order_answer(self, uid, chat_id, m, text, state):
        gid = m.get("media_group_id")
        has_file = any(k in m for k in FILE_KINDS)
        answers = state.get("answers") or []
        # остальные файлы альбома приходят отдельными сообщениями: добавляем к тому же ответу
        if gid and gid == state.get("last_group") and answers:
            if has_file and self._file_count(state) < self.s["max_files"]:
                answers[-1]["files"].append(m["message_id"])
            if text and not answers[-1]["text"]:
                answers[-1]["text"] = text[:MAX_TEXT]
            self._save(uid, state)
            return
        if state.get("mode") == "confirm":
            return self._confirm(chat_id, state, self.t("confirm_hint"))
        if not text and not has_file:
            return self.send(chat_id, self.t("need_content"))
        if has_file and self._file_count(state) >= self.s["max_files"]:
            self.send(chat_id, self.t("files_limit", max=self.s["max_files"]))
            has_file = False
            if not text:
                return
        answers.append({"text": text[:MAX_TEXT] or None, "files": [m["message_id"]] if has_file else []})
        state["answers"] = answers
        state["i"] += 1
        state["last_group"] = gid
        self._save(uid, state)
        self._ask(chat_id, state)

    @staticmethod
    def _file_count(state):
        return sum(len(a["files"]) for a in state.get("answers", []))

    def _summary_lines(self, state):
        qs = self.services[state["svc"]]["questions"]
        lines = []
        for q, a in zip(qs, state["answers"]):
            line = f"{q['label']}: {a['text'] or self.t('summary_skipped')}"
            if a["files"]:
                line += " " + self.t("summary_files", n=len(a["files"]))
            lines.append(line)
        return lines

    def _confirm(self, chat_id, state, head=None):
        state["mode"] = "confirm"
        self._save_state_for(chat_id, state)
        title = self.services[state["svc"]]["title"]
        text = (head + "\n\n" if head else "") + f"{self.t('summary_title')}\n{title}\n\n" + "\n".join(self._summary_lines(state))
        self.send(chat_id, text[:CHUNK], [
            [btn(self.t("btn_send"), f"send:{self._file_count(state)}")],
            [btn(self.t("btn_back"), f"back:{state['i']}"), btn(self.t("btn_cancel"), "cancel")],
        ])

    def _save_state_for(self, chat_id, state):
        # в личном чате id чата равен id пользователя
        self._save(chat_id, state)

    def _submit_order(self, uid, chat_id, user, state):
        svc = self.services[state["svc"]]
        name, username = self._who(user)
        source = state.get("source")
        source_label = self.s["sources"].get(source, source) if source else self.t("admin_source_none")
        nfiles = self._file_count(state)
        header = [
            html.escape(self.t("admin_order_title")),
            f"{html.escape(self.t('admin_service'))}: {html.escape(svc['title'])}",
            f"{html.escape(self.t('admin_from'))}: {html.escape(name)}" + (f", @{html.escape(username)}" if username else ""),
            f"{html.escape(self.t('admin_profile'))}: "
            f'<a href="tg://user?id={int(user["id"])}">{html.escape(self.t("admin_profile_link"))}</a>',
            f"{html.escape(self.t('admin_source'))}: {html.escape(str(source_label))}",
        ]
        if nfiles:
            header.append(f"{html.escape(self.t('admin_files'))}: {nfiles}")
        try:
            self.send(self.env.admin_chat_id, "\n".join(header), parse_mode="HTML")
            body = "\n".join(self._summary_lines(state))
            for i in range(0, len(body), CHUNK):
                self.send(self.env.admin_chat_id, body[i:i + CHUNK])
        except TelegramError as e:
            log.error("заявка не ушла в админ-чат: %s", e)
            return self.send(chat_id, self.t("order_failed"),
                             [[btn(self.t("btn_send"), f"send:{self._file_count(state)}")], [btn(self.t("btn_cancel"), "cancel")]])
        for a in state["answers"]:
            for mid in a["files"]:
                try:
                    self.api.call("forwardMessage", chat_id=self.env.admin_chat_id, from_chat_id=chat_id, message_id=mid)
                except TelegramError as e:
                    log.error("файл не переслан: %s", e)
        self._save(uid, self._reset(state))
        self._menu(chat_id, self.t("order_sent"))

    # ---------- отзывы ----------

    def _rating_prompt(self, chat_id):
        rows = [[btn(str(n), f"rate:{n}") for n in range(1, 6)], [btn(self.t("btn_menu"), "menu")]]
        self.send(chat_id, self.t("review_rate"), rows)

    def _review_text(self, uid, chat_id, m, text, state):
        if not text:
            return self.send(chat_id, self.t("review_need_text"))
        rid = uuid.uuid4().hex[:10]
        name, username = self._who(m["from"])
        admin_text = "\n".join([
            self.t("admin_review_title"),
            self.t("admin_review_rating", rating=state["rating"]),
            f"{self.t('admin_review_from')}: {name}" + (f", @{username}" if username else ""),
            "",
            text[:MAX_TEXT],
        ])
        self.store.set(f"rv:{rid}", {"rating": state["rating"], "text": text[:MAX_TEXT]})
        try:
            self.send(self.env.admin_chat_id, admin_text,
                      [[btn(self.t("btn_publish"), "pub:" + rid), btn(self.t("btn_reject"), "rej:" + rid)]])
        except TelegramError as e:
            log.error("отзыв не ушёл в админ-чат: %s", e)
            self.store.delete(f"rv:{rid}")
            return self.send(chat_id, self.t("review_failed"))
        self._save(uid, self._reset(state))
        self._menu(chat_id, self.t("review_sent"))

    def _moderate(self, cq, data, msg, chat_id):
        if str(chat_id) != str(self.env.admin_chat_id):
            return self._answer(cq)
        action, rid = data.split(":", 1)
        review = self.store.get(f"rv:{rid}")
        if not review:
            return self._answer(cq, self.t("already_done"), True)
        if action == "pub":
            if not self.env.reviews_channel_id:
                return self._answer(cq, self.t("channel_missing"), True)
            try:
                self.send(self.env.reviews_channel_id,
                          self.t("review_channel_post", rating=review["rating"], text=review["text"]))
            except TelegramError as e:
                log.error("отзыв не опубликован: %s", e)
                return self._answer(cq, self.t("channel_failed"), True)
            status = self.t("status_published")
        else:
            status = self.t("status_rejected")
        self.store.delete(f"rv:{rid}")
        self._answer(cq)
        try:
            self.api.call("editMessageText", chat_id=chat_id, message_id=msg.get("message_id"),
                          text=(msg.get("text") or "") + "\n\n" + status, reply_markup={"inline_keyboard": []})
        except TelegramError:
            pass
