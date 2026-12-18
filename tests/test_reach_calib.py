"""Testy regresji: dojście przy transpozycjach i kalibracja (bez silnika i bez Mai).

Uruchomienie: ``.venv\\Scripts\\python tests\\test_reach_calib.py`` (albo pytest).
Plik kalibracji jest podmieniany na tymczasowy - prawdziwe dane nie są ruszane.
"""
from __future__ import annotations

import json
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import chess  # noqa: E402
import chess.pgn  # noqa: E402

from chessprep import calibration as C  # noqa: E402
from chessprep import search as S  # noqa: E402


def _tmp_calib() -> None:
    C.FILE = pathlib.Path(tempfile.mkdtemp()) / "calibration.json"


class _Dummy:
    name = "fake"

    def __getattr__(self, k):
        raise AttributeError(k)


class _Stats:
    class local:
        available = False

    class lichess:
        enabled = False
        error = None


def _searcher(fen=chess.STARTING_FEN, color="white"):
    _tmp_calib()
    p = S.SearchParams(fen=fen, color=color, use_lichess=False, use_local_db=False)
    sr = S.Searcher(p, eng=_Dummy(), maia=_Dummy(), stats=_Stats())
    root = S.Node(chess.Board(fen))
    sr.root = root
    sr.nodes[root.id] = root
    sr.tt[(root.board.epd(), 0)] = root
    return sr, root


def _play(sr, node, san, p=1.0):
    mv = node.board.parse_san(san)
    sr._add_child(node, mv, p, 1.0, 1.0, 0)
    return node.children[mv.uci()]


def test_reach_our_orders_not_summed():
    sr, root = _searcher()
    a = _play(sr, root, "Nf3"); c = _play(sr, a, "Nf6", 0.5); e1 = _play(sr, c, "Nc3")
    b = _play(sr, root, "Nc3"); d = _play(sr, b, "Nf6", 0.5); e2 = _play(sr, d, "Nf3")
    assert e1 is e2
    e1.expanded, e1.error = True, 0.2
    assert abs(e1.reach - 0.5) < 1e-9          # priorytet w trakcie szukania: maksimum
    sr._mark_alive(); sr.compute_reach(reparent=True)
    assert abs(e1.reach - 0.5) < 1e-9          # 0.5.0 liczyło tu 1.0
    path = e1.path()
    assert path[0] is root and path[-1] is e1


def test_reach_opponent_orders_summed_and_cut():
    sr, root = _searcher()
    a = _play(sr, root, "e4")
    b = _play(sr, a, "Nf6", 0.3); c = _play(sr, b, "Nc3"); e1 = _play(sr, c, "Nc6", 0.5)
    d = _play(sr, a, "Nc6", 0.2); f = _play(sr, d, "Nc3"); e2 = _play(sr, f, "Nf6", 0.5)
    assert e1 is e2
    e1.novelty = {"x": 1}
    sr._mark_alive(); sr.compute_reach()
    assert abs(e1.reach - 0.25) < 1e-9         # 0.3·0.5 + 0.2·0.5
    sr._cut(c); sr._mark_alive(); sr.compute_reach()
    assert abs(e1.reach - 0.1) < 1e-9          # została tylko druga droga


def test_queue_refresh_uses_exact_reach():
    sr, root = _searcher()
    a = _play(sr, root, "e4")
    b = _play(sr, a, "Nf6", 0.3); c = _play(sr, b, "Nc3"); e1 = _play(sr, c, "Nc6", 0.5)
    d = _play(sr, a, "Nc6", 0.2); f = _play(sr, d, "Nc3"); _play(sr, f, "Nf6", 0.5)
    for n in (root, a, b, c, d, f):
        n.expanded = True
    assert abs(e1.reach - 0.15) < 1e-9         # maksimum po drogach
    sr.p.max_plies = 20
    bumped = sr._refresh_queue()
    assert e1 in bumped and abs(e1.reach - 0.25) < 1e-9


def test_skip_only_lichess():
    x = S.Node(chess.Board())
    y = S.Node(chess.Board(), x, chess.Move.from_uci("e2e4"))
    x.local_games, x.lichess_games = 0, 0
    assert S.Searcher._skip_sources(y) == (False, True)
    assert y.lichess_skipped


