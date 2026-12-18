"""Motywy kary za błąd przeciwnika (z linii silnika po złym ruchu) i widoczność kary.

Proste heurystyki python-chess (w duchu lichess-puzzler), liczone na linii ``pv`` zaczynającej
się od złego ruchu przeciwnika: po każdym NASZYM ruchu sprawdzamy widełki, związanie, szpilę,
odsłonięcie, podwójny szach, mat i groźbę mata, wiszącą / złapaną figurę, promocję, a na końcu
linii - zysk materiału. To podpowiedź "czego szukać", nie pełna analiza taktyczna.

Widoczność kary (``punish_visibility``): od jakiej głębokości płytki silnik (czysta pamięć,
``exact``) wybiera nasz ruch karzący albo ruch równie dobry. Mała głębokość = "kara widoczna od
razu" (zobaczysz ją przy szachownicy), duża = "do zapamiętania".
"""
from __future__ import annotations

import chess

VAL = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 100}
MATE_CP = 90_000
LABELS = {
    "mate": "mat", "mate_threat": "groźba mata", "fork": "widełki", "pin": "związanie",
    "skewer": "szpila", "discovered": "odsłonięcie", "double_check": "podwójny szach",
    "hanging": "wisząca figura", "trapped": "złapana figura", "material": "zysk materiału",
    "promotion": "promocja",
}
ORDER = list(LABELS)
VISIBLE_DEPTH = 4          # kara widoczna "od razu": płytki silnik znajduje ją do tej głębokości
VIS_DEPTHS = (1, 2, 3, 4, 6, 8, 10, 12)
GOOD_MARGIN = 0.05         # ruch "równie dobry" jak kara: traci najwyżej 5% szansy wygranej


def _material(board: chess.Board, color: chess.Color) -> int:
    return sum(VAL[pt] * len(board.pieces(pt, color)) for pt in (chess.PAWN, chess.KNIGHT, chess.BISHOP,
                                                                  chess.ROOK, chess.QUEEN))


def _defended(board: chess.Board, sq: chess.Square, color: chess.Color) -> bool:
    """Czy pole ``sq`` broni strona ``color``."""
    return board.is_attacked_by(color, sq)


def _fork(board: chess.Board, sq: chess.Square, us: chess.Color) -> bool:
    p = board.piece_at(sq)
    if p is None or p.piece_type == chess.KING:
        return False
    them = not us
    v = VAL[p.piece_type]
    # widełki od figury, którą przeciwnik za darmo zbije, to nie widełki
    if board.is_attacked_by(them, sq) and not _defended(board, sq, us):
        return False
    targets = 0
    for t in board.attacks(sq):
        q = board.piece_at(t)
        if q is None or q.color != them or q.piece_type == chess.PAWN:
            continue
        if q.piece_type == chess.KING or VAL[q.piece_type] > v or not _defended(board, t, them):
            targets += 1
    return targets >= 2


_DIRS = {chess.ROOK: [(1, 0), (-1, 0), (0, 1), (0, -1)], chess.BISHOP: [(1, 1), (1, -1), (-1, 1), (-1, -1)]}
_DIRS[chess.QUEEN] = _DIRS[chess.ROOK] + _DIRS[chess.BISHOP]


def _ray_pieces(board: chess.Board, sq: chess.Square, d: tuple[int, int], k: int = 2):
    f, r = chess.square_file(sq), chess.square_rank(sq)
    out = []
    while len(out) < k:
        f, r = f + d[0], r + d[1]
        if not (0 <= f < 8 and 0 <= r < 8):
            break
        s = chess.square(f, r)
        if board.piece_at(s) is not None:
            out.append(s)
    return out


