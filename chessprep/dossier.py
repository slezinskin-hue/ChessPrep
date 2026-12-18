"""Dossier przeciwnika i plan szukań (z jego książki, ``opponent.Book``).

Dla naszego koloru (przeciwnik gra drugim) liczymy:

* **częste pozycje** - gdzie w jego partiach najczęściej dochodzi do pozycji z NAMI na ruchu
  (po jego ruchu), od bieżącej pozycji (gdy książka ma drogi - format 2) albo od startu;
* **wyjście z teorii** - jego ruch, którego nie ma w partiach mistrzowskich (explorer Lichess
  /masters, z pamięci albo sieci) ani w lokalnej bazie, choć pozycja jest teoretyczna;
* **jego błędy** - płytki silnik (pamięć ocen) na jego najczęstszych pozycjach: ruchy grane
  co najmniej 2×, które tracą ≥ 10% szansy wygranej.

Z tego ranking punktów startu (``plan``): częstość × (1 + premia za błędy i wyjście z teorii).
Liczenie jest tanie i ograniczone (``MAX_THEORY``, ``MAX_ERRORS`` pozycji) i idzie w tle.
"""
from __future__ import annotations

import threading
import time
from collections import deque

import chess

MAX_PLIES = 40
MAX_NODES = 20000
MAX_THEORY = 40          # tyle jego najczęstszych pozycji sprawdzamy w teorii
MAX_ERRORS = 30          # ... i silnikiem
THEORY_MIN = 20          # pozycja "teoretyczna" = co najmniej tyle partii mistrzowskich / w bazie
ERROR_DEPTH = 12
ERROR_LOSS = 0.10        # jak "mistake" w szukaniu
MIN_MOVE_N = 2
TOP = 15


def _san_line(root: chess.Board, ucis: list[str]) -> list[str]:
    b = root.copy(stack=False)
    out = []
    for u in ucis:
        mv = chess.Move.from_uci(u)
        out.append(b.san(mv))
        b.push(mv)
    return out


def walk(book, root: chess.Board, opp_color: chess.Color, max_plies: int = MAX_PLIES) -> dict:
    """Pozycje osiągalne od ``root`` w jego partiach (wszerz): epd -> {board, path, n}.

    Na jego ruchu idziemy po jego ruchach (``book.pos``), na naszym - po ruchach jego rywali
    (``book.against``). Bez ``against`` (stara książka) droga kończy się na naszym ruchu."""
    out: dict[str, dict] = {}
    q = deque([(root.copy(stack=False), [])])
    seen = {root.epd()}
    while q and len(out) < MAX_NODES:
        b, path = q.popleft()
        epd = b.epd()
        if b.turn == opp_color:
            e = book.pos.get(epd)
            n = e[0] if e else 0
            moves = {u: m[0] for u, m in (e[1] if e else {}).items()}
        else:
            moves = dict(book.against.get(epd) or {})
            n = sum(moves.values())
        out[epd] = {"board": b, "path": path, "n": n}
        if len(path) >= max_plies:
            continue
        for u, c in sorted(moves.items(), key=lambda kv: -kv[1]):
            try:
                mv = chess.Move.from_uci(u)
            except ValueError:
                continue
            if mv not in b.legal_moves:
                continue
            nb = b.copy(stack=False)
            nb.push(mv)
            k = nb.epd()
            if k in seen:
                continue
            seen.add(k)
            q.append((nb, path + [u]))
    return out


def _child_counts(book, opp_color: chess.Color) -> dict[str, dict]:
    """Pozycje z NAMI na ruchu (po jego ruchu) z liczbą partii - z samych jego pozycji
    (działa też dla starych książek, bez dróg)."""
    out: dict[str, dict] = {}
    for epd, (n, moves) in book.pos.items():
        try:
            b = chess.Board(epd + " 0 1")
        except ValueError:
            continue
        if b.turn != opp_color:
            continue
        for u, m in moves.items():
            try:
                mv = chess.Move.from_uci(u)
            except ValueError:
                continue
            if mv not in b.legal_moves:
                continue
            nb = b.copy(stack=False)
            nb.push(mv)
            e = out.setdefault(nb.epd(), {"board": nb, "path": None, "n": 0, "parent": epd, "move": u})
            e["n"] += m[0]
    return out


