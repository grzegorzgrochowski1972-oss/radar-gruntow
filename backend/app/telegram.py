"""Bot Telegrama: kod powiązania, treść okazji i odpytywanie getUpdates.

Odpytywanie jest w tym samym procesie co strona. Działa tylko wtedy, gdy
jest TELEGRAM_BOT_TOKEN i TELEGRAM_POLLING nie jest wyłączone. Gdy proces
śpi (darmowy Render po bezczynności), pętla też śpi. Telegram trzyma
nieodebrane aktualizacje, a kolejna pobudka procesu je odbiera. Nie ma
osobnego harmonogramu.
"""

from __future__ import annotations

import logging
import os
import re
import secrets
import threading
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP

import httpx

log = logging.getLogger(__name__)

LINK_CODE_MINUTES = 30
_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_USERNAME = re.compile(r"^[A-Za-z0-9_]{5,32}$")

_thread: threading.Thread | None = None
_thread_lock = threading.Lock()
_stop = threading.Event()
_username: str | None = None
_username_known = False


class TelegramError(RuntimeError):
    """Błąd rozmowy z Telegramem bez adresu żądania, żeby nie wypisać tokena."""


def bot_token() -> str:
    return os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()


def telegram_configured() -> bool:
    return bool(bot_token())


def polling_enabled() -> bool:
    if not telegram_configured():
        return False
    flag = os.environ.get("TELEGRAM_POLLING", "1").strip().lower()
    return flag not in {"0", "false", "no", "off"}


def new_link_code() -> str:
    return "".join(secrets.choice(_CODE_ALPHABET) for _ in range(8))


def link_expiry(now: datetime | None = None) -> datetime:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current + timedelta(minutes=LINK_CODE_MINUTES)


def start_payload(text: str | None) -> str | None:
    """Zwraca kod ze /start, pusty napis dla samego /start, albo None."""
    cleaned = (text or "").strip()
    if not cleaned:
        return None
    first, _, rest = cleaned.partition(" ")
    command = first.split("@", 1)[0].lower()
    if command != "/start":
        return None
    payload = rest.strip()
    if not payload:
        return ""
    return payload.split()[0]


def opportunity_message(
    *,
    teryt: str,
    asking_price_pln: float,
    discount_pct: float,
    asking_per_m2: float | None = None,
    median_per_m2: float | None = None,
) -> str:
    lines = [
        "Okazja · Ar — Radar gruntów",
        "",
        f"Działka: {teryt}",
        f"Cena ofertowa: {_pl_amount(asking_price_pln)} zł",
    ]
    if asking_per_m2 is not None:
        lines.append(f"Cena ofertowa za m²: {_pl_amount(asking_per_m2)} zł/m²")
    lines.append(f"Rabat względem mediany RCN: {_pl_amount(discount_pct)}%")
    if median_per_m2 is not None:
        lines.append(f"Mediana RCN: {_pl_amount(median_per_m2)} zł/m²")
    lines.extend(
        [
            "",
            "To jest orientacja z Rejestru Cen Nieruchomości, a nie operat szacunkowy.",
        ]
    )
    return "\n".join(lines)


def deep_link(username: str | None, code: str) -> str | None:
    if not username or not _USERNAME.match(username):
        return None
    return f"https://t.me/{username}?start={code}"


def link_instruction(has_link: bool) -> str:
    if has_link:
        return (
            "Otwórz bota i naciśnij Start. Ten jednorazowy kod powiąże czat z Twoim zapisem. "
            f"Kod wygasa po {LINK_CODE_MINUTES} minutach."
        )
    return (
        "Otwórz bota w Telegramie, naciśnij Start i wyślij ten kod. "
        "Kod jest jednorazowy i powiąże czat z Twoim zapisem. "
        f"Wygasa po {LINK_CODE_MINUTES} minutach."
    )


