"""Porównanie modeli ludzkich ruchów (domyślnie Maia-3 79M i DSC-23M) na partiach z lokalnej bazy.

Pozycje losujemy jak w „Kalibruj model” (``calibrate_db._sample``: półruchy 16-60, poza teorią
lokalnego indeksu). Dla każdej pozycji jedna wspólna ocena silnika - kandydaci OBU modeli
(jak w szukaniu: do ``opp_coverage``, najwyżej ``opp_max_replies + 2``), 3 najlepsze ruchy
płytkiego przeglądu i ruch zagrany - więc modele porównujemy na tych samych liczbach.
Model dostaje zakres rankingu gracza na ruchu ± ``--elo-band`` (jak zakres przeciwników w szukaniu).

Miary (osobno dla przedziałów rankingu gracza na ruchu):
* przewidywany odsetek błędów (wzór z szukania / kalibracji) vs faktyczny: średnie, Brier, AUC
  (czy model odróżnia pozycje, w których ludzie się mylą),
* log-loss i prawdopodobieństwo zagranego ruchu, trafienie najbardziej prawdopodobnego ruchu.

Surowe wyniki: ``data/model_compare/<nazwa>.jsonl`` (``--report`` liczy raport z pliku bez silnika).

    .venv\\Scripts\\python tests\\compare_models.py --n 2000 --workers 4
    .venv\\Scripts\\python tests\\compare_models.py --report data\\model_compare\\run.jsonl
"""
from __future__ import annotations

import argparse
import json
import math
import os
import pathlib
import queue
import random
import sys
import threading
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import chess  # noqa: E402

from chessprep import calibrate_db as C  # noqa: E402
from chessprep import engine as E  # noqa: E402
from chessprep import explorer as X  # noqa: E402
from chessprep import human as H  # noqa: E402
from chessprep.config import DATA_DIR  # noqa: E402
from chessprep.databases import active_pgn  # noqa: E402
from chessprep.search import MISTAKE, SearchParams, win_chance  # noqa: E402

BANDS = [(0, 1800), (1800, 2000), (2000, 2200), (2200, 2400), (2400, 4000)]
CAL_BINS = [0.0, 0.05, 0.10, 0.20, 0.40, 1.01]


def make_model(name: str):
    if name == "maia2":
        return H.Maia()
    if name.startswith("dsc"):
        return H.DSC(name)
    return H.Maia3(name)


def candidates(probs: dict[str, float], sp: SearchParams) -> list[str]:
    out, cum = [], 0.0
    for u, pr in probs.items():
        if len(out) >= sp.opp_max_replies + 2 or (cum >= sp.opp_coverage and out):
            break
        out.append(u)
        cum += pr
    return out


def predicted_error(probs: dict[str, float], loss: dict[str, float]) -> float:
    """Jak w kalibracji/szukaniu: masa złych kandydatów (+ reszta, gdy poza najlepszym wszystko złe)."""
    ranked = sorted(loss.values())
    others_bad = len(ranked) >= 2 and ranked[1] >= MISTAKE
    bad = [u for u in loss if loss[u] >= MISTAKE]
    pred = sum(probs.get(u, 0.0) for u in bad)
    if others_bad:
        pred += max(0.0, 1 - sum(probs.get(u, 0.0) for u in loss))
    return min(1.0, pred)