def test_fit_ignores_low_bin_for_scale():
    base = C.PRIOR
    bins = C._empty()
    bins[0] = [0.02 * 200, 0.045 * 200, 200]   # tylko teoria (0-10%)
    curve = C.fit(bins, base)
    assert abs(C._interp(curve, 0.6) - C._interp(base, 0.6)) < 0.01
    bins[3] = [0.35 * 40, 0.05 * 40, 40]        # dane z 30-40%: skala ~0,25
    curve = C.fit(bins, base)
    assert C._interp(curve, 0.8) < 0.5 * C._interp(base, 0.8)
    ys = [y for _, y in curve]
    assert ys == sorted(ys)


def test_prior_interpolation():
    assert C.prior_for("maia3-5m", "local+masters", 1700) is C.PRIOR
    strong = C.prior_for("maia3-5m", "local+masters", 2200)
    assert abs(C._interp(strong, 0.4) - 0.13) < 1e-6
    half = C.prior_for("maia2", "players", 2200)
    assert abs(C._interp(half, 0.4) - (0.33 + 0.13) / 2) < 1e-6


def test_migration_dedupe_and_measured():
    _tmp_calib()
    C.FILE.write_text(json.dumps({"maia3-5m|2000-3200": [[0.4 * 5, 0.1 * 5, 5]] + [[0, 0, 0]] * 9,
                                  "maia2|1600-2000": [[0, 0, 0]] * 10}))
    cal = C.Calibration("maia3-5m", 2000, 3300, "local+masters")
    assert cal.kind == "search" and sum(b[2] for b in cal.bins) == 5
    data = json.loads(C.FILE.read_text())
    assert "maia3-5m|local+masters|2000-3200" in data and "maia2|local+players|1600-2000" in data
    # ta sama pozycja liczy się raz - także w kolejnym wyszukiwaniu
    cal.add(0.4, 0.1, "x")
    cal.add(0.4, 0.1, "x")
    assert sum(b[2] for b in cal.new) == 1
    cal.save()
    cal2 = C.Calibration("maia3-5m", 2000, 3300, "local+masters")
    cal2.add(0.4, 0.1, "x")
    assert sum(b[2] for b in cal2.new) == 0
    # bez pomiaru: błąd widoczny od razu dostaje mniejszą wartość niż ukryty
    assert cal2.apply(0.5, "shallow") < cal2.apply(0.5, "deep")
    # pomiar 2000-2600 obejmuje szukanie 2000-3300 (pokrycie zakresów), ale nie gracze Lichess
    bins = {k: C._empty() for k in ("all", "shallow", "deep")}
    for k, act in (("shallow", 0.03), ("deep", 0.10)):
        for kk in ("all", k):
            bins[kk][3] = [bins[kk][3][0] + 0.35 * 150, bins[kk][3][1] + act * 150, bins[kk][3][2] + 150]
    C.save_measured("maia3-5m", 2000, 2600, {**bins, "positions": 300, "errors": 20, "source": "t", "depth": 14})
    cal3 = C.Calibration("maia3-5m", 2000, 3300, "local+masters")
    assert cal3.kind == "measured" and cal3.apply(0.35, "shallow") < cal3.apply(0.35, "deep")
    assert C.Calibration("maia3-5m", 2000, 3300, "players").kind != "measured"


