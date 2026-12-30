"""Tabela publicznych źródeł przetargów na sprzedaż gruntów.

Dodanie źródła to wpis w SOURCES. Parser wybiera się polem platform.
Pola pozycji nie są uzupełniane z tej tabeli — gmina i powiat opisują źródło,
a nie konkretną działkę, chyba że ogłoszenie samo ich nie podaje.
"""

from __future__ import annotations

from app.bip_registry import generated_tender_sources

# platform:
#   html      — lista odnośników albo kart HTML
#   rss       — kanał RSS/Atom
#   spa       — BIP z API /api/menu/{menu_id}/articles
#   konstancin— tabele przetargów nieruchomości
#   eto       — tablica ogłoszeń m.st. Warszawy
#   amw       — karty przetargów AMW
#   pkp       — lista przetargów PKP S.A.
#   komornik  — karty licytacji na licytacje.komornik.pl
#   kowr      — harmonogram PDF OT Warszawa
#   gov_list  — lista ogłoszeń na gov.pl / samorzad.gov.pl

CORE_SOURCES: list[dict] = [
    # --- KOWR i sprzedawcy krajowi ---
    {
        "id": "kowr-ot-warszawa",
        "name": "KOWR OT Warszawa — harmonogram",
        "url": "https://www.gov.pl/web/kowr/ot-warszawa2",
        "platform": "kowr",
        "powiat": None,
        "gmina": None,
        "note": "Harmonogram z PDF na gov.pl. Portal nieruchomoscikowr.gov.pl blokuje automatyczne pobranie.",
    },
    {
        "id": "komornik-mazowieckie",
        "name": "Licytacje komornicze — grunty mazowieckie",
        "url": "https://licytacje.komornik.pl/wyszukiwarka-licytacji?province=mazowieckie",
        "platform": "komornik",
        "powiat": None,
        "gmina": None,
        "note": "Oficjalny portal KRK. elicytacje.komornik.pl przekierowuje tutaj. Bierzemy karty z kategorią gruntów albo działką.",
    },
    {
        "id": "amw-przetargi",
        "name": "AMW — przetargi nieruchomości",
        "url": "https://amw.com.pl/pl/nieruchomosci/przetargi-nieruchomosci?wojewodztwo=mazowieckie",
        "platform": "amw",
        "powiat": None,
        "gmina": None,
        "note": "Agencja Mienia Wojskowego. Najem, dzierżawa i lokale są pomijane.",
    },
    {
        "id": "pkp-przetargi",
        "name": "PKP S.A. — przetargi nieruchomości",
        "url": "https://www.pkp.pl/pl/nieruchomosci-przetargi?menu=2",
        "platform": "pkp",
        "powiat": None,
        "gmina": None,
        "note": "Lista przetargów PKP. Filtr województwa mazowieckiego jest stosowany po odczycie karty.",
    },
    {
        "id": "kzn-gov",
        "name": "KZN — gov.pl",
        "url": "https://www.gov.pl/web/kzn",
        "platform": "html",
        "powiat": None,
        "gmina": None,
        "note": "BIP kzn.bip.gov.pl przy próbie pobrania zwrócił HTTP 403. Zostaje strona gov.pl i odnośnik.",
    },
    {
        "id": "lasy-rdlp-warszawa",
        "name": "Lasy Państwowe — RDLP Warszawa",
        "url": "https://bip2.lasy.gov.pl/pl/bip/dg/rdlp_warszawa/",
        "platform": "html",
        "powiat": None,
        "gmina": None,
        "note": "BIP RDLP Warszawa. Wykazy sprzedaży LP są też na gov.pl DGLP.",
    },
    {
        "id": "lasy-dglp",
        "name": "Lasy Państwowe — nieruchomości do sprzedaży",
        "url": "https://www.gov.pl/web/dglp/nieruchomosci-przeznaczone-do-sprzedazy",
        "platform": "html",
        "powiat": None,
        "gmina": None,
        "note": "Zbiorcza strona DGLP. Pozycja wchodzi na listę tylko gdy tytuł mówi o sprzedaży gruntu albo działki.",
    },
    # --- Warszawa i Mazowsze ---
    {
        "id": "warszawa-eto",
        "name": "Miasto stołeczne Warszawa — ETO sprzedaż",
        "url": "https://eto.um.warszawa.pl/category/158/announcement",
        "platform": "eto",
        "powiat": "warszawski",
        "gmina": "Warszawa",
        "teryt_gmina": "1465011",
        "note": "Elektroniczna tablica ogłoszeń UM Warszawa, kategoria sprzedaż.",
    },
    {
        "id": "mazovia-przetargi",
        "name": "Urząd Marszałkowski Mazowiecki — gospodarowanie nieruchomościami",
        "url": "https://mazovia.pl/pl/bip/zalatw-sprawe/nieruchomosci/gospodarowanie-nieruchomosciami-ogloszenia-i-przetargi/",
        "platform": "html",
        "powiat": None,
        "gmina": None,
        "note": "Przetargi i wykazy województwa mazowieckiego.",
    },
    {
        "id": "wojewoda-wykazy",
        "name": "Mazowiecki Urząd Wojewódzki — wykazy nieruchomości SP",
        "url": "https://bip.mazowieckie.pl/artykul/wykaz-nieruchomosci-skarbu-panstwa-za-2026-r",
        "platform": "html",
        "powiat": None,
        "gmina": None,
        "note": "Wykaz zbiorczy wojewody. Wiersz tabeli jest brany, gdy mówi o sprzedaży działki.",
    },
    {
        "id": "wojewoda-ogloszenia",
        "name": "Mazowiecki Urząd Wojewódzki — ogłoszenia Wydziału Skarbu Państwa",
        "url": "https://bip.mazowieckie.pl/artykuly/ogloszenia-wydzialu-skarbu-panstwa-i-nieruchomosci",
        "platform": "html",
        "powiat": None,
        "gmina": None,
        "note": "Ogłoszenia wydziału nieruchomości MUW.",
    },
    # --- powiat piaseczyński ---
    {
        "id": "piaseczno-tablica",
        "name": "BIP Piaseczno — tablica ogłoszeń",
        "url": "https://bip.piaseczno.eu/artykuly/21/tablica-ogloszen",
        "platform": "html",
        "powiat": "piaseczyński",
        "gmina": "Piaseczno",
        "teryt_gmina": "1418043",
        "note": "Tablica ogłoszeń gminy Piaseczno.",
    },
    {
        "id": "piaseczno-rss",
        "name": "BIP Piaseczno — RSS",
        "url": "https://bip.piaseczno.eu/rss",
        "platform": "rss",
        "powiat": "piaseczyński",
        "gmina": "Piaseczno",
        "teryt_gmina": "1418043",
        "note": "Kanał RSS BIP Piaseczno.",
    },
    {
        "id": "piaseczno-nieruchomosci",
        "name": "Piaseczno — nieruchomości gminy",
        "url": "https://piaseczno.eu/nieruchomosci/",
        "platform": "html",
        "powiat": "piaseczyński",
        "gmina": "Piaseczno",
        "teryt_gmina": "1418043",
        "note": "Serwis miasta z listą przetargów na nieruchomości.",
    },
    {
        "id": "konstancin-przetargi",
        "name": "BIP Konstancin-Jeziorna — przetargi nieruchomości",
        "url": "https://bip.konstancinjeziorna.pl/przetargi-nieruchomosci/1/5",
        "platform": "konstancin",
        "powiat": "piaseczyński",
        "gmina": "Konstancin-Jeziorna",
        "teryt_gmina": "1418023",
        "note": "Tabele przetargów z ceną i datą, gdy są na liście.",
    },
    {
        "id": "konstancin-rss",
        "name": "BIP Konstancin-Jeziorna — RSS",
        "url": "https://bip.konstancinjeziorna.pl/rss",
        "platform": "rss",
        "powiat": "piaseczyński",
        "gmina": "Konstancin-Jeziorna",
        "teryt_gmina": "1418023",
        "note": "Kanał RSS BIP Konstancin-Jeziorna.",
    },
    {
        "id": "gora-kalwaria-przetargi",
        "name": "BIP Góra Kalwaria — przetargi",
        "url": "https://bip.gorakalwaria.pl/wiadomosci/14282/lista/1/przetargi",
        "platform": "html",
        "powiat": "piaseczyński",
        "gmina": "Góra Kalwaria",
        "teryt_gmina": "1418013",
        "note": "Lista przetargów wydziału mienia.",
    },
    {
        "id": "lesznowola-bip",
        "name": "BIP Lesznowola",
        "url": "https://bip.lesznowola.pl/",
        "platform": "html",
        "powiat": "piaseczyński",
        "gmina": "Lesznowola",
        "teryt_gmina": "1418032",
        "note": "Strona główna BIP. Pozycje tylko z tytułów o sprzedaży gruntu.",
    },
    {
        "id": "prazmow-ogloszenia",
        "name": "BIP Prażmów — ogłoszenia",
        "url": "https://bip.prazmow.pl/gmina-prazmow/ogloszenia",
        "platform": "html",
        "powiat": "piaseczyński",
        "gmina": "Prażmów",
        "teryt_gmina": "1418052",
        "note": "Ogłoszenia i wykazy gminy Prażmów.",
    },
    {
        "id": "tarczyn-www",
        "name": "Tarczyn — serwis urzędu",
        "url": "https://tarczyn.pl/",
        "platform": "html",
        "powiat": "piaseczyński",
        "gmina": "Tarczyn",
        "teryt_gmina": "1418063",
        "note": "BIP bip.tarczyn.pl ma niepełny łańcuch certyfikatu. Ogłoszenia są też na tarczyn.pl.",
    },
    {
        "id": "starostwo-piaseczno",
        "name": "BIP Powiat Piaseczyński — oferty sprzedaży",
        "url": "https://bip.piaseczno.pl/artykuly/oferty-sprzedazy-1",
        "platform": "html",
        "powiat": "piaseczyński",
        "gmina": None,
        "note": "Sprzedaż nieruchomości powiatu i Skarbu Państwa.",
    },
    # --- powiat grójecki ---
    {
        "id": "grojec-przetargi",
        "name": "BIP Gmina i Miasto Grójec — przetargi",
        "url": "https://bip.grojecmiasto.pl/wiadomosci/15329/przetargi_na_nieruchomosci",
        "platform": "html",
        "powiat": "grójecki",
        "gmina": "Grójec",
        "teryt_gmina": "1406053",
        "note": "Przetargi na nieruchomości.",
    },
    {
        "id": "grojec-wykazy",
        "name": "BIP Gmina i Miasto Grójec — wykazy",
        "url": "https://bip.grojecmiasto.pl/struktura/1/3013/dokumenty/15330/lista/1",
        "platform": "html",
        "powiat": "grójecki",
        "gmina": "Grójec",
        "teryt_gmina": "1406053",
        "note": "Wykazy nieruchomości. Wykaz to jeszcze nie przetarg.",
    },
    {
        "id": "belsk-oferty",
        "name": "BIP Belsk Duży — oferty sprzedaży",
        "url": "https://bip.belskduzy.pl/index.php?cmd=zawartosc&id=51&opt=pokaz",
        "platform": "html",
        "powiat": "grójecki",
        "gmina": "Belsk Duży",
        "teryt_gmina": "1406012",
        "note": "Aktualne oferty sprzedaży.",
    },
    {
        "id": "bledow-bip",
        "name": "BIP Błędów",
        "url": "https://bip.bledow.pl/",
        "platform": "html",
        "powiat": "grójecki",
        "gmina": "Błędów",
        "teryt_gmina": "1406022",
        "note": "BIP gminy Błędów.",
    },
    {
        "id": "chynow-przetargi",
        "name": "BIP Chynów — przetargi",
        "url": "https://bip.chynow.pl/lista/przetargi",
        "platform": "html",
        "powiat": "grójecki",
        "gmina": "Chynów",
        "teryt_gmina": "1406032",
        "note": "Lista przetargów gminy Chynów.",
    },
    {
        "id": "goszczyn-bip",
        "name": "BIP Goszczyn",
        "url": "https://bip.goszczyn.pl/",
        "platform": "html",
        "powiat": "grójecki",
        "gmina": "Goszczyn",
        "teryt_gmina": "1406042",
        "note": "BIP gminy Goszczyn.",
    },
    {
        "id": "jasieniec-bip",
        "name": "BIP Jasieniec",
        "url": "https://bip.jasieniec.pl/",
        "platform": "html",
        "powiat": "grójecki",
        "gmina": "Jasieniec",
        "teryt_gmina": "1406062",
        "note": "BIP gminy Jasieniec.",
    },
    {
        "id": "mogielnica-oferty",
        "name": "BIP Mogielnica — oferty",
        "url": "https://bip.mogielnica.pl/wiadomosci/4/lista/oferty",
        "platform": "html",
        "powiat": "grójecki",
        "gmina": "Mogielnica",
        "teryt_gmina": "1406073",
        "note": "Oferty inwestycyjne i sprzedaż działek.",
    },
    {
        "id": "nowe-miasto-bip",
        "name": "BIP Nowe Miasto nad Pilicą",
        "url": "https://bip.nowemiasto.pl/",
        "platform": "html",
        "powiat": "grójecki",
        "gmina": "Nowe Miasto nad Pilicą",
        "teryt_gmina": "1406083",
        "note": "BIP gminy Nowe Miasto nad Pilicą.",
    },
    {
        "id": "pniewy-bip",
        "name": "BIP Pniewy",
        "url": "https://bip.pniewy.pl/",
        "platform": "html",
        "powiat": "grójecki",
        "gmina": "Pniewy",
        "teryt_gmina": "1406092",
        "note": "BIP gminy Pniewy.",
    },
    {
        "id": "warka-www",
        "name": "Warka — portal urzędu",
        "url": "https://warka.pl/",
        "platform": "html",
        "powiat": "grójecki",
        "gmina": "Warka",
        "teryt_gmina": "1406113",
        "note": "bip.warka.pl przekierowuje na portal miasta.",
    },
    {
        "id": "warka-archiwum-sprzedaz",
        "name": "Warka — sprzedaż nieruchomości (archiwum)",
        "url": "https://archiwum.warka.pl/p%2c4%2csprzedaz-nieruchomosci.html",
        "platform": "html",
        "powiat": "grójecki",
        "gmina": "Warka",
        "teryt_gmina": "1406113",
        "note": "Archiwalna lista sprzedaży nieruchomości gminy Warka.",
    },
    {
        "id": "starostwo-grojec",
        "name": "BIP Powiat Grójecki",
        "url": "https://bip.grojec.pl/",
        "platform": "html",
        "powiat": "grójecki",
        "gmina": None,
        "note": "BIP starostwa grójeckiego.",
    },
    # --- powiat pruszkowski ---
    {
        "id": "pruszkow-rss",
        "name": "BIP Pruszków — RSS",
        "url": "https://bip.um.pruszkow.pl/rss",
        "platform": "rss",
        "powiat": "pruszkowski",
        "gmina": "Pruszków",
        "teryt_gmina": "1421021",
        "note": "Kanał RSS BIP miasta Pruszkowa.",
    },
    {
        "id": "piastow-ogloszenia",
        "name": "BIP Piastów — ogłoszenia",
        "url": "https://bip.piastow.pl/lista/ogloszenia",
        "platform": "html",
        "powiat": "pruszkowski",
        "gmina": "Piastów",
        "teryt_gmina": "1421011",
        "note": "Ogłoszenia miasta Piastowa.",
    },
    {
        "id": "brwinow-bip",
        "name": "BIP Brwinów",
        "url": "https://bip.brwinow.pl/",
        "platform": "spa",
        "menu_id": None,
        "powiat": "pruszkowski",
        "gmina": "Brwinów",
        "teryt_gmina": "1421033",
        "note": "BIP Brwinowa jest aplikacją JS. Bez znanego identyfikatora menu zostaje odczyt HTML i odnośnik.",
    },
    {
        "id": "michalowice-bip",
        "name": "BIP Michałowice",
        "url": "https://bip.michalowice.pl/",
        "platform": "html",
        "powiat": "pruszkowski",
        "gmina": "Michałowice",
        "teryt_gmina": "1421042",
        "note": "BIP gminy Michałowice.",
    },
    {
        "id": "nadarzyn-komunikaty",
        "name": "BIP Nadarzyn — komunikaty i ogłoszenia",
        "url": "https://bip.nadarzyn.pl/73,komunikaty-i-ogloszenia",
        "platform": "html",
        "powiat": "pruszkowski",
        "gmina": "Nadarzyn",
        "teryt_gmina": "1421052",
        "note": "Komunikaty, wykazy i przetargi gminy Nadarzyn.",
    },
    {
        "id": "raszyn-bip",
        "name": "BIP Raszyn",
        "url": "https://bip.raszyn.pl/",
        "platform": "html",
        "powiat": "pruszkowski",
        "gmina": "Raszyn",
        "teryt_gmina": "1421062",
        "note": "BIP gminy Raszyn.",
    },
    {
        "id": "starostwo-pruszkow",
        "name": "Powiat Pruszkowski — ogłoszone przetargi",
        "url": "https://samorzad.gov.pl/web/powiat-pruszkowski/ogloszone-przetargi",
        "platform": "gov_list",
        "powiat": "pruszkowski",
        "gmina": None,
        "note": "Lista sprzedaży działek powiatu na samorzad.gov.pl.",
    },
    # --- warszawski zachodni ---
    {
        "id": "ozarow-zbycie",
        "name": "BIP Ożarów Mazowiecki — nieruchomości do zbycia",
        "url": "https://bip.ozarow-mazowiecki.pl/m,20188,nieruchomosci-przeznaczone-do-zbycia.html",
        "platform": "spa",
        "menu_id": 20188,
        "powiat": "warszawski zachodni",
        "gmina": "Ożarów Mazowiecki",
        "teryt_gmina": "1432063",
        "note": "API BIP listy nieruchomości przeznaczonych do zbycia.",
    },
    {
        "id": "lomianki-bip",
        "name": "BIP Łomianki",
        "url": "https://bip.lomianki.pl/",
        "platform": "html",
        "powiat": "warszawski zachodni",
        "gmina": "Łomianki",
        "teryt_gmina": "1432053",
        "note": "BIP Łomianek.",
    },
    {
        "id": "stare-babice-bip",
        "name": "BIP Stare Babice",
        "url": "https://bip.stare-babice.pl/",
        "platform": "html",
        "powiat": "warszawski zachodni",
        "gmina": "Stare Babice",
        "teryt_gmina": "1432072",
        "note": "BIP gminy Stare Babice.",
    },
    {
        "id": "izabelin-nieruchomosci",
        "name": "BIP Izabelin — nieruchomości",
        "url": "https://bip.izabelin.pl/urzadgminy,m,5444,dot-nieruchomosci.html",
        "platform": "spa",
        "menu_id": 5444,
        "powiat": "warszawski zachodni",
        "gmina": "Izabelin",
        "teryt_gmina": "1432022",
        "note": "API BIP działu nieruchomości.",
    },
    {
        "id": "leszno-bip",
        "name": "BIP Gmina Leszno",
        "url": "https://bip.gminaleszno.pl/",
        "platform": "html",
        "powiat": "warszawski zachodni",
        "gmina": "Leszno",
        "teryt_gmina": "1432042",
        "note": "BIP gminy Leszno koło Kampinosu, nie miasta Leszna.",
    },
    {
        "id": "blonie-bip",
        "name": "BIP Błonie — ogłoszenia nieruchomości 2026",
        "url": "https://bip.blonie.pl/articles/401/2026?m=401",
        "platform": "html",
        "powiat": "warszawski zachodni",
        "gmina": "Błonie",
        "teryt_gmina": "1432013",
        "note": "Ogłoszenia przetargów gminy Błonie.",
    },
    {
        "id": "kampinos-bip",
        "name": "BIP Kampinos",
        "url": "https://bip.kampinos.pl/",
        "platform": "html",
        "powiat": "warszawski zachodni",
        "gmina": "Kampinos",
        "teryt_gmina": "1432032",
        "note": "BIP gminy Kampinos.",
    },
    {
        "id": "starostwo-pwz",
        "name": "BIP Powiat Warszawski Zachodni",
        "url": "https://bip.pwz.pl/",
        "platform": "html",
        "powiat": "warszawski zachodni",
        "gmina": None,
        "note": "BIP starostwa w Ożarowie Mazowieckim.",
    },
    # --- grodziski ---
    {
        "id": "grodzisk-wgn",
        "name": "BIP Grodzisk Mazowiecki — gospodarka nieruchomościami",
        "url": "https://bip.grodzisk.pl/m,5552,ogloszenia-wydzialu-gospodarki-nieruchomosciami.html",
        "platform": "spa",
        "menu_id": 5552,
        "powiat": "grodziski",
        "gmina": "Grodzisk Mazowiecki",
        "teryt_gmina": "1405043",
        "note": "API BIP ogłoszeń wydziału nieruchomości.",
    },
    {
        "id": "milanowek-ogloszenia",
        "name": "BIP Milanówek — ogłoszenia",
        "url": "https://bip.milanowek.pl/ogloszenia.html",
        "platform": "html",
        "powiat": "grodziski",
        "gmina": "Milanówek",
        "teryt_gmina": "1405011",
        "note": "Ogłoszenia miasta Milanówka.",
    },
    {
        "id": "podkowa-bip",
        "name": "BIP Podkowa Leśna",
        "url": "https://bip.podkowalesna.pl/",
        "platform": "html",
        "powiat": "grodziski",
        "gmina": "Podkowa Leśna",
        "teryt_gmina": "1405021",
        "note": "BIP Podkowy Leśnej.",
    },
    {
        "id": "jaktorow-przetargi",
        "name": "BIP Jaktorów — przetargi na sprzedaż nieruchomości",
        "url": "https://bip.jaktorow.pl/artykul/przetargi-na-sprzedaz-nieruchomosci-gminnych",
        "platform": "html",
        "powiat": "grodziski",
        "gmina": "Jaktorów",
        "teryt_gmina": "1405052",
        "note": "Przetargi na sprzedaż nieruchomości gminnych.",
    },
    {
        "id": "zabiawola-bip",
        "name": "BIP Żabia Wola",
        "url": "https://bip.zabiawola.akcessnet.net/",
        "platform": "html",
        "powiat": "grodziski",
        "gmina": "Żabia Wola",
        "teryt_gmina": "1405062",
        "note": "BIP gminy Żabia Wola. bip.zabiawola.pl nie zestawił połączenia TLS.",
    },
    {
        "id": "baranow-bip",
        "name": "BIP Baranów",
        "url": "https://bip.baranow.pl/",
        "platform": "html",
        "powiat": "grodziski",
        "gmina": "Baranów",
        "teryt_gmina": "1405032",
        "note": "BIP gminy Baranów.",
    },
    {
        "id": "starostwo-grodzisk",
        "name": "BIP Powiat Grodziski — sprzedaż nieruchomości",
        "url": "https://bip.powiat-grodziski.pl/index.php?cmd=zawartosc&id=4310&opt=pokaz",
        "platform": "html",
        "powiat": "grodziski",
        "gmina": None,
        "note": "Sprzedaż nieruchomości Skarbu Państwa i powiatu.",
    },
    # --- otwocki ---
    {
        "id": "otwock-bip",
        "name": "BIP Otwock",
        "url": "https://bip.otwock.pl/",
        "platform": "html",
        "powiat": "otwocki",
        "gmina": "Otwock",
        "teryt_gmina": "1417021",
        "note": "BIP miasta Otwocka.",
    },
    {
        "id": "jozefow-dzialki",
        "name": "Józefów — działki na sprzedaż",
        "url": "https://jozefow.pl/sprzedaz_dzialek/?p=1",
        "platform": "html",
        "powiat": "otwocki",
        "gmina": "Józefów",
        "teryt_gmina": "1417011",
        "note": "Lista przetargów na działki miasta Józefowa. bip.jozefow.pl nie zestawił TLS.",
    },
    {
        "id": "karczew-bip",
        "name": "BIP Karczew",
        "url": "https://bip.karczew.pl/",
        "platform": "html",
        "powiat": "otwocki",
        "gmina": "Karczew",
        "teryt_gmina": "1417043",
        "note": "BIP miasta Karczew.",
    },
    {
        "id": "celestynow-www",
        "name": "Celestynów — portal urzędu",
        "url": "https://www.celestynow.pl/",
        "platform": "html",
        "powiat": "otwocki",
        "gmina": "Celestynów",
        "teryt_gmina": "1417032",
        "note": "BIP bip.celestynow.pl ma niepełny łańcuch certyfikatu.",
    },
    {
        "id": "wiazowna-nieruchomosci",
        "name": "BIP Wiązowna — nieruchomości sprzedaż i dzierżawa",
        "url": "https://bip.ugwiazowna.nv.pl/urzad,m,7046,nieruchomosci-sprzedaz-dzierzawa.html",
        "platform": "spa",
        "menu_id": 7046,
        "powiat": "otwocki",
        "gmina": "Wiązowna",
        "teryt_gmina": "1417082",
        "note": "API BIP listy nieruchomości. Dzierżawa jest pomijana.",
    },
    {
        "id": "kolbiel-bip",
        "name": "BIP Kołbiel",
        "url": "https://kolbiel.biuletyn.net/",
        "platform": "html",
        "powiat": "otwocki",
        "gmina": "Kołbiel",
        "teryt_gmina": "1417052",
        "note": "BIP Kołbieli. bip.kolbiel.pl zwrócił HTTP 403.",
    },
    {
        "id": "osieck-bip",
        "name": "BIP Osieck",
        "url": "https://gminaosieck.bip.gov.pl/",
        "platform": "html",
        "powiat": "otwocki",
        "gmina": "Osieck",
        "teryt_gmina": "1417063",
        "note": "BIP gminy Osieck na bip.gov.pl.",
    },
    {
        "id": "sobienie-bip",
        "name": "BIP Sobienie-Jeziory",
        "url": "https://sobienie-jeziory.biuletyn.net/",
        "platform": "html",
        "powiat": "otwocki",
        "gmina": "Sobienie-Jeziory",
        "teryt_gmina": "1417072",
        "note": "BIP gminy Sobienie-Jeziory.",
    },
    {
        "id": "starostwo-otwock",
        "name": "BIP Powiat Otwocki — nieruchomości",
        "url": "https://www.bip.powiat-otwocki.pl/94,nieruchomosci",
        "platform": "html",
        "powiat": "otwocki",
        "gmina": None,
        "note": "Nieruchomości starostwa otwockiego.",
    },
    # --- dalszy pierścień ---
    {
        "id": "legionowo-bip",
        "name": "BIP Legionowo",
        "url": "https://bip.legionowo.pl/",
        "platform": "spa",
        "menu_id": None,
        "powiat": "legionowski",
        "gmina": "Legionowo",
        "teryt_gmina": "1408011",
        "note": "BIP Legionowa jest aplikacją JS.",
    },
    {
        "id": "starostwo-legionowo",
        "name": "BIP Powiat Legionowski",
        "url": "https://bip.powiat-legionowski.pl/",
        "platform": "html",
        "powiat": "legionowski",
        "gmina": None,
        "note": "BIP starostwa legionowskiego.",
    },
    {
        "id": "wolomin-mienie",
        "name": "BIP Wołomin — zbycie mienia",
        "url": "https://bip.wolomin.org/artykuly/zbycie-nabycie-mienia",
        "platform": "html",
        "powiat": "wołomiński",
        "gmina": "Wołomin",
        "teryt_gmina": "1434123",
        "note": "Zbycie mienia gminy Wołomin. bip.wolomin.pl nie zestawił TLS.",
    },
    {
        "id": "minsk-gmina-bip",
        "name": "BIP Gmina Mińsk Mazowiecki",
        "url": "https://www.bip.minskmazowiecki.pl/",
        "platform": "html",
        "powiat": "miński",
        "gmina": "Mińsk Mazowiecki",
        "teryt_gmina": "1412112",
        "note": "BIP gminy wiejskiej Mińsk Mazowiecki.",
    },
    {
        "id": "starostwo-minsk",
        "name": "BIP Powiat Miński",
        "url": "https://bip.powiatminski.pl/",
        "platform": "html",
        "powiat": "miński",
        "gmina": None,
        "note": "BIP starostwa mińskiego.",
    },
    {
        "id": "nowy-dwor-bip",
        "name": "BIP Nowy Dwór Mazowiecki",
        "url": "https://bip.nowydwormaz.pl/",
        "platform": "html",
        "powiat": "nowodworski",
        "gmina": "Nowy Dwór Mazowiecki",
        "teryt_gmina": "1414011",
        "note": "BIP miasta Nowy Dwór Mazowiecki.",
    },
    {
        "id": "starostwo-nowodwor",
        "name": "BIP Powiat Nowodworski",
        "url": "https://bip.nowodworski.pl/",
        "platform": "html",
        "powiat": "nowodworski",
        "gmina": None,
        "note": "BIP starostwa nowodworskiego.",
    },
]


