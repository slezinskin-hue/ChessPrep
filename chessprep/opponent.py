"""Przygotowanie pod konkretnego przeciwnika.

Pobieramy partie gracza (Lichess, chess.com albo z lokalnej bazy PGN po nazwisku) i budujemy
jego "książkę": dla każdej pozycji, w której on był na ruchu (pierwsze ``MAX_PLIES``
półruchów), ile razy do niej doszedł, jakie ruchy grał i jaki miał po nich wynik.

W szukaniu (``search.HumanPolicy``) jego własne ruchy mieszamy z ogólnym modelem:
waga jego statystyk = n / (n + 3), gdzie n to liczba jego partii z tą pozycją.

Filtry przy wczytywaniu: tempo partii (``speeds``: bullet/blitz/rapid/classical/correspondence,
rozpoznawane z nagłówka TimeControl albo z API), data od (``since``, "RRRR-MM") i waga świeżości:
partia sprzed ``half_life`` dni liczy się w rozkładzie ruchów (``Book.dist``) w połowie. Liczby
partii (n, "wpadł N×") zostają prawdziwe, bez wag.

Książka (format 2) ma też ``against``: ruchy grane PRZECIW przeciwnikowi (pozycje, w których był
na ruchu jego rywal) - z nich da się odtworzyć drogi od pozycji startowej (dossier przeciwnika).

Źródło "lichess_explorer": zamiast pobierać tysiące partii pytamy explorer Lichess
(``/player``) o drzewo debiutów gracza (tylko pierwsze ``EXPLORER_PLIES`` półruchów).

Książki zapisują się w ``data/opponents/<źródło>-<nick>.json``.
"""
from __future__ import annotations

import io
import json
import re
import threading
import time
from pathlib import Path

import chess
import chess.pgn
import requests

from .config import CONFIG, DATA_DIR

DIR = DATA_DIR / "opponents"
MAX_PLIES = 40
HEADERS = {"User-Agent": "ChessPrep (github.com/slezinskin-hue/ChessPrep)"}
SOURCES = {"lichess": "Lichess", "chesscom": "chess.com", "local": "baza lokalna",
           "lichess_explorer": "Lichess (explorer)"}
SPEEDS = ["bullet", "blitz", "rapid", "classical", "correspondence"]
HALF_LIFE = 365          # dni: domyślna waga świeżości (partia sprzed roku = pół partii)
EXPLORER_PLIES = 16      # explorer /player: tyle półruchów drzewa debiutów
EXPLORER_QUERIES = 120   # najwyżej tyle zapytań na kolor
EXPLORER_MIN_GAMES = 2   # gałęzie z mniejszą liczbą partii pomijamy


def speed_of(tc: str | None) -> str | None:
    """Tempo z nagłówka TimeControl ("180+2", "600", "1/86400", "-") wg progów Lichess
    (szacowany czas = baza + 40 × dodatek); None = nie wiadomo."""
    if not tc or tc in ("?", ""):
        return None
    if tc == "-" or tc.startswith("1/"):
        return "correspondence"
    m = re.match(r"^(\d+)(?:\+(\d+))?", tc.split(":")[0])
    if not m:
        return None
    est = int(m.group(1)) + 40 * int(m.group(2) or 0)
    if est < 180:
        return "bullet"
    if est < 480:
        return "blitz"
    if est < 1500:
        return "rapid"
    return "classical"


def game_date(headers) -> time.struct_time | None:
    for k in ("UTCDate", "Date", "EndDate"):
        v = headers.get(k, "")
        m = re.match(r"^(\d{4})\.(\d{2})\.(\d{2})", v)
        if m and "?" not in v[:10]:
            try:
                return time.strptime(m.group(0), "%Y.%m.%d")
            except ValueError:
                continue
    return None


def recency_weight(date: time.struct_time | None, half_life: float, now: float | None = None) -> float:
    if not half_life or date is None:
        return 1.0
    age = max(0.0, ((now or time.time()) - time.mktime(date)) / 86400)
    return 0.5 ** (age / half_life)


