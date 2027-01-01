"""Wypisuje modele bramki AI i ich ceny. Nie drukuje tokenu."""

from __future__ import annotations

from app.ai import AiError, list_models


def main() -> None:
    try:
        payload = list_models()
    except AiError as exc:
        raise SystemExit(str(exc)) from exc
    print(f"base_url={payload['base_url']}")
    for item in payload["models"]:
        print(
            f"{item.get('id')}\tenabled={item.get('enabled')}\t"
            f"input={item.get('input_price')}\toutput={item.get('output_price')}\t"
            f"reason={item.get('unavailable_reason') or ''}"
        )


if __name__ == "__main__":
    main()
