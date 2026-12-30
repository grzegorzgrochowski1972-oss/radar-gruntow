"""Strony Regulaminu, Polityki prywatności i danych firmy z LEGAL_* ."""

from __future__ import annotations

from html import escape

from app.config import legal_settings

EFFECTIVE_DATE = "30 grudnia 2026 r."


def regulamin_html() -> str:
    legal = legal_settings()
    return _page(
        title="Regulamin — Ar — Radar gruntów",
        heading="Regulamin świadczenia usług drogą elektroniczną",
        body=_regulamin_body(legal),
        legal=legal,
    )


def privacy_html() -> str:
    legal = legal_settings()
    return _page(
        title="Polityka prywatności i cookies — Ar — Radar gruntów",
        heading="Polityka prywatności i plików cookies (RODO)",
        body=_privacy_body(legal),
        legal=legal,
    )


def contact_html() -> str:
    legal = legal_settings()
    return _page(
        title="Dane firmy i kontakt — Ar — Radar gruntów",
        heading="Dane firmy i kontakt",
        body=_contact_body(legal),
        legal=legal,
    )


def provider_identity_html(legal: dict[str, str]) -> str:
    name = escape(legal["company_name"])
    nip = escape(legal["nip"])
    address = escape(legal["address"])
    email = escape(legal["email"])
    phone = escape(legal["phone"])
    ids = f"NIP: {nip}"
    if legal.get("regon"):
        ids += f", REGON: {escape(legal['regon'])}"
    return (
        f"{name}, {ids}, adres: {address}, "
        f"e-mail: <a href=\"mailto:{email}\">{email}</a>, telefon: {phone}"
    )


def _tel_href(phone: str) -> str:
    cleaned = "".join(ch for ch in phone if ch.isdigit() or ch == "+")
    return cleaned or phone


def _footer_html(legal: dict[str, str]) -> str:
    email = escape(legal["email"])
    return f"""
    <footer>
      <a href="/regulamin">Regulamin</a>
      ·
      <a href="/polityka-prywatnosci">Polityka prywatności</a>
      ·
      <a href="/kontakt">Dane firmy i kontakt</a>
      ·
      <a href="/newsletter">Newsletter</a>
      ·
      <a href="mailto:{email}">{email}</a>
    </footer>"""


def _page(*, title: str, heading: str, body: str, legal: dict[str, str]) -> str:
    return f"""<!DOCTYPE html>
<html lang="pl">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{escape(title)}</title>
  <meta name="theme-color" content="#0D5C5C" />
  <link rel="icon" type="image/svg+xml" href="/static/ar-logo.svg" />
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap" rel="stylesheet" />
  <style>
    :root {{ --ink:#101820; --muted:#667085; --line:#e6e9ee; --accent:#0f766e; --accent-2:#115e59; --bg:#f3f5f7; }}
    * {{ box-sizing: border-box; }}
    body {{ margin:0; color:var(--ink); background:var(--bg); font-family:Inter,"Segoe UI",sans-serif; line-height:1.6; }}
    a {{ color:var(--accent-2); }}
    .top {{
      display:flex; align-items:center; justify-content:space-between; gap:16px;
      min-height:56px; padding:8px 16px; background:#fff; border-bottom:1px solid var(--line);
    }}
    .brand {{ display:flex; align-items:center; gap:10px; color:inherit; text-decoration:none; }}
    .brand img {{ width:32px; height:32px; border-radius:9px; }}
    .brand strong {{ display:block; font-size:18px; letter-spacing:-0.04em; color:#0b2545; }}
    .brand span {{ display:block; color:var(--muted); font-size:11px; }}
    .top-links {{ display:flex; gap:8px; flex-wrap:wrap; }}
    .top-links a {{ font-weight:600; text-decoration:none; padding:8px 10px; border-radius:9px; }}
    .top-links a:hover {{ background:#f0fdfa; }}
    .top-links a:focus-visible, .brand:focus-visible, .back:focus-visible {{ outline:2px solid var(--accent); outline-offset:2px; }}
    .wrap {{ max-width: 820px; margin: 0 auto; padding: 24px 20px 40px; }}
    .back {{ display:inline-block; margin-bottom: 18px; font-weight:600; text-decoration:none; }}
    .back:hover {{ text-decoration:underline; }}
    article {{ background:#fff; border:1px solid var(--line); border-radius:18px; padding: 24px 22px 12px; }}
    h1 {{ margin:0 0 8px; font-size:28px; letter-spacing:-0.03em; color:var(--accent-2); }}
    h2 {{ margin: 26px 0 8px; font-size:18px; color:var(--accent-2); }}
    p, li {{ font-size:15px; }}
    footer {{
      display:flex; flex-wrap:wrap; justify-content:center; gap:12px;
      margin:0; padding:8px 16px; color:var(--muted); font-size:12px;
      background:#fff; border-top:1px solid var(--line);
    }}
    footer a {{ font-weight:600; }}
    .contact-list {{ list-style:none; padding:0; margin: 12px 0 18px; }}
    .contact-list li {{ margin: 0 0 10px; }}
    .contact-list span {{ display:block; color:var(--muted); font-size:13px; }}
    @media (max-width: 768px) {{
      .wrap {{ padding: 16px 14px 32px; overflow-x: hidden; }}
      .brand strong {{ font-size: 18px; }}
      article {{ padding: 16px 14px 8px; }}
      h1 {{ font-size: 22px; overflow-wrap: anywhere; }}
      h2 {{ font-size: 17px; }}
      p, li {{ overflow-wrap: anywhere; }}
    }}
  </style>
</head>
<body>
  <header class="top">
    <a class="brand" href="/">
      <img src="/static/ar-logo.svg" width="32" height="32" alt="" />
      <div>
        <strong>Ar</strong>
        <span>Radar gruntów</span>
      </div>
    </a>
    <nav class="top-links" aria-label="Nawigacja">
      <a href="/?cennik=1">Cennik</a>
      <a href="/">Mapa</a>
    </nav>
  </header>
  <div class="wrap">
    <a class="back" href="/">← Wróć do serwisu</a>
    <article>
      <h1>{escape(heading)}</h1>
      <p>Serwis <strong>Ar — Radar gruntów</strong> (<a href="https://radargruntow.pl">https://radargruntow.pl</a>).</p>
      {body}
    </article>
  </div>
  {_footer_html(legal)}
</body>
</html>
"""


