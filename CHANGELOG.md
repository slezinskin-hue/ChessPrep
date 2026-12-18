# Historia zmian

## [Niewydane]

### Model ruchów: DSC-23M dla partii klasycznych
- Pomiar DSC-23M vs Maia-3 79M na 2000 pozycjach z TeraBazy (`tests/compare_models.py`,
  `docs/DSC-vs-Maia3.md`): DSC lepiej przewiduje zagrany ruch w każdym przedziale rankingu
  1400–2700 (log-loss 1,30 vs 1,44, top-1 56% vs 53%), pozycje z błędami rozpoznaje tak samo
  (AUC 0,891 vs 0,890) i mniej przeszacowuje błędy (9,5% vs 11,5% przy 6,6% w partiach).
- `human_model = "auto"` wybiera model wg populacji szukania: DSC-23M dla partii klasycznych
  z rankingiem FIDE (baza lokalna, Masters, kalibracja na bazie), Maia-3 79M dla graczy Lichess.
  Status i ustawienia pokazują oba modele.
- DSC dostaje rodzaj rankingu i tempo z ustawień (`human.context_for`): gracze Lichess – ranking
  Lichess i wybrane tempa, inaczej FIDE i partie klasyczne (wcześniej zawsze FIDE / klasyczne).
- Pomiar kalibracji z porównania zapisany dla DSC-23M i Mai-3 79M (1400–2900).
- Obsługa DSC sprawdzona z prawdziwym pakietem `chessds-dsc` (v1) i wagami.

### Przegląd 18.12.2026 – dokończenie
- **Odrzucone momenty pogłębiania:** szukanie zapamiętuje, pod którym dokładnym ruchem przeciwnika
  pogłębiło każdą pozycję; weryfikacja ocenia ponownie momenty z ≥ 15 pogłębionymi pozycjami
  (najwyżej 8). Telemetria `deep_roots` (pozycji, strata złego ruchu przed → po, ok / odrzucony /
  nie sprawdzony). Mapa budżetu oznacza rodziny „odrzucony moment” i ma tabelę momentów z sumą
  pozycji pogłębiania, które poszły pod odrzucone momenty.
- **Dwufazowe MultiPV w naszych pozycjach** (`my_two_phase`, domyślnie włączone): płytki przegląd
  (gł. − 6), na pełnej głębokości najlepszy ruch i ruchy w `min_eval` / `max_drop` z zapasem 40 cp.
  Pomiar (`tests/bench_two_phase.py`, 40 naszych pozycji z zapisanych szukań, gł. 20): 12,7–18,6%
  mniej czasu; inny zestaw kandydatów w 8 z 40 pozycji przy 13 z 40 między dwoma zwykłymi przebiegami
  (szum wielowątkowego silnika); 1 dobry ruch odrzucony w fazie płytkiej.
- Hash przy 4 procesach × 6 wątków (8 pozycji, gł. 21): 256 MB 15,7 s, 512 MB 16,0 s, 1024 MB
  14,9 s – bez wyraźnej różnicy, profile zostają bez zmian.
- **Poprawka:** brakująca funkcja `loadShort` w oknie – wyniki każdego nowego szukania (z profilem
  obciążenia) nie wyświetlały się, a pasek postępu trwającego szukania przestawał się odświeżać.
- Próbne szukanie na nowym kodzie (Caro-Kann 3.e5 Bf5, czarne, 600 pozycji, gł. 20 / weryfikacja 23,
  Średnie = 2×6 wątków, bez ocen z pamięci): 25 min razem z weryfikacją (3 min), obciążenie obu
  procesów ~88%, bez błędów i restartów silnika; udziały rodzin w budżecie zgodne z dojściem (bez
  ostrzeżeń mapy budżetu, odtworzenie bez zalewania).

### Przegląd 18.12.2026 – etap 2: obciążenie komputera i przygotowanie
- **Kilka procesów silnika naraz** (`EnginePool` w `engine.py`): szukanie liczy kilka pozycji
  równolegle na osobnych procesach Stockfisha; weryfikacja i analiza w oknie idą na jednym procesie
  ze wszystkimi wątkami profilu. Dodatkowe procesy są zamykane po szukaniu. Pomiar
  (`tests/bench_pool.py`, i7-14650HX, 8 pozycji, MultiPV 4, gł. 20): 1×23 – 36,7 s, 2×12 – 21,1 s
  (1,74×), 4×6 – 11,0 s (3,35×).
