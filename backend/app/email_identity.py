"""Kanoniczny adres e-mail i lista domen z tymczasową pocztą."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

_GMAIL_DOMAINS = frozenset({"gmail.com", "googlemail.com"})
_LIST_PATH = Path(__file__).resolve().parent / "data" / "disposable_email_domains.txt"


def canonical_email(email: str) -> str:
    """Adres do porównań kont i trialu. Logowanie zostaje przy adresie podanym przy rejestracji."""
    value = (email or "").strip().lower()
    if "@" not in value:
        return value
    local, _, domain = value.partition("@")
    domain = domain.strip().rstrip(".")
    local = local.split("+", 1)[0]
    if domain in _GMAIL_DOMAINS:
        local = local.replace(".", "")
        domain = "gmail.com"
    return f"{local}@{domain}"


def email_domain(email: str) -> str:
    value = (email or "").strip().lower()
    if "@" not in value:
        return ""
    return value.rsplit("@", 1)[-1].strip().rstrip(".")


@lru_cache(maxsize=1)
def disposable_domains() -> frozenset[str]:
    if not _LIST_PATH.exists():
        return frozenset()
    domains: set[str] = set()
    for line in _LIST_PATH.read_text(encoding="utf-8").splitlines():
        item = line.strip().lower()
        if not item or item.startswith("#"):
            continue
        domains.add(item)
    return frozenset(domains)


def is_disposable_email(email: str) -> bool:
    domain = email_domain(email)
    if not domain:
        return False
    blocked = disposable_domains()
    parts = domain.split(".")
    for index in range(len(parts) - 1):
        if ".".join(parts[index:]) in blocked:
            return True
    return False
