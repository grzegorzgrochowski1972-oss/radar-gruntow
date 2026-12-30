"""Przyjęcie przekazanego alertu: ocena ogłoszeń i alert tylko o okazjach."""

from __future__ import annotations

import logging
from email.utils import parseaddr
from urllib.parse import urljoin, urlparse

import httpx

from app.config import USER_AGENT, inbound_mail_domain
from app.db import (
    get_parcel,
    parcels_with_rcn_for_location,
    save_private_listing,
)
from app.email_service import send_inbound_listing_email
from app.inbound_mail import (
    INBOUND_MAX_LISTINGS,
    canonicalize_listing_url,
    detect_forwarding_confirmation,
    email_plain_text,
    extract_listing_urls,
    is_portal_host,
    listing_canonical_key,
    parse_listing_from_email_snippet,
    portal_name,
    snippet_for_url,
    unwrap_tracking_url,
)
from app.inbound_store import (
    claim_inbound_alert,
    count_recent_receipts,
    find_inbound_listing,
    get_mailbox_by_local_part,
    mark_inbound_alert_sent,
    receipt_exists,
    release_inbound_alert,
    save_confirmation,
    save_receipt,
)
from app.listings import (
    ListingFetchError,
    ListingUrlError,
    classify_seller,
    compare_listing_to_rcn,
    fetch_listing_page,
    seller_badge,
    validate_listing_url,
)
from app.notify import deliver
from app.plans import entitlements, plan_status
from app.telegram import telegram_configured
from app.valuation import OPPORTUNITY_DISCOUNT_PCT, meets_discount_threshold

log = logging.getLogger(__name__)

RATE_LIMIT_PER_HOUR = 40
REDIRECT_TIMEOUT = 6.0
_fetch_impl = None  # test hook
_redirect_impl = None  # test hook