- **Zakładka „Obciążenie”** (`hardware.py`, `/api/system`): odczyt procesora (rdzenie wydajne
  i energooszczędne), wątków i RAM; poziomy *Maksymalne* (wszystkie wątki, ~6 na proces), *Średnie*
  (połowa wątków, nie więcej niż rdzenie P) i *Niskie* (1 proces, 2–4 wątki, niższy priorytet) oraz
  *Własne ustawienia* (procesy, wątki na proces, Hash, priorytet) z podglądem „X z Y wątków,
  Z GB z W GB RAM”. Ustawienia własne są przycinane do sprzętu (procesy × wątki ≤ wątki logiczne,
  łączny Hash ≤ 70% RAM). Działa od następnego szukania; stare `engine_threads`/`engine_hash_mb`
  w `config.local.json` nadal oznaczają jeden proces.
- **Zakładka „Przygotowanie”** (`web/extra.js`, `routes_extra.py`, ścieżki `/api/x/…`):
  - *Praktycznie vs silnik* – nasze ruchy w pozycji: ocena, wynik vs ludzie, zysk na 100 partii,
    pułapki poniżej i udział budżetu;
  - *Dossier przeciwnika* (`dossier.py`) – gdzie najczęściej dochodzi, gdzie wychodzi z teorii, gdzie
    się mylił; punkty startu dodawane do kolejki szukań jednym kliknięciem;
  - *Baza zadań Lichess* (`puzzles.py`) – import pliku `lichess_db_puzzle.csv.zst` pobranego przez
    użytkownika; karty pułapek pokazują, czy błąd zaczyna prawdziwe zadanie, jego trudność i motywy;
  - *Model DSC-23M* (`human.py`) – opcja dla partii klasycznych 2400+, po osobnej instalacji pakietu;
    „auto” go nie wybiera, ma własną kalibrację.
- **Motywy kary** na kartach pułapek (`motifs.py`: widełki, związanie, szpila, odsłonięcie, mat,
  wisząca i złapana figura) z filtrem „Motyw kary”, oraz przycisk **„czy karę widać?”** (kara
  widoczna od razu czy do zapamiętania – płytki silnik).
- Książka przeciwnika: źródło „Lichess – explorer” (`/player`) i filtry tempa, daty i świeżości.
- Testy: `tests/test_pool.py`, `tests/test_extra_features.py`; pomiar `tests/bench_pool.py`.

### Przegląd 18.12.2026 – explorer, serwer, okno
- **Koniec fałszywych TN:** explorer Lichess pyta o 60 ruchów zamiast 20 (18% odpowiedzi było
  obciętych). Odpowiedź ma `complete` i `min_games`; ruch spoza obciętej listy to „< N partii”, a nie
  TN. Zapamiętane odpowiedzi z 20 ruchami, które nie były obcięte, są używane dalej (bez ponownego
  pytania Lichess).
- Explorer ponawia zapytanie raz (po 2 s) przy błędzie 5xx i zerwanym połączeniu.
- `/api/analyse` zawsze z limitem czasu (20 s), także gdy nic nie szuka; eksport PGN pisze mat jako
  „mat” zamiast „+999.97”.
- `/api/status`: `code_version` i `code_stale`; w oknie pasek „Kod programu się zmienił – uruchom
  program ponownie”, a w podsumowaniu wyników wersja kodu, którym liczono szukanie.
- **Mapa budżetu** w podsumowaniu: udział rodzin (4 półruchy) w przeanalizowanych pozycjach vs
  dojście, z ostrzeżeniem przy udziale > 5× dojście (francuska 1098b3655b: 9.Na4 – 23% budżetu
  przy dojściu 4%).
- Nazwy debiutów (ECO) przy rodzinach – z zapamiętanych odpowiedzi explorera (`/api/openings`,
  bez sieci).
- Karta pułapki: jedna liczba główna (pkt / 100 partii) + dojście, błąd, kara; reszta w „Szczegółach”.
- Zestawy ustawień: „Szybki przegląd”, „Noc”, „Pod przeciwnika”, „Linie główne”.
- Zakładka „Drzewo” rysuje gałęzie przy rozwinięciu i ma jeden słuchacz zdarzeń (dotąd ~21 tys.);
  synchronizacja z szachownicą korzysta z indeksu pozycji zamiast przeszukiwać cały HTML.
