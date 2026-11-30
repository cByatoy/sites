"""Хранилище состояния диалога: ключ -> JSON.

MemoryStore: для локальной проверки (long polling), пропадает при перезапуске.
YdbStore: Yandex Database serverless, для облачной функции.
"""
import json
import os

TABLE = "studio_bot_kv"


class MemoryStore:
    def __init__(self):
        self._d = {}

    def get(self, key):
        v = self._d.get(key)
        return json.loads(v) if v else None

    def set(self, key, value):
        self._d[key] = json.dumps(value, ensure_ascii=False)

    def delete(self, key):
        self._d.pop(key, None)


class YdbStore:
    def __init__(self, endpoint, database):
        import ydb  # импорт здесь, чтобы тесты и polling работали без ydb

        self._ydb = ydb
        self._driver = ydb.Driver(
            endpoint=endpoint,
            database=database,
            credentials=ydb.iam.MetadataUrlCredentials(),  # сервисный аккаунт функции
        )
        self._driver.wait(fail_fast=True, timeout=10)
        self._pool = ydb.QuerySessionPool(self._driver)
        self._pool.execute_with_retries(
            f"CREATE TABLE IF NOT EXISTS {TABLE} (k Utf8, v Utf8, PRIMARY KEY (k));"
        )

    def _utf8(self, value):
        return (value, self._ydb.PrimitiveType.Utf8)

    def get(self, key):
        rs = self._pool.execute_with_retries(
            f"DECLARE $k AS Utf8; SELECT v FROM {TABLE} WHERE k = $k;",
            {"$k": self._utf8(key)},
        )
        rows = rs[0].rows
        return json.loads(rows[0]["v"]) if rows else None

    def set(self, key, value):
        self._pool.execute_with_retries(
            f"DECLARE $k AS Utf8; DECLARE $v AS Utf8; UPSERT INTO {TABLE} (k, v) VALUES ($k, $v);",
            {"$k": self._utf8(key), "$v": self._utf8(json.dumps(value, ensure_ascii=False))},
        )

    def delete(self, key):
        self._pool.execute_with_retries(
            f"DECLARE $k AS Utf8; DELETE FROM {TABLE} WHERE k = $k;",
            {"$k": self._utf8(key)},
        )


def make_store(environ=None):
    environ = os.environ if environ is None else environ
    if environ.get("YDB_ENDPOINT") and environ.get("YDB_DATABASE"):
        return YdbStore(environ["YDB_ENDPOINT"], environ["YDB_DATABASE"])
    if environ.get("STORE") == "memory":
        return MemoryStore()
    raise RuntimeError("Не заданы YDB_ENDPOINT и YDB_DATABASE (для локальной проверки: STORE=memory)")
