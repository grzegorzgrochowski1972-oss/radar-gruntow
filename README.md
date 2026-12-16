# Radar gruntów

Aplikacja do prześwietlenia działki dla inwestora gruntowego. Na start jest pomyślana o Warszawie i powiatach wokół (piaseczyński, pruszkowski, warszawski zachodni, legionowski, wołomiński, otwocki, grodziski, grójecki), ale wyszukiwanie idzie przez krajową usługę ULDK, więc numer TERYT z innej gminy też da się sprawdzić.

Nie ma kont użytkowników ani płatności. Nie pobieramy ogłoszeń z Otodom, OLX i podobnych portali.

## Co widać na karcie

- powierzchnia ewidencyjna (KIEG) i powierzchnia z geometrii (ULDK)
- zwartość kształtu i węższy bok najmniejszego prostokąta
- klasy bonitacyjne z konturu EGiB, jeśli usługa je poda
- czy w punkcie jest wektorowy MPZP (KIMPZP)
- czy krajowa usługa planów ogólnych zwraca strefę i obszar uzupełnienia zabudowy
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

W wyszukiwarce wpisz na przykład `140605_5.0041.26` (obręb Zakrzewska Wola, gmina Grójec) albo kliknij działkę na mapie. Można też podać sam obręb i numer, np. `Zakrzewska Wola 26` — gdy numer występuje w kilku gminach, aplikacja pokaże listę.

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

## Skąd biorą się dane