class Dossier:
    """Liczenie w tle (jedno naraz)."""

    def __init__(self):
        self.running = False
        self.progress: float | None = None
        self.message = ""
        self.error: str | None = None
        self.result: dict | None = None
        self._lock = threading.Lock()

    def status(self) -> dict:
        return {"running": self.running, "progress": self.progress, "message": self.message,
                "error": self.error, "result": self.result}

    def start(self, key: str, color: str, fen: str | None = None, engine=None, stats=None,
              use_engine: bool = True, use_theory: bool = True) -> None:
        from . import opponent as opponent_mod
        book = opponent_mod.shared().get(key)
        if book is None:
            raise ValueError("Nie ma takiej książki przeciwnika")
        if color not in ("white", "black"):
            raise ValueError("Zły kolor")
        root = chess.Board(fen) if fen else chess.Board()
        with self._lock:
            if self.running:
                raise RuntimeError("Dossier już się liczy")
            self.running, self.progress, self.error, self.result = True, 0.0, None, None
            self.message = "start…"
        threading.Thread(target=self._run, args=(book, color, root, engine if use_engine else None,
                                                 stats if use_theory else None), daemon=True).start()

    def _run(self, book, color, root, engine, stats) -> None:
        try:
            self.result = compute(book, color, root, engine=engine, stats=stats, progress=self._progress)
            self.message = "gotowe"
        except Exception as exc:  # noqa: BLE001
            self.error = f"{type(exc).__name__}: {exc}"
            self.message = ""
        finally:
            self.running = False
            self.progress = None

    def _progress(self, frac: float, msg: str) -> None:
        self.progress, self.message = frac, msg


