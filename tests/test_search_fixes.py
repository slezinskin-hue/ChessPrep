"""Testy poprawek z przeglądu 18.12.2026 (bez silnika i bez Mai): pogłębianie, głębokość od
dojścia, płytkie rzadkie ruchy przeciwnika, momenty trudnych linii, rozkład budżetu, zapis
wyników, fałszywe TN, odtwarzanie zapisanych szukań.

Uruchomienie: ``.venv\\Scripts\\python tests\\test_search_fixes.py`` (albo pytest).
"""
from __future__ import annotations

import json
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import chess  # noqa: E402

from chessprep import search as S  # noqa: E402
from test_reach_calib import _Eng, _opp_info, _play, _searcher  # noqa: E402


def _main_line(margin_loss=0.3):
    """Czarne = my; 1.e4 (jedyny dobry ruch białych, zły f3 traci ``margin_loss``) e5."""
    sr, root = _searcher(color="black")
    sr.p.min_reach = 0.002
    _opp_info(root, [("e2e4", 0.6, 0.0)], [("f2f3", 0.4, margin_loss)])
    root.error = 0.4
    a = _play(sr, root, "e4", 0.6)
    a.best_cp, a.edge_cp = 0, {"e7e5": 0}
    a.expanded = True
    b = _play(sr, a, "e5")
    return sr, root, a, b


# ------------------------------------------------------------------ 1. pogłębianie

def test_deep_window_after_narrow_moment():
    sr, root, a, b = _main_line()
    assert sr._deep_candidate(b) == (-(b.reach * S.DEEP_NARROW_BONUS), 0.6)
    _opp_info(b, [("g1f3", 0.4, 0.0), ("b1c3", 0.3, 0.0), ("f1c4", 0.3, 0.0)], [])  # 3 dobre: nie wąski
    c = _play(sr, b, "Nf3", 0.4)                  # półruch 3 za dokładnym ruchem
    assert sr._deep_candidate(c) is not None
    c.expanded, c.best_cp, c.edge_cp = True, 0, {"b8c6": 0}
    d = _play(sr, c, "Nc6")                       # półruch 4
    assert sr._deep_candidate(d) is not None
    _opp_info(d, [("f1b5", 0.4, 0.0), ("f1c4", 0.3, 0.0), ("d2d4", 0.3, 0.0)], [])
    e = _play(sr, d, "Bb5", 0.4)                  # półruch 5 bez nowego dokładnego ruchu - koniec
    assert sr._deep_candidate(e) is None


def test_deep_only_our_best_move():
    sr, root, a, b = _main_line()
    c5, e6 = _play(sr, a, "c5"), _play(sr, a, "e6")
    a.edge_cp = {"e7e5": 0, "c7c5": -8, "e7e6": -25}
    assert sr._deep_candidate(c5) is not None     # 8 cp od najlepszego - mieści się
    assert sr._deep_candidate(e6) is None         # 25 cp - z naszej pozycji tylko najlepszy ruch


def test_deep_root_needs_margin():
    sr, root, a, b = _main_line(margin_loss=0.105)  # zły ruch tuż nad progiem MISTAKE
    assert sr._is_narrow(root) and not sr._deep_root_ok(root)
    assert sr._deep_candidate(b) is None
    sr, root, a, b = _main_line(margin_loss=S.DEEP_ROOT_MARGIN)
    assert sr._deep_candidate(b) is not None