| Warstwa | Usługa | Co z niej bierzemy |
| --- | --- | --- |
| Działka | [ULDK GUGiK](https://uldk.gugik.gov.pl/) | TERYT, obręb, geometria. Klik na mapie to `GetParcelByXY` w EPSG:4326 |
| Gleba i hektary | KIEG, warstwy `kontury` i `uzytki` | Oznaczenie konturu i powierzchnia ewidencyjna |
| MPZP | KIMPZP, `plany_granice` i `wektor-str` | Czy w punkcie jest obiekt planu. Raster planu nie ma atrybutów |
| Plan ogólny / OUZ | WMS `PlanyOgolneGmin` | Strefa i obszar uzupełnienia zabudowy, tylko gdy usługa coś zwróci |
| Ceny | WFS RCN `ms:dzialki` | Transakcje. Współrzędne usługi są w kolejności północ–wschód i są zamieniane przed liczeniem odległości. Liczba poniżej 100 jest traktowana jako hektary |
| Droga, budynki, prąd w OSM | API mapy OpenStreetMap | Oś jezdni i obrysy w oknie około 2 km. Styk z drogą to bufor 15 m od osi. To nie jest BDOT10k ani GESUT |
| Powódź | ISOK WMS, warstwa `NZ.Fluvial` | Kilka punktów na działce. Pełne przecięcie z wielkimi poligonami WFS nie jest liczone |
| Natura 2000 | WFS GDOŚ | Przecięcie z obszarem siedliskowym i ptasim, gdy serwer nie zwróci HTTP 403 |
| Zasób KOWR | WMS `kowr`, warstwa `dzialki` | Czy punkt leży na działce zasobu. To nie jest ogłoszenie przetargu |
| Mapa | kafelki OpenStreetMap | Obrys działki w MapLibre |

Link „Otwórz w Geoportalu” prowadzi do `https://mapy.geoportal.gov.pl/imap/Imgp_2.html?identifyParcel=…`.

## Czego nie ma

- **BDOT10k.** Usługa pobierania GUGiK oddaje paczkę całego powiatu, a nie budynki w promieniu działki. Sąsiedztwo i droga są z OSM i są tak podpisane.
- **Odległość do wodociągu, gazu i realnej sieci GESUT.** KIUT w punkcie środkowym mówi tylko, czy pod pinezką jest przewód. Nie publikuje linii, z której dałoby się zmierzyć metry.
- **Plan ogólny gminy Grójec w usłudze krajowej.** Uchwała może obowiązywać w gminie, a WMS i tak zwraca pustkę. Karta wtedy nie mówi „poza OUZ”.
- **Natura 2000**, jeśli GDOŚ odetnie zapytanie (przy budowie tej wersji WFS odpowiadał HTTP 403).
- **Przetargi BIP i KOWR.** Nie ma jednego otwartego API. Miejsce na parser jest w `backend/app/tenders.py` (lista `PROVIDERS`). Pusta lista nie jest uzupełniana zmyślonymi ogłoszeniami.
- **Ogłoszenia z portali komercyjnych.** Świadomie ich nie pobieramy. Cenę ofertową wpisuje się ręcznie.
- **Wysyłka maili i płatności.** Zapis na test trzyma adres w bazie. Nic nie wychodzi na skrzynkę. Nie ma Stripe, Przelewy24 ani karty.
- **Telegram bez tokena.** Bez zmiennej `TELEGRAM_BOT_TOKEN` powiadomienia nie wychodzą. Reszta aplikacji działa, a w panelu widać, że Telegram nie jest jeszcze podłączony.

## Jak czytać widełki

Do mediany wchodzą transakcje z wolnego rynku, grunt niezabudowany, udział 1/1 (albo udział niepodany), ostatnie 36 miesięcy, stawka od 1 do 2500 zł/m², odległość do 3 km. Gdy w tym zbiorze są co najmniej trzy transakcje o podobnym metrażu (od 0,3 do 3 razy powierzchnia działki), widełki liczą się z nich. Inaczej ze wszystkich, które przeszły filtr. Przy mniej niż trzech transakcjach widełek nie ma — widać tylko tabelę.

Cena za metr powstaje z ceny brutto transakcji podzielonej przez powierzchnię nieruchomości, po złożeniu rekordów o tym samym identyfikatorze transakcji. Jedna cena nie jest mnożona przez każdą działkę z aktu osobno.

## Cena ofertowa

Po prześwietleniu działki można wpisać cenę z oferty, w złotych. Aplikacja dzieli ją przez powierzchnię użytą do widełek RCN i porównuje ze stawką mediany za m². Okazja to cena co najmniej 30% poniżej tej mediany. Porównanie pojawia się tylko wtedy, gdy widełki są gotowe, czyli gdy są co najmniej trzy porównywalne transakcje. Na karcie widać cenę ofertową, cenę za m², medianę RCN, rabat i to, czy próg 30% jest spełniony. To nadal orientacja z RCN, nie operat szacunkowy. Ceny nie pobieramy z Otodom, OLX ani innych portali.

## Zapis na test i okres próbny

W panelu bocznym jest formularz adresu e-mail. Zapis uruchamia 7-dniowy okres próbny: w bazie zostają początek i koniec. W panelu widać, czy okres trwa i ile dni zostało, albo że się zakończył. Ten sam adres nie przedłuża okresu. Próg rabatu startuje od 30%. Można dopisać obszar, a jeśli lista ma filtry, zapiszą się razem z adresem.

Adres jest identyfikatorem zapisu. Przeglądarka dostaje losowy klucz i trzyma go u siebie. W bazie jest tylko skrót tego klucza. Hasła nie ma. Nie wysyłamy maili, nie ma płatności ani listy adresów.

Po 7 dniach powiadomienia o okazjach nie wychodzą.

## Telegram

Powiadomienie idzie tylko wtedy, gdy naraz spełnione są cztery warunki: cena ofertowa jest okazją według progu tego abonenta (domyślnie co najmniej 30% poniżej mediany RCN i co najmniej 3 porównywalne transakcje), okres próbny jeszcze trwa, czat Telegram jest powiązany, a w środowisku jest `TELEGRAM_BOT_TOKEN`.

Powiązanie: po zapisie aplikacja pokazuje jednorazowy kod i, gdy zna nazwę bota, link `t.me`. Trzeba otworzyć bota i nacisnąć Start. Kod żyje 30 minut i trafia do bazy tylko jako skrót. Wiadomość zawiera identyfikator działki, cenę ofertową, rabat względem mediany RCN i informację, że to orientacja z RCN, a nie operat. Ta sama cena tej samej działki nie idzie do tego samego abonenta drugi raz.

Wysyłka dzieje się w momencie zapisu ceny ofertowej. Nie ma osobnego harmonogramu.

Odbiór `/start` to odpytywanie `getUpdates` w tym samym procesie co strona. Na jednym serwisie Render nie trzeba drugiego workera ani publicznego adresu webhooka. Pętla działa, dopóki proces żyje. Darmowy Render usypia usługę po bezczynności i wtedy pętla też staje. Telegram trzyma nieodebrane aktualizacje, więc Start naciśnięty w czasie snu zostanie odczytany po przebudzeniu (kolejne wejście na stronę albo zapis ceny). Drugi egzemplarz tej samej usługi nie powinien równolegle wołać `getUpdates`.

Token bota bierzemy wyłącznie ze zmiennej `TELEGRAM_BOT_TOKEN`. Nie commitujemy go. Bez tokena da się zbudować, uruchomić i przetestować aplikację. Testy używają atrapy API Telegrama. Opcjonalna `TELEGRAM_BOT_USERNAME` podaje nazwę do linku, gdy nie chcemy wołać `getMe`. `TELEGRAM_POLLING=0` wyłącza odpytywanie.