def _lines(board: chess.Board, us: chess.Color) -> tuple[set, set]:
    """(związania, szpile) z naszymi figurami liniowymi: zbiory (nasza figura, pierwsza, druga)."""
    them = not us
    pins, skewers = set(), set()
    for pt in (chess.BISHOP, chess.ROOK, chess.QUEEN):
        for s in board.pieces(pt, us):
            for d in _DIRS[pt]:
                ray = _ray_pieces(board, s, d)
                if len(ray) < 2:
                    continue
                a, b = board.piece_at(ray[0]), board.piece_at(ray[1])
                if a.color != them or b.color != them:
                    continue
                va, vb = VAL[a.piece_type], VAL[b.piece_type]
                if a.piece_type != chess.PAWN and vb > va and vb > VAL[pt] - 1 and a.piece_type != chess.KING:
                    pins.add((s, ray[0], ray[1]))
                elif va > vb and b.piece_type != chess.PAWN and (not _defended(board, ray[1], them) or vb > VAL[pt]):
                    skewers.add((s, ray[0], ray[1]))
    return pins, skewers


def _discovered(before: chess.Board, after: chess.Board, mv: chess.Move, us: chess.Color) -> bool:
    them = not us
    if after.is_check() and any(c != mv.to_square for c in after.checkers()):
        return True
    for pt in (chess.BISHOP, chess.ROOK, chess.QUEEN):
        for s in after.pieces(pt, us):
            if s == mv.to_square:
                continue
            new = after.attacks(s) & ~before.attacks(s)
            for t in new:
                q = after.piece_at(t)
                if q is None or q.color != them or q.piece_type == chess.PAWN:
                    continue
                if mv.from_square in chess.SquareSet(chess.between(s, t)) and \
                        (VAL[q.piece_type] > VAL[pt] or not _defended(after, t, them)):
                    return True
    return False


def _mate_threat(board: chess.Board) -> bool:
    """Po naszym ruchu (przeciwnik na ruchu): gdyby przeciwnik "spasował", mamy mata w 1."""
    if board.is_check() or board.is_game_over():
        return False
    b = board.copy(stack=False)
    b.push(chess.Move.null())
    for m in list(b.legal_moves):
        b.push(m)
        mate = b.is_checkmate()
        b.pop()
        if mate:
            return True
    return False


def _trapped(board: chess.Board, us: chess.Color) -> list[chess.Square]:
    """Figury przeciwnika (nie piony, nie król) atakowane, które nie mają bezpiecznego pola."""
    them = not us
    out = []
    if board.turn != them:
        return out
    for pt in (chess.KNIGHT, chess.BISHOP, chess.ROOK, chess.QUEEN):
        for s in board.pieces(pt, them):
            if not board.is_attacked_by(us, s):
                continue
            if board.is_pinned(them, s):
                continue
            cheaper = any(VAL[board.piece_type_at(a)] < VAL[pt] for a in board.attackers(us, s))
            if not cheaper and _defended(board, s, them):
                continue
            safe = False
            for m in board.legal_moves:
                if m.from_square != s:
                    continue
                cap = board.piece_at(m.to_square)
                if cap is not None and VAL[cap.piece_type] >= VAL[pt]:
                    safe = True
                    break
                board.push(m)
                att = board.attackers(us, m.to_square)
                bad = any(VAL[board.piece_type_at(a)] < VAL[pt] for a in att) or \
                    (att and not board.is_attacked_by(them, m.to_square))
                board.pop()
                if not bad:
                    safe = True
                    break
            if not safe:
                out.append(s)
    return out


