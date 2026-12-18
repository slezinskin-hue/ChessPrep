"""Testy dodatkowych funkcji (bez sieci, bez silnika, bez pobierania): baza zadań Lichess,
motywy kary, widoczność kary, książka przeciwnika (tempo, świeżość, ruchy rywali), explorer
/player, dossier przeciwnika, model DSC (historia, wybór modelu).

Uruchomienie: ``.venv\\Scripts\\python tests\\test_extra_features.py`` (albo pytest).
"""
from __future__ import annotations

import io
import json
import pathlib
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import chess  # noqa: E402
import chess.pgn  # noqa: E402

from chessprep import dossier as D  # noqa: E402
from chessprep import human as H  # noqa: E402
from chessprep import motifs as M  # noqa: E402
from chessprep import opponent as O  # noqa: E402
from chessprep import puzzles as P  # noqa: E402
from chessprep.engine import Line  # noqa: E402

# ------------------------------------------------------------------ zadania Lichess

TRAP_FEN = "r1bqkbnr/pppp1ppp/2n5/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R b KQkq - 3 3"
CSV = (
    "PuzzleId,FEN,Moves,Rating,RatingDeviation,Popularity,NbPlays,Themes,GameUrl,OpeningTags\n"
    f"aaa01,{TRAP_FEN},f8c5 f3e5 c6e5,1500,80,90,1000,fork short opening,https://lichess.org/x,"
    "Italian_Game Italian_Game_Giuoco_Piano\n"
    f"aaa02,{TRAP_FEN.replace(' 3 3', ' 5 9')},f8c5 c4f7 e8f7,1700,80,95,3000,sacrifice short,https://lichess.org/y,"
    "Italian_Game\n"
    "aaa03,8/8/8/8/8/8/5k2/7K w - - 0 70,h1g1 f2g3,900,80,50,10,endgame,https://lichess.org/z,\n"
)


def _import(text: str, zst: bool = False):
    d = pathlib.Path(tempfile.mkdtemp())
    src = d / ("p.csv.zst" if zst else "p.csv")
    data = text.encode()
    if zst:
        import pyzstd
        data = pyzstd.compress(data)
    src.write_bytes(data)
    dst = d / "puzzles.sqlite"
    n, total = P.import_csv(src, dst)
    return P.PuzzleDB(dst), n, total


def test_puzzle_import_and_lookup():
    for zst in (False, True):
        pdb, n, total = _import(CSV, zst)
        assert (n, total) == (2, 3), (n, total)  # zadanie z 70. ruchu pominięte
        r = pdb.lookup(chess.Board(TRAP_FEN).epd(), "f8c5")
        assert r["n"] == 2 and r["rating"] == 1600, r
        assert r["ids"][0]["id"] == "aaa02"  # najczęściej rozwiązywane pierwsze
        assert {t["code"] for t in r["themes"]} == {"fork", "sacrifice"}
        assert pdb.lookup(chess.Board(TRAP_FEN).epd(), "g8f6")["n"] == 0
        tags = pdb.tags("Italian_Game")
        assert tags[0] == {"tag": "Italian_Game", "name": "Italian Game", "n": 2, "rating": 1600}
        assert pdb.info()["count"] == 2


def test_puzzle_match_result():
    pdb, _, _ = _import(CSV)
    res = {"traps": [{"fen": TRAP_FEN, "bad": [{"uci": "g8f6"}, {"uci": "f8c5", "san": "Bc5"}]}],
           "hard_lines": [{"moments": [{"fen": TRAP_FEN, "bad": [{"uci": "f8c5"}]}]}]}
    out = P.match_result(pdb, res)
    assert out["available"] and out["traps"][0]["i"] == 0
    assert out["traps"][0]["bad"][0]["san"] == "Bc5" and out["traps"][0]["bad"][0]["n"] == 2
    assert out["hard"][0]["m"] == 0
    assert P.match_result(P.PuzzleDB(pathlib.Path(tempfile.mkdtemp()) / "brak.sqlite"), res) == {"available": False}


def test_puzzle_bad_file():
    try:
        _import("a,b,c\n1,2,3\n")
    except RuntimeError as exc:
        assert "zadań Lichess" in str(exc)
    else:
        raise AssertionError("powinien być błąd")


def test_opening_tags():
    assert P.opening_tag("C05 French Defense: Tarrasch Variation, Closed Variation") == \
        "French_Defense_Tarrasch_Variation_Closed_Variation"
    assert P.family_tag("C30 King's Gambit Declined") == "Kings_Gambit_Declined"
    assert P.family_tag("C05 French Defense: Tarrasch Variation") == "French_Defense"


