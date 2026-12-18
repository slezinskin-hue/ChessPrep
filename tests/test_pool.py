"""Testy: profile obciążenia (czyste funkcje sprzętu) i równoległe szukanie na kilku procesach
silnika - z fałszywym silnikiem (bez Stockfisha i bez Mai).

Uruchomienie: ``.venv\\Scripts\\python tests\\test_pool.py`` (albo pytest).
"""
from __future__ import annotations

import hashlib
import pathlib
import sys
import threading
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import chess  # noqa: E402

from chessprep import engine as E  # noqa: E402
from chessprep import hardware as H  # noqa: E402
from chessprep import search as S  # noqa: E402
from test_reach_calib import _Stats, _tmp_calib  # noqa: E402

LAPTOP = {"logical": 24, "physical": 16, "p_cores": 8, "e_cores": 8, "p_threads": 16, "e_threads": 8,
          "hybrid": True, "ram_total_mb": 16013, "ram_free_mb": 8000}
SMALL = {"logical": 4, "physical": 2, "hybrid": False, "ram_total_mb": 8000, "ram_free_mb": 3000}


# ------------------------------------------------------------------ profile

def test_presets_laptop():
    pr = H.presets(LAPTOP)
    mx, md, lo = pr["max"], pr["medium"], pr["low"]
    assert (mx["processes"], mx["threads"]) == (4, 6)            # pomiar: 4×6 najszybsze
    assert mx["processes"] * mx["threads"] <= LAPTOP["logical"]
    assert (md["processes"], md["threads"]) == (2, 6)
    assert lo["processes"] == 1 and 2 <= lo["threads"] <= 4 and lo["priority"] == "below_normal"
    tot = lambda d: d["processes"] * d["hash_mb"]  # noqa: E731
    assert tot(mx) > tot(md) > tot(lo)
    assert 0.35 * 8000 <= tot(mx) <= 0.5 * 8000                  # ~45% wolnej pamięci
    assert all(d["hash_mb"] % 64 == 0 for d in pr.values())


def test_presets_small_and_running_engine_hash():
    pr = H.presets(SMALL)
    for d in pr.values():
        assert d["processes"] * d["threads"] <= 4 and d["hash_mb"] >= H.HASH_MIN_MB
    assert pr["max"]["processes"] == 1 and pr["max"]["threads"] == 4
    # Hash działającego silnika wraca do puli pamięci
    assert H.presets(SMALL, engine_hash_mb=2000)["max"]["hash_mb"] > pr["max"]["hash_mb"]
    # bez danych o pamięci - nadal sensowne liczby
    d = H.presets({"logical": 8})["medium"]
    assert d["processes"] * d["threads"] <= 8 and d["hash_mb"] >= H.HASH_MIN_MB


def test_validate_custom_limits():
    d, notes = H.validate({"processes": 6, "threads": 8, "hash_mb": 4096, "priority": "x"}, LAPTOP)
    assert d["processes"] * d["threads"] <= 24 and d["threads"] == 4
    assert d["processes"] * d["hash_mb"] <= H.HASH_RAM_LIMIT * LAPTOP["ram_total_mb"]
    assert d["priority"] == "normal" and len(notes) == 2
    d, notes = H.validate({"processes": "abc", "threads": 2, "hash_mb": 128}, LAPTOP)
    assert d["processes"] == 1 and notes


def test_effective_profile():
    e = H.effective({"load_profile": "max"}, LAPTOP)
    assert e["total_threads"] == 24 and e["profile"] == "max"
    e = H.effective({}, LAPTOP)
    assert e["profile"] == "medium"                               # domyślnie średnie
    e = H.effective({"load_profile": "custom", "load_custom": {"processes": 3, "threads": 5,
                                                                 "hash_mb": 512}}, LAPTOP)
    assert (e["processes"], e["threads"], e["total_hash_mb"]) == (3, 5, 1536)
    assert "z 24 wątków" in H.summary(e, LAPTOP)


# ------------------------------------------------------------------ fałszywy silnik

def _cp(epd: str, u: str) -> int:
    return int(hashlib.md5((epd + u).encode()).hexdigest()[:4], 16) % 200 - 100


class FakeEngine:
    """Deterministyczne oceny (hash pozycji i ruchu), opcjonalne opóźnienie, licznik współbieżności."""
    name = "fake"

    def __init__(self, delay=0.0, shared=None):
        self.delay, self.stop, self.truncated, self._times = delay, None, 0, []
        self.calls = 0
        self.shared = shared if shared is not None else {"now": 0, "max": 0, "lock": threading.Lock()}

    def telemetry(self):
        return {"calls": self.calls, "busy_s": 0, "restarts": 0, "truncated": 0, "cache_hits": 0,
                "hash_mb": 16, "threads": 1, "processes": 1}

    def analyse(self, board, depth=18, multipv=1, moves=None, **kw):
        sh = self.shared
        with sh["lock"]:
            sh["now"] += 1
            sh["max"] = max(sh["max"], sh["now"])
        try:
            t_end = time.monotonic() + self.delay
            while time.monotonic() < t_end:
                if self.stop is not None and self.stop.is_set():
                    raise E.AnalysisStopped()
                time.sleep(0.002)
            self.calls += 1
            epd = board.epd()
            us = [m.uci() for m in moves] if moves else [m.uci() for m in board.legal_moves]
            out = []
            for u in us:
                cp = _cp(epd, u)  # z perspektywy strony na ruchu
                white = cp if board.turn == chess.WHITE else -cp
                out.append(E.Line(u, white, None, (300, 400, 300), [u], depth))
            out.sort(key=lambda l: -l.cp_for(board.turn))
            return out[:multipv]
        finally:
            with sh["lock"]:
                sh["now"] -= 1


