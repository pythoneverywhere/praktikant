"""Клиент языковой модели через OpenAI-совместимый API (/chat/completions).

Провайдер не зашит в код: адрес, ключ и модель берутся из настроек (LLM_BASE_URL, LLM_API_KEY, LLM_MODEL).
Так же подключаются Gemini (через совместимый шлюз), YandexGPT, GigaChat и другие.

ВАЖНО: персональные данные (ФИО, телефоны, email, паспорт и т. п.) в модель не отправляются.
Запросы к модели делаются только через app/practice/ai.py: там текст проходит маскировку (app/practice/masking.py).
"""

import json
import logging
import re
from typing import Any
from urllib import error, request

from app.core.config import Settings

logger = logging.getLogger(__name__)


class LLMError(Exception):
    pass


class LLMClient:
    def __init__(self, settings: Settings) -> None:
        self.api_key = settings.llm_api_key.strip()
        self.base_url = settings.llm_base_url.rstrip("/")
        self.model = settings.llm_model.strip()
        self.timeout = settings.llm_timeout_seconds
        self.reasoning_effort = settings.llm_reasoning_effort.strip()

    def _open(self, req: request.Request) -> dict[str, Any]:
        # Один повтор при обрыве соединения; HTTP-ошибки не повторяем.
        for attempt in (1, 2):
            try:
                with request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310 — URL из настроек
                    return json.loads(resp.read().decode("utf-8"))
            except error.HTTPError:
                raise
            except (error.URLError, TimeoutError) as exc:
                # Таймаут не повторяем: пользователь и так ждал весь срок.
                timed_out = isinstance(exc, TimeoutError) or "timed out" in str(exc)
                if attempt == 2 or timed_out:
                    raise
                logger.info("LLM: сетевой сбой, повтор: %s", exc)
        raise AssertionError("unreachable")

    @property
    def enabled(self) -> bool:
        return bool(self.api_key and self.base_url and self.model)

    def chat(self, messages: list[dict[str, str]], temperature: float = 0.3, max_tokens: int | None = None) -> dict[str, Any]:
        """Возвращает {"text": ответ модели, "usage": {...}, "model": ...}."""
        if not self.enabled:
            raise LLMError("ИИ не настроен: задайте LLM_API_KEY, LLM_BASE_URL и LLM_MODEL")
        body: dict[str, Any] = {"model": self.model, "messages": messages, "temperature": temperature}
        if max_tokens:
            body["max_tokens"] = max_tokens
        # «low» у Gemini через шлюз отключает скрытые размышления: ответ быстрее и в разы дешевле.
        if self.reasoning_effort:
            body["reasoning_effort"] = self.reasoning_effort
        req = request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            # Свой User-Agent: Cloudflare у части шлюзов отвечает 403 (error 1010) на стандартный Python-urllib.
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "User-Agent": "praktikant-llm-client/1.0",
            },
            method="POST",
        )
        try:
            data = self._open(req)
        except error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:500]
            logger.warning("LLM HTTP %s: %s", exc.code, detail)
            raise LLMError(f"HTTP {exc.code}: {detail}") from exc
        except (error.URLError, TimeoutError, ValueError) as exc:
            logger.warning("LLM: сетевая ошибка: %s", exc)
            raise LLMError(f"Сервис ИИ недоступен: {exc}") from exc
        try:
            text = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"Неожиданный ответ сервиса ИИ: {str(data)[:500]}") from exc
        return {"text": text or "", "usage": data.get("usage") or {}, "model": data.get("model") or self.model}


def parse_json_reply(text: str) -> Any:
    """Достаёт JSON из ответа модели (в т. ч. обёрнутый в ```json … ```)."""
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", cleaned, re.DOTALL)
    if fence:
        cleaned = fence.group(1).strip()
    try:
        return json.loads(cleaned)
    except ValueError:
        start = min((i for i in (cleaned.find("{"), cleaned.find("[")) if i >= 0), default=-1)
        end = max(cleaned.rfind("}"), cleaned.rfind("]"))
        if start >= 0 and end > start:
            try:
                return json.loads(cleaned[start : end + 1])
            except ValueError:
                pass
    raise LLMError("Сервис ИИ вернул ответ не в формате JSON")