- Odpytywanie szukania nie zatrzymuje się po jednym błędzie (ponawia z rosnącą przerwą, poddaje się
  po 6 nieudanych próbach z rzędu); obok pozostałego czasu „+ weryfikacja ~X min”; telemetria
  pogłębiania wg rodzin w podpowiedzi podsumowania.

### Przegląd 18.12.2026 – szukanie i silnik
- **Pogłębianie nie zalewa już poddrzewa bocznej gałęzi.** Francuska 1098b3655b: 9.Na4 (4% partii)
  dostało 942 pozycje, 9.Qd2 (79%) – 177, przez jeden „jedyny ruch” (10.c3 strata 0,101 na gł. 22,
  weryfikacja: 0,088). Teraz: (a) pogłębiamy najwyżej 4 półruchy za ostatnim dokładnym ruchem
  przeciwnika, (b) z naszych pozycji tylko nasz najlepszy ruch (± 10 cp), (c) jedna rodzina
  (4 półruchy) dostaje najwyżej 1/3 budżetu pogłębiania i najwyżej 4× swój udział w dojściu
  (co najmniej 10 pozycji), (d) dokładny ruch liczy się, gdy najlepszy zły ruch traci ≥ 0,12
  (zapas nad progiem 0,10). Każde z zabezpieczeń osobno zatrzymuje zalewanie z francuskiej
  (odtworzenie: 9.Na4 899 → 0–20 pozycji). Telemetria: `deepened_families` (5 rodzin z największą
  liczbą pogłębionych pozycji) i licznik `deep_family_cap`.
- **Test regresji przez odtwarzanie zapisanych szukań** (`tests/replay_budget.py`): drzewo z pliku
  wyników przechodzi przez logikę budżetu `Searcher` bez silnika (sekundy na szukanie); udziały
  rodzin (prawdziwe / odtworzenie / pogłębianie / dojście), ostrzeżenie przy pogłębianiu rodziny
  > 5× jej udział w dojściu, porównanie z inną wersją `search.py` (`--module`) i podmiana strat
  (`--set-loss`, stan sprzed weryfikacji). Na 28 zapisanych szukaniach: przed zmianą zalewanie
  w 1098b3655b (89% budżetu pogłębiania przy 0,4% dojścia), po zmianie żadnego.
- **Głębokość od dojścia:** pełna `depth` od 10% dojścia, `depth − 2` dla 1–10%, niżej coraz płycej
  do `depth_min` przy 0,1% (wcześniej pełna już od 1%; 69% pozycji liczyło się na pełnej gł.).
- **Rzadkie ruchy przeciwnika płycej:** pełna głębokość tylko dla ruchów z p ≥ 5% i najlepszego
  ruchu silnika; rzadsze oceniane płytszym MultiPV z przesunięciem ocen (licznik `opp_rare_shallow`).
- **Trudne linie: jedna definicja momentu** – trudny moment (nieobalony) albo, w linii głównej, wąska
  decyzja; liczba dokładnych ruchów w nagłówku liczy te same momenty, które są na liście, a wynik je
  uwzględnia. Weryfikacja linii sprawdza wszystkie jej momenty.
- **Ponowna ocena błędu bez mieszania głębokości:** do MultiPV weryfikacji idą też wszystkie ruchy ze
  stratą < 0,15 grane w ≥ 3%; oceny ruchów spoza weryfikacji są przesuwane o zmianę oceny najlepszego
  ruchu (jak przy płytkich ruchach), więc nieprzeliczony ruch nie zostanie „najlepszym”.
- Podział budżetu, gdy zaczynamy my: odpowiedzi przeciwnika po naszym ruchu z największym budżetem
  (dotąd po ruchu z największą wartością – np. h6 z 4,6% budżetu).
- **Bezpieczny zapis wyników:** wynik trafia do pamięci przed zapisem, podmiana pliku jest ponawiana
  (Windows: plik czytany przez okno albo antywirus), a gdy to nie pomoże – wyniki końcowe idą do
  pliku `<id>-HHMMSS.json` (pole `saved_as` zadania).
