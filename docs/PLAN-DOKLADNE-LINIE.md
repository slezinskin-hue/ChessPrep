# Plan: lepsze i szybsze szukanie, dokładne linie, nowinki i pułapki

*11.12.2026, gałąź `dokladne-linie`. Zrobione w tej gałęzi oznaczono ✓.*

## 1. Linie, w których przeciwnik musi grać dokładnie
* ✓ **Liczba dobrych ruchów** w każdej pozycji przeciwnika (`n_good`), liczona dokładnie, gdy
  trzeci najlepszy ruch silnika (płytki MultiPV 3) albo drugi oceniony jest już błędem.
  Wcześniej prawie nigdy nie było wiadomo, czy dobrych ruchów jest mało (5 z 104 pozycji, teraz 17).
* ✓ **Wąski moment**: 1–2 dobre ruchy (odbicia, jedyne legalne i ucieczki z szacha się nie liczą),
  trudny już przy 25% błędów (dawniej „trudny wybór” wymagał 50%).
* ✓ **Linia główna**: nasze ruchy łącznie ≤ 30 cp gorsze od najlepszych, ruchy przeciwnika
  praktycznie najlepsze. Trudne linie dostają: `main`, `narrow_moves`, `only_moves`, `streak`,
  `exact_p` (szansa, że przeciwnik zagra dobrze każdy ruch). Linie główne z ≥ 2 dokładnymi ruchami
  trafiają do „Trudnych linii” nawet wtedy, gdy model uważa te ruchy za naturalne, a w rankingu
  dostają premię. Filtry: „linie główne”, „≥ 2 dokładne ruchy”.
* ✓ **Kierowanie szukania** (`precision_boost`, domyślnie 1,5): pozycja przeciwnika z 1–2
  dobrymi ruchami na drodze poprawnej komputerowo mnoży wagę swojego poddrzewa w przydziale budżetu
  (od najbliższego `_reshare`) i dojście warunkowe dzieci (priorytet). Premie się kumulują, więc
  każdy kolejny dokładny ruch pcha szukanie dalej w głąb. Ustawienie „Premia za dokładne ruchy
  przeciwnika” (1 = wyłączone).
  Pomiar (gambit Evansa, 1600–2200, 800 pozycji, gł. 14): premia 1,0 / 1,5 / 2,0 dała te same
  5 linii głównych z ≥ 2 dokładnymi ruchami, średni półruch rozwiniętych pozycji 9,1 / 9,3 / 9,4,
  pułapek 75 / 72 / 70. Efekt na razie mały: w liniach głównych dojście warunkowe jest już bliskie 1
  (premia priorytetu ograniczona do 1), a waga w przydziale działa dopiero, gdy rodzeństwo
  przekracza przydział. Do sprawdzenia na długim szukaniu; ewentualnie mocniejsza premia
  przydziału albo osobna kolejka „pogłębiania” najlepszych linii głównych.
* ✓ **Etap pogłębiania** (`precision_share`, domyślnie 15% budżetu pozycji albo czasu): po
  zwykłym szukaniu program rozwija w głąb otwarte pozycje linii głównych, w których przeciwnik miał
  już dokładny ruch (najpierw najwięcej dokładnych ruchów, potem najmniejsza szansa przejścia bez
  błędu). Gdy takich linii nie ma, budżet wraca do zwykłego szukania. Pomiar (ten sam gambit
  Evansa, 800 pozycji): linie główne z ≥ 2 dokładnymi ruchami 5 → **12** (15%) → 14 (30%), z ≥ 3
  dokładnymi 1 → **7** → 7; pułapek 78 → 74 → 78, nowinek bez zmian (50).
  **Poprawka (11.12.2026, szukanie f313e336af):** kolejność „najwięcej dokładnych ruchów” sprawiała,
  że każdy krok w tę samą linię dokładał ruch i linia wygrywała zawsze - 284 pozycje poszły jedną
  linią do 29. półruchu (pułapki w 17. ruchu z dojściem 0,002%). Teraz klucz = dojście ×
  3^(dokładne ruchy), próg dojścia min_reach/10, najwyżej 6 półruchów poza najgłębsze miejsce
  zwykłego szukania. Dodatkowo decyzja z dobrymi ruchami granymi łącznie w ≥ 85% albo z dobrym
  ruchem, któremu Maia daje ≥ `obvious_p` (50%), nie jest dokładnym ruchem („oczywiste ruchy”).
* **Dalej:**
  * Tańsze liczenie `n_good`: MultiPV 4–5 w płytkim przeglądzie tylko w pozycjach przeciwnika,
    gdy MultiPV 3 nie rozstrzyga (S).
  * Ocena trudności znalezienia dobrego ruchu nie tylko z Mai, ale też z „ukrycia” (głębokość,
    na której silnik go widzi) – dobry ruch, który silnik widzi dopiero głęboko, jest trudny nawet
    przy naturalnym modelu (S, już mamy `find_hidden_depth`).
  * Tryb szukania „tylko linie główne” (`max_drop` ~0,15, `opp` tylko dobre ruchy): szybki
    przegląd teorii pod kątem dokładności (S).

## 2. Szybciej
* Cloud eval Lichess (`/api/cloud-eval`, darmowe oceny wielu linii dla popularnych pozycji) jako
  pierwsze źródło oceny w teorii – bez liczenia silnikiem (M; trzeba sprawdzić głębokość i MultiPV).
* Tablice końcówek (Syzygy, API Lichess) – nie liczyć silnikiem pozycji z ≤ 7 bierkami (S).
* Rozkład pracy: drugi proces silnika na pozycje przeciwnika, gdy procesor ma dużo rdzeni (M).

## 3. Nowinki ×100
* Źródła nowinek obok „rzadkich ruchów silnika”: ruchy Leeli/innych silników, które Stockfish
  ocenia blisko najlepszego (inny styl = inne pomysły); ruchy z partii korespondencyjnych (M–L).
* Ocena nowinki po tym, co przeciwnik musi znaleźć potem: `narrow_moves` / `exact_p` w 4–6
  półruchach po nowince (jest już `follow` – dodać dokładność) (S).
* „Przeciwnik poza teorią”: liczba partii po nowince w bazie Masters i u graczy osobno (S).
* Weryfikacja nowinki dwoma silnikami / większą głębokością przed pokazaniem jako TN (S).

## 4. Pułapki ×100
* Pułapka = linia, nie pozycja: łączenie pułapek z tej samej rodziny w jedną kartę z kilkoma
  błędami po drodze (już częściowo przez rodziny) (M).
* Kara łatwa do znalezienia dla mnie (bez osobnego rankingu: wystarczy „ukrycie” kary) (S).
* Sprawdzanie pułapek na prawdziwych partiach przeciwnika (jest „przeciwnik”) – w rankingu (S).

## Źródła (przegląd 11.12.2026)
* LKama, WickedLines – statystyczne szukanie praktycznych linii w explorerze Lichess.
* zorbos, Novelty Hunter – rzadkie ruchy z plików PGN.
* HollowLeaf, Repertoire Builder / Opponent Prep (Chessboard Magic).
* chessenginelab, „Calculating the Sharpness of Different Players”; matstc, „Ease for humans”;
  jk_182, testy Mai i miary złożoności (lichess.org).
* Openings.ChessBase.com (tryb Drill).
