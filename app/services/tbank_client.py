"""Клиент интернет-эквайринга Т-Банка (API v2: Init, GetQr, GetState, Cancel).

Документация: https://developer.tbank.ru/eacq/api
Подпись (Token): SHA-256 от конкатенации значений корневых скалярных параметров запроса
плюс Password, отсортированных по имени ключа. Вложенные объекты (Receipt, DATA) не участвуют.
"""

import hashlib
import hmac
import json
import logging
from typing import Any
from urllib import error, request

from app.core.config import Settings

logger = logging.getLogger(__name__)


class TBankError(Exception):
    pass


def _token_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def make_token(params: dict[str, Any], password: str) -> str:
    data = {
        k: v
        for k, v in params.items()
        if k != "Token" and v is not None and not isinstance(v, (dict, list))
    }
    data["Password"] = password
    raw = "".join(_token_value(data[k]) for k in sorted(data))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class TBankClient:
    def __init__(self, settings: Settings) -> None:
        self.terminal_key = settings.tbank_terminal_key.strip()
        self.password = settings.tbank_password.strip()
        self.base_url = settings.tbank_api_url.rstrip("/")

    def verify_notification(self, payload: dict[str, Any]) -> bool:
        token = str(payload.get("Token") or "")
        if not token or str(payload.get("TerminalKey") or "") != self.terminal_key:
            return False
        return hmac.compare_digest(make_token(payload, self.password), token.lower())

    def _call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        body = {"TerminalKey": self.terminal_key, **params}
        body["Token"] = make_token(body, self.password)
        req = request.Request(
            f"{self.base_url}/{method}",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with request.urlopen(req, timeout=20) as resp:  # noqa: S310 — URL из настроек
                data = json.loads(resp.read().decode("utf-8"))
        except (error.URLError, TimeoutError, ValueError) as exc:
            logger.exception("T-Bank %s: сетевая ошибка", method)
            raise TBankError("Платёжный сервис временно недоступен, попробуйте позже") from exc
        if not data.get("Success"):
            logger.warning(
                "T-Bank %s error %s: %s %s", method, data.get("ErrorCode"), data.get("Message"), data.get("Details")
            )
            raise TBankError(str(data.get("Message") or data.get("Details") or f"Ошибка платежа ({data.get('ErrorCode')})"))
        return data

    def init(self, **params: Any) -> dict[str, Any]:
        return self._call("Init", params)

    def get_qr(self, payment_id: str, data_type: str = "PAYLOAD") -> str:
        return str(self._call("GetQr", {"PaymentId": payment_id, "DataType": data_type}).get("Data") or "")

    def get_state(self, payment_id: str) -> str:
        return str(self._call("GetState", {"PaymentId": payment_id}).get("Status") or "")

    def cancel(self, payment_id: str) -> str:
        return str(self._call("Cancel", {"PaymentId": payment_id}).get("Status") or "")