def _since_ok(date: time.struct_time | None, since: str | None) -> bool:
    """``since`` = "RRRR-MM" albo "RRRR"; partie bez daty zostają."""
    if not since or date is None:
        return True
    y, _, mth = since.partition("-")
    return (date.tm_year, date.tm_mon) >= (int(y), int(mth or 1))


def _slug(name: str) -> str:
    s = re.sub(r"[^\w.-]+", "_", name.strip().lower())
    return re.sub(r"\.{2,}", ".", s)[:60] or "gracz"


def book_key(source: str, name: str) -> str:
    return f"{source}-{_slug(name)}"


KEY_RE = re.compile(r"^[a-z]+-[\w.-]+$")


def valid_key(key: str | None) -> bool:
    """Klucz książki ma postać ``źródło-nick`` - bez ukośników i ``..`` (nie wyjdzie poza folder)."""
    return bool(key and KEY_RE.match(key)) and ".." not in key


def _path(key: str) -> Path:
    if not valid_key(key):
        raise ValueError("Zły klucz przeciwnika")
    return DIR / f"{key}.json"


class Book:
    """Pozycje, w których przeciwnik był na ruchu: epd -> [n, {uci: [ile, suma wyników]}]."""

    def __init__(self, meta: dict, positions: dict, against: dict | None = None):
        self.meta = meta
        self.pos = positions
        self._against = against or {}

    @property
    def key(self) -> str:
        return self.meta["key"]

    def at(self, board: chess.Board) -> tuple[int, dict[str, list]]:
        e = self.pos.get(board.epd())
        return (e[0], e[1]) if e else (0, {})

    @property
    def against(self) -> dict:
        """Ruchy rywali przeciwnika: epd -> {uci: ile} (puste w starych książkach)."""
        return self._against

    def dist(self, board: chess.Board) -> tuple[int, dict[str, float]]:
        """Rozkład jego ruchów; z wagą świeżości (3. pole), gdy książka ją ma."""
        n, moves = self.at(board)
        w = {u: (m[2] if len(m) > 2 else m[0]) for u, m in moves.items()}
        tot = sum(w.values())
        if not tot:
            return n, {}
        return n, {u: v / tot for u, v in w.items()}

    def info(self, board: chess.Board, bad: set[str] | None = None) -> dict | None:
        """Co przeciwnik robił w tej pozycji (do karty pułapki)."""
        n, moves = self.at(board)
        if not n:
            return None
        out = {"reached": n, "moves": []}
        for u, (cnt, score) in sorted(moves.items(), key=lambda kv: -kv[1][0])[:5]:
            try:
                san = board.san(chess.Move.from_uci(u))
            except ValueError:
                continue
            out["moves"].append({"uci": u, "san": san, "n": cnt, "score": round(score / cnt, 2) if cnt else None,
                                 "bad": bool(bad and u in bad)})
        if bad is not None:
            out["fell"] = sum(m[0] for u, m in moves.items() if u in bad)
        return out


def _add_game(pos: dict, game: chess.pgn.Game, color: chess.Color, weight: float = 1.0,
              against: dict | None = None) -> bool:
    res = game.headers.get("Result", "*")
    score = {"1-0": 1.0, "0-1": 0.0, "1/2-1/2": 0.5}.get(res)
    if score is not None and color == chess.BLACK:
        score = 1 - score
    board = game.board()
    if board.chess960 or game.headers.get("Variant", "Standard").lower() not in ("standard", "", "from position"):
        return False
    for ply, mv in enumerate(game.mainline_moves()):
        if ply >= MAX_PLIES:
            break
        if board.turn == color:
            e = pos.setdefault(board.epd(), [0, {}])
            e[0] += 1
            m = e[1].setdefault(mv.uci(), [0, 0.0, 0.0])
            m[0] += 1
            m[1] += score if score is not None else 0.5
            m[2] = round(m[2] + weight, 4)
        elif against is not None:
            a = against.setdefault(board.epd(), {})
            a[mv.uci()] = a.get(mv.uci(), 0) + 1
        board.push(mv)
    return True


def _norm(name: str) -> str:
    return re.sub(r"\s+", " ", name.strip().casefold())


