"""Проверка ключа языковой модели: python -m scripts.llm_ping (из корня проекта).

Ключ берётся из .env (LLM_API_KEY) и на экран не выводится.
"""

import sys
import time

from app.core.config import Settings
from app.services.llm_client import LLMClient, LLMError


def main() -> int:
    settings = Settings()
    client = LLMClient(settings)
    if not client.enabled:
        print("LLM_API_KEY не задан в .env")
        return 1
    key = client.api_key
    print(f"Адрес:  {client.base_url}\nМодель: {client.model}\nКлюч:   {key[:3]}…{key[-4:]} ({len(key)} символов)")
    started = time.monotonic()
    try:
        result = client.chat(
            [{"role": "user", "content": "Ответь одним коротким предложением: какая ты модель?"}]
        )
    except LLMError as exc:
        print(f"ОШИБКА: {exc}")
        return 2
    print(f"Ответ ({time.monotonic() - started:.1f} с): {result['text'].strip()}")
    print(f"Модель в ответе: {result['model']}\nТокены: {result['usage']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