def compute(book, color: str, root: chess.Board, engine=None, stats=None, progress=None) -> dict:
    """Dossier (bez wątków - testowalne). ``engine`` - obiekt z ``analyse`` (None = bez błędów),
    ``stats`` - ``explorer.Stats`` (None = bez sprawdzania teorii)."""
    from .search import win_chance

    our = chess.WHITE if color == "white" else chess.BLACK
    opp = not our
    has_paths = bool(book.against)
    nodes = walk(book, root, opp) if has_paths else {}
    games = book.meta.get("black" if opp == chess.BLACK else "white", 0) or 0

    # ---- (a) częste pozycje z nami na ruchu
    if has_paths:
        ours = {k: v for k, v in nodes.items() if v["board"].turn == our and v["path"] and v["n"] > 0}
    else:
        ours = {k: v for k, v in _child_counts(book, opp).items()}
    base = max([v["n"] for v in ours.values()] + [1])
    if has_paths:
        rootn = nodes.get(root.epd(), {}).get("n", 0) or base
    else:
        rootn = games or base
    frequent = sorted(ours.items(), key=lambda kv: (-kv[1]["n"], len(kv[1]["path"] or [])))

    def item(epd, v, **extra):
        path = v.get("path")
        return {"epd": epd, "fen": v["board"].fen(), "n": v["n"], "share": round(v["n"] / max(1, rootn), 4),
                "path": path, "line": _san_line(root, path) if path else None, **extra}

    # jego pozycje (on na ruchu), od najczęstszych - do teorii i błędów
    if has_paths:
        his = [(k, v) for k, v in nodes.items() if v["board"].turn == opp and v["n"] > 0]
    else:
        his = []
        for epd, (n, _) in book.pos.items():
            try:
                b = chess.Board(epd + " 0 1")
            except ValueError:
                continue
            if b.turn == opp:
                his.append((epd, {"board": b, "path": None, "n": n}))
    his.sort(key=lambda kv: -kv[1]["n"])

    def child(v, u):
        nb = v["board"].copy(stack=False)
        nb.push_uci(u)
        path = v["path"] + [u] if v["path"] is not None else None
        return nb, path

    # ---- (b) wyjście z teorii
    left = []
    if stats is not None:
        todo = his[:MAX_THEORY]
        for i, (epd, v) in enumerate(todo):
            if progress:
                progress(0.05 + 0.45 * i / max(1, len(todo)), f"teoria: pozycja {i + 1}/{len(todo)}…")
            b = v["board"]
            srcs = []
            try:
                m = stats.lichess.masters(b)
                if m.get("available"):
                    srcs.append(m)
            except Exception:  # noqa: BLE001 - sieć
                pass
            try:
                if stats.local.available:
                    srcs.append(stats.local_query(b, 0, 4000))
            except Exception:  # noqa: BLE001
                pass
            srcs = [s for s in srcs if s.get("total", 0) >= THEORY_MIN]
            if not srcs:
                continue
            e = book.pos.get(epd)
            for u, mm in sorted((e[1] if e else {}).items(), key=lambda kv: -kv[1][0]):
                if mm[0] < MIN_MOVE_N:
                    continue
                games_in = 0
                sure = True
                for s in srcs:
                    hit = next((x for x in s.get("moves", []) if x["uci"] == u), None)
                    if hit:
                        games_in += hit["games"]
                    elif not s.get("complete", True):
                        sure = False
                if games_in == 0 and sure:
                    nb, path = child(v, u)
                    left.append({"epd": nb.epd(), "fen": nb.fen(), "n": mm[0], "parent_n": v["n"],
                                 "move": u, "san": b.san(chess.Move.from_uci(u)),
                                 "theory_games": max(s["total"] for s in srcs),
                                 "score": round(mm[1] / mm[0], 2), "path": path,
                                 "line": _san_line(root, path) if path else None,
                                 "share": round(mm[0] / max(1, rootn), 4)})

    # ---- (c) jego błędy
    errors = []
    if engine is not None:
        todo = [(k, v) for k, v in his if v["n"] >= MIN_MOVE_N][:MAX_ERRORS]
        for i, (epd, v) in enumerate(todo):
            if progress:
                progress(0.5 + 0.5 * i / max(1, len(todo)), f"silnik: pozycja {i + 1}/{len(todo)}…")
            b = v["board"]
            e = book.pos.get(epd)
            played = [(u, mm) for u, mm in (e[1] if e else {}).items() if mm[0] >= MIN_MOVE_N]
            if not played:
                continue
            top = engine.analyse(b, depth=ERROR_DEPTH, multipv=1)
            if not top:
                continue
            best_cp = top[0].cp_for(opp)
            for u, mm in sorted(played, key=lambda kv: -kv[1][0])[:3]:
                mv = chess.Move.from_uci(u)
                if mv not in b.legal_moves:
                    continue
                if u == top[0].move:
                    continue
                ls = engine.analyse(b, depth=ERROR_DEPTH, multipv=1, moves=[mv])
                if not ls:
                    continue
                cp = ls[0].cp_for(opp)
                loss = win_chance(best_cp) - win_chance(cp)
                if loss >= ERROR_LOSS:
                    nb, path = child(v, u)
                    errors.append({"epd": nb.epd(), "fen": nb.fen(), "n": mm[0], "parent_n": v["n"],
                                   "move": u, "san": b.san(mv), "loss": round(loss, 3),
                                   "best": top[0].move, "best_san": b.san(chess.Move.from_uci(top[0].move)),
                                   "cp": -cp, "best_cp": -best_cp,  # z NASZEJ perspektywy
                                   "score": round(mm[1] / mm[0], 2), "path": path,
                                   "line": _san_line(root, path) if path else None,
                                   "share": round(mm[0] / max(1, rootn), 4)})
        errors.sort(key=lambda x: -x["n"] * x["loss"])

    # ---- plan: ranking punktów startu
    plan: dict[str, dict] = {}
    for epd, v in frequent[:60]:
        plan[epd] = {**item(epd, v), "why": ["często"], "bonus": 0.0}
    for x in left:
        p = plan.setdefault(x["epd"], {k: x[k] for k in ("epd", "fen", "n", "share", "path", "line")} | {"why": [], "bonus": 0.0})
        p["why"].append(f"wychodzi z teorii ({x['san']})")
        p["bonus"] += 0.5
    for x in errors:
        p = plan.setdefault(x["epd"], {k: x[k] for k in ("epd", "fen", "n", "share", "path", "line")} | {"why": [], "bonus": 0.0})
        p["why"].append(f"mylił się: {x['san']} (−{x['loss'] * 100:.0f}%)")
        p["bonus"] += 2 * x["loss"] * 5
    for p in plan.values():
        p["rank"] = round(p["share"] * (1 + p["bonus"]), 5)
    ranked = sorted(plan.values(), key=lambda p: -p["rank"])
    # pozycje głębsze niż 1 półruch od korzenia - punkty startu, nie sam korzeń
    ranked = [p for p in ranked if not p["path"] or len(p["path"]) >= 1][:TOP]

    return {"opponent": {k: v for k, v in book.meta.items()}, "color": color,
            "root": root.fen(), "has_paths": has_paths, "games": games,
            "frequent": [item(k, v) for k, v in frequent[:TOP]],
            "left_theory": sorted(left, key=lambda x: -x["n"])[:TOP], "errors": errors[:TOP],
            "plan": ranked, "checked": {"theory": stats is not None, "engine": engine is not None},
            "date": time.strftime("%Y-%m-%d %H:%M")}


_shared: Dossier | None = None


def shared() -> Dossier:
    global _shared
    if _shared is None:
        _shared = Dossier()
    return _shared