- **Wersja kodu w wynikach:** `chessprep/codever.py` (skrót plików `chessprep/*.py`); pole
  `code_version` w wynikach i w `stats`.
- Szacowany czas weryfikacji w postępie zadania: `verify_eta` (s; w trybie do godziny brak).
- **Silnik:** domyślny Hash = min(4096 MB, 25% RAM) zamiast 512 MB (nadpisanie `engine_hash_mb`
  w `config.local.json`); na Windows wyłączone dławienie mocy (EcoQoS) procesu silnika
  (telemetria `eco_off`).
- Fałszywe TN po stronie szukania: gdy Lichess obciął listę ruchów, a ruchu na niej nie ma, nowinka
  nie jest TN, tylko ma `games_lt` (mniej partii niż najrzadszy ruch z listy).

### Dokładne linie (gałąź `dokladne-linie`)
- Liczba dobrych ruchów przeciwnika liczona dokładnie także wtedy, gdy trzeci najlepszy ruch
  silnika jest już błędem; nowy trudny moment „1–2 dobre ruchy”.
- Trudne linie: znaczek „linia główna” (poprawna komputerowo z obu stron), liczba dokładnych i
  jedynych ruchów przeciwnika, „cała linia bez błędu”; filtry „linie główne” i „≥ 2 dokładne ruchy”.
- Szukanie kierowane w takie linie: premia w przydziale i kolejce oraz końcowe pogłębianie
  (domyślnie 15% budżetu). Na gambicie Evansa (800 pozycji): 5 → 12 linii głównych z ≥ 2
  dokładnymi ruchami, 1 → 7 z ≥ 3.
- **Poprawka: pogłębianie schodziło jedną linią do limitu głębokości.** W szukaniu f313e336af
  (1.d4 Nf6 2.c4) wszystkie 284 pozycje pogłębiania poszły w jedną linię Grünfelda aż do 29.
  półruchu; 13 z 14 pułapek i wszystkie trudne linie to były warianty tej samej końcówki (17. ruch,
  dojście ~0,002%). Teraz o kolejności decyduje dojście (× premia za każdy dokładny ruch), pozycje
  z dojściem < min_reach/10 nie są pogłębiane, a pogłębianie wychodzi najwyżej 6 półruchów poza
  najgłębsze miejsce zwykłego szukania.
- **Oczywiste ruchy to nie dokładność:** decyzja z 1–2 dobrymi ruchami, które ludzie razem grają w
  ≥ 85% (wg partii i modelu albo samego modelu), albo w której Maia daje któremuś dobremu ruchowi
  ≥ 50% (ustawienie „oczywisty ruch”), nie liczy się już jako dokładny ruch ani trudny moment.
- **Trudne linie bez powtórzeń jednej linii:** z jednego wspólnego początku (12 półruchów)
  najwyżej 2 linie. W szukaniu 1098b3655b (francuska, 7.Be3) 8 z 10 najlepszych trudnych linii to
  był ten sam wariant zatrutego pionka różniący się dopiero po 13. ruchu; teraz 18 → 12 linii.
- **Podsumowanie budżetu:** gdy zaczynamy my, pokazuje też podział na nasze ruchy, a odpowiedzi
  przeciwnika są podpisane „odpowiedzi po …” (dotąd wyglądało, jakby całe szukanie poszło w jeden
  nasz ruch).
- **Częste błędy przeciwnika są rozwijane dalej.** Dotąd po błędzie przeciwnika szukanie kończyło
  gałąź, więc w Traxlerze (szukanie 0ac445a131) 5.Nxf7 - grane w 40% partii, a wg Stockfisha błąd
  (+1,17 → 0,00) - dostało 0% budżetu, a 5.Bxf7+ 91%. Teraz błąd grany w ≥ 10% partii, po którym
  nie mamy jeszcze wygranej, ma swoje poddrzewo (to my musimy znać, co dalej). Pozycja przed nim
  nadal jest pułapką; trudne linie nie przechodzą przez błąd przeciwnika.
- Pułapki prawie nieosiągalne (dojście < min_reach/10) - najwyżej 2 z jednej rodziny, rzadkie -
  najwyżej `family_quota`; trudne linie prawie nieosiągalne i z wynikiem 0 odpadają, z jednego
  wspólnego wejścia (3 momenty) najwyżej 3.