def test_deep_family_cap_and_telemetry():
    old = S.DEEP_FAMILY_PLIES
    S.DEEP_FAMILY_PLIES = 2                       # wszystkie kandydaty w jednej rodzinie "e4 e5"
    try:
        sr, root = _searcher(color="black")
        sr.p.min_reach = 0.002
        _opp_info(root, [("e2e4", 0.05, 0.0)], [("f2f3", 0.95, 0.3)])   # e4: 5% dojścia
        root.error = 0.95
        a = _play(sr, root, "e4", 0.05)
        _play(sr, root, "f3", 0.95)
        sr._assign_shares(root, list(root.children.values()))
        a.best_cp, a.edge_cp, a.expanded = 0, {"e7e5": 0}, True
        b = _play(sr, a, "e5")
        b.expanded = True
        kids = [_play(sr, b, b.board.san(mv), 1 / 25) for mv in list(b.board.legal_moves)[:25]]
        assert all(sr._deep_candidate(k) is not None for k in kids)
        shares = sr._family_reach_shares()
        assert abs(shares["e4 e5"] - 0.05) < 1e-9 and abs(sum(shares.values()) - 1) < 1e-9
        sr.p.budget, sr.p.precision_share = 100, 0.15   # budżet pogłębiania = 100 pozycji

        def fake_expand(node):
            node.expanded = True
            sr.analysed += 1
            return []
        sr._safe_expand = fake_expand
        import itertools
        sr._deepen(itertools.count())
        cap = max(S.DEEP_FAMILY_MIN, int(100 * min(S.DEEP_FAMILY_SHARE, S.DEEP_FAMILY_REACH * 0.05)))
        assert sr.counts["deepened"] == cap == 20 and sr.counts["deep_family_cap"] == 5, dict(sr.counts)
        tele = sr._telemetry()
        assert tele["deepened_families"] == [{"line": "e4 e5", "n": 20}]
    finally:
        S.DEEP_FAMILY_PLIES = old


def test_deep_roots_rejected_by_verification():
    """Pogłębianie zapamiętuje dokładny ruch, pod którym rozwinęło pozycje; weryfikacja ocenia go
    ponownie i telemetria pokazuje, że moment odrzucono (jak 9.Na4 Qa5+ we francuskiej)."""
    old = S.DEEP_ROOT_CHECK_MIN
    S.DEEP_ROOT_CHECK_MIN = 1
    try:
        sr, root, a, b = _main_line()
        sr.p.budget, sr.p.precision_share = 1, 0.15

        def fake_expand(node):
            node.expanded = True
            sr.analysed += 1
            return []
        sr._safe_expand = fake_expand
        import itertools
        sr._deepen(itertools.count())
        assert sr.deep_roots == {root.id: 1} and sr.deep_root_loss[root.id] == 0.3
        info = sr._deep_roots_info()
        assert info[0]["status"] == "unchecked" and info[0]["line"] == []
        # na głębokości weryfikacji f3 traci już tylko kilka cp - to nie jest wąska decyzja
        sr.eng = _Eng({"e2e4": 0, "f2f3": -5})
        sr.eng_shallow = sr.eng
        sr.p.verify_depth = 25
        assert sr._verify_deep_roots() == 1
        info = sr._deep_roots_info()[0]
        assert info["status"] == "rejected" and info["n"] == 1 and info["loss_before"] == 0.3, info
        assert sr._telemetry()["deep_roots"][0]["status"] == "rejected"
    finally:
        S.DEEP_ROOT_CHECK_MIN = old


def test_my_two_phase_drops_hopeless_candidates():
    sr, root = _searcher()                        # my = białe
    sr.p.max_drop, sr.p.min_eval = 50, -50
    sr.eng = _Eng({"e2e4": 30, "d2d4": 0, "a2a3": -60, "h2h4": -200})
    lines = sr._two_phase_mine(root.board, 22, 4)
    quick, full = sr.eng.calls
    assert quick[:2] == (16, 4) and full[0] == 22
    # a3: strata 90 cp mieści się w max_drop + zapas 40; h4 (-200) już nie
    assert set(full[2]) == {"e2e4", "d2d4", "a2a3"} and sr.counts["my_two_phase_dropped"] == 1
    assert [l.move for l in lines] == ["e2e4", "d2d4", "a2a3"]
    sr.eng = _Eng({"e2e4": 30, "d2d4": 20})       # nic do odrzucenia: zwykłe MultiPV
    sr._two_phase_mine(root.board, 22, 4)
    assert sr.eng.calls[-1] == (22, 4, None)


# ------------------------------------------------------------------ 3. głębokość od dojścia

def test_depth_by_reach():
    sr, root = _searcher()
    sr.p.depth, sr.p.depth_min = 22, 16
    d = {}
    for r in (0.5, 0.10, 0.05, 0.01, 0.003, 0.001, 0.0001):
        root.reach = r
        d[r] = sr.node_depth(root)
    assert d[0.5] == d[0.10] == 22 and d[0.05] == d[0.01] == 20, d
    assert 16 < d[0.003] < 20 and d[0.001] == d[0.0001] == 16, d
    sr.p.depth_min = 0                            # bez depth_min: zawsze pełna głębokość
    assert sr.node_depth(root) == 22
    sr.p.depth_min = 21                           # depth - 2 nie schodzi poniżej depth_min
    root.reach = 0.05
    assert sr.node_depth(root) == 21


