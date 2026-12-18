"""Konfiguracja aplikacji.

Wartości domyślne są tutaj; nadpisuje je plik ``config.local.json`` w katalogu
głównym projektu (nie trafia do gita - trzymamy tam np. token Lichess).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
WEB_DIR = ROOT / "web"
LOCAL_CONFIG = ROOT / "config.local.json"

HASH_MAX_MB = 4096      # domyślny Hash silnika: najwyżej tyle MB ...
HASH_RAM_SHARE = 0.25   # ... i najwyżej taka część pamięci RAM (potęga dwójki)
HASH_FALLBACK_MB = 512  # ... gdy nie da się odczytać wielkości pamięci


def _ram_mb() -> int | None:
    """Pamięć RAM komputera (MB) albo None."""
    try:
        if os.name == "nt":
            import ctypes

            class _MemStatus(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            st = _MemStatus()
            st.dwLength = ctypes.sizeof(st)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                return int(st.ullTotalPhys // (1024 * 1024))
            return None
        return int(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // (1024 * 1024))
    except (AttributeError, ValueError, OSError):
        return None


def default_hash_mb(ram_mb: int | None = None) -> int:
    """Domyślny Hash Stockfisha: min(HASH_MAX_MB, ~25% RAM), zaokrąglony w dół do potęgi dwójki.
    Większa tablica to mniej powtórnego liczenia tych samych pozycji w długich szukaniach."""
    ram = ram_mb if ram_mb is not None else _ram_mb()
    if not ram:
        return HASH_FALLBACK_MB
    ram = -(-ram // 1024) * 1024  # system podaje trochę mniej niż fizyczne 16 GB - w górę do pełnych GB
    mb = min(HASH_MAX_MB, int(ram * HASH_RAM_SHARE))
    p = 16
    while p * 2 <= mb:
        p *= 2
    return p

DEFAULTS: dict = {
    # Silnik
    "stockfish_path": str(ROOT / "stockfish" / "stockfish-windows-x86-64-universal.exe"),
    "engine_threads": max(1, (os.cpu_count() or 2) - 1),
    "engine_hash_mb": default_hash_mb(),   # MB; nadpisanie w config.local.json
    # Obciążenie komputera (zakładka „Obciążenie”): "max", "medium", "low" albo "custom"
    # (wtedy "load_custom": {"processes", "threads", "hash_mb", "priority"}). Profile gotowe liczą
    # się ze sprzętu przy starcie każdego szukania (hardware.py). Gdy config.local.json ma
    # engine_threads/engine_hash_mb, a nie ma load_profile - jeden proces z tymi ustawieniami.
    "load_profile": "medium",
    "load_custom": {},
    # Baza partii
    "pgn_path": str(ROOT / "games" / "TeraBaza.pgn"),
    "index_dir": str(DATA_DIR / "index"),
    "index_max_plies": 30,
    # Lichess
    "lichess_token": "",
    # Model ludzkich ruchów: "auto" (Maia-3, jeśli zainstalowana), "maia2", "maia3-5m", "maia3-23m"
    "human_model": "auto",
    # Maia-2 ("rapid" lub "blitz")
    "maia_type": "rapid",
    # Serwer lokalny
    "port": 8777,
}


LOCAL_KEYS: set[str] = set()   # klucze ustawione w config.local.json (nie wartości domyślne)


def load() -> dict:
    cfg = dict(DEFAULTS)
    if LOCAL_CONFIG.exists():
        try:
            local = json.loads(LOCAL_CONFIG.read_text(encoding="utf-8"))
            LOCAL_KEYS.update(local)
            cfg.update(local)
        except (OSError, json.JSONDecodeError) as exc:  # pragma: no cover
            print(f"[config] Nie mogę odczytać {LOCAL_CONFIG}: {exc}")
    return cfg


def save_local(updates: dict) -> None:
    """Zapisuje wybrane klucze do config.local.json (zachowując resztę)."""
    current: dict = {}
    if LOCAL_CONFIG.exists():
        try:
            current = json.loads(LOCAL_CONFIG.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            current = {}
    current.update(updates)
    LOCAL_KEYS.update(updates)
    LOCAL_CONFIG.write_text(json.dumps(current, indent=2, ensure_ascii=False), encoding="utf-8")


CONFIG = load()