def _synthetic(spread, budget=800, dead_first=None, stats=None):
    """Sztuczne drzewo bez silnika: przeciwnik ma 3 ruchy (86/10/4%), my 3 kandydatów."""
    sr, root = _searcher(color="black")  # na ruchu przeciwnik (białe)
    sr.p.spread, sr.p.budget, sr.p.max_plies = spread, budget, 14
    sr.nodes.clear()  # run() tworzy własny korzeń; stary nie może wejść do kolejki
    sr.tt.clear()
    ps = [0.86, 0.10, 0.04]

    def dead(node):  # gałąź wyczerpana: po kilku półruchach wymuszona linia kończy się (np. mat)
        if dead_first is None or node.ply < 5:
            return False
        x = node
        while x.parent is not None and x.parent.parent is not None:
            x = x.parent
        return x.move.uci() == dead_first

    def opp(node):
        sr.analysed += 1
        if dead(node):
            node.terminal = "koniec"
            return []
        out = []
        for mv, pr in zip(list(node.board.legal_moves)[:3], ps):
            c = sr._add_child(node, mv, pr, pr / ps[0], 1.0, 0)
            if c is not None:
                out.append(c)
        return out

    def mine(node):
        sr.analysed += 1
        if dead(node):
            node.terminal = "koniec"
            return []
        return [c for mv in list(node.board.legal_moves)[:3]
                if (c := sr._add_child(node, mv, 1.0, 1.0, 1.0, 0)) is not None]

    sr._expand_opponent, sr._expand_mine = opp, mine
    sr.results = lambda verify, rarity=True: {}
    sr.run()
    root = sr.root  # run() tworzy własny korzeń
    # budżet rozliczany jest po rodzicu budżetowym (bpar), jak w Searcher
    firsts = {c.move.uci(): c.used for c in root.children.values() if c.bpar is root}
    tot = sum(firsts.values())
    kids = sorted(root.children.values(), key=lambda c: -c.prob)
    if stats is not None:
        stats["kids"], stats["firsts"], stats["sr"] = kids, firsts, sr
    return [firsts.get(c.move.uci(), 0) / tot for c in kids], [c.share for c in kids]


def test_budget_spread_over_first_moves():
    got, target = _synthetic(0.7)
    assert abs(sum(target) - 1) < 1e-9 and target[0] > target[1] > target[2]
    # każdy ruch dostaje mniej więcej swój przydział (nie tylko ten najczęstszy)
    for g, t in zip(got, target):
        assert abs(g - t) < 0.08, (got, target)
    assert got[1] > 0.1 and got[2] > 0.05, got


def test_budget_spread_off_keeps_old_behaviour():
    got, _ = _synthetic(0.0)
    assert got[0] > 0.9, got


def test_budget_spread_deeper_levels():
    """Przydział obowiązuje na każdym poziomie, nie tylko przy pierwszym ruchu."""
    sr, root = _searcher(color="black")
    sr.p.spread = 0.7
    a = _play(sr, root, "e4", 0.86)
    b = _play(sr, root, "d4", 0.10)
    sr._assign_shares(root, [a, b])
    assert a.share > b.share and abs(a.share + b.share - 1) < 1e-9
    a1, a2 = _play(sr, a, "c5"), _play(sr, a, "e5")
    sr._assign_shares(a, [a1, a2])
    assert abs(a1.share - a.share / 2) < 1e-9 and abs(a2.share - a.share / 2) < 1e-9


def test_budget_returns_from_exhausted_branch():
    """Wyczerpana gałąź (wymuszona linia kończy się po kilku ruchach) oddaje przydział rodzeństwu."""
    st = {}
    probe, _ = _synthetic(0.7, 800)
    first_move = None
    sr0, root0 = _searcher(color="black")
    first_move = list(root0.board.legal_moves)[0].uci()  # ruch o p=0,86 (pierwszy z listy)
    got, _ = _synthetic(0.7, 800, dead_first=first_move, stats=st)
    used_first = st["firsts"].get(first_move, 0)
    assert used_first < 200, used_first           # gałąź skończyła się szybko (przydział ok. 600)
    others = sum(v for k, v in st["firsts"].items() if k != first_move)
    assert others + used_first >= 780, (others, used_first)  # budżet nie przepadł
    # reszta rozdzielona między dwa pozostałe ruchy wagami p^0,7 (0,10 : 0,04 → 0,66 : 0,34)
    b, c = (st["firsts"].get(k.move.uci(), 0) for k in st["kids"][1:])
    assert 0.55 < b / (b + c) < 0.78, (b, c)


def test_budget_parent_survives_reparent():
    sr, root = _searcher(color="black")
    a = _play(sr, root, "e4", 0.5)
    b = _play(sr, root, "d4", 0.5)
    sr._assign_shares(root, [a, b])
    c = _play(sr, a, "e5")
    assert c.bpar is a
    c.parent = b  # przepięcie linii (compute_reach(reparent=True))
    assert c.bpar is a
    sr.analysed = 120
    a.used, root.used = 50, 60
    assert abs(sr._overuse(c) - 50 / (a.share * 120)) < 1e-9  # liczy się po a, nie po b


