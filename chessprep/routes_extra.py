"""Dodatkowe funkcje (przegląd 18.12.2026, pkt 5): baza zadań Lichess, motywy i widoczność kary,
dossier przeciwnika z planem szukań, filtry książek przeciwnika, model DSC.

Osobny ``APIRouter`` (prefiks ``/api/x``), dołączany w ``server.py``. Wyniki szukań bierzemy
przez ``server._result`` (import w funkcjach - ``server`` importuje ten moduł).
"""
from __future__ import annotations

import json
import threading

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from . import dossier as dossier_mod
from . import human as human_mod
from . import motifs as motifs_mod
from . import opponent as opponent_mod
from . import puzzles as puzzles_mod
from .config import DATA_DIR

router = APIRouter(prefix="/api/x")


def _server():
    from . import server
    return server


def _result(job_id: str) -> dict:
    return _server()._result(job_id)


def _engine():
    """Silnik do analiz na żądanie: gdy trwa szukanie - osobny lekki proces (nie blokuje szukania)."""
    from . import engine as engine_mod
    return engine_mod.live() if _server()._search_running() else engine_mod.shallow()


# ------------------------------------------------------------------ baza zadań Lichess

class PathReq(BaseModel):
    path: str


@router.get("/puzzles/status")
def puzzles_status():
    return puzzles_mod.shared().info()


def _pick_puzzle_file() -> str | None:
    types = (("Zadania Lichess (*.csv.zst;*.csv)", "*.csv.zst;*.zst;*.csv"), ("Wszystkie pliki (*.*)", "*.*"))
    try:
        import webview
        if webview.windows:
            res = webview.windows[0].create_file_dialog(
                webview.FileDialog.OPEN, file_types=("Zadania Lichess (*.zst;*.csv)", "Wszystkie pliki (*.*)"))
            if not res:
                return None
            return res[0] if isinstance(res, (list, tuple)) else str(res)
    except ImportError:
        pass
    import tkinter as tk
    from tkinter import filedialog
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    path = filedialog.askopenfilename(title="Wybierz plik zadań Lichess (lichess_db_puzzle.csv.zst)",
                                      filetypes=[(d, p.replace(";", " ")) for d, p in types], parent=root)
    root.destroy()
    return path or None


@router.post("/puzzles/pick")
def puzzles_pick():
    return {"path": _pick_puzzle_file()}


@router.post("/puzzles/import")
def puzzles_import(req: PathReq):
    try:
        puzzles_mod.shared().start_import(req.path)
    except FileNotFoundError as exc:
        raise HTTPException(400, f"Nie ma pliku: {exc}")
    except RuntimeError as exc:
        raise HTTPException(409, str(exc))
    return puzzles_mod.shared().info()


@router.post("/puzzles/cancel")
def puzzles_cancel():
    puzzles_mod.shared().cancel()
    return {"ok": True}


_PUZ_CACHE: dict[str, tuple] = {}


@router.get("/search/{job_id}/puzzles")
def search_puzzles(job_id: str):
    res = _result(job_id)
    pdb = puzzles_mod.shared()
    key = (res.get("created"), len(res.get("traps") or []), pdb.info().get("date"))
    hit = _PUZ_CACHE.get(job_id)
    if hit and hit[0] == key:
        return hit[1]
    out = puzzles_mod.match_result(pdb, res)
    if out.get("available"):
        _PUZ_CACHE[job_id] = (key, out)
    return out


class FensReq(BaseModel):
    fens: list[str]


@router.post("/puzzles/openings")
def puzzles_openings(req: FensReq):
    """Tagi debiutów z zadaniami dla rodziny bieżącej pozycji (nazwa z pamięci explorera)."""
    from . import explorer as explorer_mod
    pdb = puzzles_mod.shared()
    if not pdb.available:
        return {"available": False}
    lx = explorer_mod.shared().lichess
    name = ""
    for fen in reversed(req.fens[-60:]):
        name = lx.cached_opening(fen)
        if name:
            break
    if not name:
        return {"available": True, "name": "", "tags": []}
    fam = puzzles_mod.family_tag(name)
    exact = puzzles_mod.opening_tag(name)
    tags = pdb.tags(fam, 25)
    for t in tags:
        t["current"] = exact.startswith(t["tag"])
    return {"available": True, "name": name, "family": fam, "tag": exact, "tags": tags}


