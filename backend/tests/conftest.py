"""Testy nie odpytują prawdziwego Telegrama i nie wymagają tokena."""

import os

os.environ["TELEGRAM_POLLING"] = "0"
os.environ["TENDERS_BACKGROUND"] = "0"
os.environ["TENDERS_RCN"] = "0"
os.environ["TENDERS_ENRICH"] = "0"
os.environ["MARKET_SCAN_BACKGROUND"] = "0"
os.environ["MARKET_TERYT"] = "0"
os.environ["PLAN_MONITOR_BACKGROUND"] = "0"
os.environ["RENEWAL_REMINDERS"] = "0"
os.environ["INVOICE_BACKGROUND"] = "0"
os.environ["INVOICE_RETRY_BACKGROUND"] = "0"
os.environ["NEWSLETTER_BACKGROUND"] = "0"
os.environ["PARCEL_PDF_SKIP_WMS"] = "1"
os.environ.pop("TELEGRAM_BOT_TOKEN", None)
os.environ.pop("TELEGRAM_BOT_USERNAME", None)
os.environ.pop("FAKTUROWNIA_DOMAIN", None)
os.environ.pop("FAKTUROWNIA_API_TOKEN", None)


def pytest_sessionstart(session):
    """Czyści powiązania Telegrama z poprzednich przebiegów testów."""
    try:
        from app.db import connect, init_db

        init_db()
        with connect() as conn:
            conn.execute(
                """
                UPDATE subscribers
                SET telegram_chat_id = NULL,
                    telegram_linked_at = NULL,
                    telegram_username = NULL,
                    telegram_display_name = NULL,
                    telegram_profile_fetched_at = NULL,
                    telegram_test_sent_at = NULL
                WHERE email LIKE %s
                """,
                ("%@example.com",),
            )
            conn.commit()
    except Exception:
        pass