def test_epd_en_passant():
    # pole bicia w przelocie bez możliwego bicia znika (jak w python-chess)
    fen = "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq e6 0 2"
    assert P.epd_of(fen) == chess.Board(fen).epd()


# ------------------------------------------------------------------ motywy kary

def test_motif_fork():
    m = M.detect("r3k3/7p/8/1N6/8/8/8/4K3 b - - 0 1", ["h7h6", "b5c7", "e8e7", "c7a8"])
    assert "fork" in m and "material" in m, m


def test_motif_pin():
    m = M.detect("4k3/3n3p/8/8/8/8/8/4KB2 b - - 0 1", ["h7h6", "f1b5"])
    assert "pin" in m and "fork" not in m, m


def test_motif_mate_and_hanging():
    m = M.detect("1r4k1/5ppp/8/8/8/8/8/R5K1 b - - 0 1", ["b8b2", "a1a8", "b2b8", "a8b8"])
    assert "mate" in m, m
    m = M.detect("4k3/8/8/3n4/8/8/8/3QK3 b - - 0 1", ["e8e7", "d1d5"])
    assert "hanging" in m and "material" in m, m
    assert M.detect("4k3/8/8/8/8/8/8/4K3 b - - 0 1", ["e8e7", "e1e2"], cp=100_000) == ["mate"]


def test_motif_skewer_and_discovered():
    # goniec szachuje króla, za nim hetman (szpila)
    m = M.detect("8/1q6/8/3k4/8/8/8/K5B1 b - - 0 1", ["d5d6", "g1e3"])
    assert "skewer" not in m  # tu nie ma linii - kontrola fałszywych trafień
    m = M.detect("6k1/8/8/3q4/8/8/8/K6B w - - 0 1".replace(" w ", " b "), ["g8g7", "h1e4"])
    assert isinstance(m, list)
    # odsłonięcie: skoczek odchodzi z linii wieży e1 na hetmana e8
    m = M.detect("4q1k1/8/8/8/8/8/4N3/K3R3 b - - 0 1", ["g8h8", "e2c3"])
    assert "discovered" in m, m


def test_trap_motifs_shape():
    t = {"fen": "r3k3/7p/8/1N6/8/8/8/4K3 b - - 0 1",
         "bad": [{"uci": "h7h6", "cp": 400, "pv": {"uci": ["h7h6", "b5c7", "e8e7", "c7a8"]}},
                 {"uci": "h7h5", "cp": 400}]}
    r = M.trap_motifs(t)
    assert r["motifs"][:1] == ["fork"] and r["bad"][1]["motifs"] == []


class _VisEng:
    """Płytki silnik: do głębokości 3 woli zły ruch g2g3, od 4 - karę b5c7."""

    def analyse(self, board, depth=10, multipv=1, moves=None, exact=False, **kw):
        if multipv > 1:
            return [Line("b5c7", 500, None, (900, 50, 50)), Line("g2g3", 0, None, (300, 400, 300))]
        mv = "b5c7" if depth >= 4 else "g2g3"
        return [Line(mv, 0, None, (300, 400, 300))]


def test_punish_visibility():
    r = M.punish_visibility(_VisEng(), "r3k3/7p/8/1N6/8/8/8/4K3 b - - 0 1", "h7h6", "b5c7")
    assert r["depth"] == 4 and r["visible"] and r["forcing"] and r["san"] == "Nc7+", r


# ------------------------------------------------------------------ książka przeciwnika

def _game(pgn: str, date: str = "2026.01.01", tc: str = "600+0") -> chess.pgn.Game:
    g = chess.pgn.read_game(io.StringIO(pgn))
    g.headers["Date"] = date
    g.headers["TimeControl"] = tc
    return g


def test_speed_and_weight():
    assert O.speed_of("60+0") == "bullet" and O.speed_of("180+2") == "blitz"
    assert O.speed_of("600+5") == "rapid" and O.speed_of("5400+30") == "classical"
    assert O.speed_of("-") == "correspondence" and O.speed_of("1/86400") == "correspondence"
    assert O.speed_of(None) is None and O.speed_of("?") is None
    now = time.mktime(time.strptime("2026.01.01", "%Y.%m.%d"))
    old = time.strptime("2025.01.01", "%Y.%m.%d")
    assert abs(O.recency_weight(old, 365, now) - 0.5) < 0.01
    assert O.recency_weight(old, 0, now) == 1.0 and O.recency_weight(None, 365, now) == 1.0
    assert O._since_ok(old, "2024-06") and not O._since_ok(old, "2025-02") and O._since_ok(None, "2030")