# ------------------------------------------------------------------ motywy i widoczność kary

_MOTIF_CACHE: dict[str, tuple] = {}


@router.get("/search/{job_id}/motifs")
def search_motifs(job_id: str):
    res = _result(job_id)
    key = (res.get("created"), len(res.get("traps") or []), sum(
        len((d.get("pv") or {}).get("uci") or []) for t in res.get("traps") or [] for d in t.get("bad") or []))
    hit = _MOTIF_CACHE.get(job_id)
    if hit and hit[0] == key:
        return hit[1]
    out = motifs_mod.result_motifs(res)
    _MOTIF_CACHE[job_id] = (key, out)
    return out


VIS_FILE = DATA_DIR / "visibility.json"
_vis_lock = threading.Lock()


def _vis_all() -> dict:
    try:
        return json.loads(VIS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


@router.get("/search/{job_id}/visibility")
def visibility_get(job_id: str):
    return {k.split("|", 1)[1]: v for k, v in _vis_all().items() if k.startswith(job_id + "|")}


class VisReq(BaseModel):
    i: int
    k: int = 0


@router.post("/search/{job_id}/visibility")
def visibility_compute(job_id: str, req: VisReq):
    """Czy nasz pierwszy ruch karzący po złym ruchu ``k`` pułapki ``i`` widać od razu."""
    res = _result(job_id)
    traps = res.get("traps") or []
    if not 0 <= req.i < len(traps):
        raise HTTPException(400, "Zły numer pułapki")
    t = traps[req.i]
    bad = (t.get("bad") or [])
    if not 0 <= req.k < len(bad):
        raise HTTPException(400, "Zły numer ruchu")
    d = bad[req.k]
    pv = (d.get("pv") or {}).get("uci") or []
    try:
        out = motifs_mod.punish_visibility(_engine(), t["fen"], d["uci"], pv[1] if len(pv) > 1 else None)
    except Exception as exc:  # noqa: BLE001 - brak silnika itd.
        raise HTTPException(500, f"Silnik: {exc}")
    key = f"{job_id}|{req.i}:{d['uci']}"
    with _vis_lock:
        allv = _vis_all()
        allv[key] = out
        try:
            VIS_FILE.write_text(json.dumps(allv), encoding="utf-8")
        except OSError:
            pass
    return out


# ------------------------------------------------------------------ przeciwnik: filtry, dossier

class OppLoadReq(BaseModel):
    source: str
    name: str
    max_games: int = 2000
    speeds: list[str] | None = None
    since: str | None = None
    half_life: float | None = opponent_mod.HALF_LIFE


@router.post("/opponent/load")
def opponent_load(req: OppLoadReq):
    try:
        opponent_mod.shared().start(req.source, req.name, max(50, min(10000, req.max_games)),
                                    speeds=req.speeds, since=req.since, half_life=req.half_life)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(400, str(exc))
    return opponent_mod.shared().status()


@router.get("/opponent/options")
def opponent_options():
    return {"sources": opponent_mod.SOURCES, "speeds": opponent_mod.SPEEDS, "half_life": opponent_mod.HALF_LIFE}


class DossierReq(BaseModel):
    key: str
    color: str
    fen: str | None = None
    engine: bool = True
    theory: bool = True


@router.post("/dossier")
def dossier_start(req: DossierReq):
    from . import explorer as explorer_mod
    eng = None
    if req.engine:
        try:
            eng = _engine()
        except Exception as exc:  # noqa: BLE001 - brak silnika: bez sprawdzania błędów
            eng = None
            print(f"[dossier] bez silnika: {exc}")
    try:
        dossier_mod.shared().start(req.key, req.color, req.fen, engine=eng,
                                   stats=explorer_mod.shared() if req.theory else None,
                                   use_engine=eng is not None, use_theory=req.theory)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except RuntimeError as exc:
        raise HTTPException(409, str(exc))
    return dossier_mod.shared().status()


@router.get("/dossier")
def dossier_status():
    return dossier_mod.shared().status()


# ------------------------------------------------------------------ modele

@router.get("/models")
def models():
    return {"models": human_mod.MODELS, "dsc_installed": human_mod.dsc_installed(),
            "dsc_install": human_mod.DSC_INSTALL}