Zmiany na podstawie przeglądu szukania 6d10b954f7 (27.11.2026) i analizy szukania 7d28e7b5fa.

### Poprawki
- **Budżet szukania rozkłada się na wszystkie rozgałęzienia**, a nie leci jedną linią. Dotąd pozycje
  najbardziej prawdopodobnej linii (np. 1. Bb3 przy 86%) miały w kolejce wyższy priorytet niż
  początek innych ruchów (O-O, 6%), więc w 15-godzinnym szukaniu 2806 z 2807 pozycji przypadło na
  jeden ruch. Teraz każde poddrzewo ma przydział budżetu (na ruchu przeciwnika ~ p^0,7, na naszym
  malejący ze stratą ruchu), a poddrzewo, które go przekroczyło, ustępuje innym. Działa na każdym
  poziomie; przydział wyczerpanych poddrzew (koniec głębokości, wymuszona linia) wraca do
  rodzeństwa. Ustawienie „Rozdział budżetu na rozgałęzienia" (0 = stare zachowanie). Podsumowanie
  szukania pokazuje przydział („cel”) obok faktycznego udziału.
- **Weryfikacja nie przekracza już czasu** w trybie „do godziny”: analizy silnika mają twardy limit
  czasu (deadline + 5 min), niedokończona analiza jest odrzucana, a rezerwa na weryfikację rośnie
  z różnicą głębokości weryfikacji i szukania (poprzednio weryfikacja na gł. 27 po szukaniu na 20
  trwała pół godziny ponad limit i sprawdziła 2 z 10 pułapek).
- **Znaczek „zweryfikowane”** oznacza teraz pełną weryfikację (nasze ruchy i błąd przeciwnika).
  Gdy zdążono sprawdzić tylko nasze ruchy, karta ma „✓ tylko ruchy”; filtr „zweryfikowane” też
  pokazuje tylko pełne. Weryfikacja nie nadpisuje już ocen pozycji przeciwnika inną głębokością niż
  jego ruchy (psuło „zysk”).
- Po pierwszym zapisie częściowym zbiór „żywych” węzłów był nieaktualny i dokładne dojście przy
  transpozycjach w trakcie szukania praktycznie nie działało dla nowych pozycji.
- Kara za błąd kończyła się ruchem przeciwnika (często biciem), więc końcowa pozycja wyglądała na
  materialną przewagę przeciwnika; teraz linia ma 10 półruchów i kończy się naszym ruchem.

### Szukanie nie utyka (przegląd 29.11.2026)
- **Strażnik silnika:** każda analiza ma awaryjny limit czasu (20 × mediana ostatnich analiz, min.
  2 min), zawieszony albo martwy Stockfish jest zabijany i uruchamiany ponownie. Gdy padnie drugi
  raz, szukanie kończy się z dotychczasowymi wynikami (bez weryfikacji) zamiast błędem. „Przerwij”
  i „Zakończ” przerywają też bieżącą analizę (wcześniej czekały na jej koniec, nawet minuty).
- Błąd jednej pozycji (np. dziwna odpowiedź Lichess, zablokowana pamięć ocen) nie kończy już
  szukania; dopiero 5 z rzędu.
- Limit rodziny („maks. udział rodziny w budżecie”) działa razem z rozdziałem budżetu. Wcześniej
  potrafił kręcić kolejką tysiące razy na każdą pozycję i i tak nie trzymał limitu.
- Drobne gałęzie (np. ruch grany w 0,07% partii) dostają najwyżej kilka pozycji, zanim ustąpią –
  wcześniej były zwolnione z pilnowania i potrafiły zabrać 17% budżetu.
- Pozycja, do której linia główna dochodzi transpozycją, jest rozliczana w budżecie linii głównej,
  a nie rzadkiej gałęzi, która znalazła ją pierwsza.
- Powtórzenie pozycji (np. wieczny szach) kończy gałąź jako remis.
- Limit wielkości drzewa (300 tys. pozycji).
- Analiza na żywo w oknie w trakcie szukania używa osobnego, lekkiego silnika z limitem 3 s i nie
  wysyła analizy przy każdym przeklikniętym ruchu.