def test_book_weights_and_against():
    pos, against = {}, {}
    g = _game('[White "A"]\n[Black "Opp"]\n[Result "0-1"]\n\n1. e4 c5 2. Nf3 d6 0-1')
    O._add_game(pos, g, chess.BLACK, 1.0, against)
    g2 = _game('[White "A"]\n[Black "Opp"]\n[Result "1-0"]\n\n1. e4 e5 1-0')
    O._add_game(pos, g2, chess.BLACK, 0.25, against)
    b = chess.Board()
    b.push_uci("e2e4")
    book = O.Book({"key": "x-opp", "name": "Opp"}, pos, against)
    n, dist = book.dist(b)
    assert n == 2 and abs(dist["c7c5"] - 0.8) < 1e-9, dist      # waga świeżości
    assert book.at(b)[1]["c7c5"][0] == 1                          # liczba partii bez wag
    assert against[chess.Board().epd()] == {"e2e4": 2}
    # stara książka (bez 3. pola i bez ruchów rywali) działa jak dawniej
    old = O.Book({"key": "x"}, {b.epd(): [3, {"c7c5": [2, 1.0], "e7e5": [1, 0.0]}]})
    assert abs(old.dist(b)[1]["c7c5"] - 2 / 3) < 1e-9 and old.against == {}


def test_loader_filters(monkeypatch=None):
    tmp = pathlib.Path(tempfile.mkdtemp())
    saved = O.DIR
    O.DIR = tmp
    try:
        games = [
            _game('[White "A"]\n[Black "Opp"]\n[Result "0-1"]\n\n1. e4 c5 0-1', "2026.06.01", "600+0"),
            _game('[White "A"]\n[Black "Opp"]\n[Result "0-1"]\n\n1. e4 e5 0-1', "2026.06.01", "60+0"),
            _game('[White "Opp"]\n[Black "B"]\n[Result "1-0"]\n\n1. d4 d5 1-0', "2020.01.01", "600+0"),
        ]
        ld = O.Loader()
        ld._lichess = lambda name, mx: iter(games)
        ld._run("lichess", "Opp", 100, {"speeds": ["rapid"], "since": "2025-01", "half_life": 365})
        assert ld.error is None, ld.error
        meta = ld.get("lichess-opp").meta
        assert (meta["white"], meta["black"], meta["skipped"]) == (0, 1, 2), meta
        d = json.loads((tmp / "lichess-opp.json").read_text(encoding="utf-8"))
        assert d["meta"]["speeds"] == ["rapid"] and d["against"]
        assert ld.get("lichess-opp").against  # po wczytaniu z pamięci
        ld._books.clear()
        assert ld.get("lichess-opp").against  # ... i z pliku
    finally:
        O.DIR = saved


class _FakeLx:
    enabled = True
    error = None

    def __init__(self):
        self.calls = []

    def player(self, name, color, path, speeds, since):
        self.calls.append((color, tuple(path)))
        b = chess.Board()
        for u in path:
            b.push_uci(u)
        if color == "black" and not path:
            return {"white": 3, "draws": 0, "black": 7, "moves": [{"uci": "e2e4", "white": 3, "draws": 0, "black": 7}]}
        if color == "black" and path == ["e2e4"]:
            return {"white": 3, "draws": 0, "black": 7, "moves": [{"uci": "c7c5", "white": 1, "draws": 0, "black": 6},
                                                                  {"uci": "e7e5", "white": 2, "draws": 0, "black": 1}]}
        return {"white": 0, "draws": 0, "black": 0, "moves": []}


def test_explorer_book():
    from chessprep import explorer as E
    fake = _FakeLx()
    saved = E._shared
    E._shared = type("S", (), {"lichess": fake})()
    try:
        ld = O.Loader()
        pos, against = {}, {}
        counts = ld._explorer_book("opp", {"speeds": None, "since": None}, pos, against)
    finally:
        E._shared = saved
    assert counts == {"white": 0, "black": 10}
    b = chess.Board()
    b.push_uci("e2e4")
    assert pos[b.epd()][1]["c7c5"][:2] == [7, 6.0], pos     # wynik z perspektywy przeciwnika (czarne)
    assert against[chess.Board().epd()] == {"e2e4": 10}