def _merge_sources() -> list[dict]:
    merged = []
    seen_ids = set()
    seen_urls = set()
    covered_gminy = set()
    covered_starostwa = set()
    for source in CORE_SOURCES:
        item = dict(source)
        item.setdefault("enabled", True)
        merged.append(item)
        seen_ids.add(item["id"])
        seen_urls.add((item.get("url") or "").rstrip("/").lower())
        teryt = "".join(ch for ch in str(item.get("teryt_gmina") or "") if ch.isdigit())[:6]
        if teryt:
            covered_gminy.add(teryt)
        elif item.get("powiat") and not item.get("gmina"):
            covered_starostwa.add(str(item.get("powiat") or "").lower())
    for source in generated_tender_sources():
        url_key = (source.get("url") or "").rstrip("/").lower()
        teryt = "".join(ch for ch in str(source.get("teryt_gmina") or "") if ch.isdigit())[:6]
        if source["id"] in seen_ids:
            continue
        if url_key and url_key in seen_urls and not source.get("generated"):
            continue
        if source.get("gmina") and teryt in covered_gminy:
            continue
        if not source.get("gmina") and str(source.get("powiat") or "").lower() in covered_starostwa:
            continue
        merged.append(source)
        seen_ids.add(source["id"])
        if url_key:
            seen_urls.add(url_key)
        if teryt:
            covered_gminy.add(teryt)
        elif source.get("powiat"):
            covered_starostwa.add(str(source.get("powiat") or "").lower())
    return merged


