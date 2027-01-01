"""Publiczne strony treści: jak to działa, FAQ, cennik i opis raportu PDF."""

from __future__ import annotations

from html import escape

from app.brand import SITE_NAME, SITE_NAME_LOCATIVE, SITE_TAGLINE
from app.config import legal_settings
from app.legal import render_public_page
from app.seo import PAGE_META, faq_node, page_json_ld, software_node

FAQ_ITEMS: list[tuple[str, str]] = [
    (
        "Jak sprawdzić przeznaczenie działki?",
        "Przeznaczenie działki sprawdza się w miejscowym planie zagospodarowania przestrzennego (MPZP) "
        "albo, gdy planu nie ma, w planie ogólnym gminy i w decyzji o warunkach zabudowy. "
        f"W {SITE_NAME_LOCATIVE} wpisuje się numer TERYT albo klika działkę na mapie. "
        "Karta pokazuje symbole MPZP i strefy planu ogólnego, gdy gmina publikuje usługę. "
        "Gdy źródło milczy, wynik to brak danych, a nie zgadywane przeznaczenie.",
    ),
    (
        "Czym różni się MPZP od planu ogólnego?",
        "MPZP jest aktem prawa miejscowego i przesądza, co wolno zbudować na konkretnym terenie. "
        "Plan ogólny gminy zastępuje studium i dzieli gminę na strefy planistyczne oraz obszar uzupełnienia zabudowy. "
        "Plan ogólny nie jest tym samym co MPZP: nie zastępuje planu miejscowego tam, gdzie MPZP obowiązuje. "
        "Przy zakupie działki sprawdza się oba dokumenty, bo obowiązujący MPZP ma pierwszeństwo przed ogólną strefą.",
    ),
    (
        "Co to jest RCN?",
        "RCN to Rejestr Cen Nieruchomości. Zawiera ceny z aktów notarialnych, a nie ceny ofertowe z ogłoszeń. "
        f"{SITE_NAME} liczy medianę i widełki z transakcji w promieniu 3 km, z ostatnich 36 miesięcy, "
        "gdy są co najmniej 3 porównywalne dane. Widełki są orientacją z RCN, a nie operatem szacunkowym.",
    ),
    (
        "Jak wycenić działkę?",
        "Orientacyjną wartość działki liczy się ze stawki za m² i powierzchni. "
        f"W {SITE_NAME_LOCATIVE} stawką jest mediana RCN, osobno dla części budowlanej i rolnej, gdy plan jest mieszany. "
        "Wycena pojawia się dopiero przy co najmniej 3 porównywalnych transakcjach. "
        "Wynik nie jest operatem rzeczoznawcy i nie uwzględnia automatycznie kosztów geodety, drogi ani odrolnienia.",
    ),
    (
        "Co to jest uzbrojenie terenu GESUT?",
        "GESUT to geodezyjna ewidencja sieci uzbrojenia terenu: prąd, woda, gaz, kanalizacja, ciepło i telekomunikacja. "
        f"{SITE_NAME} czyta warstwy KIUT i sprawdza, czy sieć przecina działkę, biegnie przy granicy albo leży w pobliżu do 100 m. "
        "To dane informacyjne, nie mapa do celów projektowych i nie warunki przyłączenia od gestora sieci.",
    ),
    (
        "Co zawiera raport PDF działki?",
        "Raport PDF zbiera zapisane prześwietlenie działki: tożsamość i powierzchnię, mapę z obrysem, "
        "MPZP, plan ogólny i OUZ, werdykt, medianę RCN, uzbrojenie terenu, ryzyka oraz listę źródeł. "
        "Gdy pola nie zapisano, w raporcie zostaje brak danych. Raport kosztuje 39 zł brutto albo wchodzi bez limitu w plan Pro.",
    ),
    (
        "Czy wynik zastępuje dokumenty urzędowe?",
        "Nie. Dane z EGiB, RCN, MPZP, planu ogólnego, GESUT, ISOK i KOWR mają charakter informacyjny. "
        "Przed decyzją inwestycyjną dokumenty źródłowe i stan prawny działki wymagają samodzielnej weryfikacji w urzędzie.",
    ),
    (
        "Jaki jest zasięg serwisu?",
        "Wyszukiwanie działki po numerze TERYT korzysta z krajowej usługi ULDK, więc numer spoza Mazowsza też da się sprawdzić. "
        "Przetargi, obserwacja planów i filtry obszaru obejmują województwo mazowieckie.",
    ),
    (
        "Jak zainstalować aplikację?",
        "Radar Gruntów można dodać do ekranu telefonu albo pulpitu bez sklepu z aplikacjami. "
        "W Chrome lub Edge pojawia się przycisk „Zainstaluj aplikację”. "
        "Na iPhonie używa się polecenia Udostępnij → Do ekranu początkowego. "
        "Mapa i analizy nadal wymagają połączenia z internetem.",
    ),
    (
        "Czym są funkcje AI?",
        "Gdy funkcje AI są włączone, na karcie działki można zadać pytanie o dane z tej karty, "
        "a listę zapisanych działek można zawęzić opisem zwykłym językiem. "
        "Ogłoszenie da się też odczytać z linku albo wklejonego tekstu i porównać z RCN, jeśli działkę da się ustalić. "
        "Odpowiedź nie zastępuje dokumentów z gminy. Bez konfiguracji AI te funkcje są ukryte. "
        "Limit dzienny zależy od planu: niezalogowani 2, Darmowy 5, Start 30, Inwestor 100, Pro 300.",
    ),
]