def run(a) -> pathlib.Path:
    pgn = active_pgn()
    if not pgn or not os.path.isfile(pgn):
        sys.exit("Brak lokalnej bazy partii")
    stats = X.shared()
    if not stats.local.available:
        sys.exit("Indeks bazy nie jest gotowy")
    models = {n: make_model(n) for n in a.models}
    for n, m in models.items():
        if not m.load() or getattr(m, "fallback", None) is not None:
            sys.exit(f"Model {n} się nie ładuje: {getattr(m, 'error', '')}")
    sp = SearchParams()
    out_dir = DATA_DIR / "model_compare"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{a.name}.jsonl"
    size = os.path.getsize(pgn)
    cp = C.CalibParams(elo_min=a.elo_min, elo_max=a.elo_max)
    path = E.resolve_engine_path()
    cache = E.shared().cache
    lock = threading.Lock()
    model_lock = threading.Lock()
    todo = queue.Queue()
    for i in range(a.n):
        todo.put(i)
    done = [0]
    t0 = time.time()
    fout = open(out, "a", encoding="utf-8")

    def worker(seed: int):
        rnd = random.Random(seed)
        eng = E.Engine(path, threads=a.threads, hash_mb=256, cache=cache)
        f = open(pgn, "rb")
        try:
            while True:
                try:
                    todo.get_nowait()
                except queue.Empty:
                    return
                while True:
                    smp = C._sample(f, size, rnd, cp, stats)
                    if smp is None:
                        continue
                    b, hist, played = smp
                    break
                mover = b.turn
                e = smp_elo(b)  # ranking gracza na ruchu (z partii, z której pochodzi pozycja)
                lo, hi = max(600, e - a.elo_band), e + a.elo_band
                with model_lock:
                    probs = {n: m.probs(b, lo, hi, hist) for n, m in models.items()}
                if not all(probs.values()):
                    todo.put(0)
                    continue
                cands = []
                for pr in probs.values():
                    cands += candidates(pr, sp)
                top = eng.analyse(b, depth=max(10, a.depth - 4), multipv=3)
                cands = list(dict.fromkeys(cands + [l.move for l in top]))
                evald = list(dict.fromkeys(cands + [played]))
                lines = eng.analyse(b, depth=a.depth, multipv=len(evald),
                                    moves=[chess.Move.from_uci(u) for u in evald])
                ev = {l.move: l.cp_for(mover) for l in lines}
                if played not in ev:
                    todo.put(0)
                    continue
                best = max(ev.values())
                loss_all = {u: max(0.0, win_chance(best) - win_chance(c)) for u, c in ev.items()}
                rec = {"fen": b.fen(), "played": played, "elo": e, "actual": int(loss_all[played] >= MISTAKE),
                       "played_loss": round(loss_all[played], 4), "models": {}}
                for n, pr in probs.items():
                    # kandydaci tego modelu - jak w szukaniu (każdy model widzi swoich + top silnika)
                    mc = list(dict.fromkeys(candidates(pr, sp) + [l.move for l in top]))
                    loss = {u: loss_all[u] for u in mc if u in loss_all}
                    top1 = next(iter(pr))
                    rec["models"][n] = {"pred": round(predicted_error(pr, loss), 4),
                                        "p_played": round(pr.get(played, 0.0), 5), "top1": top1 == played,
                                        "p_bad": round(sum(v for u, v in pr.items()
                                                           if loss_all.get(u, 0) >= MISTAKE), 4)}
                with lock:
                    fout.write(json.dumps(rec) + "\n")
                    fout.flush()
                    done[0] += 1
                    if done[0] % 50 == 0:
                        el = time.time() - t0
                        print(f"{done[0]}/{a.n} pozycji, {el / done[0]:.2f} s/poz.", flush=True)
        finally:
            eng.close()
            f.close()

    ths = [threading.Thread(target=worker, args=(a.seed + i,)) for i in range(a.workers)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    fout.close()
    return out


# _sample nie zwraca rankingu - nakładka na _random_game zapamiętuje ostatnio wylosowaną partię
# (osobno w każdym wątku), a ranking gracza na ruchu czytamy z jej nagłówków.
_tls = threading.local()
_orig_random_game = C._random_game


def _random_game_spy(f, size, rnd):
    g = _orig_random_game(f, size, rnd)
    _tls.game = g
    return g


C._random_game = _random_game_spy


def smp_elo(b: chess.Board) -> int:
    g = getattr(_tls, "game", None)
    return C._elo(g.headers, "WhiteElo" if b.turn == chess.WHITE else "BlackElo")


# ------------------------------------------------------------------ raport

def auc(pairs: list[tuple[float, int]]) -> float | None:
    pos = [p for p, y in pairs if y]
    neg = [p for p, y in pairs if not y]
    if not pos or not neg:
        return None
    allp = sorted(pairs, key=lambda t: t[0])
    # ranga średnia (remisy)
    ranks, i = {}, 0
    while i < len(allp):
        j = i
        while j + 1 < len(allp) and allp[j + 1][0] == allp[i][0]:
            j += 1
        for k in range(i, j + 1):
            ranks[k] = (i + j) / 2 + 1
        i = j + 1
    s = sum(ranks[k] for k, (_, y) in enumerate(allp) if y)
    return (s - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg))


