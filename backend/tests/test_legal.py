"""Regulamin, polityka prywatności, stopka i sitemap."""

from fastapi.testclient import TestClient

from app.main import app


def test_regulamin_renders_provider_details_and_required_sections(monkeypatch):
    monkeypatch.setenv("LEGAL_COMPANY_NAME", "Testowa Firma JDG")
    monkeypatch.setenv("LEGAL_NIP", "1234567890")
    monkeypatch.setenv("LEGAL_ADDRESS", "ul. Testowa 1, 00-001 Warszawa")
    monkeypatch.setenv("LEGAL_EMAIL", "prawo@example.com")
    monkeypatch.setenv("LEGAL_PHONE", "+48 111 222 333")
    client = TestClient(app)
    response = client.get("/regulamin")
    assert response.status_code == 200
    html = response.text
    assert "Regulamin świadczenia usług drogą elektroniczną" in html
    assert "Radar Gruntów" in html
    assert "Ar — Radar gruntów" not in html
    assert "https://radargruntow.pl" in html
    assert "Testowa Firma JDG" in html
    assert "1234567890" in html
    assert "ul. Testowa 1, 00-001 Warszawa" in html
    assert "prawo@example.com" in html
    assert "+48 111 222 333" in html
    assert "Geoportal" in html
    assert "EGiB" in html
    assert "RCN" in html
    assert "MPZP" in html
    assert "Plan Ogólny" in html
    assert "symulator podziału" in html
    assert "Telegram" in html
    assert "7-dniowy bezpłatny okres próbny" in html
    assert "49 zł" in html
    assert "99 zł" in html
    assert "199 zł" in html
    assert "39 zł" in html
    assert "0 zł" in html
    assert "brutto" in html.lower()
    assert "Paynow" in html
    assert "mElements S.A." in html
    assert "Fakturownia" in html
    assert "fakturownia.pl" in html
    assert "23%" in html
    assert "BLIK" in html
    assert "Apple Pay" in html
    assert "Google Pay" in html
    assert "kontakt@example.com" not in html
    assert "operatu szacunkowego" in html
    assert "14 dni" in html
    assert "/static/ar-logo.svg" in html
    assert "/static/pages.css" in html
    assert 'href="/"' in html
    lowered = html.lower()
    assert "pokazujemy" not in lowered
    assert "wysłaliśmy" not in lowered


def test_regulamin_renders_regon_when_set(monkeypatch):
    monkeypatch.setenv("LEGAL_COMPANY_NAME", "Testowa Firma JDG")
    monkeypatch.setenv("LEGAL_NIP", "1234567890")
    monkeypatch.setenv("LEGAL_REGON", "123456789")
    monkeypatch.setenv("LEGAL_EMAIL", "prawo@example.com")
    client = TestClient(app)
    html = client.get("/regulamin").text
    assert "REGON: 123456789" in html
    assert "NIP: 1234567890" in html
    privacy = client.get("/polityka-prywatnosci").text
    assert "REGON: 123456789" in privacy
    contact = client.get("/kontakt").text
    assert "REGON" in contact
    assert "123456789" in contact
    home = client.get("/").text
    assert "REGON: 123456789" not in home
    assert 'href="/kontakt"' in home
    assert "Dane firmy i kontakt" in home
    assert "Paynow" in html


def test_privacy_policy_covers_rodo_and_cookies(monkeypatch):
    monkeypatch.setenv("LEGAL_COMPANY_NAME", "Ewa Grochowska")
    monkeypatch.setenv("LEGAL_EMAIL", "kontakt@radargruntow.pl")
    client = TestClient(app)
    response = client.get("/polityka-prywatnosci")
    assert response.status_code == 200
    html = response.text
    assert "Polityka prywatności i plików cookies" in html
    assert "RODO" in html
    assert "Ewa Grochowska" in html
    assert "art. 6 ust. 1 lit. b" in html
    assert "art. 6 ust. 1 lit. c" in html
    assert "art. 6 ust. 1 lit. f" in html
    assert "art. 6 ust. 1 lit. a" in html
    assert "newsletter" in html.lower()
    assert "świadczeniu usług drogą elektroniczną" in html
    assert "Render" in html
    assert "Neon" in html
    assert "Resend" in html
    assert "Telegram" in html
    assert "Paynow" in html
    assert "mElements" in html
    assert "Fakturownia" in html
    assert "fakturownia.pl" in html
    assert "Prezesa" in html
    assert "cookie sesji" in html
    assert "identyfikatorem przeglądarki" in html
    assert "Surowe wartości nie są przechowywane" in html
    assert "tracker" in html.lower()
    assert "href=\"/\"" in html


