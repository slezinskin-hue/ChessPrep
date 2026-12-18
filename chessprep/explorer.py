"""Statystyki partii: explorer Lichess (online) + lokalny indeks bazy PGN.

Explorer Lichess wymaga tokenu (darmowy, lichess.org/account/oauth/token, bez
uprawnień). Odpowiedzi trzymamy w SQLite, żeby nie pytać dwa razy o to samo.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from urllib.parse import parse_qs, urlsplit

import chess
import requests

from .config import CONFIG, DATA_DIR
from .dbindex import GameIndex

LICHESS_BUCKETS = [0, 1000, 1200, 1400, 1600, 1800, 2000, 2200, 2500]
DEFAULT_SPEEDS = ["blitz", "rapid", "classical"]
CACHE_TTL = 30 * 24 * 3600  # statystyki zmieniają się powoli

HARD_TIMEOUT = 15  # s - po tym czasie porzucamy zapytanie do Lichess
RETRY_WAIT = 2.0   # s - przerwa przed ponowną próbą (5xx / zerwane połączenie)
EXPLORER_MOVES = 60  # tyle ruchów prosimy; krótsza lista = pełna (bez obcięcia)
OPENING_INDEX_TTL = 600  # s - indeks nazw debiutów z pamięci odpowiedzi
_LEGACY_MOVES = 20   # dawny limit - jego odpowiedzi z pamięci są dobre, gdy nie były obcięte
_HTTP_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="lichess")

_CASTLE_FIX = {"e1h1": "e1g1", "e1a1": "e1c1", "e8h8": "e8g8", "e8a8": "e8c8"}


def lichess_buckets(elo_min: int, elo_max: int) -> list[int]:
    """Przedziały Lichess (dolne granice) nachodzące na [elo_min, elo_max)."""
    out = []
    for i, lo in enumerate(LICHESS_BUCKETS):
        hi = LICHESS_BUCKETS[i + 1] if i + 1 < len(LICHESS_BUCKETS) else 4000
        if lo < elo_max and hi > elo_min:
            out.append(lo)
    return out or [LICHESS_BUCKETS[-1]]


def _pos_key(fen: str) -> str:
    """FEN bez liczników ruchów (ta sama pozycja z innej kolejności ruchów)."""
    return " ".join(fen.split(" ")[:4])


def _norm_uci(board: chess.Board, uci: str) -> str:
    if uci in _CASTLE_FIX:
        frm = chess.parse_square(uci[:2])
        if board.piece_type_at(frm) == chess.KING:
            return _CASTLE_FIX[uci]
    return uci


class LichessExplorer:
    URL = "https://explorer.lichess.org"

    def __init__(self, token: str | None = None):
        self.token = token if token is not None else CONFIG.get("lichess_token", "")
        DATA_DIR.mkdir(exist_ok=True)
        self.db = sqlite3.connect(DATA_DIR / "lichess.sqlite", check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS cache (url TEXT PRIMARY KEY, ts REAL, body TEXT)")
        self.db.commit()
        self._lock = threading.Lock()
        self._last = 0.0
        self._blocked_until = 0.0
        self.error: str | None = None
        self.session = requests.Session()
        self.stats = {"requests": 0, "cache_hits": 0, "pauses": 0, "errors": 0, "skipped_paused": 0}

    def telemetry(self) -> dict:
        return dict(self.stats)

    @property
    def enabled(self) -> bool:
        return bool(self.token)

    def _url(self, path: str, params: dict) -> str:
        return requests.Request("GET", self.URL + path, params=params).prepare().url

    def _cached(self, path: str, params: dict) -> dict | None:
        """Tylko pamięć (bez sieci) - None, gdy brak świeżego wpisu."""
        url = self._url(path, params)
        try:
            with self._lock:
                row = self.db.execute("SELECT ts, body FROM cache WHERE url=?", (url,)).fetchone()
        except sqlite3.Error:
            return None
        if row and time.time() - row[0] < CACHE_TTL:
            try:
                return json.loads(row[1])
            except ValueError:
                return None
        return None

    def _get_moves(self, path: str, params: dict) -> tuple[dict | None, int]:
        """Zapytanie z ``moves=EXPLORER_MOVES``. Gdy go nie ma w pamięci, a jest dawna
        odpowiedź z ``moves=20`` z krótszą listą (czyli pełna), używamy jej - bez
        ponownego pytania Lichess o tysiące zapamiętanych pozycji."""
        full = {**params, "moves": EXPLORER_MOVES}
        if self._cached(path, full) is None:
            old = self._cached(path, {**params, "moves": _LEGACY_MOVES})
            if old is not None and len(old.get("moves") or []) < _LEGACY_MOVES:
                self.stats["cache_hits"] += 1
                return old, EXPLORER_MOVES
        return self._get(path, full), EXPLORER_MOVES

    def _get(self, path: str, params: dict) -> dict | None:
        url = self._url(path, params)
        try:
            with self._lock:
                row = self.db.execute("SELECT ts, body FROM cache WHERE url=?", (url,)).fetchone()
        except sqlite3.Error:
            row = None
        if row and time.time() - row[0] < CACHE_TTL:
            try:
                data = json.loads(row[1])
                self.stats["cache_hits"] += 1
                return data
            except ValueError:
                pass  # uszkodzony wpis - pytamy jeszcze raz
        if not self.enabled:
            self.error = "Brak tokenu Lichess"
            return None
        if time.time() < self._blocked_until:
            self.stats["skipped_paused"] += 1
            return None  # po 429 przez minutę nie pytamy (szukanie idzie dalej bez Lichess)
        for attempt in range(2):  # jedna ponowna próba przy 5xx / zerwanym połączeniu
            if attempt:
                time.sleep(RETRY_WAIT)
            with self._lock:
                wait = 0.25 - (time.time() - self._last)  # nie zasypujemy serwera
                if wait > 0:
                    time.sleep(wait)
                # Twardy limit czasu: zdarza się, że połączenie (np. przez skaner HTTPS
                # antywirusa) zawiesza się mimo timeoutu requests - wtedy porzucamy wątek.
                self.stats["requests"] += 1
                fut = _HTTP_POOL.submit(self.session.get, url, timeout=(5, 10),
                                        headers={"Authorization": f"Bearer {self.token}"})
                try:
                    r = fut.result(timeout=HARD_TIMEOUT)
                except FutureTimeout:
                    self.error = "Lichess nie odpowiada - pauza 60 s"
                    self.stats["pauses"] += 1
                    self._blocked_until = time.time() + 60
                    self.session = requests.Session()  # nowe połączenie przy następnej próbie
                    return None
                except requests.RequestException as exc:
                    self.error = f"Błąd sieci: {exc}"
                    self.stats["errors"] += 1
                    r = None
                finally:
                    self._last = time.time()
            if r is None:  # zerwane połączenie - jeszcze raz
                self.session = requests.Session()
                continue
            if r.status_code == 429:
                self.error = "Limit zapytań Lichess - pauza 60 s"
                self.stats["pauses"] += 1
                self._blocked_until = time.time() + 60
                return None
            if r.status_code == 401:
                self.error = "Token Lichess odrzucony (401)"
                return None
            if r.status_code != 200:
                self.error = f"Lichess HTTP {r.status_code}"
                if r.status_code >= 500:
                    self.stats["errors"] += 1
                    continue  # chwilowy błąd serwera - jeszcze raz
                return None
            body = r.text
            try:
                data = json.loads(body)
            except ValueError:  # 200, ale nie JSON (np. strona błędu pośrednika) - nie zapisujemy
                self.error = "Lichess zwrócił niepoprawną odpowiedź"
                self.stats["errors"] += 1
                return None
            self.error = None
            try:
                with self._lock:
                    self.db.execute("INSERT OR REPLACE INTO cache VALUES (?,?,?)", (url, time.time(), body))
                    self.db.commit()
            except sqlite3.Error:
                pass  # pamięć odpowiedzi nie może przerwać szukania
            return data
        return None

    def _opening_index(self) -> dict[str, str]:
        """Pozycja (FEN bez liczników ruchów) -> nazwa debiutu, ze wszystkich zapamiętanych
        odpowiedzi. Budowane raz (jeden przebieg po tabeli) i odświeżane co OPENING_INDEX_TTL."""
        idx = getattr(self, "_op_idx", None)
        if idx is not None and time.time() - self._op_idx_ts < OPENING_INDEX_TTL:
            return idx
        idx = {}
        try:
            with self._lock:
                rows = self.db.execute("SELECT url, body FROM cache WHERE instr(body, '\"opening\":{') > 0").fetchall()
        except sqlite3.Error:
            rows = []
        for url, body in rows:
            try:
                fen = parse_qs(urlsplit(url).query).get("fen", [""])[0]
                op = json.loads(body).get("opening") or {}
            except ValueError:
                continue
            name = f"{op.get('eco', '')} {op.get('name', '')}".strip()
            if fen and name:
                idx[_pos_key(fen)] = name
        self._op_idx, self._op_idx_ts = idx, time.time()
        return idx

    def cached_opening(self, fen: str) -> str:
        """Nazwa debiutu (ECO + nazwa) z zapamiętanych odpowiedzi explorera - bez sieci;
        "" = brak (pozycja bez nazwy albo nie było o nią zapytania)."""
        return self._opening_index().get(_pos_key(fen), "")

    @staticmethod
    def _parse(board: chess.Board, data: dict | None, limit: int = EXPLORER_MOVES) -> dict:
        """``complete`` = False, gdy lista ruchów mogła zostać obcięta (tyle ruchów, ile
        prosiliśmy) - wtedy ruchu spoza listy nie wolno uznać za nigdy niegrany, a jedynie
        za grany rzadziej niż ``min_games`` (najrzadszy ruch z listy)."""
        if data is None:
            return {"available": False, "total": 0, "moves": [], "complete": True, "min_games": 0}
        moves = []
        for m in data.get("moves", []):
            n = m["white"] + m["draws"] + m["black"]
            moves.append({"uci": _norm_uci(board, m["uci"]), "games": n, "white": m["white"],
                          "draws": m["draws"], "black": m["black"],
                          "avg_rating": m.get("averageRating")})
        total = data.get("white", 0) + data.get("draws", 0) + data.get("black", 0)
        opening = data.get("opening") or {}
        return {"available": True, "total": total, "moves": moves,
                "complete": len(moves) < limit,
                "min_games": min((m["games"] for m in moves), default=0),
                "opening": f"{opening.get('eco', '')} {opening.get('name', '')}".strip()}

    def query(self, board: chess.Board, elo_min: int, elo_max: int,
              speeds: list[str] | None = None) -> dict:
        params = {
            "variant": "standard",
            "fen": board.fen(),
            "speeds": ",".join(speeds or DEFAULT_SPEEDS),
            "ratings": ",".join(str(b) for b in lichess_buckets(elo_min, elo_max)),
            "topGames": 0,
            "recentGames": 0,
        }
        return self._parse(board, *self._get_moves("/lichess", params))

    def masters(self, board: chess.Board) -> dict:
        return self._parse(board, *self._get_moves("/masters", {"fen": board.fen(), "topGames": 0}))

    # -------------------------------------------------- partie gracza (/player)
    PLAYER_TTL = 24 * 3600      # explorer gracza indeksuje nowe partie - pamięć krótsza
    PLAYER_TIMEOUT = 120        # s - pierwsze zapytanie o gracza czeka na indeksowanie

    def player(self, name: str, color: str, play: list[str] | None = None,
               speeds: list[str] | None = None, since: str | None = None,
               fen: str = chess.STARTING_FEN, modes: str = "rated") -> dict | None:
        """Statystyki partii gracza (``color`` = jego kolor) w pozycji ``fen`` + ``play``.

        Explorer odpowiada strumieniem NDJSON (kolejne linie = coraz pełniejsze wyniki w miarę
        indeksowania); bierzemy ostatnią niepustą linię. None = błąd (opis w ``error``)."""
        params = {"player": name, "color": color, "variant": "standard", "fen": fen,
                  "play": ",".join(play or []), "recentGames": 0, "moves": EXPLORER_MOVES}
        if speeds:
            params["speeds"] = ",".join(speeds)
        if modes:
            params["modes"] = modes
        if since:
            params["since"] = since
        url = self._url("/player", params)
        try:
            with self._lock:
                row = self.db.execute("SELECT ts, body FROM cache WHERE url=?", (url,)).fetchone()
        except sqlite3.Error:
            row = None
        if row and time.time() - row[0] < self.PLAYER_TTL:
            try:
                self.stats["cache_hits"] += 1
                return json.loads(row[1])
            except ValueError:
                pass
        if not self.enabled:
            self.error = "Brak tokenu Lichess"
            return None
        if time.time() < self._blocked_until:
            self.stats["skipped_paused"] += 1
            return None

        def fetch():
            last = None
            with self.session.get(url, timeout=(5, 60), stream=True,
                                  headers={"Authorization": f"Bearer {self.token}"}) as r:
                if r.status_code != 200:
                    return r.status_code, None
                for line in r.iter_lines(decode_unicode=True):
                    if line and line.strip():
                        last = line
            return 200, last

        with self._lock:  # tylko odstęp między zapytaniami - długiego czekania nie blokujemy
            wait = 0.25 - (time.time() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.time()
            self.stats["requests"] += 1
        fut = _HTTP_POOL.submit(fetch)
        try:
            status, body = fut.result(timeout=self.PLAYER_TIMEOUT)
        except FutureTimeout:
            self.error = "Explorer gracza nie odpowiada"
            return None
        except requests.RequestException as exc:
            self.error = f"Błąd sieci: {exc}"
            self.stats["errors"] += 1
            return None
        if status == 429:
            self.error = "Limit zapytań Lichess - pauza 60 s"
            self.stats["pauses"] += 1
            self._blocked_until = time.time() + 60
            return None
        if status == 404:
            self.error = "Nie ma takiego gracza na Lichess"
            return None
        if status != 200 or not body:
            self.error = f"Explorer gracza: HTTP {status}"
            return None
        try:
            data = json.loads(body)
        except ValueError:
            self.error = "Explorer gracza zwrócił niepoprawną odpowiedź"
            return None
        self.error = None
        try:
            with self._lock:
                self.db.execute("INSERT OR REPLACE INTO cache VALUES (?,?,?)", (url, time.time(), body))
                self.db.commit()
        except sqlite3.Error:
            pass
        return data


class Stats:
    """Wspólny dostęp do statystyk z bazy lokalnej i z Lichess."""

    def __init__(self):
        self.local = GameIndex()
        self.lichess = LichessExplorer()

    def reload_local(self) -> None:
        self.local = GameIndex()

    def release_local(self) -> None:
        """Zamyka zmapowane pliki indeksu (np. przed jego przebudową)."""
        import gc
        self.local = GameIndex("__brak_indeksu__")
        gc.collect()

    def local_query(self, board: chess.Board, elo_min: int, elo_max: int) -> dict:
        r = self.local.query(board, elo_min, elo_max)
        r["moves"] = [m.as_dict() for m in r["moves"]]
        return r

    def lichess_query(self, board: chess.Board, elo_min: int, elo_max: int,
                      speeds: list[str] | None = None, source: str = "players") -> dict:
        """source: "players" (gracze Lichess, filtr rankingu i tempa), "masters"
        (partie mistrzowskie OTB, bez filtrów) albo "both" (suma obu)."""
        parts = []
        if source in ("players", "both"):
            parts.append(self.lichess.query(board, elo_min, elo_max, speeds))
        if source in ("masters", "both"):
            parts.append(self.lichess.masters(board))
        parts = [p for p in parts if p["available"]]
        if not parts:
            return {"available": False, "total": 0, "moves": [], "source": source,
                    "complete": True, "min_games": 0}
        if len(parts) == 1:
            return {**parts[0], "source": source}
        merged: dict[str, dict] = {}
        for p in parts:
            for m in p["moves"]:
                t = merged.setdefault(m["uci"], {"uci": m["uci"], "games": 0, "white": 0, "draws": 0,
                                                 "black": 0, "avg_rating": None})
                for k in ("games", "white", "draws", "black"):
                    t[k] += m[k]
        moves = sorted(merged.values(), key=lambda m: -m["games"])
        cut = [p for p in parts if not p.get("complete", True)]
        # ruch spoza połączonej listy: w każdym obciętym źródle grany rzadziej niż jego
        # najrzadszy ruch, w pełnym - wcale; stąd górna granica = suma po obciętych
        min_games = (sum(p.get("min_games", 0) for p in cut) if cut
                     else min((m["games"] for m in moves), default=0))
        return {"available": True, "total": sum(p["total"] for p in parts), "moves": moves,
                "complete": not cut, "min_games": min_games,
                "opening": next((p["opening"] for p in parts if p.get("opening")), ""), "source": source}


_shared: Stats | None = None


def shared() -> Stats:
    global _shared
    if _shared is None:
        _shared = Stats()
    return _shared
