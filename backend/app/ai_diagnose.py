"""Jedno minimalne wywołanie modelu. Nie wypisuje tokenu."""

from __future__ import annotations

from app.ai import AiError, ai_available, chat_completion, disabled_reason


def main() -> None:
    if not ai_available():
        raise SystemExit(f"AI wyłączone: {disabled_reason()}")
    try:
        result = chat_completion([{"role": "user", "content": "Odpowiedz jednym słowem: ok"}], max_tokens=32)
    except AiError as exc:
        raise SystemExit(f"błąd {exc.status_code}: {exc}") from exc
    print(f"ok model={result['model']} odpowiedz={(result['text'] or '')[:80]}")


if __name__ == "__main__":
    main()