HOW_IT_WORKS_PLAIN = (
    "W polu wyszukiwania wpisuje się identyfikator działki, na przykład 140605_5.0041.26, "
    "albo obręb i numer. Można też kliknąć działkę na mapie. "
    "Serwis pobiera geometrię z ULDK, powierzchnię i klasy gleby z EGiB, planowanie z usług gminy, "
    "ceny z RCN oraz uzbrojenie z GESUT. Wynik pojawia się na karcie działki. "
    "Gdy usługa nie odpowie, pole zostaje oznaczone jako brak danych."
)

REPORT_SCOPE_PLAIN = (
    "Raport PDF działki zawiera tożsamość działki, mapę z obrysem, planowanie (MPZP, plan ogólny i OUZ), "
    "werdykt, Rejestr Cen Nieruchomości, uzbrojenie terenu, ryzyka i ograniczenia, porównanie ceny ofertowej "
    "oraz listę źródeł. Dokument ma charakter informacyjny."
)


def faq_pairs() -> list[tuple[str, str]]:
    return list(FAQ_ITEMS)


def _faq_html() -> str:
    blocks = []
    for question, answer in FAQ_ITEMS:
        blocks.append(
            "<section class=\"faq-item\">"
            f"<h2>{escape(question)}</h2>"
            f"<p>{escape(answer)}</p>"
            "</section>"
        )
    return "".join(blocks)


def _crumbs(*items: tuple[str, str]) -> str:
    parts = ['<nav class="okruszki" aria-label="Okruszki">', '<a href="/">Strona główna</a>']
    for name, path in items:
        parts.append(" · ")
        parts.append(f'<a href="{escape(path)}">{escape(name)}</a>')
    parts.append("</nav>")
    return "".join(parts)


def how_it_works_html() -> str:
    meta = PAGE_META["/jak-to-dziala"]
    legal = legal_settings()
    body = f"""
      {_crumbs(("Jak to działa", "/jak-to-dziala"))}
      <p>{escape(SITE_TAGLINE)}. Poniżej jest przebieg sprawdzenia działki, bez logowania.</p>
      <h2>1. Wyszukanie działki</h2>
      <p>Wpisuje się pełny identyfikator TERYT, na przykład <strong>140605_5.0041.26</strong>, albo obręb i numer, na przykład Zakrzewska Wola 26. Działkę można też kliknąć na mapie. Geometrię oddaje usługa ULDK Głównego Urzędu Geodezji i Kartografii.</p>
      <h2>2. Karta działki</h2>
      <p>Karta zbiera powierzchnię ewidencyjną, kształt, klasy bonitacyjne, MPZP, strefy planu ogólnego i obszar uzupełnienia zabudowy. Gdy gmina publikuje WFS, liczone jest przecięcie działki z przeznaczeniami. Pusty wynik nie jest zapisywany jako „poza planem”.</p>
      <h2>3. Cena, uzbrojenie i ryzyka</h2>
      <p>Mediana RCN pochodzi z aktów notarialnych w promieniu 3 km. Uzbrojenie pochodzi z GESUT przez KIUT: prąd, woda, gaz, kanalizacja, ciepło i telekomunikacja. Osobno sprawdzane są powódź ISOK, Natura 2000, zasób KOWR i styk z drogą w OpenStreetMap.</p>
      <h2>4. Alerty i raport</h2>
      <p>Po założeniu konta można obserwować gminy i działki. Raport PDF działki kosztuje 39 zł brutto albo jest bez limitu w planie Pro. Opis zawartości jest na stronie <a href="/przykladowy-raport">przykładowego raportu</a>.</p>
      <p>Odpowiedzi na częste pytania są w <a href="/faq">FAQ</a>. Ceny planów są w <a href="/cennik">cenniku</a>.</p>
    """
    json_ld = page_json_ld(
        path="/jak-to-dziala",
        title=meta["title"],
        crumbs=[("Strona główna", "/"), ("Jak to działa", "/jak-to-dziala")],
    )
    return render_public_page(
        title=meta["title"],
        heading="Jak to działa",
        description=meta["description"],
        path="/jak-to-dziala",
        body=body,
        legal=legal,
        json_ld=json_ld,
    )