class TelegramClient:
    def __init__(self, token: str, transport: httpx.BaseTransport | None = None, timeout: float = 40):
        self._timeout = timeout
        self._http = httpx.Client(
            transport=transport,
            timeout=timeout,
            base_url=f"https://api.telegram.org/bot{token}/",
        )

    def close(self) -> None:
        self._http.close()

    def get_me(self) -> dict:
        return self._call("getMe", timeout=5)

    def get_chat(self, chat_id: int) -> dict:
        result = self._call("getChat", json={"chat_id": chat_id}, timeout=8)
        return result if isinstance(result, dict) else {}

    def send_message(self, chat_id: int, text: str) -> dict:
        return self._call("sendMessage", json={"chat_id": chat_id, "text": text})

    def get_updates(self, offset: int | None = None, timeout: int = 0) -> list:
        payload: dict = {"timeout": timeout, "allowed_updates": ["message"]}
        if offset is not None:
            payload["offset"] = offset
        result = self._call("getUpdates", json=payload, timeout=max(self._timeout, timeout + 10))
        return result if isinstance(result, list) else []

    def _call(self, method: str, json: dict | None = None, timeout: float | None = None):
        try:
            response = self._http.post(method, json=json or {}, timeout=timeout)
            response.raise_for_status()
            body = response.json()
        except httpx.HTTPError:
            raise TelegramError("Nie udało się połączyć z Telegramem.") from None
        except ValueError:
            raise TelegramError("Telegram zwrócił nieczytelną odpowiedź.") from None
        if not isinstance(body, dict) or not body.get("ok"):
            description = ""
            if isinstance(body, dict):
                description = str(body.get("description") or "")
            raise TelegramError(description or "Telegram odrzucił żądanie.")
        return body.get("result")


def bot_username(client: TelegramClient | None = None) -> str | None:
    """Nazwa bota do linku t.me. Najpierw TELEGRAM_BOT_USERNAME, potem getMe."""
    global _username, _username_known
    override = _clean_username(os.environ.get("TELEGRAM_BOT_USERNAME", ""))
    if override:
        return override
    if _username_known:
        return _username
    if not telegram_configured():
        return None
    owns_client = client is None
    api = client or TelegramClient(bot_token())
    try:
        me = api.get_me()
        _username = _clean_username(str((me or {}).get("username") or ""))
    except TelegramError:
        log.warning("Nie udało się odczytać nazwy bota Telegram.")
        _username = None
    finally:
        if owns_client:
            api.close()
    _username_known = True
    return _username


def reset_username_cache() -> None:
    global _username, _username_known
    _username = None
    _username_known = False


def handle_update(update: dict, client: TelegramClient | None = None) -> None:
    from app.db import consume_link_code
    from app.identity import hash_secret

    message = update.get("message") or {}
    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    if chat_id is None:
        return
    payload = start_payload(message.get("text"))
    if payload is None:
        return
    if payload == "":
        _reply(
            client,
            int(chat_id),
            "Aby powiązać ten czat, otwórz link z Ar — Radar gruntów i naciśnij Start. Kod jest jednorazowy.",
        )
        return
    result = consume_link_code(
        hash_secret(payload),
        int(chat_id),
        datetime.now(timezone.utc),
        profile=telegram_profile_from_message(message),
    )
    if result.get("ok"):
        _reply(
            client,
            int(chat_id),
            "Ten czat jest powiązany z zapisem w Ar — Radar gruntów. "
            "W trakcie aktywnego okresu próbnego zostanie tu wysłane powiadomienie o okazji. "
            "Ta sama okazja nie zostanie wysłana drugi raz.",
        )
        return
    if result.get("reason") == "used":
        _reply(client, int(chat_id), "Ten kod został już użyty. Wygeneruj nowy w aplikacji.")
        return
    _reply(client, int(chat_id), "Ten kod jest nieważny albo wygasł. Wygeneruj nowy w aplikacji i naciśnij Start.")


