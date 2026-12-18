"""Pomiar: ile trwa analiza tych samych pozycji na 1 procesie silnika vs K procesach (pula).

Uruchomienie (z katalogu projektu, potrzebny Stockfish)::

    .venv\\Scripts\\python tests\\bench_pool.py                    # 1×23, 2×12, 4×6
    .venv\\Scripts\\python tests\\bench_pool.py --setups 1x24 4x6 --depth 18

Bez pamięci ocen (``use_cache=False``) i z osobnym plikiem pamięci w katalogu tymczasowym.
"""
from __future__ import annotations

import argparse
import pathlib
import queue
import sys
import tempfile
import threading
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import chess  # noqa: E402

from chessprep import engine as E  # noqa: E402

FENS = [
    # francuska, sycylijska, hiszpańska, Caro-Kann, obrona słowiańska, KID, angielska, włoska
    "rnbqkb1r/ppp2ppp/4pn2/3p2B1/3PP3/2N5/PPP2PPP/R2QKBNR b KQkq - 3 4",
    "r1bqkb1r/pp2pppp/2np1n2/8/3NP3/2N5/PPP2PPP/R1BQKB1R w KQkq - 2 6",
    "r1bqkb1r/1ppp1ppp/p1n2n2/4p3/B3P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 2 5",
    "rn1qkbnr/pp2pppp/2p5/3pPb2/3P4/8/PPP2PPP/RNBQKBNR w KQkq - 1 4",
    "rnbqkb1r/pp2pppp/2p2n2/3p4/2PP4/2N5/PP2PPPP/R1BQKBNR w KQkq - 2 4",
    "rnbq1rk1/ppp1ppbp/3p1np1/8/2PPP3/2N2N2/PP3PPP/R1BQKB1R w KQ - 1 6",
    "r1bqkbnr/pppp1ppp/2n5/4p3/2P5/2N5/PP1PPPPP/R1BQKBNR w KQkq - 2 3",
    "r1bqk1nr/pppp1ppp/2n5/2b1p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 4 4",
]


def run(k: int, t: int, depth: int, multipv: int, hash_mb: int, cache) -> float:
    path = E.resolve_engine_path()
    engines = [E.Engine(path, threads=t, hash_mb=hash_mb, cache=cache) for _ in range(k)]
    for e in engines:  # start procesów i alokacja Hash poza pomiarem
        e.analyse(chess.Board(), depth=1, use_cache=False)
    q: queue.Queue = queue.Queue()
    for f in FENS:
        q.put(f)

    def worker(e):
        while True:
            try:
                f = q.get_nowait()
            except queue.Empty:
                return
            e.analyse(chess.Board(f), depth=depth, multipv=multipv, use_cache=False, exact=True)

    t0 = time.perf_counter()
    ths = [threading.Thread(target=worker, args=(e,)) for e in engines]
    for th in ths:
        th.start()
    for th in ths:
        th.join()
    dt = time.perf_counter() - t0
    for e in engines:
        e.close()
    return dt


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--setups", nargs="*", default=["1x23", "2x12", "4x6"])
    ap.add_argument("--depth", type=int, default=20)
    ap.add_argument("--multipv", type=int, default=4)
    ap.add_argument("--hash", type=int, default=512, help="MB na proces")
    a = ap.parse_args()
    cache = E.EvalCache(pathlib.Path(tempfile.mkdtemp()) / "bench.sqlite")
    base = None
    for s in a.setups:
        k, t = (int(x) for x in s.lower().split("x"))
        dt = run(k, t, a.depth, a.multipv, a.hash, cache)
        base = base or dt
        print(f"{k}×{t:<3} {len(FENS)} pozycji, MultiPV {a.multipv}, gł. {a.depth}: {dt:6.1f} s  "
              f"({base / dt:.2f}× względem {a.setups[0]})", flush=True)


if __name__ == "__main__":
    main()