def test_budget_no_penalty_for_tiny_allocations():
    sr, root = _searcher(color="black")
    sr.p.spread, sr.analysed = 0.7, 200
    a = _play(sr, root, "e4", 0.9)
    b = _play(sr, root, "d4", 0.001)
    sr._assign_shares(root, [a, b])
    root.used, b.used = 200, 1
    c = _play(sr, b, "d5")
    assert b.share * 200 < S.MIN_ALLOW
    assert sr._overuse(c) <= 1.0 + 1e-9  # przydział < MIN_ALLOW pozycji: kilka pozycji wolno
    b.used = S.MIN_ALLOW + 1
    assert sr._overuse(c) > S.OVERUSE    # ale nie więcej - drobna gałąź nie zjada budżetu


def test_fair_from_scales_with_budget():
    sr, _ = _searcher()
    sr.p.budget = 120
    assert sr._fair_from() == 24
    sr.p.budget = 0
    assert sr._fair_from() == S.FAIR_FROM
    sr.p.budget = 5000
    assert sr._fair_from() == S.FAIR_FROM


def test_my_move_weight_falls_with_loss():
    import math
    sr, root = _searcher()  # na ruchu my
    a, b = _play(sr, root, "e4"), _play(sr, root, "d4")
    a.w, b.w = 1.0, math.exp(-60 / S.MY_LOSS_SCALE)
    sr._assign_shares(root, [a, b])
    assert a.share > 0.7 and abs(a.share + b.share - 1) < 1e-9


class _FakeEng:
    def __init__(self):
        self.max_time = "nie wołano"

    def analyse(self, board, depth=18, multipv=1, moves=None, max_time=None, **kw):
        self.max_time = max_time
        return [S.engine_mod.Line("e2e4", 10, None, (400, 200, 400), ["e2e4"], depth)]


def test_verify_time_limit():
    import time
    sr, root = _searcher()
    sr.eng = _FakeEng()
    sr.p.deadline = time.time() - 1000  # po deadline + 5 min
    try:
        sr._vanalyse(root.board, 20)
        raise AssertionError("brak VerifyTimeout")
    except S.VerifyTimeout:
        pass
    assert sr.eng.max_time == "nie wołano"  # silnik nie został nawet uruchomiony
    sr.p.deadline = time.time() + 100
    sr._vanalyse(root.board, 20)
    assert 350 < sr.eng.max_time < 401  # limit = czas do deadline + 300 s


def test_reverify_not_marked_when_interrupted():
    import time
    sr, root = _searcher(color="black")
    n = _play(sr, root, "e4")
    n.move_info = [{"uci": "e7e5", "cp": 0, "loss": 0.0, "p": 0.5, "best": True},
                   {"uci": "c7c5", "cp": 0, "loss": 0.0, "p": 0.5, "best": False}]
    sr.p.deadline = time.time() - 1000
    try:
        sr.reverify_opponent(n)
        raise AssertionError("brak VerifyTimeout")
    except S.VerifyTimeout:
        pass
    assert not n.reverified


def test_reserve_grows_with_verify_depth():
    import time
    sr, _ = _searcher()
    sr.p.depth = 20
    total = 10000
    now = time.time()
    sr.t0, sr.p.deadline = now - (total - 1500), now + 1500   # zostało 1500 s z 10000
    sr.p.verify_depth = 20   # rezerwa 1200 s: jeszcze szukamy
    assert not sr._stop_expanding()
    sr.p.verify_depth = 27   # rezerwa 1200 · 1,3^4 ≈ 3400 s: czas na weryfikację, szukanie kończy się
    assert sr._stop_expanding()
    sr.p.verify_depth = 40   # rezerwa ograniczona do 40% całości
    sr.t0, sr.p.deadline = now - 5000, now + 5000            # zostało 50% - jeszcze szukamy
    assert not sr._stop_expanding()


# ------------------------------------------------------------------ 0.7: zabezpieczenia szukania

