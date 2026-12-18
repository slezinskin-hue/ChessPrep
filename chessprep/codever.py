"""Wersja kodu: krótki skrót SHA-1 wszystkich plików ``chessprep/*.py``.

``code_version()`` - wersja kodu, który ten proces wczytał (liczona raz, przy imporcie modułu);
trafia do wyników szukań (wiadomo, którym kodem liczono). ``disk_version()`` - wersja plików na
dysku teraz; inna niż ``code_version()`` = kod się zmienił, serwer trzeba uruchomić ponownie.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

_DIR = Path(__file__).resolve().parent


def _compute() -> str:
    h = hashlib.sha1()
    for f in sorted(_DIR.glob("*.py")):
        try:
            data = f.read_bytes()
        except OSError:
            continue
        h.update(f.name.encode("utf-8"))
        h.update(b"\0")
        h.update(data.replace(b"\r\n", b"\n"))  # git na Windows może zmieniać końce linii
        h.update(b"\0")
    return h.hexdigest()[:10]


_VERSION = _compute()


def code_version() -> str:
    """Wersja kodu wczytanego przez ten proces (z chwili importu)."""
    return _VERSION


def disk_version() -> str:
    """Wersja plików na dysku teraz (bez pamięci podręcznej)."""
    return _compute()