### Szybciej
- Rzadsze ruchy przeciwnika (poza „odpowiedziami przeciwnika”) oceniane płycej – liczą się tylko
  do odsetka błędów. Nowinki w teorii dwufazowo: najpierw wszystkie kandydaty płytko, głęboko tylko
  obiecujące. Ponowna ocena błędu przy weryfikacji tylko dla najważniejszych ruchów (3–6 zamiast ~10).
- Weryfikacja planowana według zmierzonego czasu analiz (podsumowanie nie obiecuje 26 wyników,
  gdy zmieszczą się 4); opcjonalny limit czasu weryfikacji także w trybie liczby pozycji.

### Nowe
- **Maia-3 79M** – najdokładniejszy model; „automatycznie” wybiera teraz właśnie jego (wagi ok.
  300 MB pobiorą się przy pierwszym użyciu). Gdy się nie załaduje, program próbuje 23M, 5M, a na
  końcu Mai-2. Nowy model ma osobną kalibrację – warto puścić ⚙ → Kalibruj model.
- **Szukaj dalej** (nagłówek „Wyniki”): te same ustawienia i pozycja; policzone pozycje biorą się z
  pamięci ocen, więc szukanie szybko odtwarza drzewo i idzie dalej (np. po awarii albo „jeszcze 2 h”).
- **Repertuar ★**: wszystkie wyniki z gwiazdką ze wszystkich wyszukiwań danym kolorem połączone w
  jedno drzewo PGN (do schowka).
- **Asymetria przygotowania** na kartach pułapek: jak często gracz z tego rankingu w ogóle widzi
  tę pozycję (na Twoich ruchach liczy się, jak często grają je ludzie) – np. „25× rzadziej” niż
  Ty, gdy wybierasz tę linię.
- Telemetria w podsumowaniu: czas silnika, oceny z pamięci, ponowne uruchomienia silnika, pauzy
  Lichess, błędy, limity (szczegóły w dymku).

## [0.6.0] – 2026-11-24

Zmiany na podstawie dwóch przeglądów długiego szukania z Maią-3 (`docs/REVIEW-2026-11-24.md`,
`docs/REVIEW-2026-11-24-b.md`).

### Poprawki
- **Dojście przy transpozycjach** było zawyżone (średnio ~3×): drogi różniące się kolejnością
  Twoich ruchów były sumowane, choć zagrasz tylko jedną. Teraz dojście liczone jest dokładnie
  (Twoje alternatywy – maksimum, ruchy przeciwnika – suma). Zmienia ranking pułapek i „na 100
  partii”, a szukanie nie wciąga się już w gałęzie z wieloma kolejnościami ruchów.
- **Głębokość ukrycia i znacznik „ukryta”**: płytkie analizy dostawały z pamięci ocen wyniki
  głębokich, więc „ukryta” przy niezweryfikowanych pułapkach była zawsze fałszem. Teraz liczy je
  osobny mały proces silnika z czystą pamięcią.
- Nagłówek PGN drzewa podaje właściwy model (Maia-3 zamiast zawsze Maia-2).

### Mniej fałszywych pułapek
- Kalibracja odsetka błędów osobno dla źródła partii (gracze Lichess / Masters / baza lokalna),
  bez progu 30 partii (waga modelu robi to płynnie), ta sama definicja błędu przy zbieraniu danych
  i ich stosowaniu, każda pozycja liczy się raz (powtórki tego samego otwarcia nie przeważają).
  Na koniec szukania wszystkie pozycje są przeliczane jedną krzywą, z danymi z tego szukania.
  Dane z 0.5.0 są przenoszone.
- Ostrzejsza krzywa startowa dla silnych graczy (płynnie od rankingu 1800 do 2200, w pełni dla
  partii klasycznych) – modele przeszacowywały ich błędy kilkukrotnie. Błędy, które silnik widzi od
  razu, dostają dodatkowo ×0,6, dopóki nie ma pomiaru z „Kalibruj model”.
- **Kalibruj model** (⚙): pomiar na losowych pozycjach z partii z Twojej bazy, osobno dla błędów
  widocznych od razu i ukrytych. Działa też dla szukań o podobnym zakresie rankingu; kolejne
  kalibracje się sumują. Głębokość ukrycia liczona jest w trakcie szukania dla każdej pozycji
  z błędem (do głębokości 10), więc kalibracja wie, który to rodzaj.
