# Radar Gruntów

Aplikacja do prześwietlenia działki dla inwestora gruntowego. Zasięg regionalny obejmuje województwo mazowieckie: 42 powiaty i 314 gmin. Wyszukiwanie działek idzie przez krajową usługę ULDK, więc numer TERYT spoza województwa też da się sprawdzić.

Publiczne wyszukiwanie działek i mapa działają bez logowania. Konto zakłada się adresem e-mail i hasłem; rejestracja uruchamia 7-dniowy trial z funkcjami planu Inwestor. Potem konto jest na planie Darmowy, chyba że zostanie opłacony Start, Inwestor albo Pro. Ceny brutto: Start 49 zł / 30 dni albo 490 zł / rok, Inwestor 99 zł / 30 dni albo 990 zł / rok, Pro 199 zł / 30 dni albo 1990 zł / rok, raport PDF działki 39 zł. Płatności online obsługuje Paynow by mBank (BLIK, szybki przelew, karta, Apple Pay, Google Pay). Bez kluczy `PAYNOW_API_KEY` i `PAYNOW_SIGNATURE_KEY` checkout pozostaje wyłączony. Otodom, OLX, Gratka, Morizon i podobne portale komercyjne nie są skanowane: ich regulaminy zabraniają automatycznego pobierania ogłoszeń. Link albo treść oferty z takiego portalu można wkleić ręcznie. Przy planie Inwestor, Pro albo trialu własne alerty e-mail z tych portali można przekazać na osobny adres odbiorczy w Ar. Automatyczny skan bierze tylko źródła z flagą `enabled` w `backend/app/market_sources.py`.

## Co widać na karcie

- powierzchnia ewidencyjna (KIEG) i powierzchnia z geometrii (ULDK)
- zwartość kształtu i węższy bok najmniejszego prostokąta
- klasy bonitacyjne z konturu EGiB, jeśli usługa je poda
- czy w punkcie jest wektorowy MPZP; gdy gmina ma własny WFS, karta liczy też przecięcie działki z przeznaczeniami
- strefy planu ogólnego i obszar uzupełnienia zabudowy z gminnego WFS, gdy gmina zgłosiła usługę w EZiUDP; krajowa usługa zostaje zapasem
- rozbicie działki na strefę budowlaną, rolną i drogę (m² i procent powierzchni), bez zgadywania gdy WFS milczy
- kolorowy podział strefowy wewnątrz analizowanej działki na mapie i te same kolory na kafelkach karty: budowlana, rolna/niebudowlana, droga i OUZ
- orientacyjny symulator podziału na działki około 1000–1200 m² i rachunek flipa; przy mieszanym planie podział dotyczy tylko części budowlanej
- jeden werdykt: Nadaje się do podziału, wymaga sprawdzenia albo Nie nadaje się do podziału
- przybliżony styk z drogą i liczba budynków w 100 m (OpenStreetMap, nie rejestr dróg i nie BDOT10k)
- próbka punktów na warstwie powodzi rzecznej ISOK
- Natura 2000 z WFS GDOŚ, gdy usługa nie odrzuci zapytania
- czy działka jest w warstwie zasobu KOWR
- mediana i widełki z Rejestru Cen Nieruchomości w promieniu 3 km

Gdy źródło nie odpowie albo nie ma geometrii potrzebnej do pomiaru, karta mówi **brak danych**. Aplikacja nie wstawia wtedy zera ani widełek z głowy.

Widełki cenowe to szacunek z aktów notarialnych, nie operat szacunkowy.

## Uruchomienie w Dockerze

Potrzebny jest Docker z wtyczką Compose.

```bash
docker compose up --build
```