def test_repetition_ends_branch():
    sr, root = _searcher()
    x = root
    for san in ["Nf3", "Nf6", "Ng1", "Ng8"]:
        x = _play(sr, x, san)
    assert sr._is_repetition(x)          # pozycja startowa po 4 półruchach (te same figury)
    assert not sr._is_repetition(x.parent)
    assert sr.expand(x) == [] and x.terminal == "powtórzenie" and x.my_cp == 0


def test_family_share_in_queue_key():
    sr, root = _searcher(color="black")
    sr.p.spread, sr.p.family_share, sr.analysed = 0.7, 0.5, 400
    a = _play(sr, root, "e4", 0.9)
    sr._assign_shares(root, [a])
    root.used = a.used = 400
    b = _play(sr, a, "c5")
    sr._assign_shares(a, [b])
    sr.fam_count[b.family] = 300                 # rodzina zużyła 75% przy limicie 50%
    assert sr._qkey(b)[0] == 1                   # ustępuje pozycjom spoza rodziny
    sr.fam_count[b.family] = 100
    assert sr._qkey(b)[0] == 0


def test_bpar_moves_to_likelier_path():
    sr, root = _searcher(color="black")         # na ruchu przeciwnik
    rare = _play(sr, root, "Nf3", 0.01)
    main = _play(sr, root, "e4", 0.9)
    sr._assign_shares(root, [rare, main])
    x = _play(sr, rare, "e5")                    # 1.Nf3 e5
    y = _play(sr, x, "e4", 0.5)                  # 1.Nf3 e5 2.e4
    assert y.bpar is x
    m1 = _play(sr, main, "e5")                   # 1.e4 e5
    ex = sr._add_child(m1, m1.board.parse_san("Nf3"), 0.5, 1.0, 1.0, 0)   # transpozycja: 1.e4 e5 2.Nf3
    assert ex is y and y.bpar is m1 and y.share < 0 and sr.counts["bpar_moved"] == 1


class _Eng:
    """Fałszywy silnik: oceny z tablicy (UCI -> cp z perspektywy strony na ruchu), głębokość
    zmienia ocenę o `shift` cp."""

    def __init__(self, cps, shallow_shift=0):
        self.cps, self.shift, self.calls = cps, shallow_shift, []

    def analyse(self, board, depth=18, multipv=1, moves=None, **kw):
        self.calls.append((depth, multipv, tuple(m.uci() for m in moves) if moves else None))
        legal = [m.uci() for m in board.legal_moves]
        us = [m.uci() for m in moves] if moves else [u for u in legal if u in self.cps]
        out = []
        for u in us:
            cp = self.cps[u] + (self.shift if depth < 18 else 0)
            white = cp if board.turn == chess.WHITE else -cp
            out.append(S.engine_mod.Line(u, white, None, (400, 200, 400), [u], depth))
        out.sort(key=lambda l: -l.cp_for(board.turn))
        return out[:multipv]


def test_shallow_extras_shifted_to_full_depth():
    sr, root = _searcher(color="black")          # przeciwnik = białe
    sr.eng = _Eng({"e2e4": 30, "d2d4": 20, "a2a3": -100}, shallow_shift=50)
    evals = {"e2e4": -30, "d2d4": -20}            # z perspektywy NASZEJ (czarne) na pełnej głębokości
    sr._shallow_extras(root.board, 22, "e2e4", ["a2a3"], evals, {})
    # płytko: e4 80, a3 -50 (białe) -> różnica 130 cp; po przesunięciu a3 = -30 + 130 = 100 dla nas
    assert evals["a2a3"] == 100, evals
    assert sr.eng.calls[-1][0] == 18 and set(sr.eng.calls[-1][2]) == {"a2a3", "e2e4"}


def test_two_phase_keeps_promising_only():
    sr, root = _searcher()
    sr.p.my_candidates, sr.p.max_drop, sr.p.novelty_max_loss, sr.p.min_eval = 2, 50, 50, -50
    cps = {"e2e4": 30, "d2d4": 25, "c2c4": 10, "g1f3": 0, "a2a3": -150, "h2h4": -200}
    sr.eng = _Eng(cps)
    lines = sr._two_phase(root.board, 22, 8)
    full = sr.eng.calls[-1]
    assert full[0] == 22 and set(full[2]) == {"e2e4", "d2d4", "c2c4", "g1f3"}, full
    assert [l.move for l in lines][:2] == ["e2e4", "d2d4"]