# ------------------------------------------------------------------ 4. rzadkie ruchy przeciwnika płytko

def test_rare_opponent_moves_shallow():
    sr, root = _searcher(color="black")          # na ruchu przeciwnik (białe)
    sr.p.depth, sr.p.depth_min, sr.p.opp_max_replies, sr.p.opp_coverage = 22, 0, 4, 0.99
    # oceny z perspektywy białych; wszystkie ruchy dobre (bez błędów - bez głębokości ukrycia)
    sr.eng = sr.eng_shallow = _Eng({"e2e4": 30, "d2d4": 25, "c2c4": 20, "a2a3": 5, "h2h3": 0})
    policy = {"e2e4": 0.6, "d2d4": 0.3, "a2a3": 0.04, "h2h3": 0.03, "c2c4": 0.03}
    sr.policy = lambda *a, **k: (policy, dict(policy), {}, None, None, 0)
    sr._expand_opponent(root)
    full = [c for c in sr.eng.calls if c[0] == 22]
    assert len(full) == 1 and set(full[0][2]) == {"e2e4", "d2d4"}, sr.eng.calls  # p ≥ 5% + najlepszy
    shallow = [c for c in sr.eng.calls if c[0] == 18 and c[2]]
    assert shallow and {"a2a3", "h2h3"} <= set(shallow[-1][2]), sr.eng.calls
    assert {"a2a3", "h2h3"} <= {d["uci"] for d in root.move_info}   # nadal ocenione (płycej)
    assert sr.counts["opp_rare_shallow"] >= 2


# ------------------------------------------------------------------ 5. momenty trudnych linii

def test_hard_line_moments_unified():
    sr, root, a, b = _main_line()                 # root: wąska decyzja (jedyny dobry ruch)
    _opp_info(b, [("g1f3", 0.2, 0.0), ("b1c3", 0.1, 0.0), ("f1c4", 0.1, 0.0)], [("d1h5", 0.6, 0.3)])
    b.error, b.moment = 0.6, {"type": "hard"}     # trudny moment (3 dobre ruchy - nie wąski)
    lines = sr.collect_hard_lines()
    assert len(lines) == 1 and lines[0]["moments"] == [root, b], lines
    assert lines[0]["narrow"] == 1 and lines[0]["only"] == 1   # nagłówek = momenty z listy
    # nie linia główna (nasz ruch za drogi): wąska decyzja nie jest momentem i nie liczy się
    a.edge_cp = {"e7e5": -80}
    lines = sr.collect_hard_lines()
    assert lines[0]["moments"] == [b] and lines[0]["narrow"] == 0 and not lines[0]["main"]


# ------------------------------------------------------------------ 6. ponowna ocena bez mieszania głębokości

def test_reverify_includes_near_moves_and_shifts_rest():
    sr, root = _searcher(color="black")          # przeciwnik = białe
    root.policy = {"e2e4": 0.45, "d2d4": 0.15, "c2c4": 0.1, "g1f3": 0.04, "a2a3": 0.01, "f2f3": 0.15,
                   "b2b3": 0.05, "h2h4": 0.05}
    root.maia_p = dict(root.policy)
    root.move_info = [  # oceny z NASZEJ perspektywy z szukania
        {"uci": "e2e4", "cp": -30, "loss": 0.0, "p": 0.45, "best": True},
        {"uci": "d2d4", "cp": -20, "loss": 0.01, "p": 0.15, "best": False},
        {"uci": "c2c4", "cp": -10, "loss": 0.02, "p": 0.1, "best": False},
        {"uci": "g1f3", "cp": 50, "loss": 0.11, "p": 0.04, "best": False},   # blisko i grany ≥ 3%
        {"uci": "a2a3", "cp": 60, "loss": 0.12, "p": 0.01, "best": False},   # rzadki - zostaje stary
        {"uci": "f2f3", "cp": 200, "loss": 0.3, "p": 0.15, "best": False},
        {"uci": "b2b3", "cp": 250, "loss": 0.35, "p": 0.05, "best": False},   # trzy najczęstsze złe:
        {"uci": "h2h4", "cp": 300, "loss": 0.4, "p": 0.05, "best": False}]    # f3, b3, h4
    # na głębokości weryfikacji wszystko o 40 cp lepiej dla białych
    sr.eng = _Eng({"e2e4": 70, "d2d4": 60, "c2c4": 50, "g1f3": -10, "a2a3": -20, "f2f3": -160,
                   "b2b3": -210, "h2h4": -260})
    sr.eng_shallow = sr.eng
    sr.p.verify_depth = 25
    sr.reverify_opponent(root)
    asked = set(sr.eng.calls[0][2])
    assert "g1f3" in asked and "a2a3" not in asked, asked
    cp = {d["uci"]: d["cp"] for d in root.move_info}
    assert cp["e2e4"] == -70 and cp["a2a3"] == 60 - 40      # stary ruch przesunięty jak najlepszy
    assert [d["uci"] for d in root.move_info if d["best"]] == ["e2e4"]