def start_polling() -> None:
    global _thread
    if not telegram_configured():
        log.info("Telegram nie jest podłączony (brak TELEGRAM_BOT_TOKEN). Reszta aplikacji działa.")
        return
    if not polling_enabled():
        log.info("Odpytywanie Telegrama jest wyłączone (TELEGRAM_POLLING).")
        return
    with _thread_lock:
        if _thread is not None and _thread.is_alive():
            return
        _stop.clear()
        _thread = threading.Thread(target=_poll_loop, name="telegram-poll", daemon=True)
        _thread.start()
    log.info("Odpytywanie Telegrama działa w tym procesie, dopóki proces żyje.")


def _poll_loop() -> None:
    token = bot_token()
    if not token:
        return
    client = TelegramClient(token)
    offset: int | None = None
    try:
        while not _stop.is_set():
            try:
                updates = client.get_updates(offset=offset, timeout=25)
            except TelegramError:
                log.warning("Pętla Telegrama nie pobrała aktualizacji. Kolejna próba za chwilę.")
                if _stop.wait(5):
                    return
                continue
            for update in updates:
                try:
                    handle_update(update, client)
                except Exception:
                    log.exception("Nie udało się obsłużyć aktualizacji Telegrama.")
                update_id = update.get("update_id")
                if isinstance(update_id, int):
                    offset = update_id + 1
    finally:
        client.close()


def _reply(client: TelegramClient | None, chat_id: int, text: str) -> None:
    if client is None:
        return
    try:
        client.send_message(chat_id, text)
    except TelegramError:
        log.warning("Nie udało się wysłać odpowiedzi bota.")


def telegram_profile_from_message(message: dict | None) -> dict:
    payload = message or {}
    person = payload.get("from") or payload.get("chat") or {}
    return telegram_profile_from_chat(person)


def telegram_profile_from_chat(chat: dict | None) -> dict:
    person = chat or {}
    first = str(person.get("first_name") or "").strip()
    last = str(person.get("last_name") or "").strip()
    username = _clean_username(str(person.get("username") or ""))
    display = " ".join(part for part in (first, last) if part) or None
    return {"username": username, "display_name": display}


def telegram_account_label(display_name: str | None, username: str | None) -> str | None:
    name = (display_name or "").strip()
    user = _clean_username(username or "")
    if name and user:
        return f"{name} (@{user})"
    if name:
        return name
    if user:
        return f"@{user}"
    return None


def fetch_linked_chat_profile(chat_id: int, client: TelegramClient | None = None) -> dict:
    """Jednorazowy odczyt profilu już powiązanego czatu. Nie woła getUpdates."""
    if not telegram_configured() and client is None:
        return {"username": None, "display_name": None}
    owns_client = client is None
    api = client or TelegramClient(bot_token())
    try:
        chat = api.get_chat(int(chat_id))
        return telegram_profile_from_chat(chat)
    except TelegramError:
        log.warning("Nie udało się odczytać profilu powiązanego czatu Telegram.")
        return {"username": None, "display_name": None}
    finally:
        if owns_client:
            api.close()


TEST_MESSAGE = (
    "Wiadomość testowa z Ar — Radar gruntów. "
    "Powiązanie Telegrama działa. Alerty o okazjach wychodzą na ten czat przy aktywnym abonamencie."
)
TEST_COOLDOWN_SECONDS = 60


def _clean_username(value: str) -> str | None:
    cleaned = value.strip().lstrip("@")
    if _USERNAME.match(cleaned):
        return cleaned
    return None


def _pl_amount(value: float) -> str:
    cents = int(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) * 100)
    sign = "-" if cents < 0 else ""
    zloty, grosz = divmod(abs(cents), 100)
    grouped = f"{zloty:,}".replace(",", " ")
    if grosz == 0:
        return f"{sign}{grouped}"
    return f"{sign}{grouped},{f'{grosz:02d}'.rstrip('0')}"