def test_fit_plan_to_time_left():
    import time
    sr, _ = _searcher()
    sr.eng = type("E", (), {"_times": [10.0] * 9})()
    sr.p.depth, sr.p.verify_depth = 20, 22                    # 10 s · 1,8² · 3 ≈ 97 s na wynik
    sr.p.deadline = time.time() + 1000 - 300                 # zostało 1000 s (z 5 min zapasu)
    nt, nh, nn, est = sr._fit_plan(20, 10, 10)
    assert 90 < est < 100 and nt + nh + nn <= 12 and nt > nh > 0 and nn > 0, (nt, nh, nn, est)
    sr.p.deadline = 0
    assert sr._fit_plan(20, 10, 10)[:3] == (20, 10, 10)       # bez limitu czasu: bez zmian


def test_engine_failure_keeps_results():
    """Silnik padł w trakcie szukania: szukanie kończy się z wynikami (bez weryfikacji)."""
    sr, _ = _searcher(color="black")
    sr.p.budget, sr.p.spread = 50, 0.7
    sr.nodes.clear()
    sr.tt.clear()
    n = {"k": 0}

    def opp(node):
        n["k"] += 1
        if n["k"] > 5:
            raise S.engine_mod.EngineFailure("test")
        sr.analysed += 1
        return [c for mv in list(node.board.legal_moves)[:2]
                if (c := sr._add_child(node, mv, 0.5, 1.0, 1.0, 0)) is not None]

    def mine(node):
        sr.analysed += 1
        return [c for mv in list(node.board.legal_moves)[:2]
                if (c := sr._add_child(node, mv, 1.0, 1.0, 1.0, 0)) is not None]

    sr._expand_opponent, sr._expand_mine = opp, mine
    got = {}
    sr.results = lambda verify, rarity=True: got.setdefault("verify", verify) or {}
    sr.run()
    assert sr.engine_error == "test" and got["verify"] is False


def test_pop_reach_asymmetry():
    sr, root = _searcher()                       # my = białe, na ruchu my
    root.move_games = {"e2e4": 80, "f2f4": 20}
    a = _play(sr, root, "f4")                    # nasz rzadki ruch (20% ludzi)
    b = _play(sr, a, "d5", 0.5)
    assert abs(sr.pop_reach(b) - 0.2 * 0.5) < 1e-9
    root.move_games = {"e2e4": 5}
    assert sr.pop_reach(b) is None               # za mało partii, żeby ocenić


def test_merge_pgns_repertoire():
    from chessprep import study
    a = '[Event "a"]\n\n1. e4 e5 2. Nf3 { pułapka A } *'
    b = '[Event "b"]\n\n1. e4 c5 2. Nf3 { B } *'
    c = '[Event "c"]\n\n1. e4 e5 2. Bc4 *'
    out = study.merge_pgns([a, b, c], "Rep")
    assert len(out) == 1
    g = chess.pgn.read_game(__import__("io").StringIO(out[0]))
    e4 = g.variations[0]
    assert e4.move.uci() == "e2e4" and len(g.variations) == 1
    assert sorted(v.move.uci() for v in e4.variations) == ["c7c5", "e7e5"]
    e5 = e4.variation(chess.Move.from_uci("e7e5"))
    assert sorted(v.move.uci() for v in e5.variations) == ["f1c4", "g1f3"]
    assert "pułapka A" in e5.variation(chess.Move.from_uci("g1f3")).comment


# ------------------------------------------------------------------ dokładne linie

def _opp_info(node, good, bad, exact=True, maia=0.5):
    """Ustaw węzłowi przeciwnika ruchy: good/bad = [(uci, p, loss)]; p(Maia) = p × maia."""
    node.move_info = [{"uci": u, "p": p, "loss": loss, "cp": 0, "maia": p * maia, "san": u, "best": i == 0}
                      for i, (u, p, loss) in enumerate(good + bad)]
    node.n_good, node.good_exact = len(good), exact
    node.p_good = sum(p for _, p, _ in good)
    node.expanded = True