- Maia-3 przy zakresie powyżej 2600 przesuwa dolny ranking w górę (2000–3300 → 2400–2600,
  1800–2700 → 1900–2600).
- Pozycje osiągalne różnymi ruchami przeciwnika dostają w kolejce szukania dokładne dojście.

### Szybciej, czytelniej
- Bez zapytań do Lichess o pozycje, których poprzedniczki nie mają tam partii (w długim szukaniu
  ~58% zapytań); dla wyników program i tak dopytuje.
- Weryfikacja na przemian pułapka – linia – nowinka: gdy skończy się czas, każda grupa ma
  sprawdzone swoje najlepsze wyniki. W podsumowaniu: ile sprawdzono z ilu, czy przerwano, ile
  pozycji odcięto, i jak budżet rozłożył się na pierwsze ruchy przeciwnika.
- Karty pułapek: „widać od razu (gł. N)” dla błędów z samego modelu, które silnik widzi płytko,
  „ukryta (gł. > N)”, filtr „pewne (z partii albo ukryte)” i **netto** linii: czy pierwsze odejście
  od najlepszego ruchu opłaca się razem ze wszystkimi pułapkami po nim.
- Panel „Ruchy ludzi” mówi, czy Maia-3 widzi historię ruchów (bez historii przewidywania są inne).
- Lista zapisanych wyszukiwań nie wczytuje za każdym razem wszystkich plików.

### Aktualizacje modeli
- Przy starcie program sprawdza nowe wersje Mai-3 (program i wagi) oraz Mai-2 i pyta, czy
  zaktualizować. Wagi pobierają się od razu, a paczki instalują przy następnym uruchomieniu
  programu (wcześniej widać, co się zmieni, np. torch). Wagi Mai-3 nie podmieniają się już same.
- Weryfikacja pilnuje czasu także w środku wyniku; panel „Ruchy ludzi” sprawdza historię ruchów.

## [0.5.0] – 2026-11-23

Zmiany na podstawie nocnego szukania na 2500 pozycji (wnioski: `docs/POMYSLY.md`, sekcja 0).

### Poprawki
- Kliknięcie wyniku ustawiało pozycję po kilku ruchach, gdy zapamiętana w oknie historia ruchów nie
  prowadziła do pozycji szukania. Historia zapisuje się teraz razem z wynikami (działa też po
  restarcie) i jest sprawdzana przy każdym kliknięciu.
- Weryfikacja sprawdza teraz także, czy błąd przeciwnika nadal jest błędem na głębokości
  weryfikacji; fałszywe pułapki odpadają.

### Lepsze wyniki
- Nowy ranking pułapek: oczekiwana strata przeciwnika na partię (dojście × siła) bez punktów „za samą
  siłę”; pułapki z bardzo małym dojściem idą na koniec („rzadkie dojście”), najwyżej kilka wyników z
  jednej rodziny wariantów na początku listy.
- Szukanie nie „nurkuje” w jedną forsowną linię: priorytet łączy szansę dojścia warunkową i
  bezwarunkową, a jedna rodzina wariantów może zająć najwyżej część budżetu.
- Kalibracja modelu ludzkich ruchów na prawdziwych partiach (Maia przeszacowuje wysokie odsetki
  błędów: przewidywane 60–100% to w partiach ~42%). Kalibrowana jest tylko część przewidywania
  pochodząca z modelu, nie z partii. Krzywa uczy się z każdego szukania.
- Nowe miary: zysk praktyczny (oczekiwany wynik przeciw człowiekowi), punkty na 100 partii, koszt
  linii, głębokość ukrycia błędu. Dotychczasowe wskaźniki zostały.
- Trudne linie: wynik = oczekiwana liczba błędów przeciwnika (ważona szansą dojścia), bez dubli.
- Nowinki: rzadkość także jako udział w partiach („rzadki wariant”); ranking według tego, czy
  przeciwnik zaraz potem się myli i czy wychodzi poza teorię.
- Limity wyników zależne od wielkości szukania (do 300 pułapek, 150 linii, 150 nowinek), więcej
  wyników weryfikowanych.
- Przy „W partiach” 95% przedział ufności i oznaczenie małej próby.

