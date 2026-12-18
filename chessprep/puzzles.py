"""Baza zadań Lichess (database.lichess.org/#puzzles) jako potwierdzenie pułapek.

W pliku ``lichess_db_puzzle.csv(.zst)`` każde zadanie ma FEN = pozycję PRZED ruchem przeciwnika
i ``Moves[0]`` = ten ruch (błąd, po którym zaczyna się zadanie). Pułapka (pozycja + zły ruch
przeciwnika) pasuje więc do zadania, gdy zgadza się pozycja (EPD, bez liczników ruchów) i ruch.

Import (uruchamia użytkownik, plik pobiera sam) idzie strumieniowo do ``data/puzzles.sqlite``:
tylko zadania z pozycji do ``MAX_FULLMOVE`` ruchu (debiut i wczesna gra środkowa), klucz =
64-bitowy skrót (EPD + ruch). Do tego tabela ``tags``: tagi debiutów z liczbą zadań i średnią
trudnością (punkty startu bogate w zadania).

Plik .zst czytamy pakietem ``zstandard``, ``backports.zstd`` albo ``pyzstd`` (który jest
zainstalowany); bez nich trzeba plik rozpakować (np. 7-Zip) i wskazać .csv.
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
import sqlite3
import threading
import time
from collections import Counter
from pathlib import Path

import chess

from .config import DATA_DIR

DB_PATH = DATA_DIR / "puzzles.sqlite"
MAX_FULLMOVE = 40        # zadania z późniejszych pozycji pomijamy (pułapki są w debiucie)
BATCH = 20000
URL = "https://database.lichess.org/#puzzles"

THEMES_PL = {
    "fork": "widełki", "pin": "związanie", "skewer": "szpila", "discoveredAttack": "odsłonięcie",
    "doubleCheck": "podwójny szach", "hangingPiece": "wisząca figura", "trappedPiece": "złapana figura",
    "mate": "mat", "mateIn1": "mat w 1", "mateIn2": "mat w 2", "mateIn3": "mat w 3", "mateIn4": "mat w 4",
    "mateIn5": "mat w 5+", "sacrifice": "poświęcenie", "deflection": "odciągnięcie", "attraction": "przyciągnięcie",
    "clearance": "zwolnienie pola", "interference": "przesłonięcie", "intermezzo": "ruch pośredni",
    "kingsideAttack": "atak na króla", "queensideAttack": "atak na skrzydle hetmańskim",
    "advantage": "przewaga", "crushing": "miażdżąca przewaga", "equality": "wyrównanie",
    "short": "krótkie", "long": "długie", "veryLong": "bardzo długie", "oneMove": "jeden ruch",
    "opening": "debiut", "middlegame": "gra środkowa", "endgame": "końcówka",
    "promotion": "promocja", "underPromotion": "podpromocja", "exposedKing": "odsłonięty król",
    "quietMove": "cichy ruch", "defensiveMove": "ruch obronny", "zugzwang": "zugzwang",
    "capturingDefender": "bicie obrońcy", "xRayAttack": "rentgen", "backRankMate": "mat na ostatniej linii",
    "smotheredMate": "mat zduszony", "master": "partia mistrzowska", "masterVsMaster": "mistrz vs mistrz",
    "superGM": "super-arcymistrz", "advancedPawn": "zaawansowany pion", "attackingF2F7": "atak na f2/f7",
    "castling": "roszada", "enPassant": "bicie w przelocie",
}


def key_of(epd: str, uci: str) -> int:
    """64-bitowy skrót (ze znakiem, jak INTEGER w SQLite) pozycji EPD i ruchu UCI."""
    h = hashlib.blake2b(f"{epd} {uci}".encode(), digest_size=8).digest()
    return int.from_bytes(h, "big", signed=True)


def epd_of(fen: str) -> str:
    """EPD jak ``chess.Board.epd()`` (pole bicia w przelocie tylko, gdy bicie jest możliwe)."""
    parts = fen.split(" ")
    if len(parts) >= 4 and parts[3] != "-":
        try:
            return chess.Board(fen).epd()
        except ValueError:
            pass
    return " ".join(parts[:4])


def _zst_reader(raw):
    """Strumień rozpakowanych bajtów z pliku .zst (pierwszy dostępny pakiet)."""
    try:
        import zstandard
        return zstandard.ZstdDecompressor().stream_reader(raw)
    except ImportError:
        pass
    try:
        from backports.zstd import ZstdFile
        return ZstdFile(raw)
    except ImportError:
        pass
    try:
        import pyzstd
        return pyzstd.ZstdFile(raw)
    except ImportError:
        pass
    raise RuntimeError("Brak pakietu do plików .zst (zstandard / pyzstd). Rozpakuj plik "
                       "(np. 7-Zip) i wskaż lichess_db_puzzle.csv albo zainstaluj: "
                       ".venv\\Scripts\\python -m pip install zstandard")


def zst_supported() -> bool:
    try:
        _zst_reader(io.BytesIO(b""))
        return True
    except RuntimeError:
        return False
    except Exception:  # noqa: BLE001 - pakiet jest, tylko pusty strumień
        return True


def opening_tag(name: str) -> str:
    """Nazwa debiutu ("C05 French Defense: Tarrasch Variation") -> tag Lichess
    ("French_Defense_Tarrasch_Variation")."""
    name = re.sub(r"^[A-E]\d\d\s+", "", name.strip())
    name = name.replace("'", "")
    return re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_")


def family_tag(name: str) -> str:
    return opening_tag(re.sub(r"^[A-E]\d\d\s+", "", name.strip()).split(":")[0])


class PuzzleDB:
    def __init__(self, path: Path = DB_PATH):
        self.path = Path(path)
        self._db: sqlite3.Connection | None = None
        self._lock = threading.Lock()
        self.running = False
        self.progress: float | None = None
        self.message = ""
        self.error: str | None = None
        self._cancel = threading.Event()

    # -------------------------------------------------- dostęp
    def _conn(self) -> sqlite3.Connection | None:
        if self._db is None and self.path.exists() and not self.running:
            try:
                db = sqlite3.connect(self.path, check_same_thread=False)
                db.execute("SELECT 1 FROM puzzles LIMIT 1")
                self._db = db
            except sqlite3.Error:
                return None
        return self._db

    @property
    def available(self) -> bool:
        return self._conn() is not None

    def info(self) -> dict:
        out = {"available": False, "running": self.running, "progress": self.progress,
               "message": self.message, "error": self.error, "zst": zst_supported(), "url": URL,
               "max_fullmove": MAX_FULLMOVE}
        db = self._conn()
        if db is not None:
            with self._lock:
                meta = dict(db.execute("SELECT k, v FROM meta").fetchall())
            out.update({"available": True, "count": int(meta.get("count", 0)), "file": meta.get("file", ""),
                        "date": meta.get("date", ""), "total": int(meta.get("total", 0))})
        return out

    def lookup(self, epd: str, uci: str, limit: int = 3) -> dict | None:
        """Zadania zaczynające się od ruchu ``uci`` w pozycji ``epd`` (None = brak bazy)."""
        db = self._conn()
        if db is None:
            return None
        with self._lock:
            rows = db.execute("SELECT id, rating, pop, plays, themes, openings FROM puzzles WHERE k=? "
                              "ORDER BY plays DESC", (key_of(epd, uci),)).fetchall()
        if not rows:
            return {"n": 0}
        themes = Counter(t for r in rows for t in (r[4] or "").split())
        for generic in ("opening", "middlegame", "endgame", "short", "long", "veryLong", "oneMove",
                        "advantage", "crushing", "master", "masterVsMaster", "superGM"):
            themes.pop(generic, None)
        return {"n": len(rows), "rating": round(sum(r[1] for r in rows) / len(rows)),
                "rating_min": min(r[1] for r in rows), "rating_max": max(r[1] for r in rows),
                "plays": sum(r[3] for r in rows),
                "themes": [{"code": t, "pl": THEMES_PL.get(t, t), "n": c} for t, c in themes.most_common(4)],
                "openings": sorted({o for r in rows for o in (r[5] or "").split()})[:3],
                "ids": [{"id": r[0], "rating": r[1], "plays": r[3]} for r in rows[:limit]]}

    def tags(self, prefix: str = "", limit: int = 20) -> list[dict]:
        db = self._conn()
        if db is None:
            return []
        with self._lock:
            rows = db.execute("SELECT tag, n, rating_sum FROM tags WHERE tag LIKE ? ESCAPE '\\' "
                              "ORDER BY n DESC LIMIT ?",
                              (prefix.replace("_", "\\_") + "%", limit)).fetchall()
        return [{"tag": t, "name": t.replace("_", " "), "n": n, "rating": round(rs / n) if n else None}
                for t, n, rs in rows]

    # -------------------------------------------------- import
    def start_import(self, path: str) -> None:
        p = Path(path.strip().strip('"'))
        if not p.is_file():
            raise FileNotFoundError(str(p))
        if p.suffix.lower() == ".zst":
            _zst_reader(io.BytesIO(b""))  # brak pakietu -> RuntimeError z instrukcją
        with self._lock:
            if self.running:
                raise RuntimeError("Import już trwa")
            self.running, self.progress, self.error = True, 0.0, None
            self.message = "start…"
            self._cancel.clear()
        threading.Thread(target=self._import, args=(p,), daemon=True).start()

    def cancel(self) -> None:
        self._cancel.set()

    def _import(self, src: Path) -> None:
        tmp = self.path.with_suffix(".tmp")
        try:
            if self._db is not None:
                self._db.close()
                self._db = None
            if tmp.exists():
                tmp.unlink()
            count, total = import_csv(src, tmp, progress=self._progress, cancel=self._cancel)
            tmp.replace(self.path)
            self.message = f"Zaimportowano {count:,} zadań (z {total:,}; tylko do {MAX_FULLMOVE}. ruchu)".replace(",", " ")
        except Exception as exc:  # noqa: BLE001
            self.error = str(exc)
            self.message = ""
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
        finally:
            self.running = False
            self.progress = None

    def _progress(self, frac: float, count: int, total: int) -> None:
        self.progress = frac
        self.message = f"import… {frac * 100:.0f}% · {count:,} zadań z {total:,}".replace(",", " ")


def import_csv(src: Path, dst: Path, progress=None, cancel: threading.Event | None = None,
               max_fullmove: int = MAX_FULLMOVE) -> tuple[int, int]:
    """Plik CSV zadań (zwykły albo .zst) -> baza SQLite ``dst``. Zwraca (zapisane, wszystkie)."""
    size = src.stat().st_size or 1
    db = sqlite3.connect(dst)
    db.executescript("""
        PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;
        CREATE TABLE puzzles (k INTEGER, id TEXT, rating INTEGER, pop INTEGER, plays INTEGER,
                              themes TEXT, openings TEXT);
        CREATE TABLE tags (tag TEXT PRIMARY KEY, n INTEGER, rating_sum INTEGER);
        CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT);
    """)
    tags: dict[str, list[int]] = {}
    count = total = 0
    with open(src, "rb") as raw:
        stream = _zst_reader(raw) if src.suffix.lower() == ".zst" else raw
        text = io.TextIOWrapper(stream, encoding="utf-8", newline="")
        reader = csv.reader(text)
        header = next(reader, None) or []
        col = {name: i for i, name in enumerate(header)}
        need = ("PuzzleId", "FEN", "Moves", "Rating")
        if not all(c in col for c in need):
            raise RuntimeError("To nie jest plik zadań Lichess (brak kolumn PuzzleId, FEN, Moves, Rating)")
        get = lambda row, name: row[col[name]] if name in col and col[name] < len(row) else ""  # noqa: E731
        batch = []
        for row in reader:
            total += 1
            try:
                fen = row[col["FEN"]]
                rating = int(get(row, "Rating") or 0)
                ops = get(row, "OpeningTags")
                for t in ops.split():
                    e = tags.setdefault(t, [0, 0])
                    e[0] += 1
                    e[1] += rating
                parts = fen.split(" ")
                if len(parts) < 6 or int(parts[5]) > max_fullmove:
                    continue
                first = row[col["Moves"]].split(" ", 1)[0]
                batch.append((key_of(epd_of(fen), first), row[col["PuzzleId"]], rating,
                              int(get(row, "Popularity") or 0), int(get(row, "NbPlays") or 0),
                              get(row, "Themes"), ops))
            except (ValueError, IndexError):
                continue
            if len(batch) >= BATCH:
                db.executemany("INSERT INTO puzzles VALUES (?,?,?,?,?,?,?)", batch)
                count += len(batch)
                batch = []
                if progress:
                    progress(min(0.99, raw.tell() / size), count, total)
                if cancel is not None and cancel.is_set():
                    db.close()
                    raise RuntimeError("Import przerwany")
        if batch:
            db.executemany("INSERT INTO puzzles VALUES (?,?,?,?,?,?,?)", batch)
            count += len(batch)
    if progress:
        progress(0.99, count, total)
    db.executemany("INSERT INTO tags VALUES (?,?,?)", [(t, n, s) for t, (n, s) in tags.items()])
    db.executemany("INSERT INTO meta VALUES (?,?)", [("count", str(count)), ("total", str(total)),
                                                     ("file", src.name), ("date", time.strftime("%Y-%m-%d %H:%M"))])
    db.execute("CREATE INDEX ix_k ON puzzles (k)")
    db.commit()
    db.close()
    return count, total


def bad_moves_of(item: dict) -> list[dict]:
    return (item.get("bad") or [])[:3]


def match_result(pdb: PuzzleDB, res: dict) -> dict:
    """Dopasowanie pułapek (i momentów trudnych linii) wyniku do zadań."""
    if not pdb.available:
        return {"available": False}
    traps = []
    for i, t in enumerate(res.get("traps") or []):
        epd = epd_of(t["fen"])
        hits = []
        for d in bad_moves_of(t):
            r = pdb.lookup(epd, d["uci"])
            if r and r["n"]:
                hits.append({"uci": d["uci"], "san": d.get("san", d["uci"]), **r})
        if hits:
            traps.append({"i": i, "bad": hits})
    hard = []
    for i, h in enumerate(res.get("hard_lines") or []):
        for j, m in enumerate(h.get("moments") or []):
            epd = epd_of(m["fen"])
            for d in bad_moves_of(m):
                r = pdb.lookup(epd, d["uci"])
                if r and r["n"]:
                    hard.append({"i": i, "m": j, "uci": d["uci"], "san": d.get("san", d["uci"]), **r})
    return {"available": True, "traps": traps, "hard": hard}


_shared: PuzzleDB | None = None


def shared() -> PuzzleDB:
    global _shared
    if _shared is None:
        _shared = PuzzleDB()
    return _shared