def test_precision_main_line_with_streak():
    sr, root = _searcher(color="black")          # przeciwnik = białe, na ruchu
    _opp_info(root, [("e2e4", 0.6, 0.0)], [("f2f3", 0.4, 0.3)])          # jedyny ruch
    a = _play(sr, root, "e4", 0.6)
    a.best_cp = 0
    a.edge_cp = {"e7e5": 0}
    b = _play(sr, a, "e5")
    _opp_info(b, [("g1f3", 0.5, 0.0), ("b1c3", 0.2, 0.01)], [("d1h5", 0.3, 0.2)])  # 2 dobre
    c = _play(sr, b, "Nf3", 0.5)
    pr = sr.precision(c)
    assert pr["main"] and pr["only"] == 1 and pr["narrow"] == 2 and pr["streak"] == 2, pr
    assert abs(pr["exact_p"] - 0.6 * 0.7) < 1e-9
    # nasz ruch dużo gorszy od najlepszego - to już nie linia główna
    a.edge_cp = {"e7e5": -80}
    assert not sr.precision(c)["main"]


def test_narrow_moment_with_few_good_moves():
    sr, root = _searcher(color="black")
    sr.p.hard_error, sr.p.obvious_p = 0.25, 0.5
    root.error, root.only_move = 0.35, False     # 35% błędów: za mało na "trudny wybór" (50%)
    root.n_good, root.good_exact, root.p_good = 2, True, 0.65
    good = [{"uci": "e2e4", "san": "e4", "p": 0.4, "cp": 0, "maia": 0.3},
            {"uci": "d2d4", "san": "d4", "p": 0.25, "cp": 0, "maia": 0.2}]
    bad = [{"uci": "f2f3", "san": "f3", "p": 0.35, "cp": 200, "maia": 0.35}]
    sr._classify_moment(root, good, bad)
    assert root.moment and root.moment["type"] == "narrow" and root.moment["n_good"] == 2
    root.good_exact, root.moment = False, None   # nie wiadomo, czy reszta ruchów to błędy
    sr._classify_moment(root, good, bad)
    assert root.moment is None or root.moment["type"] != "narrow"
    # dwa dobre ruchy, które model daje razem 90% - oczywiste, nie trudne
    root.good_exact, root.moment = True, None
    good2 = [dict(good[0], maia=0.48), dict(good[1], maia=0.42)]
    sr._classify_moment(root, good2, bad)
    assert root.moment is None


def test_obvious_pair_is_not_narrow():
    sr, root = _searcher(color="black")
    # dwa dobre ruchy grane razem w 95% - żadna dokładność
    _opp_info(root, [("e2e4", 0.6, 0.0), ("d2d4", 0.35, 0.01)], [("f2f3", 0.05, 0.3)])
    assert not sr._is_narrow(root)
    # te same dwa ruchy, ale ludzie często się mylą - wąski moment
    _opp_info(root, [("e2e4", 0.45, 0.0), ("d2d4", 0.2, 0.01)], [("f2f3", 0.35, 0.3)])
    assert sr._is_narrow(root)
    # ... ale gdy Maia daje któremuś dobremu ruchowi ≥ 50%, to naturalny ruch - nie dokładność
    _opp_info(root, [("e2e4", 0.45, 0.0), ("d2d4", 0.2, 0.01)], [("f2f3", 0.35, 0.3)], maia=1.2)
    assert not sr._is_narrow(root)


def test_deepening_respects_reach_floor_and_depth_cap():
    sr, root = _searcher(color="black")
    sr.p.min_reach = 0.002
    _opp_info(root, [("e2e4", 0.6, 0.0)], [("f2f3", 0.4, 0.3)])
    a = _play(sr, root, "e4", 0.6)
    a.best_cp, a.edge_cp = 0, {"e7e5": 0}
    b = _play(sr, a, "e5")
    assert sr._deep_candidate(b) is not None
    b.reach = 0.0001                             # poniżej min_reach × DEEP_REACH_FLOOR
    assert sr._deep_candidate(b) is None
    b.reach = 0.5
    sr._deep_ply_cap = b.ply                     # zwykłe szukanie doszło płyciej
    assert sr._deep_candidate(b) is None