class FakeMaia:
    name = "fake"
    label = "fake"
    error = None

    def probs(self, board, *a, **k):
        legal = sorted(m.uci() for m in board.legal_moves)
        w = {u: 1 + int(hashlib.md5((board.epd() + u).encode()).hexdigest()[:2], 16) for u in legal}
        s = sum(w.values())
        return {u: v / s for u, v in w.items()}


def _run(eng, budget=60, job=None, precision_share=0.15):
    _tmp_calib()
    p = S.SearchParams(fen=chess.STARTING_FEN, color="white", use_lichess=False, use_local_db=False,
                       budget=budget, depth=12, depth_min=0, verify_depth=12)
    p.precision_share = precision_share
    sr = S.Searcher(p, job=job, eng=eng, maia=FakeMaia(), stats=_Stats())
    sr.calib.save = lambda: None
    sr.results = lambda verify, rarity=True: {"verify": verify}
    res = sr.run()
    return sr, res


def _tree_sig(sr) -> list:
    return sorted((n.ply, n.board.epd(), n.expanded, tuple(sorted(n.children))) for n in sr.nodes.values())


def _check_tree(sr) -> None:
    for n in sr.nodes.values():
        for u, c in n.children.items():
            assert c.id in sr.nodes, "dziecko spoza drzewa"
            assert any(par is n and uu == u for par, uu in c.parents), "brak drogi do rodzica"
    assert sr._inflight == 0 and not sr._busy


def test_k1_equivalence():
    a, _ = _run(FakeEngine())
    b, _ = _run(E.EnginePool([FakeEngine()]))        # pula z jednym procesem = zwykłe szukanie
    assert a.analysed == b.analysed == 60
    assert _tree_sig(a) == _tree_sig(b)
    assert b._par == 1


def test_pool_parallel_consistent():
    shared = {"now": 0, "max": 0, "lock": threading.Lock()}
    engines = [FakeEngine(0.02, shared) for _ in range(3)]
    pool = E.EnginePool(engines, {"processes": 3, "threads": 2, "total_threads": 6, "hash_mb": 64})
    sr, _ = _run(pool, budget=60)
    assert sr._par == 3
    assert sr.analysed == 60                          # budżet co do pozycji (analizy w toku liczone)
    assert shared["max"] >= 2                         # silniki liczyły równolegle
    assert all(e.calls > 0 for e in engines)          # każdy proces dostał pracę
    _check_tree(sr)
    tl = pool.telemetry()
    assert tl["processes"] == 3 and len(tl["per_process"]) == 3
    assert sum(x["calls"] for x in tl["per_process"]) == tl["calls"]
    assert pool.gate is None                          # blokada drzewa odpięta po szukaniu
    # ten sam rodzaj wyników co przy jednym procesie (inna kolejność rozwijania - inne drzewo)
    one, _ = _run(FakeEngine(), budget=60)
    assert abs(len(sr.nodes) - len(one.nodes)) < 0.5 * len(one.nodes)


def test_pool_cancel():
    job = S.Job(S.SearchParams(fen=chess.STARTING_FEN))
    engines = [FakeEngine(0.05) for _ in range(3)]
    pool = E.EnginePool(engines)
    threading.Timer(0.4, job.cancel.set).start()
    t0 = time.time()
    sr, res = _run(pool, budget=100000, job=job)
    assert time.time() - t0 < 5
    assert res == {"verify": False}                   # przerwane - bez weryfikacji
    _check_tree(sr)
    assert all(e.stop is None for e in engines)       # stop zdjęty po szukaniu


def test_pool_routes_threads_and_gate():
    engines = [FakeEngine() for _ in range(2)]
    pool = E.EnginePool(engines)
    gate = threading.Lock()
    pool.gate = gate
    b = chess.Board()
    pool.analyse(b, depth=5)                          # wątek niezwiązany: proces 0, bez bramki
    assert engines[0].calls == 1

    seen = {}

    def w():
        pool.bind(1)
        with gate:
            pool.analyse(b, depth=5)
            seen["locked_after"] = gate.locked()
        pool.bind(None)

    t = threading.Thread(target=w)
    t.start()
    t.join()
    assert engines[1].calls == 1 and seen["locked_after"]


if __name__ == "__main__":
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("ok  ", name)
            except Exception as exc:  # noqa: BLE001
                fails += 1
                import traceback
                traceback.print_exc()
                print("FAIL", name, exc)
    sys.exit(1 if fails else 0)