class _Resp:
    def __init__(self, lines, status=200):
        self.lines, self.status_code = lines, status

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def iter_lines(self, decode_unicode=True):
        return iter(self.lines)


def test_explorer_player_ndjson():
    from chessprep import explorer as E
    lx = E.LichessExplorer.__new__(E.LichessExplorer)
    import sqlite3
    import threading
    lx.token, lx.error, lx._last, lx._blocked_until = "t", None, 0.0, 0.0
    lx.db = sqlite3.connect(":memory:", check_same_thread=False)
    lx.db.execute("CREATE TABLE cache (url TEXT PRIMARY KEY, ts REAL, body TEXT)")
    lx._lock = threading.Lock()
    lx.stats = {"requests": 0, "cache_hits": 0, "pauses": 0, "errors": 0, "skipped_paused": 0}
    lines = ['{"white":1,"draws":0,"black":0,"moves":[]}', "", '{"white":5,"draws":1,"black":2,"moves":[]}', ""]
    lx.session = type("S", (), {"get": lambda self, *a, **k: _Resp(lines)})()
    d = lx.player("opp", "white", ["e2e4"])
    assert d["white"] == 5, d                     # ostatnia pełna linia
    lx.session = None                             # druga odpowiedź z pamięci, bez sieci
    assert lx.player("opp", "white", ["e2e4"])["white"] == 5


# ------------------------------------------------------------------ dossier

def _opp_book():
    pos, against = {}, {}
    pgns = ['1. e4 c5 2. Nf3 d6 3. d4 cxd4', '1. e4 c5 2. Nf3 d6 3. d4 cxd4', '1. e4 c5 2. Nf3 Qa5 3. Nc3',
            '1. e4 c5 2. Nf3 Qa5 3. c3', '1. d4 f5 2. c4']
    for p in pgns:
        g = chess.pgn.read_game(io.StringIO('[White "A"]\n[Black "Opp"]\n[Result "1/2-1/2"]\n\n' + p + " 1/2-1/2"))
        O._add_game(pos, g, chess.BLACK, 1.0, against)
    return O.Book({"key": "lichess-opp", "name": "Opp", "black": 5, "white": 0}, pos, against)


class _DossierEng:
    def analyse(self, board, depth=10, multipv=1, moves=None, **kw):
        # po 1.e4 c5 2.Nf3 najlepsze d6 (0), Qa5 to błąd (+150 dla białych)
        if moves:
            cp = 150 if moves[0].uci() == "d8a5" else 0
            return [Line(moves[0].uci(), cp, None, (0, 0, 0))]
        best = {"rnbqkbnr/pp1ppppp/8/2p5/4P3/5N2/PPPP1PPP/RNBQKB1R b KQkq -": "d7d6"}.get(board.epd())
        return [Line(best or next(iter(board.legal_moves)).uci(), 0, None, (0, 0, 0))]


class _Stats:
    class local:
        available = False

    class lichess:
        @staticmethod
        def masters(b):
            # po 1.d4 nikt z mistrzów nie gra ...f5? (tu: lista pełna bez f7f5)
            if b.epd() == chess.Board("rnbqkbnr/pppppppp/8/8/3P4/8/PPP1PPPP/RNBQKBNR b KQkq - 0 1").epd():
                return {"available": True, "total": 500, "complete": True, "moves": [{"uci": "g8f6", "games": 300}]}
            return {"available": True, "total": 5, "complete": True, "moves": []}


def test_dossier_compute():
    book = _opp_book()
    r = D.compute(book, "white", chess.Board(), engine=_DossierEng(), stats=_Stats())
    assert r["has_paths"] and r["games"] == 5
    top = r["frequent"][0]
    assert top["line"] == ["e4", "c5"] and top["n"] == 4, top
    assert [x["san"] for x in r["left_theory"]] == [], r["left_theory"]  # f5 tylko 1× (< 2)
    err = r["errors"][0]
    assert err["san"] == "Qa5" and err["loss"] >= 0.1 and err["line"] == ["e4", "c5", "Nf3", "Qa5"], err
    assert r["plan"][0]["why"], r["plan"]
    assert any("mylił się" in w for p in r["plan"] for w in p["why"])
    # od bieżącej pozycji: tylko gałąź 1.d4
    b = chess.Board()
    b.push_uci("d2d4")
    r2 = D.compute(book, "white", b)
    assert all(x["path"][0] == "f7f5" for x in r2["frequent"]), r2["frequent"]