Aplikacja jest na [http://localhost:8000](http://localhost:8000).

Hasło bazy na starcie to `land` / `land`. Na serwerze ustaw własne przez zmienne `POSTGRES_USER`, `POSTGRES_PASSWORD` i `POSTGRES_DB` (plik `.env.example`).

W wyszukiwarce wpisz na przykład `140605_5.0041.26` (obręb Zakrzewska Wola, gmina Grójec) albo kliknij działkę na mapie. Można też podać sam obręb i numer, np. `Zakrzewska Wola 26`, albo gminę, obręb i numer, np. `Konstancin-Jeziorna Łęg 325`. ULDK jest pytane o obręb i numer, a gmina wybiera właściwy wiersz. Gdy numer występuje w kilku gminach, aplikacja pokaże listę.

Z terminala kontenera:

```bash
docker compose exec web python -m app.cli 140605_5.0041.26
```

## Uruchomienie bez Dockera

Potrzebny jest PostgreSQL z PostGIS.

```bash
# raz, na czystej bazie
sudo -u postgres psql -c "CREATE USER land WITH PASSWORD 'land' SUPERUSER;"
sudo -u postgres psql -c "CREATE DATABASE land_flip OWNER land;"
sudo -u postgres psql -d land_flip -c "CREATE EXTENSION IF NOT EXISTS postgis;"

cd backend
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
export DATABASE_URL=postgresql://land:land@localhost:5432/land_flip
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

## Testy

```bash
cd backend
pip install -r requirements.txt
export DATABASE_URL=postgresql://land:land@localhost:5432/land_flip
pytest
```

Test bazy jest pomijany, gdy Postgres nie działa. Reszta liczy kształt, gleby, oś współrzędnych RCN i widełki na danych przykładowych, bez sieci.

Funkcje AI włączają się po ustawieniu `AI_API_KEY` albo `NEON_AI_GATEWAY_TOKEN` oraz `AI_MODEL`. Adres bramki to `AI_BASE_URL` albo `NEON_AI_GATEWAY_BASE_URL` z dopisanym `/v1`. Lista modeli: `python -m app.ai_models`. Token nie jest wypisywany.

## Skąd biorą się dane

| Warstwa | Usługa | Co z niej jest brane |
| --- | --- | --- |
| Działka | [ULDK GUGiK](https://uldk.gugik.gov.pl/) | TERYT, obręb, geometria. Klik na mapie to `GetParcelByXY` w EPSG:4326 |
| Gleba i hektary | KIEG, warstwy `kontury` i `uzytki` | Oznaczenie konturu i powierzchnia ewidencyjna |
| MPZP | EZiUDP gminy, zapas KIMPZP | Przeznaczenia z WFS `lay63`, gdy gmina je publikuje. Inaczej punkt w KIMPZP |
| Plan ogólny / OUZ | EZiUDP gminy, zapas WMS `PlanyOgolneGmin` | Strefy i OUZ z WFS. Pusty wynik nie jest traktowany jako „poza OUZ” |
| Mapa warstw | KIEG, EMUiA albo KINA, MPZP i POG | Przełącznik na mapie. POG gminy jest w EPSG:2180, więc kafelki składa backend |
| Ceny | WFS RCN `ms:dzialki` | Transakcje. Współrzędne usługi są w kolejności północ–wschód i są zamieniane przed liczeniem odległości. Liczba poniżej 100 jest traktowana jako hektary |
| Droga, budynki, prąd w OSM | API mapy OpenStreetMap | Oś jezdni i obrysy w oknie około 2 km. Styk z drogą to bufor 15 m od osi. To nie jest BDOT10k ani GESUT |
| Powódź | ISOK WMS, warstwa `NZ.Fluvial` | Kilka punktów na działce. Pełne przecięcie z wielkimi poligonami WFS nie jest liczone |
| Natura 2000 | WFS GDOŚ | Przecięcie z obszarem siedliskowym i ptasim, gdy serwer nie zwróci HTTP 403 |
| Zasób KOWR | WMS `kowr`, warstwa `dzialki` | Czy punkt leży na działce zasobu. To nie jest ogłoszenie przetargu |
| Mapa | kafelki OpenStreetMap oraz WMS przez `/api/map/tiles` | Obrys działki w MapLibre. EGiB widać przy dużym zbliżeniu |

Link „Otwórz w Geoportalu” prowadzi do `https://mapy.geoportal.gov.pl/imap/Imgp_2.html?identifyParcel=…`.

## Czego nie ma

- **BDOT10k.** Usługa pobierania GUGiK oddaje paczkę całego powiatu, a nie budynki w promieniu działki. Sąsiedztwo i droga są z OSM i są tak podpisane.
- **Odległość do wodociągu, gazu i realnej sieci GESUT.** KIUT w punkcie środkowym mówi tylko, czy pod pinezką jest przewód. Nie publikuje linii, z której dałoby się zmierzyć metry.
- **Plan ogólny w usłudze krajowej.** Krajowy WMS bywa pusty, nawet gdy gmina ma uchwałę. Wtedy karta korzysta z gminnego WFS z EZiUDP. Gdy i tej usługi nie ma, pisze że planu nie sprawdzono, a nie że działka jest poza OUZ.
- **Natura 2000**, jeśli GDOŚ odetnie zapytanie (przy budowie tej wersji WFS odpowiadał HTTP 403).
- **Portal ofert KOWR** (`nieruchomoscikowr.gov.pl`). Blokuje automatyczne pobranie, więc lista nie bierze z niego pozycji. Harmonogram OT Warszawa pochodzi z PDF na gov.pl.
- **Masowe pobieranie ogłoszeń z portali komercyjnych.** OLX, Otodom, Gratka, Morizon, Adresowo, Nieruchomości-online, Tabelaofert, Domiporta, Sprzedajemy, Lento i DzialkiOferty zostają wyłączone. Powód jest przy każdym źródle w `backend/app/market_sources.py`.
- **Płatności Paynow bez kluczy.** Bez `PAYNOW_API_KEY` i `PAYNOW_SIGNATURE_KEY` przycisk płatności jest wyłączony, a webhook odrzuca powiadomienia bez poprawnego podpisu.
- **Poczta bez klucza Resend.** Bez `RESEND_API_KEY` konto i reset hasła działają, ale wiadomość powitalna ani link do zmiany hasła nie wychodzą na skrzynkę.
- **Telegram bez tokena.** Bez zmiennej `TELEGRAM_BOT_TOKEN` powiadomienia nie wychodzą. Reszta aplikacji działa, a w panelu widać, że Telegram nie jest jeszcze podłączony.

## Zmiany planów

Alerty o zmianach MPZP i planu ogólnego są funkcją aktywnego trialu albo abonamentu. Na karcie działki jest przycisk **Obserwuj**. Obserwowana działka dopisuje też gminę. Lista obserwacji jest w panelu abonamentu. Sekcja **Zmiany planów** pokazuje oś czasu zdarzeń z filtrami powiatu, gminy, rodzaju planu i etapu. Na karcie widać otwarte procedury gminy. Gdy da się porównać strefy obserwowanej działki, zmiana przeznaczenia (np. SR → SJ albo rolne → budowlane) jest oznaczona osobno.

Skan w procesie strony czyta EZiUDP, WFS Rejestru Urbanistycznego, usługi ATOM APP oraz BIP gmin z tej samej listy co przetargi. Klasyfikacja ogłoszeń szuka planu ogólnego, POG, MPZP, studium, przystąpienia, wyłożenia, konsultacji i uchwalenia. Termin uwag albo wniosków jest pokazywany tylko wtedy, gdy da się go odczytać z tekstu. Pierwszy udany odczyt źródła jest linią bazową i nie wysyła alertu. Nieudane pobranie nie jest zapisywane jako pusty wynik. Obowiązuje robots.txt i odstęp między zapytaniami do tego samego hosta. Alert wychodzi raz na zdarzenie i abonenta: Telegram, gdy czat jest powiązany, oraz e-mail.

`PLAN_MONITOR_BACKGROUND=0` wyłącza skan w tle. Testy nie odpytują rejestrów.

## Przetargi

W panelu bocznym jest lista ogłoszeń odczytanych ze stron publicznych oraz linki do biuletynów. Źródła są w `backend/app/tender_sources.py`: BIP gmin i starostw województwa mazowieckiego, ETO Warszawy, województwo, KOWR, AMW, PKP, Lasy Państwowe, KZN i licytacje komornicze. Rejestr TERYT jest w `backend/app/data/mazowieckie_teryt.json`, a sprawdzone adresy BIP w `backend/app/data/mazowieckie_bip.json`. Harmonogram KOWR OT Warszawa jest pobierany z pliku PDF podlinkowanego na gov.pl. Pokrycie źródeł pokazuje `GET /api/status`. Na listę wchodzi sprzedaż działki albo gruntu. Dzierżawa, najem i lokale są pomijane. Cena, powierzchnia, termin i TERYT pojawiają się wyłącznie wtedy, gdy są w tekście. Numer działki bez pełnego identyfikatora nie łączy ogłoszenia z kartą.

Lista jest odświeżana w tle i trzymana w pamięci przez kilka godzin, żeby `/api/tenders` nie odpytywał BIP przy każdym wejściu. Jedno niedostępne źródło nie zatrzymuje pozostałych. Przy każdej pozycji jest rodzaj: przetarg, wykaz albo licytacja komornicza. Domyślnie lista pokazuje województwo mazowieckie. Pozycje spoza tego obszaru widać po zaznaczeniu „Pokaż także poza obszarem” albo przez `GET /api/tenders?scope=all`. Powierzchnia poniżej 20 m² nie jest pokazywana, gdy odczyt nie daje wiarygodnej wartości. Gdy jest cena i powierzchnia, lista liczy stawkę za m² i porównuje ją z medianą RCN, jeśli są co najmniej 3 porównywalne dane. Domyślny próg okazji to 30% poniżej mediany RCN; zalogowany abonent dostaje swój zapisany próg, a parametr `min_discount` go zmienia. Filtr `GET /api/tenders?only_opportunities=1&min_discount=20` zostawia pozycje z rabatem co najmniej 20%. W przetargu cena wywoławcza może wzrosnąć, a RCN jest orientacją, nie operatem. Gdy na liście nie ma ceny, powierzchni albo działki, odświeżenie w tle czyta stronę ogłoszenia i załącznik PDF albo DOCX. Skan bez tekstu zostaje bez tych pól. TERYT jest ustalany z gminy, obrębu i numeru działki przez tę samą usługę ULDK co wyszukiwanie. Gdy porównania nie da się zrobić, pozycja mówi „Brak danych do porównania z RCN”. Gdy strony nic nie oddadzą, lista zostaje pusta. Ogłoszenia przetargowe nie są wymyślane.

Po każdym odświeżeniu listy wychodzi alert o okazji z przetargu. Dostaje go konto z trialem albo planem Start, Inwestor, Pro lub dostępem przyznanym, z powiązanym Telegramem albo adresem e-mail, z włączonymi automatycznymi alertami (`market_watch.auto_alerts`) oraz z włączonym przełącznikiem **Alerty o okazjach z przetargów** (`market_watch.tender_alerts`, domyślnie włączony). Rabat musi być co najmniej równy zapisanemu progowi konta (`subscribers.discount_threshold_pct`, domyślnie 30). Obszar, cena i powierzchnia są sprawdzane tak samo jak przy ogłoszeniach z rynku (`market_watch.areas` oraz widełki ceny i powierzchni). Pozycje ze strażnikiem „Cena lub powierzchnia wymaga sprawdzenia w ogłoszeniu” nie są wysyłane. Ta sama pozycja idzie do tego samego abonenta tylko raz (`tender_alert_deliveries`). Pierwsze odświeżenie po wdrożeniu wysyła też okazje, które już są na liście; kolejne odświeżenia nie powtarzają wysyłki.

Wiadomość zawiera tytuł, gminę, obręb i działkę, cenę wywoławczą, powierzchnię, stawkę zł/m², medianę RCN i liczbę transakcji, rabat, termin przetargu, link do źródła oraz link do karty działki na radargruntow.pl (`/?teryt=…`), gdy TERYT jest znany.

## Ogłoszenia prywatne i alerty

W nagłówku jest panel **Ogłoszenia prywatne i alerty**. Wklejasz link do oferty, którą sam otworzyłeś, albo tekst ogłoszenia czy maila z alertu. Link jest pobierany raz, z krótkim limitem czasu i limitem rozmiaru. Wolno tylko publiczne adresy `http://` i `https://`. Localhost, sieci prywatne i link-local są odrzucane. Gdy portal zwróci 403, Cloudflare albo inną blokadę, komunikat mówi o tym wprost i prosi o wklejenie treści. Dane nie są zgadywane.

Z tekstu wyciągane są tytuł, cena w zł (`120 000 zł`, `120 tys. zł`, `85 500 PLN`), powierzchnia (`m²`, ary × 100, hektary × 10 000), stawka zł/m², lokalizacja i TERYT, jeśli jest w treści. Filtr sprzedawcy oznacza `Prywatne`, `Prawdopodobnie biuro` albo `Do potwierdzenia` i pokazuje dopasowane sygnały. Przed zapisem możesz poprawić cenę, powierzchnię, lokalizację i TERYT.

Gdy TERYT jest znany i działka jest już prześwietlona, stawka jest porównywana z medianą RCN tej działki. Przycisk **Prześwietl działkę i zapisz cenę ofertową** otwiera kartę, zapisuje cenę i uruchamia dotychczasową logikę okazji oraz Telegrama. Bez TERYT porównanie idzie z medianami RCN już zapisanymi dla tej gminy albo powiatu. Gdy takich danych nie ma, pojawia się komunikat: „Brak wystarczających danych RCN dla tej lokalizacji — wpisz TERYT działki, żeby porównać”. Okazja to cena co najmniej 30% poniżej mediany.

Na OLX albo Otodom można ustawić darmowy alert z filtrem „Prywatne”, a potem wkleić treść maila albo przekazać ją na `POST /api/listings/inbound` (`subject`, `text`, `url`, `source`). To jest wejście dla własnego przekierowania, nie skaner portalu.

## Alerty z portali na adres w Ar

Przy aktywnym trialu albo abonamencie w panelu **Ogłoszenia prywatne i alerty** pojawia się osobny adres odbiorczy, na przykład `…@in.radargruntow.pl`. Adres jest losowy. Można go skopiować albo wygenerować nowy; poprzedni wtedy przestaje działać.

Na OLX, Otodom, Gratce, Morizonie, Domiporcie, Adresowo i Nieruchomości-online ustawia się własne powiadomienia e-mail o nowych działkach. W Gmailu, Interii albo Onecie filtr przekazuje te wiadomości na adres w Ar. Gdy skrzynka wyśle kod albo link potwierdzenia przekazywania (np. Gmail), kod i link pojawiają się w tym samym panelu.

`POST /api/inbound/email` przyjmuje webhook Resend `email.received`. Podpis sprawdza `RESEND_INBOUND_WEBHOOK_SECRET`. Treść wiadomości, gdy webhook jej nie zawiera, jest pobierana z API Resend. Załączniki są pomijane. Z maila zostają link, cena, powierzchnia, lokalizacja i wynik porównania z RCN. Pełna treść nie jest zapisywana. Ta sama oferta nie jest oceniana drugi raz. Alert Telegram i e-mail wychodzi raz, tylko gdy rabat spełnia próg konta. Na liście źródło ma etykietę „z powiadomień e-mail”.

MX domeny głównej `radargruntow.pl` zostaje przy OVH (przekazywanie `kontakt@`). Odbiór działa wyłącznie na subdomenie `in.radargruntow.pl`.

### DNS w OVH dla subdomeny odbiorczej

Rekordy domeny głównej (`radargruntow.pl` MX, SPF itd.) zostają bez zmian. W strefie DNS `radargruntow.pl` dodaje się wyłącznie wpisy subdomeny `in`:

| Typ | Subdomena | Priorytet | Cel / wartość | TTL |
| --- | --- | --- | --- | --- |
| MX | `in` | `10` | wartość MX z karty domeny w Resend (często `receive.forge.rmta.net` albo `receive-euw1.forge.rmta.net`; zawsze kopiować z panelu) | domyślny OVH |
| TXT | `in` albo host DKIM wskazany przez Resend, np. `resend._domainkey.in` | — | wartość DKIM z panelu Resend po dodaniu domeny `in.radargruntow.pl` | domyślny OVH |

Jeśli Resend pokaże dodatkowy rekord weryfikacyjny (TXT albo CNAME) dla `in.radargruntow.pl`, dodaje się go dokładnie tak, jak w panelu. Nie dodaje się MX Resend na `radargruntow.pl`.

### Resend i Render

1. W Resend: **Domains → Add Domain**, nazwa `in.radargruntow.pl`. Region najlepiej EU, jeśli konto na to pozwala.
2. Skopiować rekordy DNS z karty domeny i dodać je w OVH jak wyżej. Poczekać na status **Verified**.
3. Na karcie domeny włączyć **Receiving**. Skopiować rekord MX i dodać go w OVH jako MX subdomeny `in` z priorytetem `10`. Kliknąć **I've added the record** i poczekać na weryfikację MX.
4. **Webhooks → Add Webhook**. URL: `https://radargruntow.pl/api/inbound/email`. Zdarzenie: `email.received`.
5. Skopiować **Signing secret** webhooka.
6. W Render, w Environment serwisu WWW, ustawić:
   - `RESEND_INBOUND_WEBHOOK_SECRET` = signing secret z kroku 5
   - `INBOUND_MAIL_DOMAIN` = `in.radargruntow.pl`
   - `RESEND_API_KEY` musi już być ustawiony (pobranie treści wiadomości)
7. Wdrożyć serwis ponownie po dodaniu zmiennych.

Gdyby odbiór Resend był niedostępny, ten sam endpoint przyjmuje JSON z polami `to`, `subject`, `text`, `html` po nagłówku `X-Inbound-Secret` zgodnym z `INBOUND_WEBHOOK_SECRET`. Wtedy pocztę na subdomenie można skierować przez Cloudflare Email Routing (Worker wysyła JSON na webhook) albo trasę Mailgun.

## Ogłoszenia z rynku

Przy trialu albo planie Start, Inwestor lub Pro w nagłówku jest panel **Ogłoszenia z rynku**. Lista pokazuje nowe działki ze źródeł, które pozwalają na automatyczny odczyt. Filtry obejmują gminę, powiat, cenę, powierzchnię, okazje według zapisanego progu rabatu oraz obserwowany obszar. W ustawieniach abonamentu można włączyć albo wyłączyć automatyczne alerty, osobno włączyć alerty o okazjach z przetargów, wpisać gminy albo powiaty (domyślnie obszar konta) oraz widełki ceny i powierzchni.

Skan działa w tym samym procesie co strona, co około 3 godziny (`MARKET_SCAN_HOURS`, `MARKET_SCAN_BACKGROUND=0` wyłącza wątek). Zapytania mają podpis `Ar - Radar gruntow (+https://radargruntow.pl)`, respektują `robots.txt`, czekają co najmniej 2 sekundy między wejściami na ten sam host i korzystają z cache. Z ogłoszenia zostają link, tytuł, cena, powierzchnia, lokalizacja, data i źródło. Zdjęcia i pełne opisy nie są zapisywane.

Włączone źródła:

| Źródło | Dlaczego jest włączone |
| --- | --- |
| [tu-zamieszkam.pl — otwarte dane](https://tu-zamieszkam.pl/przetargi/dane.json) | Katalog jest publikowany jako JSON/CSV na licencji CC BY 4.0, z zgodą na ponowne wykorzystanie po podaniu źródła. `robots.txt` dopuszcza pobieranie. Brane są tylko działki i grunty. |
| [tu-zamieszkam.pl — RSS](https://tu-zamieszkam.pl/przetargi/feed.xml) | Kanał jest wystawiony do subskrypcji nowych ogłoszeń. Uzupełnia zrzut JSON. |

Wyłączone źródła i powód:

| Źródło | Dlaczego zostaje wyłączone |
| --- | --- |
| OLX | Regulamin zabrania agregowania danych ogłoszeń i scrapingu bez zgody. RSS jest wyłączony w `robots.txt`. |
| Otodom | Regulamin Grupy OLX zabrania agregowania i dalszego udostępniania danych. |
| Gratka i Morizon | Regulamin zabrania zautomatyzowanego pozyskiwania danych w celach komercyjnych. |
| Adresowo | Regulamin zabrania parsowania botami i kopiowania ogłoszeń. |
| Nieruchomości-online | §14a zabrania botów, crawlerów i masowego pobierania. |
| Tabelaofert | Regulamin ogranicza użytek do niekomercyjnego i wymaga pisemnej zgody na inne korzystanie z bazy. |
| Domiporta | `robots.txt` wyłącza Scrapy, a regulamin nie daje zgody na automatyczne zbieranie do dalszego udostępniania. |
| Sprzedajemy.pl | `robots.txt` blokuje m.in. klienty `aggregator` i `Python-urllib`. |
| Lento.pl | Nie ma kanału do ponownego wykorzystania, a serwis stawia wyzwanie antybotowe. Blokada nie jest obchodzona. |
| DzialkiOferty.pl | Regulamin zabrania masowego automatycznego pobierania bazy bez zgody. RSS jest dla partnerów po kontakcie. |

Ta sama działka z JSON i RSS schodzi do jednej pozycji. Gdy stawka zł/m² jest nierealna (powyżej 20 000 albo poniżej 0,5) albo rabat jest poniżej −95%, porównanie z RCN nie jest liczone i pojawia się komunikat „Cena lub powierzchnia wymaga sprawdzenia w ogłoszeniu”. Alert Telegram i e-mail wychodzi raz na abonenta i ogłoszenie, gdy rabat spełnia zapisany próg, obszar pasuje do obserwacji, a plan jest aktywny. W wiadomości są cena, zł/m², mediana, rabat, link do źródła i link do karty w serwisie.

`GET /api/market/listings` i `PUT /api/market/watch` wymagają zapisu albo konta z aktywnym planem. `GET /api/market/sources` pokazuje, które źródła są włączone.

### Format `market_watch` i `plan_watches` do wpisu SQL

`market_watch.areas` to tablica JSON tekstów. Każdy element to etykieta miejsca, tak jak wpisuje się ją w panelu: nazwa gminy, powiatu, obrębu albo województwa. Wielkość liter i polskie znaki nie muszą się zgadzać z ogłoszeniem — porównanie składa tekst do małych liter bez ogonków. Pusta tablica `[]` albo `NULL` bierze `subscribers.area_label`. Kilka obszarów działa jako suma: wystarczy jedno trafienie.

Przykłady wartości, które aplikacja dopasowuje:

- `"Grójec"`
- `"Piaseczno"`
- `"powiat piaseczyński"`
- `"powiat grójecki"`
- `"Konstancin-Jeziorna"`
- `"Zakrzewska Wola"`

Dopasowanie szuka etykiety w polach gminy, powiatu, województwa, opisu lokalizacji, tytułu i TERYT ogłoszenia albo przetargu. Tokeny krótsze niż 4 znaki są pomijane; słowa `powiat`, `gmina`, `gm` i `pow` też. Przykład wiersza:

```sql
INSERT INTO market_watch (
    subscriber_id, auto_alerts, tender_alerts, areas,
    min_price_pln, max_price_pln, min_area_m2, max_area_m2
) VALUES (
    1, TRUE, TRUE, '["Grójec", "powiat piaseczyński"]'::jsonb,
    50000, 400000, 800, 5000
)
ON CONFLICT (subscriber_id) DO UPDATE SET
    auto_alerts = EXCLUDED.auto_alerts,
    tender_alerts = EXCLUDED.tender_alerts,
    areas = EXCLUDED.areas,
    min_price_pln = EXCLUDED.min_price_pln,
    max_price_pln = EXCLUDED.max_price_pln,
    min_area_m2 = EXCLUDED.min_area_m2,
    max_area_m2 = EXCLUDED.max_area_m2,
    updated_at = NOW();
```

`plan_watches.kind` przyjmuje wyłącznie `gmina` albo `parcel`. `gmina_teryt` to 6-cyfrowy kod gminy TERYT, bez cyfry rodzaju jednostki. API obcina wpis do pierwszych 6 cyfr, więc `1406053` zapisze się jako `140605`. Dla `kind = 'gmina'` pole `teryt` zostaje pustym napisem `''`. Dla `kind = 'parcel'` pole `teryt` to pełny identyfikator działki, np. `140605_5.0041.26`, a `gmina_teryt` to pierwsze 6 znaków tego identyfikatora. Unikalność: `(subscriber_id, kind, gmina_teryt, teryt)`.

```sql
INSERT INTO plan_watches (subscriber_id, kind, gmina_teryt, teryt, commune, county)
VALUES
    (1, 'gmina', '140605', '', 'Grójec', 'grójecki'),
    (1, 'parcel', '140605', '140605_5.0041.26', 'Grójec', 'grójecki')
ON CONFLICT (subscriber_id, kind, gmina_teryt, teryt) DO NOTHING;
```

Kody gmin pochodzą z rejestru TERYT województwa mazowieckiego (`backend/app/data/mazowieckie_teryt.json`). W `plan_watches` zapisuje się kod 6-cyfrowy. W źródłach przetargów ten sam kod występuje z cyfrą rodzaju (7 znaków). Obserwować można dowolną gminę województwa. Skan w tle obejmuje tylko gminy, które ktoś obserwuje.

Powiat piaseczyński (`1418`):

| Gmina | `plan_watches.gmina_teryt` | Kod 7-znakowy ze źródeł |
| --- | --- | --- |
| Góra Kalwaria | `141801` | `1418013` |
| Konstancin-Jeziorna | `141802` | `1418023` |
| Lesznowola | `141803` | `1418032` |
| Piaseczno | `141804` | `1418043` |
| Prażmów | `141805` | `1418052` |
| Tarczyn | `141806` | `1418063` |

Powiat grójecki (`1406`):

| Gmina | `plan_watches.gmina_teryt` | Kod 7-znakowy ze źródeł |
| --- | --- | --- |
| Belsk Duży | `140601` | `1406012` |
| Błędów | `140602` | `1406022` |
| Chynów | `140603` | `1406032` |
| Goszczyn | `140604` | `1406042` |
| Grójec | `140605` | `1406053` |
| Jasieniec | `140606` | `1406062` |
| Mogielnica | `140607` | `1406073` |
| Nowe Miasto nad Pilicą | `140608` | `1406083` |
| Pniewy | `140609` | `1406092` |
| Warka | `140611` | `1406113` |

## Symulator podziału

Na karcie jest orientacyjny szacunek, nie projekt geodezyjny. Liczba działek bierze środek przedziału: 1100 m². Droga wewnętrzna ma 6,5 m, czyli środek przedziału 5–8 m, i jest doliczana, gdy węższy bok prostokąta opisanego ma co najmniej 40 m. Przy węższym, ale nadal sensownym boku (od 25 m) przyjmowany jest jeden rząd przy drodze zewnętrznej i udział drogi 0. Udział drogi to pole pasa podzielone przez powierzchnię działki.

Szacunku nie ma, gdy brakuje powierzchni albo szerokości, węższy bok ma mniej niż 22 m, powierzchnia jest mniejsza niż około 1000 m², prostokąt opisany jest dużo większy niż sama działka albo z geometrii nie wychodzą co najmniej dwie działki. Wtedy karta mówi wprost, że liczby nie szacuje.

Gdy WFS pokazuje na działce strefę budowlaną i niebudowlaną, symulator bierze tylko część budowlaną. Dla `140605_5.0041.26` to około 5 223 m² i około 4 działki, a nie 10–11 z całej powierzchni. Część rolna zostaje osobno. Pas drogowy nie wchodzi do działek budowlanych.

## Rachunek flipa

Gdy jest zapisana cena ofertowa, jest traktowana jako cena zakupu. Wartość wydzielonych działek to liczba działek z symulatora razy 1100 m² razy mediana RCN z tej samej karty. Marża w złotych i procentach pojawia się tylko wtedy, gdy obie strony są znane: jest cena oraz gotowa mediana (co najmniej 3 porównywalne transakcje i powierzchnia) i symulator podał liczbę działek. Bez tego marży nie ma jako liczby.

Koszty geodety, drogi, notariusza i odrolnienia domyślnie nie są odjęte. Można wpisać jedną kwotę w formularzu ceny. Wtedy jest odjęta i opisana jako założenie, nie jako wycena tych prac. Stawka nie pochodzi z ogłoszeń działek budowlanych i nie jest wymyślona.

Przy mieszanym planie część budowlana i rolna są wyceniane osobno. Mediana RCN danej strefy pojawia się dopiero przy co najmniej 3 porównywalnych transakcjach. Można też wpisać własną stawkę zł/m². Na karcie widać, czy stawka pochodzi z RCN, czy z wpisu. Bez stawki nie ma wymyślonej ceny.

## Werdykt

Jedna ocena: „Nadaje się do podziału”, „wymaga sprawdzenia” albo „Nie nadaje się do podziału”.

„Nie nadaje się do podziału” pada, gdy karta wie o glebie klas I–III, Naturze 2000, próbce w strefie zalewowej, braku styku z drogą publiczną w OSM albo o tym, że sensowny podział się nie mieści. „Nadaje się” wymaga potwierdzonego dojazdu, braku tych przeszkód i co najmniej dwóch działek z symulatora. Cena wyraźnie poniżej mediany (co najmniej 30%) wzmacnia ten werdykt. Cena, która progu nie spełnia, zostawia „wymaga sprawdzenia”.

Plan ogólny i obszar uzupełnienia zabudowy wchodzą do werdyktu tylko wtedy, gdy usługa coś zwróciła. Pusty wynik nie jest traktowany jako „poza OUZ”. Znany brak OUZ nie jest odmową warunków zabudowy. Karta nie twierdzi, że działka na pewno dostanie warunki zabudowy.

## Jak czytać widełki

Do mediany wchodzą transakcje z wolnego rynku, grunt niezabudowany, udział 1/1 (albo udział niepodany), ostatnie 36 miesięcy, stawka od 1 do 2500 zł/m², odległość do 3 km. Gdy w tym zbiorze są co najmniej trzy transakcje o podobnym metrażu (od 0,3 do 3 razy powierzchnia działki), widełki liczą się z nich. Inaczej ze wszystkich, które przeszły filtr. Przy mniej niż trzech transakcjach widełek nie ma — widać tylko tabelę.

Cena za metr powstaje z ceny brutto transakcji podzielonej przez powierzchnię nieruchomości, po złożeniu rekordów o tym samym identyfikatorze transakcji. Jedna cena nie jest mnożona przez każdą działkę z aktu osobno.

## Cena ofertowa

Po prześwietleniu działki można wpisać cenę z oferty, w złotych. Aplikacja dzieli ją przez powierzchnię użytą do widełek RCN i porównuje ze stawką mediany za m². Okazja to cena co najmniej 30% poniżej tej mediany. Porównanie pojawia się tylko wtedy, gdy widełki są gotowe, czyli gdy są co najmniej trzy porównywalne transakcje. Na karcie widać cenę ofertową, cenę za m², medianę RCN, rabat i to, czy próg 30% jest spełniony. To nadal orientacja z RCN, nie operat szacunkowy. Cenę z oferty wpisujesz ręcznie albo jest wyciągana z wklejonego tekstu lub z jednorazowego pobrania linku, który sam wkleisz. Kwota nie jest zgadywana, gdy jej nie ma.

## Abonament: Darmowy, Start, Inwestor i Pro

W panelu bocznym jest formularz adresu e-mail. Zapis uruchamia **trial 7 dni za 0 zł** z funkcjami planu Inwestor. W bazie zostają początek i koniec trialu. Ten sam adres nie przedłuża trialu. Po trialu konto przechodzi na plan Darmowy.

Ceny brutto:

1. Darmowy — 0 zł: 5 analiz działek w miesiącu kalendarzowym, lista przetargów bez okazji, bez alertów.
2. Start — 49 zł / 30 dni albo 490 zł / rok: nielimitowane analizy, okazje, alerty w maksymalnie 2 gminach.
3. Inwestor — 99 zł / 30 dni albo 990 zł / rok: pełne alerty, nielimitowane gminy, adres do przekazywania maili. Pierwsze 30 dni za 49 zł raz na konto.
4. Pro — 199 zł / 30 dni albo 1990 zł / rok: wszystko z Inwestora, raporty PDF bez limitu, zespół do 3 osób (zaproszenia wkrótce).
5. Raport PDF działki — 39 zł jednorazowo.

Cennik jest w górnym pasku (**Cennik**) i w panelu abonamentu. Płatność jest jednorazowa za okres i nie odnawia się automatycznie. Przed końcem okresu wychodzi przypomnienie z linkiem do płatności. Przy checkout można podać dane do faktury. Po potwierdzeniu płatności hak `on_payment_completed(payment)` wystawia fakturę VAT 23% w Fakturowni i wysyła ją na e-mail nabywcy. Lista **Faktury** jest w panelu abonamentu. Bez `FAKTUROWNIA_DOMAIN` i `FAKTUROWNIA_API_TOKEN` płatność działa dalej, a faktura czeka na konfigurację. Token API jest wysyłany wyłącznie w nagłówku `Authorization: Bearer`.

Katalog planów: `GET /api/plans`. Podgląd zapisu: `GET /api/subscription`. Konfiguracja płatności: `GET /api/billing/config`. Checkout: `POST /api/billing/checkout`. Status zamówienia: `GET /api/billing/orders/{order_id}`. Raporty PDF: `GET /api/reports` i `GET /api/reports/{id}`. Webhook Paynow: `POST /api/billing/paynow/webhook`. Gdy klucze Paynow nie są ustawione, `POST /api/subscription/test-plan` nadal pozwala przełączyć plan w testach.

Adres jest identyfikatorem zapisu. Można zapisać sam e-mail (przeglądarka dostaje losowy klucz, w bazie jest tylko jego skrót) albo założyć konto z hasłem. Hasło jest przechowywane jako skrót `scrypt`. Po zalogowaniu trial, Telegram i alerty są powiązane z kontem. Istniejący zapis jest łączony z kontem po adresie e-mail, bez względu na wielkość liter. Nie ma publicznej listy adresów.

Rejestracja: `POST /api/auth/register`. Logowanie: `POST /api/auth/login`. Sesja: `GET /api/auth/me`. Reset hasła: `POST /api/auth/forgot-password` i `POST /api/auth/reset-password`. Regulamin: `/regulamin`. Polityka prywatności: `/polityka-prywatnosci`. Dane firmy i kontakt: `/kontakt`.

Powiadomienia o okazjach wychodzą przy trialu oraz planach Start, Inwestor, Pro i dostępie przyznanym. Na planie Darmowy alerty nie wychodzą.

## Telegram

Powiadomienie idzie tylko wtedy, gdy naraz spełnione są te warunki: cena ofertowa jest okazją według progu tego abonenta (domyślnie co najmniej 30% poniżej mediany RCN i co najmniej 3 porównywalne transakcje), działka pasuje do zapisanego obszaru, plan pozwala na alerty (trial, Start, Inwestor, Pro albo dostęp przyznany), czat Telegram jest powiązany, w środowisku jest `TELEGRAM_BOT_TOKEN`, a działka przechodzi sprawdzalne warunki flipu. Te warunki to potwierdzony dojazd do drogi publicznej, brak chronionej gleby klas I–III, brak strefy zalewowej i brak Natura 2000. Sensowny podział jest wymagany tylko wtedy, gdy symulator go policzył. Brak geometrii sam z siebie alertu nie kasuje, ale policzony brak podziału już tak.

Pusty obszar abonenta nikogo nie wyklucza. Wpisany obszar musi pasować do województwa, powiatu, gminy albo obrębu działki (na przykład „powiat grójecki” albo „Grójec”).

Powiązanie: po zapisie aplikacja pokazuje jednorazowy kod i, gdy zna nazwę bota, link `t.me`. Trzeba otworzyć bota i nacisnąć Start. Kod żyje 30 minut i trafia do bazy tylko jako skrót. Przy powiązaniu zapisywane są imię, nazwisko i nazwa użytkownika z aktualizacji `/start`. W panelu widać wtedy na przykład „Powiązane konto Telegram: Imię Nazwisko (@username)”. Dla czatu powiązanego wcześniej, bez tych pól, aplikacja raz odczytuje profil przez `getChat` i zapisuje wynik. `getUpdates` zostaje wyłącznie w pętli odbioru `/start`. Przycisk **Wyślij wiadomość testową** wysyła krótką wiadomość na powiązany czat, nie częściej niż raz na minutę. Przycisk **Odłącz Telegram** po potwierdzeniu czyści powiązanie. Wiadomość o okazji zawiera identyfikator działki, cenę ofertową, rabat względem mediany RCN i informację, że to orientacja z RCN, a nie operat. Ta sama cena tej samej działki nie idzie do tego samego abonenta drugi raz.

Wysyłka dzieje się w momencie zapisu ceny ofertowej. Nie ma osobnego harmonogramu.

Odbiór `/start` to odpytywanie `getUpdates` w tym samym procesie co strona. Na jednym serwisie Render nie trzeba drugiego workera ani publicznego adresu webhooka. Pętla działa, dopóki proces żyje. Darmowy Render usypia usługę po bezczynności i wtedy pętla też staje. Telegram trzyma nieodebrane aktualizacje, więc Start naciśnięty w czasie snu zostanie odczytany po przebudzeniu (kolejne wejście na stronę albo zapis ceny). Drugi egzemplarz tej samej usługi nie powinien równolegle wołać `getUpdates`.

Token bota jest brany wyłącznie ze zmiennej `TELEGRAM_BOT_TOKEN`. Nie trafia do repozytorium. Bez tokena da się zbudować, uruchomić i przetestować aplikację. Testy używają atrapy API Telegrama. Opcjonalna `TELEGRAM_BOT_USERNAME` podaje nazwę do linku, gdy nie ma potrzeby wołać `getMe`. `TELEGRAM_POLLING=0` wyłącza odpytywanie.

## Newsletter

Bezpłatny cotygodniowy newsletter o gruntach, przepisach i inwestycjach wychodzi w poniedziałek o 07:00 czasu Europe/Warsaw. Przy rejestracji jest osobne, domyślnie odznaczone pole zgody. Istniejące konta nie są zapisywane automatycznie; w panelu pojawia się jednorazowe zaproszenie. Zgodę można włączyć albo wyłączyć w panelu. Każda wiadomość ma link wypisu oraz nagłówki `List-Unsubscribe` i `List-Unsubscribe-Post`. Archiwum wysłanych wydań jest publiczne pod `/newsletter`.

Treść składa się z Dziennika Ustaw (API ELI), projektów RCL, aktualności GDDKiA Oddział Warszawa, MZDW i Mazowsza, zdarzeń planów gmin z województwa mazowieckiego oraz okazji z przetargów. Pusta sekcja jest pomijana. Pozycje nie powtarzają się między wydaniami. Gdy ustawiony jest `NEWSLETTER_LLM_API_KEY`, streszczenia pisze model zgodny z OpenAI; w przeciwnym razie używany jest szablon z tytułu i pierwszego zdania. Źródło jest zawsze podlinkowane.

Pierwsze wydania (domyślnie 2, `NEWSLETTER_APPROVAL_REQUIRED_ISSUES`) powstają jako szkic i idą tylko do właściciela (`NEWSLETTER_OWNER_EMAIL`, a gdy puste — `LEGAL_EMAIL`) z linkami „Zatwierdź i wyślij” oraz „Odrzuć”. Szkic niezatwierdzony w ciągu 3 dni wygasa. Kolejne wydania wychodzą automatycznie. Podgląd i wysyłka testowa: `/newsletter/admin` po zalogowaniu właściciela.

`NEWSLETTER_BACKGROUND=0` wyłącza harmonogram. `NEWSLETTER_SIGNING_SECRET` podpisuje linki. Wysyłka idzie przez Resend, paczkami, z tabelą dostaw. Odbicia i skargi można kierować na `POST /api/newsletter/webhook`.