SOURCES: list[dict] = _merge_sources()


def enabled_sources() -> list[dict]:
    return [item for item in SOURCES if item.get("enabled", True) and str(item.get("url") or "").startswith("http")]


def public_links() -> list[dict]:
    links = [
        {
            "title": "KOWR — serwis gov.pl",
            "url": "https://www.gov.pl/web/kowr",
            "note": "Ogłoszenia oddziałów terenowych. Portal ofert blokuje automatyczne pobranie.",
        },
        {
            "title": "Działki w zasobie KOWR (WMS GUGiK)",
            "url": "https://mapy.geoportal.gov.pl/wss/ext/kowr",
            "note": "Warstwa mówi, czy działka jest w zasobie, a nie czy jest wystawiona na przetarg.",
        },
        {
            "title": "KZN BIP — sprzedaż nieruchomości",
            "url": "https://kzn.bip.gov.pl/sprzedaz-nieruchomosci/",
            "note": "Przy automatycznym pobraniu BIP KZN zwrócił HTTP 403. Odnośnik zostaje do ręcznego otwarcia.",
        },
        {
            "title": "E-licytacje komornicze",
            "url": "https://elicytacje.komornik.pl/",
            "note": "Adres przekierowuje na portal licytacje.komornik.pl.",
        },
        {
            "title": "BIP Warszawa",
            "url": "https://bip.warszawa.pl/",
            "note": "Strona główna BIP miasta. Lista sprzedaży jest czytana z ETO.",
        },
    ]
    seen = {item["url"] for item in links}
    for source in SOURCES:
        url = source.get("url") or ""
        if not url.startswith("http") or url in seen:
            continue
        seen.add(source["url"])
        note = source.get("note") or "Źródło publiczne. Pozycja trafia na listę tylko po odczycie ogłoszenia."
        if not source.get("enabled", True):
            note = source.get("disabled_reason") or note
        links.append(
            {
                "title": source["name"],
                "url": source["url"],
                "note": note,
            }
        )
    return links