def _contact_body(legal: dict[str, str]) -> str:
    name = escape(legal["company_name"])
    nip = escape(legal["nip"])
    regon = escape(legal["regon"]) if legal.get("regon") else "brak danych"
    address = escape(legal["address"])
    email = escape(legal["email"])
    phone = escape(legal["phone"])
    tel = escape(_tel_href(legal["phone"]))
    return f"""
      <p>Dane usługodawcy serwisu Ar — Radar gruntów.</p>
      <ul class="contact-list">
        <li><span>Nazwa</span>{name}</li>
        <li><span>NIP</span>{nip}</li>
        <li><span>REGON</span>{regon}</li>
        <li><span>Adres</span>{address}</li>
        <li><span>E-mail</span><a href="mailto:{email}">{email}</a></li>
        <li><span>Telefon</span><a href="tel:{tel}">{phone}</a></li>
      </ul>
    """


def _regulamin_body(legal: dict[str, str]) -> str:
    email = escape(legal["email"])
    identity = provider_identity_html(legal)
    return f"""
      <h2>1. Dane usługodawcy i definicje</h2>
      <p>Usługodawcą jest {identity}.</p>
      <p>Użyte w Regulaminie określenia oznaczają:</p>
      <ul>
        <li><strong>Serwis</strong> — serwis internetowy Ar — Radar gruntów dostępny pod adresem https://radargruntow.pl.</li>
        <li><strong>Usługodawca</strong> — podmiot wskazany powyżej, świadczący usługi drogą elektroniczną.</li>
        <li><strong>Usługobiorca</strong> — osoba korzystająca z Serwisu, w tym posiadacz Konta.</li>
        <li><strong>Konto</strong> — indywidualny dostęp do funkcji Serwisu po rejestracji adresu e-mail i hasła.</li>
        <li><strong>Okres próbny</strong> — 7-dniowy bezpłatny dostęp do funkcji planu Inwestor, bez opłaty i bez podawania karty.</li>
        <li><strong>Plan</strong> — Darmowy, Start, Inwestor albo Pro, zgodnie z cennikiem.</li>
      </ul>

      <h2>2. Zakres usług świadczonych drogą elektroniczną</h2>
      <p>W Serwisie udostępniana jest analiza działek na podstawie publicznych rejestrów i usług, w szczególności Geoportalu, EGiB, RCN, MPZP oraz Planu Ogólnego. Zasięg funkcji regionalnych, w tym przetargów, obserwacji planów oraz filtrów obszaru, obejmuje województwo mazowieckie. Dostępne są także: orientacyjny symulator podziału działki, alerty cenowe, powiadomienia Telegram po powiązaniu czatu oraz alerty o zmianach planów miejscowych i planów ogólnych.</p>
      <p>Publiczne wyszukiwanie działek i podgląd mapy pozostają dostępne bez logowania. Plan Darmowy na Koncie obejmuje do 5 analiz działek w miesiącu kalendarzowym. Alerty, porównanie okazji w przetargach, ocena ogłoszeń prywatnych i lista ogłoszeń z rynku wymagają planu Start albo wyższego albo aktywnego trialu. Adres do przekazywania alertów z portali jest w planie Inwestor, Pro albo w trialu.</p>
      <p>Automatyczny skan ogłoszeń działek korzysta wyłącznie ze źródeł, które pozwalają na taki odczyt, w szczególności z otwartych danych i kanałów RSS. Z ogłoszenia zapisywane są link oraz pola kluczowe: tytuł, cena, powierzchnia, lokalizacja, data i źródło. Zdjęcia i pełne opisy nie są kopiowane. Portale, których regulamin zabrania automatycznego pobierania, nie są skanowane; ofertę z takiego portalu można ocenić po wklejeniu linku albo treści.</p>
      <p>Przy planie Inwestor, Pro albo aktywnym trialu można przekazywać własne alerty e-mail z portali na osobny adres odbiorczy w Serwisie. Z wiadomości wyodrębniane są linki i pola ogłoszenia. Pełna treść wiadomości nie jest przechowywana. Alert wychodzi tylko wtedy, gdy ocena spełnia zapisany próg rabatu.</p>

      <h2>3. Wymagania techniczne, rejestracja konta i zasady korzystania</h2>
      <p>Do korzystania z Serwisu potrzebne są: urządzenie z dostępem do Internetu, aktualna przeglądarka z włączoną obsługą JavaScript oraz cookies niezbędnych do sesji po zalogowaniu.</p>
      <p>Rejestracja Konta wymaga podania adresu e-mail, hasła o długości co najmniej 8 znaków oraz akceptacji Regulaminu i Polityki prywatności. Konto jest aktywowane po poprawnym utworzeniu. Zakazane jest korzystanie z Serwisu w sposób sprzeczny z prawem, próba nieuprawnionego dostępu do Kont innych osób oraz zakłócanie działania Serwisu.</p>
      <p>Hasło jest przechowywane wyłącznie w postaci skrótu. Link do zmiany hasła jest ważny przez 60 minut.</p>

      <h2>4. Plany, ceny i płatności</h2>
      <p>Ceny są podane jako kwoty brutto w złotych polskich (PLN):</p>
      <ul>
        <li>7-dniowy bezpłatny okres próbny z funkcjami planu Inwestor — 0 zł, bez podawania karty;</li>
        <li>plan Darmowy — 0 zł: do 5 analiz działek w miesiącu kalendarzowym, lista przetargów bez oznaczeń okazji, bez alertów;</li>
        <li>plan Start — 49 zł za 30 dni albo 490 zł za rok;</li>
        <li>plan Inwestor — 99 zł za 30 dni albo 990 zł za rok; pierwsze 30 dni może kosztować 49 zł raz na Konto;</li>
        <li>plan Pro — 199 zł za 30 dni albo 1990 zł za rok, w tym nielimitowane raporty PDF działek;</li>
        <li>raport PDF działki — 39 zł jednorazowo, także na planie Darmowy i Start.</li>
      </ul>
      <p>Płatności online (BLIK, szybkie przelewy, karty Visa i Mastercard, Apple Pay, Google Pay) są przetwarzane przez Paynow (mElements S.A., Grupa mBank). Po wyborze płatności następuje przekierowanie do operatora. Dane karty nie są przechowywane w Serwisie. Każdy okres jest opłacany osobno i nie odnawia się automatycznie. Przed końcem okresu wysyłane jest przypomnienie z linkiem do płatności.</p>
      <p>Przy płatności można podać dane do faktury: dla osoby prywatnej imię i nazwisko, adres oraz e-mail, a po zaznaczeniu faktury na firmę — NIP, nazwę firmy i adres.</p>
      <p>Po potwierdzeniu płatności faktura VAT ze stawką 23% jest wystawiana elektronicznie w serwisie Fakturownia (fakturownia.pl) i przesyłana na adres e-mail podany przy płatności. Numer, data, kwota i plik PDF faktury są też dostępne w panelu Konta.</p>
      <p>Dostęp do usługi cyfrowej jest aktywowany automatycznie i niezwłocznie po potwierdzeniu płatności przez operatora. Okres dostępu trwa 30 dni albo rok od przedłużenia, z uwzględnieniem niewykorzystanego, już opłaconego czasu.</p>
      <p>Z płatnego planu można zrezygnować w dowolnym momencie przed rozpoczęciem kolejnego okresu rozliczeniowego. Rezygnacja zachowuje dostęp do końca już opłaconego okresu. Po zakończeniu trialu albo płatnego okresu Konto przechodzi na plan Darmowy.</p>

      <h2>5. Charakter informacyjny danych</h2>
      <p>Dane pochodzące z rejestrów publicznych (EGiB, RCN, MPZP, Plan Ogólny, GUGiK) oraz szacunki marży mają wyłącznie charakter poglądowy i informacyjny. Nie stanowią operatu szacunkowego, wyceny rzeczoznawcy majątkowego ani porady prawnej lub inwestycyjnej. Przed decyzją inwestycyjną dokumenty źródłowe i stan prawny działki wymagają samodzielnej weryfikacji.</p>

      <h2>6. Prawo odstąpienia od umowy, reklamacje i zwroty</h2>
      <p>Konsument oraz osoba fizyczna prowadząca działalność gospodarczą, gdy umowa nie ma dla niej charakteru zawodowego, może odstąpić od umowy zawartej na odległość w terminie 14 dni bez podawania przyczyny, z zastrzeżeniem przepisów o świadczeniu usług cyfrowych i rozpoczęciu spełniania świadczenia za wyraźną zgodą.</p>
      <p>Reklamacje i wnioski o zwrot składa się na adres <a href="mailto:{email}">{email}</a>. Reklamacja zostanie rozpatrzona w ciągu 14 dni od jej otrzymania. W zgłoszeniu warto podać adres e-mail Konta, datę płatności oraz opis problemu. Uznany zwrot jest realizowany tą samą drogą płatności, o ile operator płatności na to pozwala.</p>

      <h2>7. Postanowienia końcowe</h2>
      <p>Regulamin obowiązuje od {EFFECTIVE_DATE} Usługodawca może zmienić Regulamin z ważnych przyczyn, w szczególności przy zmianie zakresu usług albo przepisów prawa. O zmianie posiadacze Konta zostaną poinformowani w Serwisie albo na adres e-mail Konta. W sprawach nieuregulowanych stosuje się prawo polskie.</p>
    """