def summarize(recs: list[dict], name: str) -> dict:
    n = len(recs)
    if not n:
        return {}
    preds = [(r["models"][name]["pred"], r["actual"]) for r in recs]
    ll = [-math.log(max(1e-4, r["models"][name]["p_played"])) for r in recs]
    cal = []
    for lo, hi in zip(CAL_BINS, CAL_BINS[1:]):
        sel = [(p, y) for p, y in preds if lo <= p < hi]
        if sel:
            cal.append({"bin": f"{lo:.0%}-{min(hi, 1):.0%}", "n": len(sel),
                        "pred": sum(p for p, _ in sel) / len(sel), "actual": sum(y for _, y in sel) / len(sel)})
    return {"n": n, "actual": sum(y for _, y in preds) / n, "pred": sum(p for p, _ in preds) / n,
            "brier": sum((p - y) ** 2 for p, y in preds) / n, "auc": auc(preds),
            "logloss": sum(ll) / n, "p_played": sum(r["models"][name]["p_played"] for r in recs) / n,
            "top1": sum(r["models"][name]["top1"] for r in recs) / n, "cal": cal}


def report(path: pathlib.Path) -> str:
    recs = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    names = list(recs[0]["models"]) if recs else []
    lines = [f"# Porównanie modeli: {', '.join(names)} ({len(recs)} pozycji, {path.name})", ""]
    groups = [("wszystkie", recs)] + [(f"{lo}-{hi if hi < 4000 else '…'}", [r for r in recs if lo <= r["elo"] < hi])
                                     for lo, hi in BANDS]
    lines.append("| ranking | n | błędy w partiach | model | przewidywane | Brier | AUC | log-loss | p(zagrany) | top-1 |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|")
    for g, rs in groups:
        for nm in names:
            s = summarize(rs, nm)
            if not s:
                continue
            lines.append(f"| {g} | {s['n']} | {s['actual']:.1%} | {nm} | {s['pred']:.1%} | {s['brier']:.4f} | "
                         f"{(s['auc'] or 0):.3f} | {s['logloss']:.3f} | {s['p_played']:.1%} | {s['top1']:.1%} |")
    lines += ["", "## Kalibracja (wszystkie pozycje): przewidywany vs faktyczny odsetek błędów", ""]
    for nm in names:
        s = summarize(recs, nm)
        lines.append(f"* **{nm}**: " + "; ".join(f"{c['bin']}: {c['pred']:.1%} → {c['actual']:.1%} (n={c['n']})"
                                                for c in s.get("cal", [])))
    return "\n".join(lines)


def save_calibration(path: pathlib.Path, elo_min: int, elo_max: int) -> list[str]:
    """Zapisuje pomiar kalibracji (jak zadanie „Kalibruj model”) dla każdego modelu z pliku:
    przedziały przewidywanego błędu [suma przewidywań, suma błędów, liczba]. Bez podziału na błędy
    widoczne płytko / ukryte (porównanie ich nie liczy) - krzywe klas biorą wtedy krzywą ogólną."""
    from chessprep import calibration as calib_mod
    recs = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    recs = [r for r in recs if elo_min <= r["elo"] <= elo_max]
    out = []
    for name in (recs[0]["models"] if recs else {}):
        bins = calib_mod._empty()
        for r in recs:
            pred = r["models"][name]["pred"]
            b = bins[min(calib_mod.BINS - 1, int(pred * calib_mod.BINS))]
            b[0] += pred
            b[1] += r["actual"]
            b[2] += 1
        res = {"all": bins, "positions": len(recs), "errors": sum(r["actual"] for r in recs),
               "depth": 14, "source": f"porównanie modeli ({path.name})"}
        calib_mod.save_measured(name, elo_min, elo_max, res)
        out.append(f"{name}: {len(recs)} pozycji, {elo_min}-{elo_max}")
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="*", default=["maia3-79m", "dsc-23m"])
    ap.add_argument("--n", type=int, default=2000)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--threads", type=int, default=5)
    ap.add_argument("--depth", type=int, default=14)
    ap.add_argument("--elo-min", type=int, default=1400)
    ap.add_argument("--elo-max", type=int, default=2900)
    ap.add_argument("--elo-band", type=int, default=100)
    ap.add_argument("--seed", type=int, default=12345)
    ap.add_argument("--name", default=time.strftime("run-%Y%m%d-%H%M"))
    ap.add_argument("--report", help="tylko raport z pliku .jsonl")
    ap.add_argument("--save-calibration", action="store_true",
                    help="zapisz pomiar kalibracji modeli (zakres --elo-min..--elo-max) do data/calibration.json")
    a = ap.parse_args()
    path = pathlib.Path(a.report) if a.report else run(a)
    print(report(path))
    if a.save_calibration:
        for line in save_calibration(path, a.elo_min, a.elo_max):
            print("kalibracja zapisana:", line)


if __name__ == "__main__":
    main()
