"""Rejestr TERYT Mazowsza, źródła BIP i wybór obszaru."""

from fastapi.testclient import TestClient

from app.bip_registry import coverage_report, generated_tender_sources
from app.main import app
from app.market import listing_matches_watch
from app.plan_catalog import catalog_gminy, gmina_by_teryt
from app.plan_monitor import _gminy_to_scan
from app.tender_sources import SOURCES, enabled_sources
from app.teryt import gminy, powiaty, registry_summary, starostwa
from app.tenders import item_in_target_area


def test_registry_covers_mazowieckie_powiaty_and_gminy():
    summary = registry_summary()
    assert summary["teryt"] == "14"
    assert summary["powiaty"] == 42
    assert summary["gminy"] == 314
    assert summary["starostwa"] == 37
    names = {item["name"] for item in powiaty()}
    assert "piaseczyński" in names
    assert "grójecki" in names
    assert "ciechanowski" in names
    assert "Warszawa" in names
    gmina_codes = {item["teryt"] for item in gminy()}
    assert "140605" in gmina_codes
    assert "141804" in gmina_codes
    assert "146501" in gmina_codes
    assert "140201" in gmina_codes
    assert all(item["teryt"].startswith("14") for item in gminy())
    assert len(starostwa()) == 37


def test_plan_catalog_lists_every_mazowieckie_gmina():
    items = catalog_gminy()
    assert len(items) == 314
    grojec = gmina_by_teryt("140605")
    assert grojec["name"] == "Grójec"
    assert grojec["county"] == "grójecki"
    ciechanow = [item for item in items if item["name"] == "Ciechanów"]
    assert len(ciechanow) == 2


def test_generated_sources_register_gminy_and_starostwa():
    generated = generated_tender_sources()
    if not generated:
        return
    kinds_gmina = [item for item in generated if item.get("gmina")]
    kinds_starostwo = [item for item in generated if not item.get("gmina")]
    assert kinds_gmina
    ids = {item["id"] for item in SOURCES}
    assert any(item["id"] in ids or item.get("gmina") for item in generated)
    enabled = enabled_sources()
    assert enabled
    assert all(item.get("enabled", True) for item in enabled)
    disabled = [item for item in SOURCES if not item.get("enabled", True)]
    assert all(item.get("disabled_reason") for item in disabled)


def test_coverage_endpoint_reports_gminy_and_starostwa():
    client = TestClient(app)
    status = client.get("/api/status")
    assert status.status_code == 200
    body = status.json()
    assert body["ok"] is True
    assert body["region"]["gminy"] == 314
    assert body["region"]["powiaty"] == 42
    bip = body["bip"]
    assert bip["gminy_total"] == 314
    assert bip["gminy_active"] + bip["gminy_disabled"] == 314
    assert bip["gminy_registered"] == 314
    assert bip["gminy_active"] >= 200
    assert bip["starostwa_total"] == 37
    assert bip["starostwa_active"] + bip["starostwa_disabled"] == 37
    assert bip["starostwa_registered"] == 37
    regions = client.get("/api/regions").json()
    assert regions["gminy_count"] == 314
    assert regions["powiaty_count"] == 42
    assert regions["wojewodztwo"]["label"] == "województwo mazowieckie"
    plan = client.get("/api/plan-gminy").json()
    names = {item["name"] for item in plan["items"]}
    assert "Grójec" in names
    assert "Piaseczno" in names
    assert "Ciechanów" in names
    assert "Płock" in names


def test_pickers_markup_and_existing_area_labels_stay_valid():
    client = TestClient(app)
    html = client.get("/").text
    assert 'id="subscribe-powiat"' in html
    assert 'id="subscribe-gmina"' in html
    assert 'id="market-powiat"' in html
    assert 'id="market-areas"' in html
    assert 'id="plan-watch-powiat"' in html
    assert 'id="plan-filter-county"' in html
    assert "piaseczyński" not in html.split('id="plan-filter-county"', 1)[1][:400]
    assert "województwo mazowieckie" in html
    assert "Warszawa i okolice" not in html
    js = client.get("/static/app.js").text
    assert "/api/regions" in js
    assert "fillRegionPickers" in js
    subscriber = {"area_label": "powiat grójecki"}
    item = {
        "gmina": "Grójec",
        "powiat": "grójecki",
        "title": "Działka w Grójcu",
        "location_text": "Grójec, powiat grójecki",
    }
    assert listing_matches_watch(item, {"areas": ["Grójec", "powiat piaseczyński"]}, subscriber) is True
    assert listing_matches_watch(item, {"areas": ["powiat piaseczyński"]}, subscriber) is False
    assert listing_matches_watch(
        {"gmina": "Ciechanów", "powiat": "ciechanowski", "title": "Działka w Ciechanowie"},
        {"areas": ["Ciechanów"]},
        {"area_label": ""},
    )


def test_plan_monitor_scans_only_watched_gminy(monkeypatch):
    monkeypatch.setattr("app.plan_monitor.watched_gmina_codes", lambda: ["140201", "146501"])
    scanned = _gminy_to_scan()
    codes = {item["teryt"] for item in scanned}
    assert codes == {"140201", "146501"}
    assert "140605" not in codes


def test_rcn_scope_accepts_gmina_outside_old_ring():
    assert item_in_target_area(
        {
            "title": "Sprzedaż działki w Ciechanowie",
            "gmina": "Ciechanów",
            "powiat": "ciechanowski",
            "teryt": "140201_1.0001.1",
            "source_powiat": "ciechanowski",
            "source_gmina": "Ciechanów",
        }
    )
    coverage = coverage_report()
    assert isinstance(coverage, dict)


def test_mobile_tabs_remain_on_homepage():
    client = TestClient(app)
    html = client.get("/").text
    assert 'class="mobile-tabs"' in html
    assert 'data-mobile-tab="mapa"' in html
    assert 'data-mobile-tab="dzialki"' in html
    assert 'data-mobile-tab="menu"' in html
    css = client.get("/static/app.css").text
    assert ".mobile-tabs" in css
    assert "--mobile-tabbar-h" in css
