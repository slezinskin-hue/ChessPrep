"""Pomiar: dwufazowe MultiPV w naszych pozycjach (płytki przegląd 4 kandydatów, potem pełna
głębokość tylko dla ruchów w zasięgu progów) vs zwykłe MultiPV 4.

Pozycje: losowe nasze rozwinięte pozycje z zapisanych szukań (data/searches). Bez pamięci ocen.

    .venv\\Scripts\\python tests\\bench_two_phase.py --n 40 --depth 20
"""
from __future__ import annotations

import argparse
import glob
import json
import pathlib
import random
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import chess  # noqa: E402

from chessprep import engine as E  # noqa: E402


def positions(n: int, seed: int = 7) -> list[tuple[str, int, int]]:
    """(FEN, min_eval, max_drop) - nasze rozwinięte pozycje poza teorią."""
    out = []
    for f in sorted(glob.glob(str(ROOT / "data" / "searches" / "*.json"))):
        try:
            d = json.loads(pathlib.Path(f).read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        tree, p = d.get("tree"), d.get("params") or {}
        if not tree:
            continue
        st = [tree]
        while st:
            x = st.pop()
            if x.get("transposition"):
                continue
            ch = x.get("children") or []
            if x.get("mine") and ch and not x.get("terminal") and not any(c.get("novelty") for c in ch):
                out.append((x["fen"], int(p.get("min_eval", -50)), int(p.get("max_drop", 120))))
            st.extend(ch)
    random.Random(seed).shuffle(out)
    return out[:n]


def two_phase(eng, b: chess.Board, depth: int, k: int, min_eval: int, max_drop: int, margin: int, drop: int):
    quick = eng.analyse(b, depth=max(10, depth - drop), multipv=k, use_cache=False, exact=True)
    if not quick:
        return quick, 0
    side = b.turn
    best = quick[0].cp_for(side)
    keep = [l.move for i, l in enumerate(quick)
            if i == 0 or (l.cp_for(side) >= min_eval - margin and best - l.cp_for(side) <= max_drop + margin)]
    if len(keep) == len(quick):
        return eng.analyse(b, depth=depth, multipv=k, use_cache=False), 0
    # bez exact: druga faza korzysta z tablicy silnika po pierwszej (jak w szukaniu)
    full = eng.analyse(b, depth=depth, multipv=len(keep), use_cache=False,
                       moves=[chess.Move.from_uci(u) for u in keep])
    return full, len(quick) - len(keep)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=40)
    ap.add_argument("--depth", type=int, default=20)
    ap.add_argument("--k", type=int, default=4)
    ap.add_argument("--threads", type=int, default=6)
    ap.add_argument("--margin", type=int, default=40)
    ap.add_argument("--drop", type=int, default=6, help="płytki przegląd na gł. depth - drop")
    a = ap.parse_args()
    pos = positions(a.n)
    cache = E.EvalCache(pathlib.Path(tempfile.mkdtemp()) / "bench.sqlite")
    eng = E.Engine(E.resolve_engine_path(), threads=a.threads, hash_mb=512, cache=cache)
    eng.analyse(chess.Board(), depth=1, use_cache=False)
    t_one = t_two = 0.0
    dropped = changed = noise = lost = 0
    for fen, me, md in pos:
        b = chess.Board(fen)
        t0 = time.perf_counter()
        one = eng.analyse(b, depth=a.depth, multipv=a.k, use_cache=False, exact=True)
        t_one += time.perf_counter() - t0
        t0 = time.perf_counter()
        two, dr = two_phase(eng, b, a.depth, a.k, me, md, a.margin, a.drop)
        t_two += time.perf_counter() - t0
        dropped += dr
        side = b.turn

        def ok(ls):
            return {l.move for l in ls if ls and l.cp_for(side) >= me and ls[0].cp_for(side) - l.cp_for(side) <= md}
        ok1, ok2 = ok(one), ok(two)
        changed += ok1 != ok2
        # szum: to samo zwykłe MultiPV drugi raz (wielowątkowy Stockfish nie jest deterministyczny)
        again = eng.analyse(b, depth=a.depth, multipv=a.k, use_cache=False, exact=True)
        noise += ok(again) != ok1
        # prawdziwa strata dwufazowości: dobry ruch (w obu zwykłych), którego faza płytka nie przepuściła
        lost += len((ok1 & ok(again)) - {l.move for l in two})
    eng.close()
    print(f"{len(pos)} pozycji, gł. {a.depth}, MultiPV {a.k}, {a.threads} wątków: "
          f"zwykłe {t_one:.1f} s, dwufazowe {t_two:.1f} s ({(1 - t_two / t_one) * 100:+.1f}% czasu mniej), "
          f"pominięte linie {dropped}, inny zestaw kandydatów w {changed} pozycjach "
          f"(zwykłe vs zwykłe: {noise}), dobre ruchy odrzucone w fazie płytkiej: {lost}", flush=True)


if __name__ == "__main__":
    main()