class Loader:
    """Wczytywanie partii w tle (jedno naraz)."""

    def __init__(self):
        self.running = False
        self.progress: float | None = None
        self.message = ""
        self.error: str | None = None
        self.last_key: str | None = None
        self._books: dict[str, Book] = {}
        self._lock = threading.Lock()

    # -------------------------------------------------- dostęp do książek
    def list(self) -> list[dict]:
        out = []
        if DIR.exists():
            for f in sorted(DIR.glob("*.json"), key=lambda f: -f.stat().st_mtime):
                try:
                    with open(f, encoding="utf-8") as fh:
                        head = json.loads(fh.read()).get("meta", {})
                    out.append(head)
                except (OSError, json.JSONDecodeError):
                    continue
        return out

    def get(self, key: str | None) -> Book | None:
        if not valid_key(key):
            return None
        b = self._books.get(key)
        if b is None and _path(key).exists():
            try:
                d = json.loads(_path(key).read_text(encoding="utf-8"))
                b = Book(d["meta"], d["positions"], d.get("against"))
                self._books[key] = b
            except (OSError, json.JSONDecodeError, KeyError):
                return None
        return b

    def delete(self, key: str) -> None:
        if not valid_key(key):
            raise ValueError("Zły klucz przeciwnika")
        self._books.pop(key, None)
        p = _path(key)
        if p.exists():
            p.unlink()

    def status(self) -> dict:
        return {"running": self.running, "progress": self.progress, "message": self.message,
                "error": self.error, "last": self.get(self.last_key).meta if self.last_key and self.get(self.last_key) else None}

    # -------------------------------------------------- wczytywanie
    def start(self, source: str, name: str, max_games: int = 2000, speeds: list[str] | None = None,
              since: str | None = None, half_life: float | None = HALF_LIFE) -> None:
        """``speeds`` - tylko te tempa (None = wszystkie); ``since`` - "RRRR-MM" (od tego miesiąca);
        ``half_life`` - dni, po których partia waży połowę (0/None = bez wagi)."""
        if source not in SOURCES:
            raise ValueError("Nieznane źródło")
        speeds = [x for x in (speeds or []) if x in SPEEDS] or None
        if speeds and len(speeds) == len(SPEEDS):
            speeds = None
        if since and not re.match(r"^\d{4}(-\d{2})?$", since):
            raise ValueError("Data od: RRRR albo RRRR-MM")
        flt = {"speeds": speeds, "since": since or None, "half_life": float(half_life or 0)}
        name = name.strip()
        if not name:
            raise ValueError("Podaj nick albo nazwisko gracza")
        with self._lock:
            if self.running:
                raise RuntimeError("Trwa wczytywanie innego gracza")
            self.running, self.progress, self.error = True, 0.0, None
            self.message = "start…"
        threading.Thread(target=self._run, args=(source, name, max_games, flt), daemon=True).start()

    def _run(self, source: str, name: str, max_games: int, flt: dict | None = None) -> None:
        flt = flt or {"speeds": None, "since": None, "half_life": 0.0}
        pos: dict = {}
        against: dict = {}
        counts = {"white": 0, "black": 0}
        skipped = 0
        try:
            if source == "lichess_explorer":
                counts = self._explorer_book(name, flt, pos, against)
            else:
                self._flt = flt
                games = {"lichess": self._lichess, "chesscom": self._chesscom, "local": self._local}[source](name, max_games)
                target = _norm(name)
                now = time.time()
                for g in games:
                    w, b = _norm(g.headers.get("White", "")), _norm(g.headers.get("Black", ""))
                    color = chess.WHITE if w == target else chess.BLACK if b == target else None
                    if color is None:
                        continue
                    date = game_date(g.headers)
                    sp = speed_of(g.headers.get("TimeControl"))
                    if (flt["speeds"] and sp is not None and sp not in flt["speeds"]) or not _since_ok(date, flt["since"]):
                        skipped += 1
                        continue
                    if _add_game(pos, g, color, recency_weight(date, flt["half_life"], now), against):
                        counts["white" if color == chess.WHITE else "black"] += 1
            total = counts["white"] + counts["black"]
            if not total:
                raise RuntimeError("Nie znaleziono partii tego gracza" + (" (z wybranymi filtrami)" if skipped else ""))
            key = book_key(source, name)
            meta = {"key": key, "source": source, "source_label": SOURCES[source], "name": name,
                    "games": total, **counts, "positions": len(pos), "date": time.strftime("%Y-%m-%d %H:%M"),
                    "speeds": flt["speeds"], "since": flt["since"], "half_life": flt["half_life"],
                    "skipped": skipped, "format": 2}
            DIR.mkdir(parents=True, exist_ok=True)
            tmp = _path(key).with_suffix(".tmp")
            tmp.write_text(json.dumps({"meta": meta, "positions": pos, "against": against}), encoding="utf-8")
            tmp.replace(_path(key))
            self._books[key] = Book(meta, pos, against)
            self.last_key = key
            self.message = f"Wczytano {total} partii ({counts['white']} białymi, {counts['black']} czarnymi)"
        except Exception as exc:
            self.error = f"{exc}"
            self.message = ""
        finally:
            self.running = False
            self.progress = None

    @staticmethod
    def _read_pgns(text: str):
        f = io.StringIO(text)
        while True:
            try:
                g = chess.pgn.read_game(f)
            except Exception:
                continue
            if g is None:
                return
            yield g

    def _lichess(self, name: str, max_games: int):
        token = CONFIG.get("lichess_token", "")
        headers = {**HEADERS, "Accept": "application/x-chess-pgn"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        url = f"https://lichess.org/api/games/user/{requests.utils.quote(name)}"
        flt = getattr(self, "_flt", None) or {}
        params = {"max": max_games, "moves": "true", "tags": "true", "clocks": "false", "evals": "false",
                  "opening": "false", "perfType": ",".join(flt.get("speeds") or SPEEDS)}
        if flt.get("since"):
            y, _, mth = flt["since"].partition("-")
            params["since"] = int(time.mktime((int(y), int(mth or 1), 1, 0, 0, 0, 0, 0, -1)) * 1000)
        self.message = "pobieram partie z Lichess…"
        with requests.get(url, params=params, headers=headers, stream=True, timeout=(10, 60)) as r:
            if r.status_code == 404:
                raise RuntimeError("Nie ma takiego gracza na Lichess")
            if r.status_code != 200:
                raise RuntimeError(f"Lichess HTTP {r.status_code}")
            buf, n = [], 0
            for line in r.iter_lines(decode_unicode=True):
                line = line or ""
                if line.startswith("[Event ") and buf:
                    n += 1
                    if n % 50 == 0:
                        self.message = f"pobrano {n} partii z Lichess…"
                        self.progress = min(0.99, n / max_games)
                    yield from self._read_pgns("\n".join(buf))
                    buf = []
                buf.append(line)
            if buf:
                yield from self._read_pgns("\n".join(buf))

    def _chesscom(self, name: str, max_games: int):
        base = f"https://api.chess.com/pub/player/{requests.utils.quote(name.lower())}/games/archives"
        r = requests.get(base, headers=HEADERS, timeout=(10, 30))
        if r.status_code == 404:
            raise RuntimeError("Nie ma takiego gracza na chess.com")
        if r.status_code != 200:
            raise RuntimeError(f"chess.com HTTP {r.status_code}")
        archives = r.json().get("archives", [])[::-1]  # od najnowszych
        flt = getattr(self, "_flt", None) or {}
        if flt.get("since"):  # adresy archiwów kończą się na /RRRR/MM
            y, _, mth = flt["since"].partition("-")
            lim = (int(y), int(mth or 1))
            archives = [a for a in archives if tuple(int(x) for x in a.rstrip("/").split("/")[-2:]) >= lim]
        tc_map = {"daily": "correspondence"}
        n = 0
        for i, url in enumerate(archives):
            if n >= max_games:
                break
            self.message = f"pobieram partie z chess.com ({i + 1}/{len(archives)} mies.)…"
            self.progress = min(0.99, n / max_games)
            rr = requests.get(url, headers=HEADERS, timeout=(10, 60))
            if rr.status_code != 200:
                continue
            for g in rr.json().get("games", []):
                if g.get("rules") != "chess" or not g.get("pgn"):
                    continue
                tc = tc_map.get(g.get("time_class"), g.get("time_class"))
                if flt.get("speeds") and tc and tc not in flt["speeds"]:
                    continue
                for game in self._read_pgns(g["pgn"]):
                    n += 1
                    yield game
                if n >= max_games:
                    break
            time.sleep(0.2)

    def _local(self, name: str, max_games: int):
        from . import databases
        pgn = databases.active_pgn()
        if not pgn or not Path(pgn).exists():
            raise RuntimeError("Nie wybrano lokalnej bazy PGN")
        size = Path(pgn).stat().st_size
        target = _norm(name)
        tag = re.compile(r'^\[(White|Black) "(.*)"\]')
        done = 0
        n = 0
        buf: list[str] = []
        match = False
        lines = 0
        self.message = "przeszukuję bazę…"
        with open(pgn, "rb") as f:
            for raw in f:
                done += len(raw)
                lines += 1
                if lines % 500_000 == 0:
                    self.progress = done / size
                    self.message = f"przeszukuję bazę… {done * 100 // size}% · znaleziono {n} partii"
                if raw.startswith(b"[Event "):
                    if match and buf:
                        n += 1
                        yield from self._read_pgns("".join(buf))
                        if n >= max_games:
                            return
                    buf, match = [], False
                line = raw.decode("utf-8", "replace")
                if not match and line.startswith(("[White ", "[Black ")):
                    m = tag.match(line)
                    if m and _norm(m.group(2)) == target:
                        match = True
                buf.append(line)
            if match and buf:
                yield from self._read_pgns("".join(buf))


    def _explorer_book(self, name: str, flt: dict, pos: dict, against: dict) -> dict:
        """Drzewo debiutów gracza z explorera Lichess (/player), dla obu kolorów: od najczęstszych
        gałęzi, najwyżej ``EXPLORER_QUERIES`` zapytań na kolor. Wagi świeżości tu nie ma
        (explorer daje tylko sumy) - zamiast niej filtr ``since``."""
        import heapq

        from . import explorer as explorer_mod
        lx = explorer_mod.shared().lichess
        if not lx.enabled:
            raise RuntimeError("Explorer Lichess wymaga tokenu (Ustawienia)")
        counts = {"white": 0, "black": 0}
        for ci, color in enumerate((chess.WHITE, chess.BLACK)):
            cname = "white" if color == chess.WHITE else "black"
            heap = [(0, 0, [])]  # (-liczba partii, licznik, droga UCI)
            seen: set[str] = set()
            q = 0
            tick = 0
            while heap and q < EXPLORER_QUERIES:
                _, _, path = heapq.heappop(heap)
                board = chess.Board()
                for u in path:
                    board.push_uci(u)
                epd = board.epd()
                if epd in seen:
                    continue
                seen.add(epd)
                q += 1
                self.message = f"explorer Lichess: {cname}, zapytanie {q}/{EXPLORER_QUERIES}…"
                self.progress = min(0.99, (ci + q / EXPLORER_QUERIES) / 2)
                data = lx.player(name, cname, path, flt.get("speeds"), flt.get("since"))
                if data is None:
                    if q == 1:
                        raise RuntimeError(lx.error or "Explorer Lichess nie odpowiada")
                    continue
                total = data.get("white", 0) + data.get("draws", 0) + data.get("black", 0)
                if not path:
                    counts[cname] = total
                mine = board.turn == color
                for m in data.get("moves", []):
                    n = m.get("white", 0) + m.get("draws", 0) + m.get("black", 0)
                    if not n:
                        continue
                    uci = explorer_mod._norm_uci(board, m["uci"])
                    if mine:
                        e = pos.setdefault(epd, [0, {}])
                        e[0] = total
                        wins = m.get("white", 0) if color == chess.WHITE else m.get("black", 0)
                        e[1][uci] = [n, wins + 0.5 * m.get("draws", 0), float(n)]
                    else:
                        against.setdefault(epd, {})[uci] = n
                    if len(path) + 1 < EXPLORER_PLIES and n >= EXPLORER_MIN_GAMES:
                        tick += 1
                        heapq.heappush(heap, (-n, tick, path + [uci]))
        return counts


_shared: Loader | None = None


def shared() -> Loader:
    global _shared
    if _shared is None:
        _shared = Loader()
    return _shared