### Szybsze i dłuższe szukanie
- Transpozycje: ta sama pozycja jest liczona raz (w nocnym szukaniu powtórki zjadały 30% budżetu).
  Gdy weryfikacja odrzuci jedną kolejność ruchów, wyniki osiągalne inną kolejnością zostają.
- Konfigurowalna mniejsza głębokość silnika dla mało prawdopodobnych gałęzi.
- Tryb „do godziny”, zapis wyników co 15 minut i podgląd wyników częściowych (także z listy
  zapisanych), „Zakończ i zweryfikuj”, kolejka szukań w kolejności dodania, z usuwaniem z kolejki.

### Nowe
- **Maia-3** (opcjonalna, rankingi 600–2600) z wyborem modelu w ustawieniach; Maia-2 zostaje jako
  domyślna, gdy Maia-3 nie jest zainstalowana albo nie da się jej załadować.
- **Przygotowanie pod przeciwnika**: partie z Lichess, chess.com albo z lokalnej bazy (po nazwisku);
  jego ruchy w szukaniu, kolumna w „Ruchy ludzi”, informacja przy pułapkach.

## [0.4.0] – 2026-11-22

### Nowe
- **Kara za błąd**: przy każdym złym ruchu przeciwnika (pułapki i trudne linie) widać linię
  silnika, która go wykorzystuje. Kliknięcie ustawia pozycję po błędzie, a dalsze ruchy
  przechodzi się strzałką →. Nowe wyszukiwania zapisują karę od razu; w starszych liczy ją
  przycisk „jak ukarać?”.
- **Prawdziwe partie**: przy każdej pułapce widać, ilu graczy z wybranego rankingu naprawdę w
  nią wpadło (baza lokalna, Lichess, Masters) i jaki był potem Twój wynik w porównaniu z
  wynikiem ze wszystkich partii z tą pozycją.
- **Rodziny wariantów**: wyniki o wspólnym początku stoją obok siebie, z nagłówkami, które można
  zwijać (do 3 poziomów). Wspólna część linii jest wyszarzona. Przełącznik „od najlepszych”
  przywraca dawny układ.
- **Szukaj głębiej**: przycisk przy rodzinie uruchamia nowe wyszukiwanie od jej pozycji, z
  ustawieniami tamtego wyszukiwania.
- **Gwiazdki i notatki** przy pułapkach, liniach i nowinkach, z filtrem „★ moje”. Do tego filtry
  „zweryfikowane”, „ukryte” i „TN”.
- **Eksport do studium Lichess**: nowe albo istniejące studium, osobny rozdział dla każdej
  rodziny, komentarze, `?`/`!`, kara za błędy, notatki. Okno sprawdza uprawnienia tokenu i podaje
  link do utworzenia tokenu ze `study:write`. „Kopiuj PGN” daje te same rozdziały do schowka.
- Dokumentacja techniczna: `docs/ARCHITEKTURA.md`.

## [0.3.1] – 2026-11-22
- „✕ Zamknij” zamyka otwarte wyszukiwanie, a „Nowa” ustawia pozycję wyjściową.
- Długi opis zapisanego wyszukiwania nie wypycha przycisków poza okno.
- Pliki interfejsu są wysyłane z `no-cache`, więc po aktualizacji od razu działa nowa wersja.

## [0.3.0] – 2026-11-22
- Wybór silnika w ustawieniach, z osobną pamięcią ocen dla każdego silnika.
- Wybór bazy PGN z automatycznym indeksowaniem w tle (przerwij/wznów, pasek postępu).
- Wyniki podążają za szachownicą: lista przewija się do pozycji, którą ustawisz.

## [0.2.0] – 2026-11-22
- Nowinki (rzadkie ruchy w teorii, ≤ 0,5 piona od silnika, TN).
- Trudne linie: serie trudnych, nieoczywistych ruchów przeciwnika.
- Ukryte pułapki (silnik na małej głębokości też by się pomylił).
- Wybór bazy Lichess: gracze, Masters lub obie.

## [0.1.0] – 2026-11-22
- Pierwsza wersja: szukanie pułapek (Stockfish + Maia-2 + baza PGN + Lichess), okno desktopowe,
  zapisywane wyszukiwania, eksport drzewa do PGN.
