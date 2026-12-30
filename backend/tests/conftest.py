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
os.environ.pop("TELEGRAM_BOT_TOKEN", None)
os.environ.pop("TELEGRAM_BOT_USERNAME", None)