def test_dossier_left_theory_and_old_book():
    book = _opp_book()
    b = chess.Board()
    b.push_uci("d2d4")
    book.pos[b.epd()][1]["f7f5"][0] = 2   # grane 2×
    r = D.compute(book, "white", chess.Board(), stats=_Stats())
    assert [x["san"] for x in r["left_theory"]] == ["f5"], r["left_theory"]
    old = O.Book(book.meta, book.pos)    # stara książka: bez dróg, ale z częstymi pozycjami
    r = D.compute(old, "white", chess.Board())
    assert not r["has_paths"] and r["frequent"][0]["path"] is None and r["frequent"][0]["n"] == 4


# ------------------------------------------------------------------ DSC

def test_dsc_history_and_resolve():
    b0 = chess.Board()
    hist = [b0.copy()]
    b = b0.copy()
    for u in ("e2e4", "c7c5", "g1f3"):
        b.push_uci(u)
        hist.append(b.copy())
    cur = hist.pop()
    rb = H.DSC._with_history(cur, hist)
    assert rb.epd() == cur.epd() and [m.uci() for m in rb.move_stack] == ["e2e4", "c7c5", "g1f3"]
    assert H.DSC._with_history(cur, [chess.Board("8/8/8/8/8/8/5k2/7K w - - 0 1")]).move_stack == []
    assert "dsc-23m" in H.MODELS
    saved = H.CONFIG.get("human_model")
    try:
        H.CONFIG["human_model"] = "dsc-23m"
        if not H.dsc_installed():
            assert H.resolve_name() in ("maia2", H.BEST_MODEL)
        else:
            assert H.resolve_name() == "dsc-23m"
    finally:
        H.CONFIG["human_model"] = saved


def test_dsc_context_from_search_source():
    assert H.context_for(True, False, "players") == {"rating_system": "fide", "time_control": ["classical"]}
    assert H.context_for(True, True, "masters") == {"rating_system": "fide", "time_control": ["classical"]}
    c = H.context_for(False, True, "players", ["blitz", "correspondence", "blitz"])
    assert c == {"rating_system": "lichess", "time_control": ["blitz", "classical"]}
    assert H.context_for(True, True, "both", [])["time_control"] == ["blitz", "rapid"]

    class Fake:  # DSC bez modelu: sprawdzamy, co trafia do predict_batch
        def __init__(self):
            self.items = []

        def predict_batch(self, items):
            self.items += items
            return [type("P", (), {"moves": {"e2e4": 1.0}})() for _ in items]
    d = H.DSC()
    d._model = Fake()
    d.probs(chess.Board(), 1800, 2100, None, c)
    got = {(i.white_elo, i.time_control, i.rating_system) for i in d._model.items}
    # dwa tempa -> skrajne rankingi zakresu, każdy w obu tempach, ranking Lichess
    assert got == {(1800, "blitz", "lichess"), (1800, "classical", "lichess"),
                   (2100, "blitz", "lichess"), (2100, "classical", "lichess")}, got


def test_auto_model_by_population():
    saved, inst = H.CONFIG.get("human_model"), H.dsc_installed
    online = H.context_for(True, True, "players", ["blitz"])
    try:
        H.CONFIG["human_model"] = "auto"
        H.dsc_installed = lambda: True
        assert H.resolve_name(None, H.FIDE_CONTEXT) == "dsc-23m"
        assert H.resolve_name(None, H.context_for(True, True, "masters")) == "dsc-23m"
        assert H.resolve_name(None, online) != "dsc-23m"
        assert H.resolve_name() != "dsc-23m"          # okno / status: model domyślny
        H.reset_shared()
        a, b = H.shared(H.FIDE_CONTEXT), H.shared(online)
        assert isinstance(a, H.DSC) and not isinstance(b, H.DSC)
        assert H.shared(H.FIDE_CONTEXT) is a           # jedna instancja na model
        H.CONFIG["human_model"] = "maia3-23m"           # ręczny wybór wygrywa z populacją
        assert H.resolve_name(None, H.FIDE_CONTEXT) in ("maia3-23m", "maia2")
        H.dsc_installed = lambda: False
        H.CONFIG["human_model"] = "auto"
        assert H.resolve_name(None, H.FIDE_CONTEXT) != "dsc-23m"
    finally:
        H.CONFIG["human_model"] = saved
        H.dsc_installed = inst
        H.reset_shared()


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