def test_precision_boost_steers_search():
    sr, root = _searcher(color="black")          # przeciwnik = białe
    sr.p.precision_boost = 1.5
    _opp_info(root, [("e2e4", 0.5, 0.0), ("d2d4", 0.2, 0.01)], [("f2f3", 0.3, 0.3)])   # 2 dobre ruchy
    a, b = _play(sr, root, "e4", 0.5), _play(sr, root, "d4", 0.2)
    a.creach, b.creach = 0.5, 0.2
    a.prio = sr._prio(a.creach, a.reach)
    w0, p0 = root.w, a.prio
    sr._precision_boost(root, [a, b])
    assert root.w == w0 * 1.5 and a.creach == 0.75 and a.prio > p0 and sr.counts["precision_boost"] == 1
    sr.p.precision_boost = 1.0                   # wyłączone
    sr._precision_boost(root, [a, b])
    assert root.w == w0 * 1.5
    c = _play(sr, a, "e5")
    _opp_info(c, [("g1f3", 0.9, 0.0)] + [(u, 0.01, 0.0) for u in ("b1c3", "f1c4")], [])   # 3 dobre - nie
    sr.p.precision_boost = 1.5
    sr._precision_boost(c, [])
    assert c.w == 1.0


def test_deepening_phase_split_and_candidates():
    sr, root = _searcher(color="black")
    sr.p.budget, sr.p.precision_share = 200, 0.15
    sr.analysed = 169
    assert not sr._main_phase_over()
    sr.analysed = 170
    assert sr._main_phase_over()                 # 85% budżetu na zwykłe szukanie
    sr.p.precision_share = 0
    assert not sr._main_phase_over()
    _opp_info(root, [("e2e4", 0.6, 0.0)], [("f2f3", 0.4, 0.3)])          # dokładny ruch
    a = _play(sr, root, "e4", 0.6)
    a.best_cp, a.edge_cp = 0, {"e7e5": 0}
    b = _play(sr, a, "e5")
    assert sr._deep_candidate(b) is not None     # otwarta pozycja na linii głównej po dokładnym ruchu
    a.edge_cp = {"e7e5": -90}
    assert sr._deep_candidate(b) is None         # nasz ruch zbyt kosztowny - nie linia główna


def test_popular_mistake_is_followed():
    assert S._follow_mistake({"p": 0.40, "cp": 0})            # 5.Nxf7 w Traxlerze: 40% partii
    assert not S._follow_mistake({"p": 0.05, "cp": 0})        # rzadki błąd - koniec
    assert not S._follow_mistake({"p": 0.40, "cp": 400})      # już wygrywamy - koniec
    sr, root = _searcher(color="black")
    _opp_info(root, [("e2e4", 0.5, 0.0)], [("f2f3", 0.4, 0.2)])
    good, bad = _play(sr, root, "e4", 0.5), _play(sr, root, "f3", 0.4)
    c = _play(sr, bad, "e5")
    assert sr._through_mistake(c) and not sr._through_mistake(_play(sr, good, "e5"))


def test_budget_mine_counts_our_root_moves():
    sr, root = _searcher(color="white")          # zaczynamy my
    a, b = _play(sr, root, "e4"), _play(sr, root, "d4")
    for n in (root, a, b, _play(sr, a, "e5"), _play(sr, a, "c5")):
        n.expanded = True
    bm = sr._budget_mine()
    assert [x["san"] for x in bm] == ["e4", "d4"] and bm[0]["analysed"] == 3 and bm[1]["analysed"] == 1


def test_hard_lines_capped_by_common_prefix():
    sr, _ = _searcher()
    items = [{"node": type("N", (), {})(), "k": k} for k in ("a", "a", "a", "b")]
    sr._family_key = lambda n, plies=4: next(i["k"] for i in items if i["node"] is n)
    out = S._cap(items, lambda c: sr._family_key(c["node"], S.HARD_PREFIX_PLIES), S.HARD_PREFIX_QUOTA)
    assert [c["k"] for c in out] == ["a", "a", "b"]


if __name__ == "__main__":
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("ok  ", name)
            except Exception as exc:  # noqa: BLE001
                fails += 1
                print("FAIL", name, type(exc).__name__, exc)
    sys.exit(1 if fails else 0)
