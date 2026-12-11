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
* **Dalej:**
  * Kierowanie szukania w takie linie: wyższy priorytet dzieci wąskich pozycji na drodze bez
    kosztu, żeby szukanie szło w głąb linii głównych z dokładnymi ruchami (M).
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
