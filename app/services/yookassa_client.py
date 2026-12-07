"""Клиент API ЮKassa v3 (платежи и возвраты).

Документация: https://yookassa.ru/developers/api
Авторизация: HTTP Basic, логин — shopId, пароль — секретный ключ магазина.
Каждый POST идёт с заголовком Idempotence-Key: повтор с тем же ключом не создаёт второй платёж/возврат.

Уведомления (webhook) ЮKassa не подписывает, поэтому мы не доверяем телу уведомления:
берём из него только id объекта и запрашиваем актуальное состояние через API.
"""

import base64
import json
import logging
import uuid
from typing import Any
from urllib import error, request

from app.core.config import Settings

logger = logging.getLogger(__name__)


class YooKassaError(Exception):
    pass


def money(kopecks: int) -> dict[str, str]:
    return {"value": f"{kopecks // 100}.{kopecks % 100:02d}", "currency": "RUB"}


def to_kopecks(amount: dict[str, Any] | None) -> int:
    """{"value": "1500.00", "currency": "RUB"} -> 150000. Не рубли — 0 (не совпадёт с суммой платежа)."""
    if not amount or str(amount.get("currency") or "") != "RUB":
        return 0
    rub, _, kop = str(amount.get("value") or "0").partition(".")
    return int(rub or 0) * 100 + int((kop + "00")[:2])


class YooKassaClient:
    def __init__(self, settings: Settings) -> None:
        self.shop_id = settings.yookassa_shop_id.strip()
        self.secret_key = settings.yookassa_secret_key.strip()
        self.base_url = settings.yookassa_api_url.rstrip("/")

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None, idempotence_key: str | None = None) -> dict[str, Any]:
        auth = base64.b64encode(f"{self.shop_id}:{self.secret_key}".encode()).decode()
        headers = {"Authorization": f"Basic {auth}", "Content-Type": "application/json"}
        if method == "POST":
            headers["Idempotence-Key"] = idempotence_key or str(uuid.uuid4())
        req = request.Request(
            f"{self.base_url}/{path.lstrip('/')}",
            data=json.dumps(body or {}, ensure_ascii=False).encode("utf-8") if method == "POST" else None,
            headers=headers,
            method=method,
        )
        try:
            with request.urlopen(req, timeout=20) as resp:  # noqa: S310 — URL из настроек
                return json.loads(resp.read().decode("utf-8"))
        except error.HTTPError as exc:
            try:
                data = json.loads(exc.read().decode("utf-8"))
            except ValueError:
                data = {}
            logger.warning(
                "YooKassa %s %s -> HTTP %s: %s %s", method, path, exc.code, data.get("code"), data.get("description")
            )
            raise YooKassaError(str(data.get("description") or f"Ошибка платёжного сервиса (HTTP {exc.code})")) from exc
        except (error.URLError, TimeoutError, ValueError) as exc:
            logger.exception("YooKassa %s %s: сетевая ошибка", method, path)
            raise YooKassaError("Платёжный сервис временно недоступен, попробуйте позже") from exc

    def create_payment(self, body: dict[str, Any], idempotence_key: str) -> dict[str, Any]:
        return self._call("POST", "/payments", body, idempotence_key)

    def get_payment(self, payment_id: str) -> dict[str, Any]:
        return self._call("GET", f"/payments/{payment_id}")

    def create_refund(self, body: dict[str, Any], idempotence_key: str) -> dict[str, Any]:
        return self._call("POST", "/refunds", body, idempotence_key)

    def get_refund(self, refund_id: str) -> dict[str, Any]:
        return self._call("GET", f"/refunds/{refund_id}")
