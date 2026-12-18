# DSC-23M vs Maia-3 79M – pomiar na TeraBazie (18.12.2026)

Skrypt: `tests/compare_models.py` (surowe wyniki: `data/model_compare/main.jsonl`).

## Jak mierzono

* 2000 losowych pozycji z partii TeraBazy (turnieje OTB, ranking FIDE), półruchy 16–60, poza teorią
  lokalnego indeksu (< 30 partii) – tak samo jak w zadaniu „Kalibruj model”.
* Model dostaje ranking gracza na ruchu ± 100. DSC: ranking FIDE, tempo klasyczne.
* Jedna wspólna ocena silnika (gł. 14) dla kandydatów obu modeli, 3 najlepszych ruchów silnika
  i ruchu zagranego; przewidywany odsetek błędów liczony wzorem z szukania.
* Przedziały ufności 95% z bootstrapu (500 losowań, różnice parami na tych samych pozycjach).

## Wyniki

| ranking | n | błędy w partiach | model | przewidywane | Brier | AUC | log-loss | p(zagrany) | top-1 |
|---|---|---|---|---|---|---|---|---|---|
| wszystkie | 2000 | 6.6% | Maia-3 79M | 11.5% | 0.0574 | 0.890 | 1.436 | 41.8% | 52.9% |
| wszystkie | 2000 | 6.6% | DSC-23M | 9.5% | 0.0490 | 0.891 | 1.302 | 43.6% | 56.2% |
| < 1800 | 324 | 9.9% | Maia-3 79M | 13.7% | 0.0667 | 0.899 | 1.498 | 41.3% | 54.0% |
| < 1800 | 324 | 9.9% | DSC-23M | 11.1% | 0.0545 | 0.896 | 1.350 | 44.2% | 58.6% |
| 1800–2000 | 298 | 8.4% | Maia-3 79M | 13.3% | 0.0578 | 0.933 | 1.589 | 38.2% | 48.3% |
| 1800–2000 | 298 | 8.4% | DSC-23M | 10.0% | 0.0488 | 0.906 | 1.375 | 42.8% | 55.4% |
| 2000–2200 | 475 | 6.3% | Maia-3 79M | 11.2% | 0.0643 | 0.866 | 1.432 | 42.0% | 53.7% |
| 2000–2200 | 475 | 6.3% | DSC-23M | 9.3% | 0.0581 | 0.851 | 1.282 | 44.3% | 56.4% |
| 2200–2400 | 506 | 5.7% | Maia-3 79M | 10.5% | 0.0571 | 0.854 | 1.505 | 40.4% | 50.8% |
| 2200–2400 | 506 | 5.7% | DSC-23M | 9.1% | 0.0514 | 0.875 | 1.382 | 40.5% | 52.4% |
| 2400+ | 397 | 3.8% | Maia-3 79M | 10.0% | 0.0419 | 0.909 | 1.187 | 46.2% | 57.4% |
| 2400+ | 397 | 3.8% | DSC-23M | 8.4% | 0.0310 | 0.965 | 1.129 | 46.7% | 59.4% |

Różnica DSC − Maia-3 (95% CI):

| ranking | log-loss (− = DSC lepszy) | Brier | AUC (+ = DSC lepszy) | top-1 |
|---|---|---|---|---|
| wszystkie | −0.134 [−0.162, −0.105] | −0.008 [−0.012, −0.005] | +0.001 [−0.027, +0.027] | +3.3 pkt [+1.7, +4.7] |
| < 1800 | −0.148 [−0.222, −0.075] | −0.012 [−0.021, −0.005] | −0.002 [−0.067, +0.077] | +4.6 pkt [0.0, +9.0] |
| 1800–2000 | −0.213 [−0.302, −0.140] | −0.009 [−0.019, +0.001] | −0.027 [−0.087, +0.019] | +7.0 pkt [+3.4, +11.4] |
| 2000–2200 | −0.150 [−0.203, −0.097] | −0.006 [−0.012, +0.001] | −0.015 [−0.063, +0.019] | +2.7 pkt [−0.4, +5.7] |
| 2200–2400 | −0.123 [−0.181, −0.061] | −0.006 [−0.012, +0.001] | +0.021 [−0.041, +0.076] | +1.6 pkt [−2.2, +5.3] |
| 2400+ | −0.058 [−0.120, −0.002] | −0.011 [−0.019, −0.004] | +0.056 [+0.004, +0.131] | +2.0 pkt [−1.3, +5.5] |

Kalibracja (przewidywany → faktyczny odsetek błędów):

* Maia-3 79M: 0–5%: 0.3% → 0.9%; 5–10%: 7.4% → 3.5%; 10–20%: 14.6% → 6.8%; 20–40%: 28.4% → 12.2%; 40–100%: 65.3% → 37.8%
* DSC-23M: 0–5%: 0.2% → 1.0%; 5–10%: 7.1% → 3.2%; 10–20%: 14.0% → 6.7%; 20–40%: 28.4% → 19.0%; 40–100%: 62.8% → 41.1%

## Wnioski

1. **Rozkład ruchów: DSC wyraźnie lepszy w każdym przedziale rankingu** (log-loss, CI bez zera;
   top-1 +3 pkt ogólnie, +7 pkt przy 1800–2000). Od rozkładu zależą dojścia do pozycji i podział
   budżetu, więc to najważniejsza miara dla szukania.
2. **Rozpoznawanie pozycji, w których ludzie się mylą (AUC): bez istotnej różnicy** poza 2400+
   (DSC lepszy, ale tylko 15 błędów w próbie).
3. **Oba modele przeszacowują błędy** (~1,5–2×); DSC mniej. Poziom i tak poprawia kalibracja.
4. **Zastrzeżenia:** TeraBaza to partie OTB, czyli dane podobne do treningowych DSC (części partii
   mogą być w jego zbiorze uczącym). Na partiach online (gracze Lichess) DSC nie był sprawdzany –
   tam zostaje Maia-3 (uczona na Lichess).

## Co zmieniono w programie

* `human_model = "auto"` wybiera model wg populacji szukania (`human.context_for`): **DSC-23M** dla
  partii klasycznych z rankingiem FIDE (baza lokalna, Lichess Masters), **Maia-3 79M** dla
  statystyk graczy Lichess. Kalibracja na bazie („Kalibruj model”) używa modelu partii klasycznych.
* DSC dostaje rodzaj rankingu i tempo z ustawień szukania (Lichess: rankingi Lichess, wybrane tempa).
* Pomiar kalibracji z tego porównania zapisany dla obu modeli (zakres 1400–2900;
  `compare_models.py --save-calibration`).
* Ręczny wybór modelu w ustawieniach nadal wygrywa z „auto”.

Powtórzenie: `.venv\Scripts\python tests\compare_models.py --n 2000 --workers 4`
(~25 min na 4 procesach silnika), raport z pliku: `--report data\model_compare\main.jsonl`.