# ------------------------------------------------------------------ 7. rozkład budżetu

def test_budget_split_follows_largest_budget():
    sr, root = _searcher(color="white")          # zaczynamy my
    e4, d4 = _play(sr, root, "e4"), _play(sr, root, "d4")
    e4.value, d4.value = 1.0, 0.1                 # e4 ma większą wartość, ale mało budżetu
    root.expanded = e4.expanded = d4.expanded = True
    for san, p in (("d5", 0.6), ("Nf6", 0.4)):
        x = _play(sr, d4, san, p)
        x.expanded = True
        _play(sr, x, "c4").expanded = True
    split = sr._budget_split()
    assert split and split[0]["after"] == "d4" and {s["san"] for s in split} == {"d5", "Nf6"}, split


# ------------------------------------------------------------------ 8. bezpieczny zapis

def _jm():
    jm = S.JobManager()
    jm.dir = pathlib.Path(tempfile.mkdtemp())
    return jm


def _failing_replace(fails):
    real = pathlib.Path.replace
    state = {"n": 0}

    def repl(self, target):
        state["n"] += 1
        if fails is None or state["n"] <= fails:
            raise PermissionError("plik czytany")
        return real(self, target)
    return real, repl


def test_save_retries_and_falls_back():
    import time
    sleep = time.sleep
    time.sleep = lambda s: None
    try:
        jm = _jm()
        job = S.Job(S.SearchParams())
        jm.jobs[job.id] = job
        real, repl = _failing_replace(3)          # trzy razy zajęty, potem przechodzi
        pathlib.Path.replace = repl
        try:
            jm._save(job, {"partial": False, "x": 1})
        finally:
            pathlib.Path.replace = real
        d = json.loads((jm.dir / f"{job.id}.json").read_text(encoding="utf-8"))
        assert d["x"] == 1 and d["code_version"] and job.saved_as is None
        real, repl = _failing_replace(None)       # cały czas zajęty
        pathlib.Path.replace = repl
        try:
            try:
                jm._save(job, {"partial": True, "x": 2})
                raise AssertionError("zapis częściowy powinien zgłosić błąd")
            except PermissionError:
                pass
            job.result = {"partial": False, "x": 3}
            jm._save(job, job.result)
        finally:
            pathlib.Path.replace = real
        alt = jm.dir / f"{job.saved_as}.json"
        assert job.saved_as and alt.exists() and json.loads(alt.read_text(encoding="utf-8"))["x"] == 3
        assert jm.load(job.id)["x"] == 3          # nie stary plik pod własnym id
    finally:
        time.sleep = sleep


def test_result_set_before_save():
    jm = _jm()

    class _Searcher:
        def __init__(self, *a, **k):
            pass

        def run(self):
            return {"traps": []}

    def bad_save(job, res):
        raise OSError("dysk pełny")

    real = S.Searcher
    S.Searcher = _Searcher
    try:
        jm._save = bad_save
        job = S.Job(S.SearchParams())
        jm._run(job)
    finally:
        S.Searcher = real
    assert job.result == {"traps": [], "partial": False} and job.status == "done"
    assert "Nie udało się zapisać" in job.message and job.info()["verify_eta"] is None


# ------------------------------------------------------------------ 9-10. wersja kodu, czas weryfikacji