class InboundRejected(Exception):
    def __init__(self, message: str, *, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def extract_recipient_local_part(addresses: list | str | None) -> str | None:
    domain = inbound_mail_domain()
    values: list[str] = []
    if isinstance(addresses, str):
        values = [addresses]
    elif isinstance(addresses, list):
        values = [str(item) for item in addresses if item]
    for raw in values:
        _, addr = parseaddr(raw)
        email = (addr or raw).strip().lower()
        if "@" not in email:
            continue
        local, _, host = email.partition("@")
        host = host.strip().rstrip(".")
        if host == domain and local:
            return local
    return None


def process_inbound_email(
    *,
    to_addresses: list | str | None,
    received_for: list | str | None = None,
    subject: str | None = None,
    html: str | None = None,
    text: str | None = None,
    provider_email_id: str | None = None,
    fetch_pages: bool = True,
) -> dict:
    local_part = extract_recipient_local_part(to_addresses) or extract_recipient_local_part(received_for)
    if not local_part:
        raise InboundRejected("Nieznany adres odbiorczy.", status_code=404)
    mailbox = get_mailbox_by_local_part(local_part)
    if mailbox is None:
        raise InboundRejected("Nieznany adres odbiorczy.", status_code=404)
    if provider_email_id and receipt_exists(provider_email_id):
        return {"ok": True, "duplicate": True, "saved": 0, "alerts": 0}
    if count_recent_receipts(local_part) >= RATE_LIMIT_PER_HOUR:
        raise InboundRejected("Przekroczono limit wiadomości dla tego adresu.", status_code=429)

    subscriber = {
        "id": mailbox["subscriber_id"],
        "email": mailbox.get("email"),
        "discount_threshold_pct": mailbox.get("discount_threshold_pct"),
        "telegram_chat_id": mailbox.get("telegram_chat_id"),
        "plan_code": mailbox.get("plan_code"),
        "trial_started_at": mailbox.get("trial_started_at"),
        "trial_ends_at": mailbox.get("trial_ends_at"),
        "paid_started_at": mailbox.get("paid_started_at"),
        "paid_ends_at": mailbox.get("paid_ends_at"),
        "promo_used": mailbox.get("promo_used"),
        "area": mailbox.get("area"),
    }
    if not entitlements(subscriber).get("inbound_email"):
        save_receipt(
            local_part=local_part,
            provider_email_id=provider_email_id,
            listing_count=0,
            status="inactive_plan",
        )
        raise InboundRejected(
            "Ocena alertów z e-maila wymaga planu Inwestor, Pro albo aktywnego trialu.",
            status_code=403,
        )

    confirmation = detect_forwarding_confirmation(subject=subject, text=text, html=html)
    if confirmation:
        saved = save_confirmation(mailbox["subscriber_id"], confirmation)
        save_receipt(
            local_part=local_part,
            provider_email_id=provider_email_id,
            listing_count=0,
            status="confirmation",
        )
        log.info("Zapisano potwierdzenie przekazywania dla skrzynki abonenta %s.", mailbox["subscriber_id"])
        return {
            "ok": True,
            "confirmation": True,
            "confirmation_id": saved["id"],
            "saved": 0,
            "alerts": 0,
        }

    plain = email_plain_text(html=html, text=text, subject=subject)
    urls = extract_listing_urls(html=html, text=text)
    resolved = []
    for url in urls[:INBOUND_MAX_LISTINGS]:
        resolved.append(_resolve_listing_url(url))
    unique_urls = []
    seen = set()
    for url in resolved:
        key = canonicalize_listing_url(url) if is_portal_host(urlparse(url).hostname) else url
        if key in seen:
            continue
        seen.add(key)
        unique_urls.append(url)

    saved_items = []
    alerts = 0
    threshold = float(subscriber.get("discount_threshold_pct") or OPPORTUNITY_DISCOUNT_PCT)
    if unique_urls:
        for url in unique_urls:
            item = _evaluate_one_url(
                url,
                plain=plain,
                subject=subject,
                subscriber_id=mailbox["subscriber_id"],
                threshold_pct=threshold,
                fetch_pages=fetch_pages,
            )
            if item is None:
                continue
            saved_items.append(item)
            if item.get("alert_sent"):
                alerts += 1
    elif plain:
        parsed = parse_listing_from_email_snippet(plain, source_url=None, title=subject)
        if parsed.get("price_pln") or parsed.get("area_m2") or parsed.get("source_url"):
            item = _store_evaluated(
                parsed,
                subscriber_id=mailbox["subscriber_id"],
                threshold_pct=threshold,
                portal=portal_name(parsed.get("source_url")),
            )
            if item:
                saved_items.append(item)
                if item.get("alert_sent"):
                    alerts += 1

    save_receipt(
        local_part=local_part,
        provider_email_id=provider_email_id,
        listing_count=len(saved_items),
        status="processed",
    )
    log.info(
        "Przyjęto alert e-mail dla abonenta %s: %s ogłoszeń, %s alertów.",
        mailbox["subscriber_id"],
        len(saved_items),
        alerts,
    )
    return {
        "ok": True,
        "saved": len(saved_items),
        "alerts": alerts,
        "items": saved_items,
        "duplicate": False,
        "confirmation": False,
    }


def notify_inbound_opportunity(subscriber: dict, item: dict) -> bool:
    threshold = subscriber.get("discount_threshold_pct")
    if threshold is None or not item.get("comparable"):
        return False
    if not meets_discount_threshold(item.get("discount_pct"), threshold):
        return False
    if not entitlements(subscriber).get("inbound_email"):
        return False
    claim_id = claim_inbound_alert(int(subscriber["id"]), int(item["id"]))
    if claim_id is None:
        return False
    telegram_ok = False
    email_ok = False
    if subscriber.get("telegram_chat_id") and telegram_configured():
        try:
            deliver(int(subscriber["telegram_chat_id"]), inbound_telegram_message(item))
            telegram_ok = True
        except Exception:
            log.warning("Nie wysłano alertu Telegram o ogłoszeniu z powiadomienia e-mail.")
    if subscriber.get("email"):
        try:
            result = send_inbound_listing_email(subscriber["email"], item)
            email_ok = bool(result.get("sent"))
        except Exception:
            log.warning("Nie wysłano alertu e-mail o ogłoszeniu z powiadomienia e-mail.")
    if telegram_ok or email_ok:
        mark_inbound_alert_sent(claim_id, telegram_sent=telegram_ok, email_sent=email_ok)
        return True
    if telegram_configured() or subscriber.get("email"):
        if subscriber.get("telegram_chat_id") or subscriber.get("email"):
            release_inbound_alert(claim_id)
        else:
            mark_inbound_alert_sent(claim_id, telegram_sent=False, email_sent=False)
    else:
        mark_inbound_alert_sent(claim_id, telegram_sent=False, email_sent=False)
    return False


def inbound_telegram_message(item: dict) -> str:
    from app.config import public_base_url
    from app.market_notify import _amount

    base = public_base_url()
    lines = [
        "Okazja z powiadomienia e-mail · Ar — Radar gruntów",
        "",
        item.get("title") or "Ogłoszenie działki",
        f"Cena: {_amount(item.get('price_pln'))} zł",
    ]
    if item.get("price_per_m2") is not None:
        lines.append(f"Stawka: {_amount(item.get('price_per_m2'))} zł/m²")
    if item.get("area_m2") is not None:
        lines.append(f"Powierzchnia: {_amount(item.get('area_m2'))} m²")
    if item.get("rcn_median_per_m2") is not None:
        lines.append(f"Mediana RCN: {_amount(item.get('rcn_median_per_m2'))} zł/m²")
    if item.get("discount_pct") is not None:
        lines.append(f"Rabat względem mediany RCN: {_amount(item.get('discount_pct'))}%")
    if item.get("location_text"):
        lines.append(f"Lokalizacja: {item['location_text']}")
    lines.extend(
        [
            "",
            "Źródło: z powiadomień e-mail",
            f"Ogłoszenie: {item.get('source_url') or 'brak linku'}",
            f"Lista w serwisie: {base}/",
            "",
            "To jest orientacja z Rejestru Cen Nieruchomości, a nie operat szacunkowy.",
        ]
    )
    return "\n".join(lines)


def _evaluate_one_url(
    url: str,
    *,
    plain: str,
    subject: str | None,
    subscriber_id: int,
    threshold_pct: float,
    fetch_pages: bool,
) -> dict | None:
    snippet = snippet_for_url(plain, url)
    parsed = None
    host = urlparse(url).hostname
    if fetch_pages and is_portal_host(host):
        parsed = _fetch_listing(url)
    if parsed is None:
        parsed = parse_listing_from_email_snippet(snippet or plain, source_url=url, title=subject)
    else:
        fallback = parse_listing_from_email_snippet(snippet or plain, source_url=url, title=subject)
        for key in ("price_pln", "area_m2", "location_text", "teryt", "gmina", "powiat", "title"):
            if not parsed.get(key) and fallback.get(key):
                parsed[key] = fallback[key]
        if parsed.get("price_pln") is not None and parsed.get("area_m2"):
            parsed["price_per_m2"] = round(float(parsed["price_pln"]) / float(parsed["area_m2"]), 2)
        parsed["source_url"] = parsed.get("source_url") or url
    return _store_evaluated(
        parsed,
        subscriber_id=subscriber_id,
        threshold_pct=threshold_pct,
        portal=portal_name(url),
    )


def _store_evaluated(parsed: dict, *, subscriber_id: int, threshold_pct: float, portal: str | None) -> dict | None:
    canonical = listing_canonical_key(parsed.get("source_url"), parsed)
    if not canonical:
        return None
    existing = find_inbound_listing(subscriber_id, canonical)
    if existing:
        return None
    evaluated = _evaluate_parsed(parsed, threshold_pct=threshold_pct)
    evaluated["subscriber_id"] = subscriber_id
    evaluated["source_kind"] = "email_alert"
    evaluated["portal"] = portal
    evaluated["canonical_key"] = canonical
    evaluated["source_label"] = "z powiadomień e-mail"
    try:
        saved = save_private_listing(evaluated)
    except Exception as exc:
        if _is_unique_violation(exc):
            return None
        raise
    subscriber = _subscriber_for_alert(subscriber_id)
    saved["alert_sent"] = bool(subscriber and notify_inbound_opportunity(subscriber, saved))
    return saved


def _evaluate_parsed(parsed: dict, *, threshold_pct: float) -> dict:
    item = dict(parsed)
    if item.get("price_pln") is not None and item.get("area_m2"):
        item["price_per_m2"] = round(float(item["price_pln"]) / float(item["area_m2"]), 2)
    parcel_report = None
    teryt = (item.get("teryt") or "").strip() or None
    if teryt:
        try:
            parcel_report = get_parcel(teryt)
        except Exception:
            parcel_report = None
    location_rows = []
    if not parcel_report:
        try:
            location_rows = parcels_with_rcn_for_location(
                gmina=item.get("gmina"),
                powiat=item.get("powiat"),
                location_text=item.get("location_text"),
            )
        except Exception:
            location_rows = []
    comparison = compare_listing_to_rcn(
        item,
        parcel_report=parcel_report,
        location_rows=location_rows,
        threshold_pct=threshold_pct,
    )
    item.update(comparison)
    if item.get("discount_pct") is None or not item.get("comparable"):
        item["is_opportunity"] = False
    else:
        item["is_opportunity"] = meets_discount_threshold(item.get("discount_pct"), threshold_pct)
    if not item.get("seller_type"):
        item.update(classify_seller(item.get("raw_excerpt") or item.get("title") or ""))
    item["seller_badge"] = seller_badge(item.get("seller_type"))
    item["opportunity_threshold_pct"] = threshold_pct
    return item


def _fetch_listing(url: str) -> dict | None:
    try:
        if _fetch_impl is not None:
            return _fetch_impl(url)
        return fetch_listing_page(url)
    except (ListingFetchError, ListingUrlError):
        return None
    except Exception:
        log.warning("Jednorazowe pobranie strony ogłoszenia z alertu nie doszło do skutku.")
        return None


def _resolve_listing_url(url: str) -> str:
    current = unwrap_tracking_url(url)
    host = urlparse(current).hostname
    if is_portal_host(host):
        return canonicalize_listing_url(current)
    redirected = _follow_one_portal_redirect(current)
    if redirected:
        return canonicalize_listing_url(redirected)
    return current


def _follow_one_portal_redirect(url: str) -> str | None:
    if _redirect_impl is not None:
        return _redirect_impl(url)
    try:
        current = validate_listing_url(url)
    except ListingUrlError:
        return None
    try:
        with httpx.Client(
            timeout=REDIRECT_TIMEOUT,
            follow_redirects=False,
            headers={"User-Agent": USER_AGENT, "Accept": "text/html,*/*;q=0.8"},
        ) as client:
            response = client.get(current)
    except httpx.HTTPError:
        return None
    if response.status_code not in {301, 302, 303, 307, 308}:
        final_host = urlparse(str(response.url) if response.url else current).hostname
        if is_portal_host(final_host):
            return str(response.url)
        return None
    location = response.headers.get("location")
    if not location:
        return None
    target = urljoin(current, location)
    host = urlparse(target).hostname
    if not is_portal_host(host):
        return None
    try:
        validate_listing_url(target)
    except ListingUrlError:
        return None
    return target


def _subscriber_for_alert(subscriber_id: int) -> dict | None:
    from app.db import connect, ensure_db

    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            SELECT id, email, discount_threshold_pct, telegram_chat_id, plan_code,
                   trial_started_at, trial_ends_at, paid_started_at, paid_ends_at, promo_used, area_label
            FROM subscribers
            WHERE id = %s
            """,
            (subscriber_id,),
        ).fetchone()
    if not row:
        return None
    return {
        "id": int(row["id"]),
        "email": row.get("email"),
        "discount_threshold_pct": None
        if row.get("discount_threshold_pct") is None
        else float(row["discount_threshold_pct"]),
        "telegram_chat_id": None if row.get("telegram_chat_id") is None else int(row["telegram_chat_id"]),
        "plan_code": row.get("plan_code") or "trial",
        "trial_started_at": row.get("trial_started_at"),
        "trial_ends_at": row.get("trial_ends_at"),
        "paid_started_at": row.get("paid_started_at"),
        "paid_ends_at": row.get("paid_ends_at"),
        "promo_used": bool(row.get("promo_used")),
        "area": row.get("area_label"),
    }


def _is_unique_violation(exc: Exception) -> bool:
    text = str(exc).lower()
    return "duplicate" in text or "unique" in text or "private_listings_inbound_once" in text