def _privacy_body(legal: dict[str, str]) -> str:
    email = escape(legal["email"])
    identity = provider_identity_html(legal)
    return f"""
      <h2>1. Administrator danych osobowych</h2>
      <p>Administratorem danych osobowych jest {identity}.</p>
      <p>W sprawach dotyczących ochrony danych osobowych kontakt odbywa się pod adresem <a href="mailto:{email}">{email}</a>.</p>

      <h2>2. Zakres przetwarzanych danych</h2>
      <p>W związku z Kontem i korzystaniem z Serwisu mogą być przetwarzane:</p>
      <ul>
        <li>adres e-mail;</li>
        <li>hasło przechowywane wyłącznie w postaci skrótu (zaszyfrowane / zahaszowane);</li>
        <li>status subskrypcji, etap planu i daty okresu próbnego albo płatnego;</li>
        <li>identyfikatory płatności, kwota, waluta i status transakcji Paynow;</li>
        <li>dane do faktury podane przy płatności: imię i nazwisko albo nazwa firmy, NIP, adres i e-mail;</li>
        <li>numer, data, kwota i status faktury VAT oraz identyfikator dokumentu w Fakturowni;</li>
        <li>licznik analiz działek w miesiącu kalendarzowym oraz zakupione raporty PDF;</li>
        <li>powiązany identyfikator czatu Telegram, jeśli powiadomienia zostaną włączone;</li>
        <li>zapisane filtry, alerty, obserwowane gminy i działki oraz ogłoszenia prywatne przekazane przez Usługobiorcę;</li>
        <li>ustawienia obserwacji ogłoszeń z rynku: obszar, widełki ceny i powierzchni oraz to, czy alerty automatyczne są włączone;</li>
        <li>adres odbiorczy do przekazywania alertów z portali, wyodrębnione pola ogłoszeń oraz kod albo link potwierdzenia przekazywania, jeśli skrzynka go przyśle;</li>
        <li>logi techniczne niezbędne do działania i bezpieczeństwa Serwisu;</li>
        <li>zgoda na bezpłatny cotygodniowy newsletter: znacznik czasu, źródło zgody i wersja tekstu zgody, a także data wypisania.</li>
      </ul>

      <h2>3. Cele i podstawy prawne przetwarzania</h2>
      <ul>
        <li>założenie i obsługa Konta, okresu próbnego i abonamentu — art. 6 ust. 1 lit. b RODO (wykonanie umowy);</li>
        <li>obsługa płatności i rozliczeń — art. 6 ust. 1 lit. b oraz lit. c RODO;</li>
        <li>wysyłka wiadomości transakcyjnych, w tym potwierdzenia rejestracji, płatności i linku do zmiany hasła — art. 6 ust. 1 lit. b RODO;</li>
        <li>wysyłka bezpłatnego cotygodniowego newslettera o gruntach, przepisach i inwestycjach — art. 6 ust. 1 lit. a RODO (zgoda) oraz art. 10 ustawy o świadczeniu usług drogą elektroniczną. Zgoda jest dobrowolna, niezależna od założenia Konta i może być wycofana w każdej chwili w panelu Konta albo przez link wypisu w wiadomości. Wycofanie zgody nie wpływa na zgodność z prawem wcześniejszej wysyłki;</li>
        <li>obowiązki prawne, w tym rozliczenia i reklamacje — art. 6 ust. 1 lit. c RODO;</li>
        <li>zapewnienie bezpieczeństwa Serwisu, dochodzenie roszczeń i zapobieganie nadużyciom — art. 6 ust. 1 lit. f RODO (prawnie uzasadniony interes administratora).</li>
      </ul>

      <h2>4. Odbiorcy danych</h2>
      <p>Dane mogą być powierzane podmiotom przetwarzającym, w zakresie niezbędnym do działania Serwisu:</p>
      <ul>
        <li>Render — hosting aplikacji;</li>
        <li>Neon — baza danych;</li>
        <li>Resend — dostawca poczty transakcyjnej oraz odbioru wiadomości przekazywanych na adres w Serwisie;</li>
        <li>Telegram — opcjonalne powiadomienia, wyłącznie po powiązaniu czatu;</li>
        <li>Paynow (mElements S.A., Grupa mBank) — obsługa płatności online (BLIK, szybkie przelewy, karty Visa i Mastercard, Apple Pay, Google Pay);</li>
        <li>Fakturownia (fakturownia.pl) — wystawianie i wysyłka faktur VAT ze stawką 23%.</li>
      </ul>
      <p>Dane nie są sprzedawane. Przekazanie poza Europejski Obszar Gospodarczy następuje wyłącznie wtedy, gdy dany dostawca stosuje mechanizm zgodny z RODO.</p>

      <h2>5. Okres przechowywania i prawa osoby, której dane dotyczą</h2>
      <p>Dane Konta są przechowywane przez czas posiadania Konta, a po jego usunięciu przez okres przedawnienia ewentualnych roszczeń. Dane płatności są przechowywane przez okres wymagany przepisami o rachunkowości i przedawnieniu roszczeń. Logi techniczne są przechowywane przez okres niezbędny do bezpieczeństwa Serwisu. Token sesji i token zmiany hasła wygasają zgodnie z czasem ważności zapisanym w Serwisie.</p>
      <p>Przysługuje prawo dostępu do danych, sprostowania, usunięcia, ograniczenia przetwarzania, przenoszenia danych, sprzeciwu wobec przetwarzania opartego na prawnie uzasadnionym interesie oraz wniesienia skargi do Prezesa Urzędu Ochrony Danych Osobowych. Żądanie można złożyć na adres <a href="mailto:{email}">{email}</a>.</p>

      <h2>6. Pliki cookies</h2>
      <p>Serwis korzysta wyłącznie z niezbędnych technicznych plików cookies sesyjnych, służących do uwierzytelniania i bezpieczeństwa sesji po zalogowaniu. Nie są stosowane reklamowe trackery stron trzecich. Cookies sesyjne można usunąć w ustawieniach przeglądarki; po wylogowaniu cookie sesji jest czyszczone.</p>
      <p>Niniejsza Polityka obowiązuje od {EFFECTIVE_DATE}</p>
    """