def test_code_version_and_verify_eta():
    from chessprep import codever
    v = codever.code_version()
    assert len(v) == 10 and v == codever.disk_version()
    sr, root = _searcher()
    sr.job = S.Job(sr.p)
    sr.eng = type("E", (), {"_times": [10.0] * 9})()
    sr.p.depth, sr.p.verify_depth = 20, 22        # 10 s · 1,8² · 3 ≈ 97 s na wynik
    sr._verify_items = 10
    sr._status("x")
    assert 900 < sr.job.info()["verify_eta"] < 1000
    sr.p.verify_minutes = 5
    sr._status("x")
    assert sr.job.info()["verify_eta"] == 300
    sr.p.deadline = 1e12                          # tryb do godziny: weryfikacja w czasie do końca
    sr._status("x")
    assert sr.job.info()["verify_eta"] is None


# ------------------------------------------------------------------ 11. Hash silnika

def test_default_hash():
    from chessprep import config
    assert config.default_hash_mb(16013) == 4096 and config.default_hash_mb(65536) == 4096
    assert config.default_hash_mb(8000) == 2048 and config.default_hash_mb(None if False else 0) in (
        config.HASH_FALLBACK_MB, config.default_hash_mb())


# ------------------------------------------------------------------ 12. fałszywe TN

class _Policy:
    def __init__(self, trunc):
        self.truncated_below = trunc

    def counts(self, board, *a):
        self.truncated_below = self._t
        return {"e2e4": 100}, 0, 100, {"e2e4": (0, 100)}


def test_truncated_list_is_not_tn():
    for trunc, tn in ((None, True), (7, False)):
        sr, root = _searcher()                   # my = białe, na ruchu
        sr.p.depth, sr.p.novelty_two_phase = 20, False
        sr.eng = _Eng({"e2e4": 30, "d2d4": 20})
        pol = _Policy(trunc)
        pol._t = trunc
        sr.policy = pol
        sr._expand_mine(root)
        nv = root.children["d2d4"].novelty
        assert nv is not None and nv["tn"] is tn and nv.get("games_lt") == trunc, nv


def test_explorer_complete_flag_read():
    """HumanPolicy.counts czyta ``complete``/``min_games`` z wyniku explorera (domyślnie pełna lista)."""
    class _Lich:
        enabled, error = True, None

    class _Stats:
        class local:
            available = False
        lichess = _Lich()

        def __init__(self, r):
            self.r = r

        def lichess_query(self, *a):
            return self.r

    p = S.SearchParams(use_local_db=False)
    r = {"available": True, "total": 500, "moves": [{"uci": "e2e4", "games": 480}, {"uci": "d2d4", "games": 20}]}
    hp = S.HumanPolicy(p, None, _Stats(r))
    hp.counts(chess.Board())
    assert hp.truncated_below is None
    hp = S.HumanPolicy(p, None, _Stats(dict(r, complete=False, min_games=20)))
    hp.counts(chess.Board())
    assert hp.truncated_below == 20


# ------------------------------------------------------------------ odtwarzanie zapisanych szukań

def test_replay_saved_search_no_flooding():
    """Szybki test regresji na jednym zapisanym szukaniu (pomijany, gdy brak danych)."""
    import replay_budget as R
    files = sorted((p for p in R.SEARCH_DIR.glob("*.json") if 50_000 < p.stat().st_size < 3_000_000),
                   key=lambda p: p.stat().st_size) if R.SEARCH_DIR.exists() else []
    data = None
    for f in files:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if d.get("tree") and (d.get("analysed") or 0) >= 200:
            data = d
            break
    if data is None:
        print("     (pominięty: brak zapisanych szukań)")
        return
    rep = R.replay(data, S, R.Evals())
    assert rep["analysed"] == data["analysed"]
    assert not R.flooding(rep, rep["reach"]), R.flooding(rep, rep["reach"])
    real = R.real_families(data)
    top = real.most_common(1)[0][0]
    tot_r, tot_p = sum(real.values()), sum(rep["families"].values())
    # odtworzenie trzyma rozkład budżetu prawdziwego szukania (największa rodzina ± 15 pkt %)
    assert abs(real[top] / tot_r - rep["families"][top] / tot_p) < 0.15, (top, real[top], rep["families"][top])
    assert abs(sum(rep["reach"].values()) - 1) < 1e-6


if __name__ == "__main__":
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("ok  ", name)
            except Exception as exc:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                fails += 1
                print("FAIL", name, type(exc).__name__, exc)
    sys.exit(1 if fails else 0)