def faq_html() -> str:
    meta = PAGE_META["/faq"]
    legal = legal_settings()
    body = (
        _crumbs(("Pytania i odpowiedzi", "/faq"))
        + "<p>Poniższe odpowiedzi opisują, jak czytać dane działki w serwisie "
        + escape(SITE_NAME)
        + ". Mają charakter informacyjny.</p>"
        + _faq_html()
        + '<p>Więcej o przebiegu analizy: <a href="/jak-to-dziala">Jak to działa</a>.</p>'
    )
    json_ld = page_json_ld(
        path="/faq",
        title=meta["title"],
        crumbs=[("Strona główna", "/"), ("Pytania i odpowiedzi", "/faq")],
        extra_nodes=[faq_node(FAQ_ITEMS)],
    )
    return render_public_page(
        title=meta["title"],
        heading="Pytania i odpowiedzi",
        description=meta["description"],
        path="/faq",
        body=body,
        legal=legal,
        json_ld=json_ld,
    )


def pricing_html() -> str:
    meta = PAGE_META["/cennik"]
    legal = legal_settings()
    body = f"""
      {_crumbs(("Cennik", "/cennik"))}
      <p>Ceny są kwotami brutto w złotych. Płatność jest jednorazowa za okres i nie odnawia się automatycznie. Operatorem płatności jest Paynow.</p>
      <table class="cennik">
        <thead><tr><th>Plan</th><th>Cena</th><th>Zakres</th></tr></thead>
        <tbody>
          <tr><td>Darmowy</td><td>0 zł</td><td>5 analiz działek w miesiącu kalendarzowym, lista przetargów bez okazji, bez alertów. Gdy AI jest włączone: 5 pytań dziennie.</td></tr>
          <tr><td>Start</td><td>49 zł / 30 dni albo 490 zł / rok</td><td>Nielimitowane analizy, okazje i alerty w maksymalnie 2 gminach. Gdy AI jest włączone: 30 pytań dziennie.</td></tr>
          <tr><td>Inwestor</td><td>99 zł / 30 dni albo 990 zł / rok</td><td>Pełne alerty, nielimitowane gminy i adres do przekazywania maili z portali. Pierwsze 30 dni może kosztować 49 zł raz na konto. Gdy AI jest włączone: 100 pytań dziennie.</td></tr>
          <tr><td>Pro</td><td>199 zł / 30 dni albo 1990 zł / rok</td><td>Wszystko z planu Inwestor oraz raporty PDF działek bez limitu. Gdy AI jest włączone: 300 pytań dziennie.</td></tr>
          <tr><td>Raport PDF działki</td><td>39 zł jednorazowo</td><td>Zapisane prześwietlenie działki w pliku PDF, także na planie Darmowy i Start. <a href="/przykladowy-raport">Zobacz przykładowy raport</a>.</td></tr>
        </tbody>
      </table>
      <p>Po rejestracji konto działa na planie Darmowy. 7-dniowy trial z funkcjami planu Inwestor, bez opłaty i bez podawania karty, rozpoczyna się po potwierdzeniu adresu e-mail, jeżeli nie został wcześniej wykorzystany. Potem konto przechodzi na plan Darmowy, chyba że zostanie opłacony Start, Inwestor albo Pro.</p>
      <p><a href="/?cennik=1">Otwórz cennik na mapie i wybierz plan</a>.</p>
    """
    json_ld = page_json_ld(
        path="/cennik",
        title=meta["title"],
        crumbs=[("Strona główna", "/"), ("Cennik", "/cennik")],
        extra_nodes=[software_node()],
    )
    return render_public_page(
        title=meta["title"],
        heading="Cennik",
        description=meta["description"],
        path="/cennik",
        body=body,
        legal=legal,
        json_ld=json_ld,
    )


