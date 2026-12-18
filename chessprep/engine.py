"""Stockfish przez UCI (python-chess) + trwała pamięć ocen w SQLite.

Wszystkie oceny zwracamy z perspektywy BIAŁYCH (UCI podaje je z perspektywy
strony na ruchu - tu to ujednolicamy). Oprócz centypionów bierzemy też WDL
(promile wygranej/remisu/przegranej), z którego liczymy "oczekiwany wynik"
(expected score, 0..1) - to lepsza miara wagi błędu niż same centypiony.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import statistics
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

import chess
import chess.engine

from . import config as config_mod
from . import hardware
from .config import CONFIG, DATA_DIR, ROOT

MATE_CP = 100_000
# bez migającego okna konsoli silnika na Windows (gdy aplikacja działa bez konsoli)
_NO_WINDOW = {"creationflags": 0x08000000} if __import__("os").name == "nt" else {}


@dataclass
class Line:
    move: str                 # UCI pierwszego ruchu
    cp: int                   # ocena z perspektywy białych (mat -> +-MATE_CP)
    mate: int | None          # mat w N (dodatnie = białe matują), z perspektywy białych
    wdl: tuple[int, int, int]  # promile (wygrana białych, remis, wygrana czarnych)
    pv: list[str] = field(default_factory=list)
    depth: int = 0

    def es(self, color: chess.Color) -> float:
        """Oczekiwany wynik (0..1) dla podanego koloru."""
        w, d, l = self.wdl
        s = (w + d / 2) / 1000
        return s if color == chess.WHITE else 1 - s

    def cp_for(self, color: chess.Color) -> int:
        return self.cp if color == chess.WHITE else -self.cp

    def as_dict(self) -> dict:
        return {"move": self.move, "cp": self.cp, "mate": self.mate, "wdl": list(self.wdl),
                "pv": self.pv, "depth": self.depth}

    @staticmethod
    def from_dict(d: dict) -> "Line":
        return Line(d["move"], d["cp"], d["mate"], tuple(d["wdl"]), d.get("pv", []), d.get("depth", 0))


def fen_key(board: chess.Board) -> str:
    return board.epd()


class EvalCache:
    def __init__(self, path=None):
        DATA_DIR.mkdir(exist_ok=True)
        self.path = path or DATA_DIR / "evals.sqlite"
        self._lock = threading.Lock()
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS evals (fen TEXT, root TEXT, multipv INT, depth INT, lines TEXT,"
            " PRIMARY KEY (fen, root, multipv))"
        )
        self.db.commit()

    def get(self, fen: str, root: str, multipv: int, depth: int) -> list[Line] | None:
        try:
            with self._lock:
                row = self.db.execute(
                    "SELECT lines FROM evals WHERE fen=? AND root=? AND multipv>=? AND depth>=?"
                    " ORDER BY depth DESC LIMIT 1", (fen, root, multipv, depth)).fetchone()
            if not row:
                return None
            return [Line.from_dict(d) for d in json.loads(row[0])][:multipv]
        except (sqlite3.Error, ValueError, KeyError, TypeError):
            return None  # uszkodzony wpis albo zablokowana baza - po prostu policzymy od nowa

    def put(self, fen: str, root: str, multipv: int, depth: int, lines: list[Line]) -> None:
        try:
            with self._lock:
                self.db.execute(
                    "INSERT OR REPLACE INTO evals VALUES (?,?,?,?,?)",
                    (fen, root, multipv, depth, json.dumps([l.as_dict() for l in lines])))
                self.db.commit()
        except sqlite3.Error as exc:  # pełny dysk, zablokowany plik - pamięć ocen nie może przerwać szukania
            print(f"[engine] Nie zapisano oceny w pamięci: {exc}")


class EngineMissing(RuntimeError):
    pass


class EngineFailure(RuntimeError):
    """Silnik padł albo się zawiesił także po ponownym uruchomieniu."""


class AnalysisStopped(RuntimeError):
    """Analiza przerwana na żądanie (``Engine.stop`` – np. „Przerwij” w szukaniu)."""


class _EngineHung(RuntimeError):
    pass


HANG_GRACE = 60.0          # s ponad limit czasu analizy, po których silnik uznajemy za zawieszony
SAFETY_MIN = 120.0         # awaryjny limit czasu jednej analizy: co najmniej tyle sekund ...
SAFETY_FACTOR = 20.0       # ... albo tyle × mediana ostatnich analiz
SAFETY_START = 900.0       # zanim zbierze się pomiar


class _AnyEvent:
    """Kilka zdarzeń jak jedno (``is_set`` = którekolwiek ustawione)."""

    def __init__(self, *events):
        self.events = [e for e in events if e is not None]

    def is_set(self) -> bool:
        return any(e.is_set() for e in self.events)


def any_event(*events) -> _AnyEvent:
    return _AnyEvent(*events)


def resolve_engine_path() -> str | None:
    """Ścieżka silnika: z konfiguracji, a gdy jej brak - pierwszy stockfish*.exe w stockfish/."""
    p = CONFIG.get("stockfish_path") or ""
    if p and Path(p).is_file():
        return p
    for folder, pattern in ((ROOT / "stockfish", "stockfish*"), (ROOT / "engines", "*")):
        if folder.is_dir():
            for cand in sorted(folder.rglob(pattern)):
                if cand.is_file() and cand.suffix.lower() in (".exe", "") and "src" not in cand.parts:
                    return str(cand)
    return None


def engine_key(path: str) -> str:
    """Identyfikator silnika do pamięci ocen (inna wersja silnika = osobna pamięć)."""
    st = Path(path).stat()
    raw = f"{Path(path).resolve()}|{st.st_size}|{int(st.st_mtime)}"
    return hashlib.sha1(raw.encode()).hexdigest()[:12]


def _cache_for(path: str | None) -> "EvalCache":
    folder = DATA_DIR / "evals"
    folder.mkdir(parents=True, exist_ok=True)
    if not path:
        return EvalCache(folder / "brak-silnika.sqlite")
    target = folder / f"{engine_key(path)}.sqlite"
    legacy = DATA_DIR / "evals.sqlite"  # pamięć sprzed wyboru silnika = domyślny Stockfish
    default = ROOT / "stockfish" / "stockfish-windows-x86-64-universal.exe"
    if not target.exists() and legacy.exists() and Path(path).resolve() == default.resolve():
        try:  # kopia przez API SQLite - działa także, gdy stary plik jest otwarty
            src = sqlite3.connect(legacy)
            dst = sqlite3.connect(target)
            src.backup(dst)
            dst.close()
            src.close()
        except sqlite3.Error:
            pass
    return EvalCache(target)


def probe(path: str, timeout: float = 20.0) -> str:
    """Sprawdza, czy plik jest silnikiem UCI. Zwraca jego nazwę albo rzuca wyjątek."""
    if not Path(path).is_file():
        raise EngineMissing(f"Nie ma pliku: {path}")
    result: dict = {}

    def run():
        try:
            eng = chess.engine.SimpleEngine.popen_uci(path, timeout=timeout, **_NO_WINDOW)
            result["name"] = eng.id.get("name", Path(path).stem)
            eng.quit()
        except Exception as exc:  # noqa: BLE001
            result["error"] = exc

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(timeout + 5)
    if "name" in result:
        return result["name"]
    err = result.get("error")
    raise EngineMissing(f"To nie wygląda na silnik UCI ({type(err).__name__ if err else 'brak odpowiedzi'})")


PROCESS_SET_INFORMATION = 0x0200
PROCESS_POWER_THROTTLING = 4             # PROCESS_INFORMATION_CLASS.ProcessPowerThrottling
POWER_THROTTLING_EXECUTION_SPEED = 0x1   # ControlMask: decydujemy o dławieniu; StateMask 0 = bez dławienia


def _disable_power_throttling(eng) -> bool | None:
    """Windows 11 dławi procesy bez okna (EcoQoS: rdzenie E, niższe taktowanie) - silnik działa
    w tle, więc bywa liczony wolniej. Wyłączamy to dla procesu silnika (SetProcessInformation).
    Zwraca True/False (udało się / nie), None poza Windows. Nigdy nie rzuca wyjątku."""
    if __import__("os").name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        pid = eng.protocol.transport.get_pid()

        class _State(ctypes.Structure):
            _fields_ = [("Version", wintypes.ULONG), ("ControlMask", wintypes.ULONG),
                        ("StateMask", wintypes.ULONG)]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.SetProcessInformation.restype = wintypes.BOOL
        k32.SetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        h = k32.OpenProcess(PROCESS_SET_INFORMATION, False, pid)
        if not h:
            return False
        try:
            st = _State(1, POWER_THROTTLING_EXECUTION_SPEED, 0)
            return bool(k32.SetProcessInformation(h, PROCESS_POWER_THROTTLING, ctypes.byref(st),
                                                  ctypes.sizeof(st)))
        finally:
            k32.CloseHandle(h)
    except Exception:  # noqa: BLE001 - starszy Windows, brak uprawnień, inna wersja python-chess
        return False


NORMAL_PRIORITY_CLASS = 0x0020
BELOW_NORMAL_PRIORITY_CLASS = 0x4000


def _set_priority(eng, priority: str) -> bool | None:
    """Priorytet procesu silnika ("normal" / "below_normal"): przy niskim obciążeniu komputer
    zostaje responsywny do innej pracy. None poza Windows/bez wsparcia. Nigdy nie rzuca wyjątku."""
    try:
        pid = eng.protocol.transport.get_pid()
        if __import__("os").name != "nt":
            __import__("os").setpriority(__import__("os").PRIO_PROCESS, pid, 10 if priority == "below_normal" else 0)
            return True
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.SetPriorityClass.restype = wintypes.BOOL
        k32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        h = k32.OpenProcess(PROCESS_SET_INFORMATION, False, pid)
        if not h:
            return False
        try:
            cls = BELOW_NORMAL_PRIORITY_CLASS if priority == "below_normal" else NORMAL_PRIORITY_CLASS
            return bool(k32.SetPriorityClass(h, cls))
        finally:
            k32.CloseHandle(h)
    except Exception:  # noqa: BLE001 - brak uprawnień, inna wersja python-chess, system bez setpriority
        return None


class Engine:
    def __init__(self, path: str | None = None, threads: int | None = None, hash_mb: int | None = None,
                 cache: "EvalCache | None" = None, priority: str = "normal"):
        self.path = path or resolve_engine_path()
        if threads is None or hash_mb is None:
            prof = current_profile()
            threads = threads or prof["total_threads"]
            hash_mb = hash_mb or prof["hash_mb"]
        self.threads = threads
        self.hash_mb = hash_mb
        self.priority = priority
        self._lock = threading.Lock()
        self._engine: chess.engine.SimpleEngine | None = None
        # kilka procesów jednego szukania dzieli jedną pamięć ocen (jedno połączenie z blokadą)
        self.cache = cache or _cache_for(self.path)
        self.name = Path(self.path).stem if self.path else "brak silnika"
        self.stop = None                 # obiekt z is_set(): przerwij bieżącą analizę (AnalysisStopped)
        self.restarts = 0                # ile razy silnik uruchomiono ponownie po awarii
        self.last_error: str | None = None
        self.truncated = 0               # ile analiz skończył limit czasu (płycej niż żądano)
        self._times: deque = deque(maxlen=60)   # czasy ostatnich analiz (do awaryjnego limitu)
        self.busy_seconds = 0.0          # łączny czas pracy silnika (telemetria)
        self.calls = 0
        self.cache_hits = 0
        self.eco_off: bool | None = None  # Windows: wyłączone dławienie mocy (EcoQoS) procesu silnika

    def telemetry(self) -> dict:
        return {"calls": self.calls, "cache_hits": self.cache_hits, "busy_s": round(self.busy_seconds),
                "restarts": self.restarts, "truncated": self.truncated, "last_error": self.last_error,
                "hash_mb": self.hash_mb, "threads": self.threads, "processes": 1, "eco_off": self.eco_off}

    def reconfigure(self, threads: int | None = None, hash_mb: int | None = None,
                    priority: str | None = None) -> None:
        """Nowe Threads/Hash/priorytet. Działający proces dostaje ``setoption`` (czeka na koniec
        bieżącej analizy); gdy się nie uda - zostaje zamknięty i ruszy z nowymi ustawieniami."""
        with self._lock:
            opts = {}
            if threads and threads != self.threads:
                self.threads = threads
                opts["Threads"] = threads
            if hash_mb and hash_mb != self.hash_mb:
                self.hash_mb = hash_mb
                opts["Hash"] = hash_mb
            new_pr = bool(priority) and priority != self.priority
            if new_pr:
                self.priority = priority
            if self._engine is None:
                return
            try:
                have = self._engine.options
                opts = {k: v for k, v in opts.items() if k in have}
                if opts:
                    self._engine.configure(opts)
                if new_pr:
                    _set_priority(self._engine, self.priority)
            except Exception as exc:  # noqa: BLE001
                print(f"[engine] Nie udało się zmienić ustawień silnika ({exc}) - uruchomię go ponownie")
                self._kill()

    def _ensure(self) -> chess.engine.SimpleEngine:
        if self._engine is None:
            if not self.path:
                raise EngineMissing("Nie wybrano silnika - wybierz go w ustawieniach (⚙).")
            self._engine = chess.engine.SimpleEngine.popen_uci(self.path, **_NO_WINDOW)
            self.eco_off = _disable_power_throttling(self._engine)
            opts = self._engine.options
            cfg = {}
            if "Threads" in opts:
                cfg["Threads"] = self.threads
            if "Hash" in opts:
                cfg["Hash"] = self.hash_mb
            if "UCI_ShowWDL" in opts:
                cfg["UCI_ShowWDL"] = True
            self._engine.configure(cfg)
            if self.priority != "normal":
                _set_priority(self._engine, self.priority)
            self.name = self._engine.id.get("name", self.name)
        return self._engine

    def close(self) -> None:
        with self._lock:
            self._kill()

    def _kill(self) -> None:
        """Zamyka proces silnika (wywoływać pod ``_lock``). Przy zawieszonym silniku ``quit``
        nie odpowie - wtedy zamykamy transport, co kończy proces."""
        eng, self._engine = self._engine, None
        if eng is None:
            return
        try:
            eng.quit()
        except Exception:  # noqa: BLE001 - zawieszony albo martwy proces
            try:
                eng.close()
            except Exception:  # noqa: BLE001
                pass

    def safety_time(self) -> float:
        """Awaryjny limit czasu jednej analizy: zwykle nieosiągalny, chroni przed zawieszeniem."""
        if len(self._times) < 5:
            return SAFETY_START
        return max(SAFETY_MIN, SAFETY_FACTOR * statistics.median(self._times))

    def analyse(self, board: chess.Board, depth: int = 18, multipv: int = 1,
                moves: list[chess.Move] | None = None, use_cache: bool = True,
                exact: bool = False, max_time: float | None = None) -> list[Line]:
        """Najlepsze linie (posortowane od najlepszej dla strony na ruchu).

        ``moves`` ogranicza analizę do podanych ruchów (searchmoves).
        ``exact`` - wynik dokładnie z tej głębokości: bez głębszych zapisów z pamięci ocen
        i z wyczyszczoną tablicą transpozycji silnika (płytkie "pierwsze wrażenie",
        głębokość ukrycia). Inaczej płytka analiza widziałaby wyniki wcześniejszych, głębszych.
        ``max_time`` (s) - twardy limit czasu analizy; gdy silnik nie zdąży, wynik ma mniejszą
        głębokość (``Line.depth``) i trafia do pamięci ocen z tą głębokością, nie z żądaną.
        """
        if board.is_game_over(claim_draw=False):
            return []
        legal = board.legal_moves.count()
        multipv = max(1, min(multipv, len(moves) if moves else legal))
        key = fen_key(board)
        root = ",".join(sorted(m.uci() for m in moves)) if moves else ""
        if exact:
            root = f"@{depth}|{root}"  # osobny zapis tylko dla tej głębokości
        if use_cache:
            hit = self.cache.get(key, root, multipv, depth)
            if hit is not None:
                self.cache_hits += 1
                return hit
        t_limit = max(0.05, max_time) if max_time else self.safety_time()
        infos, cut = None, False
        for attempt in (0, 1):
            try:
                infos, cut = self._run(board, depth, multipv, moves, exact, t_limit)
                break
            except AnalysisStopped:
                raise
            except (chess.engine.EngineError, chess.engine.EngineTerminatedError, TimeoutError,
                    OSError, _EngineHung) as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                self.restarts += 1
                print(f"[engine] Silnik nie odpowiada ({self.last_error}) - uruchamiam ponownie")
                with self._lock:
                    self._kill()
                if attempt:
                    raise EngineFailure(f"Silnik przestał działać: {self.last_error}") from exc
        if isinstance(infos, dict):
            infos = [infos]
        lines = []
        for info in infos:
            if "pv" not in info or not info["pv"]:
                continue
            score = info["score"].white()
            mate = score.mate()
            cp = score.score(mate_score=MATE_CP)
            wdl_info = info.get("wdl")
            if wdl_info is not None:
                w = wdl_info.white()
                wdl = (w.wins, w.draws, w.losses)
            else:
                m = score.wdl(model="sf")
                wdl = (m.wins, m.draws, m.losses)
            lines.append(Line(info["pv"][0].uci(), cp, mate, wdl,
                              [m.uci() for m in info["pv"][:12]], info.get("depth", depth)))
        side = board.turn
        lines.sort(key=lambda l: -l.cp_for(side))
        if use_cache and lines:
            # limit czasu skończył analizę wcześniej: zapis z osiągniętą, nie żądaną głębokością
            reached = min(depth, min(l.depth for l in lines)) if cut else depth
            self.cache.put(key, root, multipv, reached, lines)
        return lines

    def _run(self, board: chess.Board, depth: int, multipv: int, moves, exact: bool,
             t_limit: float) -> tuple[list, bool]:
        """Jedna analiza pod nadzorem: wątek strażnika przerywa ją na żądanie (``self.stop``)
        i zabija proces, gdy silnik nie skończy w ``t_limit + HANG_GRACE``. Zwraca (infos, czy
        analizę skończył limit czasu)."""
        stop = self.stop
        with self._lock:
            eng = self._ensure()
            t0 = time.monotonic()
            done = threading.Event()
            flags = {"stopped": False, "hung": False}
            with eng.analysis(board, chess.engine.Limit(depth=depth, time=t_limit), multipv=multipv,
                              root_moves=moves or None,
                              game=object() if exact else None) as an:  # nowa "partia" = ucinewgame

                def watch():
                    while not done.wait(0.25):
                        if stop is not None and not flags["stopped"] and stop.is_set():
                            flags["stopped"] = True
                            try:
                                an.stop()
                            except Exception:  # noqa: BLE001
                                pass
                        if time.monotonic() - t0 > t_limit + HANG_GRACE:
                            flags["hung"] = True
                            try:
                                eng.close()  # kończy proces; wait() niżej dostaje wyjątek
                            except Exception:  # noqa: BLE001
                                pass
                            return

                threading.Thread(target=watch, daemon=True).start()
                try:
                    an.wait()
                    infos = an.multipv
                except Exception:
                    if flags["hung"]:
                        raise _EngineHung(f"brak odpowiedzi przez {t_limit + HANG_GRACE:.0f} s") from None
                    raise
                finally:
                    done.set()
            elapsed = time.monotonic() - t0
        self.calls += 1
        self.busy_seconds += elapsed
        if flags["stopped"]:
            raise AnalysisStopped()
        cut = elapsed >= 0.97 * t_limit
        if cut:
            self.truncated += 1
        else:
            self._times.append(elapsed)
        return infos, cut

    def eval_moves(self, board: chess.Board, moves: list[chess.Move], depth: int) -> dict[str, Line]:
        """Ocena konkretnych ruchów (każdy osobno, żeby wynik był dokładny)."""
        out: dict[str, Line] = {}
        for mv in moves:
            res = self.analyse(board, depth=depth, multipv=1, moves=[mv])
            if res:
                out[mv.uci()] = res[0]
        return out


SOLO_SPEEDUP_EXP = 0.2   # analiza na K× więcej wątków jest ok. K^0.2 razy szybsza (pomiar 1×23 vs 4×6)
_PER_PROC = ("calls", "busy_s", "restarts", "truncated", "cache_hits")


class EnginePool:
    """Kilka procesów silnika jednego szukania. Wątek roboczy przypisany ``bind(i)`` analizuje
    na procesie ``i``; pozostałe wątki (weryfikacja, wątek główny) - na procesie 0.

    ``gate`` (blokada drzewa szukania): wątek roboczy oddaje ją na czas analizy i bierze z
    powrotem po niej - zmiany w drzewie idą po kolei, a silniki liczą równolegle.
    ``parallel(True)`` - proces 0 ma ``threads`` wątków jak pozostałe; ``parallel(False)`` - proces
    0 liczy sam na wszystkich wątkach profilu (etapy jednowątkowe, np. weryfikacja)."""

    def __init__(self, engines: list, profile: dict | None = None):
        self.engines = list(engines)
        self.size = len(self.engines)
        self.profile = profile or {}
        self.gate = None
        self._local = threading.local()
        self._start = [self._snap(e) for e in self.engines]
        per = self.profile.get("threads")
        self.par_threads = per or getattr(self.engines[0], "threads", None)
        self.solo_threads = self.profile.get("total_threads") or self.par_threads

    @staticmethod
    def _snap(e) -> dict:
        fn = getattr(e, "telemetry", None)
        try:
            return fn() if callable(fn) else {}
        except Exception:  # noqa: BLE001
            return {}

    # przypisanie wątków do procesów
    def bind(self, i: int | None) -> None:
        self._local.idx = i

    def current(self):
        i = getattr(self._local, "idx", None)
        return self.engines[i or 0], i is not None

    def analyse(self, board, *args, **kw):
        eng, bound = self.current()
        gate = self.gate if bound else None
        if gate is not None:
            gate.release()
        try:
            return eng.analyse(board, *args, **kw)
        finally:
            if gate is not None:
                gate.acquire()

    def parallel(self, on: bool) -> None:
        e0 = self.engines[0]
        n = self.par_threads if on else self.solo_threads
        if n and hasattr(e0, "reconfigure"):
            e0.reconfigure(threads=n)

    def close_extra(self) -> None:
        """Zamyka procesy 1..K-1 (proces 0 to wspólny silnik programu - zostaje)."""
        for e in self.engines[1:]:
            try:
                e.close()
            except Exception:  # noqa: BLE001
                pass

    # zachowanie jak jeden silnik (atrybuty czytane przez Searcher)
    @property
    def name(self) -> str:
        return getattr(self.engines[0], "name", "silnik")

    @property
    def stop(self):
        return getattr(self.engines[0], "stop", None)

    @stop.setter
    def stop(self, value) -> None:
        for e in self.engines:
            e.stop = value

    @property
    def truncated(self) -> int:
        return sum(getattr(e, "truncated", 0) for e in self.engines)

    @property
    def _times(self) -> list:
        """Czasy analiz przeliczone na proces 0 liczący sam (oszacowanie czasu weryfikacji)."""
        f = max(1, self.size) ** SOLO_SPEEDUP_EXP
        return [t / f for e in self.engines for t in list(getattr(e, "_times", []) or [])]

    def telemetry(self) -> dict:
        snaps = [self._snap(e) for e in self.engines]
        out: dict = {}
        for k in _PER_PROC:
            out[k] = sum(s.get(k, 0) or 0 for s in snaps)
        out["last_error"] = next((s.get("last_error") for s in snaps if s.get("last_error")), None)
        out["hash_mb"] = self.profile.get("hash_mb") or snaps[0].get("hash_mb")
        out["threads"] = self.par_threads
        out["processes"] = self.size
        eco = [s.get("eco_off") for s in snaps if s.get("eco_off") is not None]
        out["eco_off"] = all(eco) if eco else None
        out["per_process"] = [{k: (s.get(k, 0) or 0) - (s0.get(k, 0) or 0) for k in _PER_PROC}
                              for s, s0 in zip(snaps, self._start)]
        return out


def current_profile() -> dict:
    """Profil obciążenia, którego użyje następne szukanie (procesy, wątki, Hash, priorytet)."""
    hw = hardware.detect()
    run = _shared.hash_mb if _shared is not None and _shared._engine is not None else 0
    if "load_profile" not in config_mod.LOCAL_KEYS and (
            {"engine_threads", "engine_hash_mb"} & config_mod.LOCAL_KEYS):
        # starsze ręczne ustawienie w config.local.json - jeden proces jak dotąd
        d, notes = hardware.validate({"processes": 1, "threads": CONFIG.get("engine_threads"),
                                      "hash_mb": CONFIG.get("engine_hash_mb")}, hw)
        d.update(profile="config", label="Ustawienia z config.local.json", notes=notes,
                 total_threads=d["threads"], total_hash_mb=d["hash_mb"])
        return d
    return hardware.effective(CONFIG, hw, engine_hash_mb=run)


def search_pool(profile: dict | None = None):
    """Silnik(i) do szukania wg profilu: wspólny silnik dostaje ustawienia profilu (Threads =
    wszystkie wątki profilu, Hash na proces, priorytet); przy kilku procesach - EnginePool
    z dodatkowymi procesami (zamykanymi po szukaniu przez ``close_extra``). Zwraca (silnik, profil)."""
    prof = profile or current_profile()
    main = shared()
    main.reconfigure(threads=prof["total_threads"], hash_mb=prof["hash_mb"], priority=prof["priority"])
    if prof["processes"] <= 1 or not main.path:
        return main, prof
    extra = [Engine(main.path, threads=prof["threads"], hash_mb=prof["hash_mb"], cache=main.cache,
                    priority=prof["priority"]) for _ in range(prof["processes"] - 1)]
    for e in extra:
        e.name = main.name
    return EnginePool([main] + extra, prof), prof


_shared: Engine | None = None
_shallow: Engine | None = None


def shared() -> Engine:
    global _shared
    if _shared is None:
        _shared = Engine()
    return _shared


def shallow() -> Engine:
    """Drugi, mały proces silnika do płytkich analiz (1 wątek, 16 MB): czyszczenie jego tablicy
    transpozycji przed każdą analizą nic nie kosztuje i nie psuje pamięci głównego silnika."""
    global _shallow
    main = shared()
    if _shallow is None or _shallow.path != main.path:
        if _shallow is not None:
            _shallow.close()
        _shallow = Engine(main.path, threads=1, hash_mb=16)
    return _shallow


_live: Engine | None = None
LIVE_TIME = 3.0  # s: analiza na żywo w trakcie szukania (żeby nie zabierała mocy szukaniu)


def live() -> Engine:
    """Osobny lekki proces silnika (2 wątki, 64 MB) do analizy na żywo w oknie, gdy trwa
    szukanie: nie czeka na długie analizy szukania i ich nie blokuje."""
    global _live
    main = shared()
    if _live is None or _live.path != main.path:
        if _live is not None:
            _live.close()
        _live = Engine(main.path, threads=2, hash_mb=64)
    return _live


def close_all() -> None:
    for e in (_shared, _shallow, _live):
        if e is not None:
            e.close()


def set_engine(path: str) -> str:
    """Sprawdza i ustawia nowy silnik (zapisuje w config.local.json). Zwraca jego nazwę."""
    global _shared
    name = probe(path)
    CONFIG["stockfish_path"] = path
    config_mod.save_local({"stockfish_path": path})
    old = _shared
    _shared = Engine(path)
    _shared.name = name
    if old is not None:
        old.close()
    return name