def detect(fen: str, pv: list[str], cp: int | None = None, max_ours: int = 4) -> list[str]:
    """Motywy kary. ``fen`` = pozycja przed złym ruchem przeciwnika, ``pv`` = [zły ruch, nasza
    kara, …], ``cp`` = ocena po złym ruchu z naszej perspektywy (mat, gdy ≥ ``MATE_CP``)."""
    found: set[str] = set()
    try:
        b = chess.Board(fen)
    except ValueError:
        return []
    if not pv:
        return []
    try:
        first = chess.Move.from_uci(pv[0])
        if first not in b.legal_moves:
            return []
        first_cap = b.is_capture(first)
        b.push(first)
    except ValueError:
        return []
    us = b.turn
    start_diff = _material(b, us) - _material(b, not us)
    trapped_seen: set[int] = set()
    ours = 0
    prev_cap = first_cap
    for i, u in enumerate(pv[1:]):
        try:
            mv = chess.Move.from_uci(u)
        except ValueError:
            break
        if mv not in b.legal_moves:
            break
        mine = i % 2 == 0
        if not mine:
            prev_cap = b.is_capture(mv)
            b.push(mv)
            continue
        ours += 1
        if ours > max_ours:
            break
        before = b.copy(stack=False)
        cap = b.piece_at(mv.to_square)
        last = b.peek() if b.move_stack else None
        recapture = prev_cap and last is not None and last.to_square == mv.to_square
        if cap is not None and cap.piece_type != chess.PAWN and ours <= 2 and not recapture \
                and not _defended(before, mv.to_square, not us):
            found.add("hanging")
        if mv.promotion:
            found.add("promotion")
        pins0, sk0 = _lines(before, us)
        b.push(mv)
        if b.is_checkmate():
            found.add("mate")
            break
        if len(b.checkers()) >= 2:
            found.add("double_check")
        if _fork(b, mv.to_square, us):
            found.add("fork")
        pins1, sk1 = _lines(b, us)
        if pins1 - pins0:
            found.add("pin")
        if sk1 - sk0:
            found.add("skewer")
        if _discovered(before, b, mv, us):
            found.add("discovered")
        if ours <= 2 and _mate_threat(b):
            found.add("mate_threat")
        for s in _trapped(b, us):
            trapped_seen.add(s)
    gain = (_material(b, us) - _material(b, not us)) - start_diff
    if gain >= 2:
        found.add("material")
        if trapped_seen:
            found.add("trapped")
    if cp is not None and cp >= MATE_CP:
        found.add("mate")
    return [k for k in ORDER if k in found]


def trap_motifs(trap: dict) -> dict:
    """Motywy dla każdego złego ruchu pułapki (z jego linii kary) + suma."""
    per = []
    allm: list[str] = []
    for d in (trap.get("bad") or [])[:3]:
        pv = (d.get("pv") or {}).get("uci") or []
        m = detect(trap["fen"], pv, d.get("cp")) if len(pv) >= 2 else []
        per.append({"uci": d["uci"], "motifs": m})
        allm += [x for x in m if x not in allm]
    return {"bad": per, "motifs": [k for k in ORDER if k in allm]}


def result_motifs(res: dict) -> dict:
    return {"labels": LABELS, "traps": [trap_motifs(t) for t in (res.get("traps") or [])]}


# ------------------------------------------------------------------ widoczność kary

def punish_visibility(eng, fen: str, bad_uci: str, punish_uci: str | None = None,
                      deep: int = 14, max_depth: int = 12) -> dict:
    """Od jakiej głębokości płytki silnik wybiera karę (albo ruch równie dobry) po złym ruchu."""
    from .search import win_chance

    b = chess.Board(fen)
    b.push_uci(bad_uci)
    us = b.turn
    top = eng.analyse(b, depth=deep, multipv=3)
    if not top:
        return {"depth": None, "visible": None}
    best = top[0].cp_for(us)
    good = {l.move for l in top if win_chance(l.cp_for(us)) >= win_chance(best) - GOOD_MARGIN}
    if punish_uci:
        good.add(punish_uci)
    first = punish_uci or top[0].move
    mv = chess.Move.from_uci(first)
    forcing = b.is_capture(mv) or b.gives_check(mv)
    found = None
    for d in VIS_DEPTHS:
        if d > max_depth:
            break
        ls = eng.analyse(b, depth=d, multipv=1, exact=True)
        if ls and ls[0].move in good:
            found = d
            break
    return {"depth": found, "visible": found is not None and found <= VISIBLE_DEPTH,
            "forcing": forcing, "move": first, "san": b.san(mv), "good": sorted(good),
            "max_depth": max_depth}