def sample_report_html() -> str:
    meta = PAGE_META["/przykladowy-raport"]
    legal = legal_settings()
    body = f"""
      {_crumbs(("Przykładowy raport", "/przykladowy-raport"))}
      <p>Poniżej jest prawdziwy raport PDF działki Zakrzewska Wola 26 (TERYT 140605_5.0041.26) z 1 stycznia 2027 r. Raport dotyczy działki, nie jej właściciela. Raport dla własnej działki kosztuje 39 zł brutto albo jest bez limitu w planie Pro.</p>
      <p class="sample-actions">
        <a class="sample-btn" href="/static/przyklad/Raport-Radar-Gruntow-Zakrzewska-Wola-26.pdf">Pobierz przykładowy raport PDF</a>
        <a class="sample-btn sample-btn-secondary" href="/">Sprawdź swoją działkę</a>
      </p>
      <div class="sample-gallery">
        <figure><img src="/static/przyklad/raport-strona-1.png" alt="Pierwsza strona przykładowego raportu PDF" /><figcaption>Strona 1</figcaption></figure>
        <figure><img src="/static/przyklad/raport-strona-2.png" alt="Druga strona przykładowego raportu PDF" /><figcaption>Strona 2</figcaption></figure>
        <figure><img src="/static/przyklad/raport-strona-4.png" alt="Czwarta strona przykładowego raportu PDF" /><figcaption>Strona 4</figcaption></figure>
      </div>
      <h2>Tożsamość działki</h2>
      <p>TERYT, obręb, numer, gmina, powiat, województwo, powierzchnia ewidencyjna i powierzchnia z geometrii oraz wymiary działki.</p>
      <h2>Mapa działki</h2>
      <p>Obrys z geometrii ULDK, podkład mapowy oraz kolory stref z przecięcia z MPZP i planem ogólnym, gdy dane są dostępne.</p>
      <h2>Planowanie: MPZP, plan ogólny i OUZ</h2>
      <p>Symbole przeznaczenia, powierzchnie i udziały stref. Gdy źródło nie odda danych, raport wpisuje brak danych.</p>
      <h2>Werdykt</h2>
      <p>Jedna ocena: Nadaje się do podziału, wymaga sprawdzenia albo Nie nadaje się do podziału, wraz z uzasadnieniem z karty.</p>
      <h2>Rejestr Cen Nieruchomości</h2>
      <p>Mediana i widełki z transakcji, mediany według stref oraz tabela najbliższych porównywalnych sprzedaży, gdy są co najmniej 3 dane.</p>
      <h2>Uzbrojenie terenu</h2>
      <p>Sieci GESUT z KIUT: położenie względem działki i odległość. Dane są informacyjne i nie są mapą do celów projektowych.</p>
      <h2>Ryzyka i ograniczenia</h2>
      <p>Powódź ISOK, Natura 2000, zasób KOWR, gleby klas I–III, styk z drogą i budynki w otoczeniu.</p>
      <h2>Cena ofertowa i źródła</h2>
      <p>Gdy zapisano cenę ofertową albo przetargową, raport porównuje ją z medianą RCN. Na końcu jest lista źródeł i ich stan.</p>
      <p>Raport kosztuje 39 zł brutto. Zakup odbywa się po zalogowaniu, z poziomu karty działki. <a href="/cennik">Cennik</a>.</p>
    """
    json_ld = page_json_ld(
        path="/przykladowy-raport",
        title=meta["title"],
        crumbs=[("Strona główna", "/"), ("Przykładowy raport", "/przykladowy-raport")],
        extra_nodes=[
            {
                "@type": "DigitalDocument",
                "name": "Przykładowy raport PDF działki Zakrzewska Wola 26",
                "url": "https://radargruntow.pl/static/przyklad/Raport-Radar-Gruntow-Zakrzewska-Wola-26.pdf",
                "encodingFormat": "application/pdf",
                "datePublished": "2027-01-01",
                "inLanguage": "pl-PL",
                "isAccessibleForFree": True,
            }
        ],
    )
    return render_public_page(
        title=meta["title"],
        heading="Przykładowy raport PDF działki",
        description=meta["description"],
        path="/przykladowy-raport",
        body=body,
        legal=legal,
        json_ld=json_ld,
    )


def homepage_fallback_html() -> str:
    items = []
    for question, answer in FAQ_ITEMS[:6]:
        items.append(f"<h3>{escape(question)}</h3><p>{escape(answer)}</p>")
    return f"""
    <section class="seo-landing" id="o-serwisie">
      <div class="seo-landing-inner">
        <h2>Czym jest {escape(SITE_NAME)}</h2>
        <p>{escape(SITE_TAGLINE)}. Wpisuje się numer działki albo klika mapę. Karta zbiera MPZP, plan ogólny, ceny RCN, uzbrojenie GESUT i ryzyka z publicznych usług. Gdy źródło milczy, pole zostaje oznaczone jako brak danych.</p>
        <p>Wyszukiwanie po TERYT korzysta z krajowej usługi ULDK. Przetargi, obserwacja planów i filtry obszaru obejmują województwo mazowieckie.</p>
        <nav class="seo-links" aria-label="Opis serwisu">
          <a href="/jak-to-dziala">Jak to działa</a>
          <a href="/faq">Pytania i odpowiedzi</a>
          <a href="/cennik">Cennik</a>
          <a href="/przykladowy-raport">Przykładowy raport</a>
          <a href="/newsletter">Newsletter</a>
        </nav>
        <h2>Najczęstsze pytania</h2>
        {''.join(items)}
        <p><a href="/faq">Wszystkie pytania i odpowiedzi</a></p>
      </div>
    </section>
    """