def test_homepage_footer_and_auth_controls_use_legal_email(monkeypatch):
    monkeypatch.setenv("LEGAL_EMAIL", "biuro@example.com")
    client = TestClient(app)
    page = client.get("/")
    assert page.status_code == 200
    html = page.text
    assert 'href="/regulamin"' in html
    assert 'href="/polityka-prywatnosci"' in html
    assert 'href="/kontakt"' in html
    assert "Dane firmy i kontakt" in html
    assert 'href="/newsletter"' in html
    assert 'href="mailto:biuro@example.com"' in html
    assert "NIP:" not in html
    assert "{{LEGAL_IDENTITY}}" not in html
    assert "Zaloguj się" in html
    assert "Załóż konto" in html
    assert "Wyloguj" in html
    assert "{{LEGAL_EMAIL}}" not in html


def test_sitemap_lists_legal_pages():
    client = TestClient(app)
    body = client.get("/sitemap.xml").text
    assert "<loc>https://radargruntow.pl/</loc>" in body
    assert "<loc>https://radargruntow.pl/regulamin</loc>" in body
    assert "<loc>https://radargruntow.pl/polityka-prywatnosci</loc>" in body
    assert "<loc>https://radargruntow.pl/kontakt</loc>" in body
    assert "<loc>https://radargruntow.pl/newsletter</loc>" in body
    assert "<loc>https://radargruntow.pl/faq</loc>" in body


def test_contact_page_shows_legal_details_with_mailto_and_tel(monkeypatch):
    monkeypatch.setenv("LEGAL_COMPANY_NAME", "Testowa Firma JDG")
    monkeypatch.setenv("LEGAL_NIP", "1234567890")
    monkeypatch.setenv("LEGAL_REGON", "123456789")
    monkeypatch.setenv("LEGAL_ADDRESS", "ul. Testowa 1, 00-001 Warszawa")
    monkeypatch.setenv("LEGAL_EMAIL", "prawo@example.com")
    monkeypatch.setenv("LEGAL_PHONE", "+48 111 222 333")
    client = TestClient(app)
    response = client.get("/kontakt")
    assert response.status_code == 200
    html = response.text
    assert "Dane firmy i kontakt" in html
    assert "Testowa Firma JDG" in html
    assert "1234567890" in html
    assert "123456789" in html
    assert "ul. Testowa 1, 00-001 Warszawa" in html
    assert 'href="mailto:prawo@example.com"' in html
    assert 'href="tel:+48111222333"' in html
    assert "+48 111 222 333" in html
    assert 'href="/regulamin"' in html
    assert 'href="/polityka-prywatnosci"' in html
    assert 'href="/kontakt"' in html
    regulamin = client.get("/regulamin").text
    assert "Testowa Firma JDG" in regulamin
    assert "1234567890" in regulamin
    assert "ul. Testowa 1, 00-001 Warszawa" in regulamin
    privacy = client.get("/polityka-prywatnosci").text
    assert 'href="/kontakt"' in privacy
    assert "Dane firmy i kontakt" in privacy
    assert "NIP: 1234567890" not in privacy.split("<footer>", 1)[-1]


def test_public_search_stays_available_without_login():
    client = TestClient(app)
    page = client.get("/")
    assert page.status_code == 200
    analyze = client.post("/api/analyze", json={})
    assert analyze.status_code == 400
    me = client.get("/api/auth/me")
    assert me.status_code == 401
