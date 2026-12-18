"""Sprzęt komputera i profile obciążenia (ile procesów silnika, wątków i pamięci Hash).

``detect()`` czyta rdzenie logiczne/fizyczne, rdzenie P/E (hybrydowe procesory Intela - na Windows
przez GetLogicalProcessorInformationEx i EfficiencyClass) oraz pamięć RAM (GlobalMemoryStatusEx).
``presets()`` i ``effective()`` to czyste funkcje liczb sprzętu - do testów bez prawdziwego komputera.

Profil = ``processes`` procesów Stockfisha, każdy z ``threads`` wątkami i ``hash_mb`` MB Hash.
Kilka procesów liczy kilka pozycji naraz: przy 24 wątkach 4×6 daje ~3× więcej pozycji na godzinę
niż 1×23 (wątki jednego procesu skalują się słabo, osobne procesy - prawie liniowo).
"""
from __future__ import annotations

import os
import time

PROFILES = ("max", "medium", "low")
LABELS = {"max": "Maksymalne obciążenie", "medium": "Średnie obciążenie", "low": "Niskie obciążenie",
          "custom": "Własne ustawienia"}
PRIORITIES = ("normal", "below_normal")
DEFAULT_PROFILE = "medium"

MAX_PROCESSES = 8           # więcej procesów niż tyle nic nie daje (Python i Maia też potrzebują CPU)
PROC_THREADS = 6            # docelowo tyle wątków na proces (pomiar: 4×6 najlepsze na 24 wątkach)
HASH_MIN_MB = 16
HASH_MAX_PROC_MB = 8192     # najwyżej tyle MB Hash na jeden proces
HASH_RAM_LIMIT = 0.70       # łączny Hash najwyżej taka część RAM (walidacja ustawień własnych)
HASH_SHARE = {"max": 0.45, "medium": 0.25, "low": 0.08}   # część WOLNEJ pamięci na Hash wszystkich procesów
HASH_STEP = 64              # Hash zaokrąglany w dół do wielokrotności (MB)


# ------------------------------------------------------------------ wykrywanie sprzętu

def _cpu_topology_windows() -> dict | None:
    """Rdzenie fizyczne i ich klasy wydajności (Windows 7+). None, gdy się nie da."""
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    fn = k32.GetLogicalProcessorInformationEx
    fn.restype = wintypes.BOOL
    fn.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
    size = wintypes.DWORD(0)
    fn(0, None, ctypes.byref(size))  # RelationProcessorCore = 0; pierwszy raz tylko rozmiar
    if not size.value:
        return None
    buf = ctypes.create_string_buffer(size.value)
    if not fn(0, buf, ctypes.byref(size)):
        return None
    raw = buf.raw[:size.value]
    cores = []  # (klasa wydajności, liczba wątków logicznych)
    off = 0
    ptr = ctypes.sizeof(ctypes.c_void_p)
    while off + 8 <= len(raw):
        rel = int.from_bytes(raw[off:off + 4], "little")
        sz = int.from_bytes(raw[off + 4:off + 8], "little")
        if sz <= 0:
            break
        if rel == 0:
            # PROCESSOR_RELATIONSHIP: Flags(1) EfficiencyClass(1) Reserved(20) GroupCount(2),
            # potem GROUP_AFFINITY[GroupCount] (Mask: ULONG_PTR, Group: WORD, Reserved: WORD[3])
            eff = raw[off + 9]
            groups = int.from_bytes(raw[off + 30:off + 32], "little")
            ga = off + 32
            n = 0
            for g in range(max(1, groups)):
                mask = int.from_bytes(raw[ga + g * (ptr + 8): ga + g * (ptr + 8) + ptr], "little")
                n += bin(mask).count("1")
            cores.append((eff, max(1, n)))
        off += sz
    if not cores:
        return None
    top = max(c[0] for c in cores)
    hybrid = any(c[0] != top for c in cores)
    p = [c for c in cores if c[0] == top] if hybrid else cores
    e = [c for c in cores if c[0] != top] if hybrid else []
    return {"physical": len(cores), "logical": sum(c[1] for c in cores),
            "p_cores": len(p), "e_cores": len(e),
            "p_threads": sum(c[1] for c in p), "e_threads": sum(c[1] for c in e), "hybrid": hybrid}


def _cpu_name() -> str:
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                return str(winreg.QueryValueEx(k, "ProcessorNameString")[0]).strip()
        except OSError:
            pass
    try:
        import platform
        return platform.processor() or ""
    except Exception:  # noqa: BLE001
        return ""


def memory_mb() -> tuple[int | None, int | None]:
    """(cała, wolna) pamięć RAM w MB albo None."""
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
                return int(st.ullTotalPhys >> 20), int(st.ullAvailPhys >> 20)
            return None, None
        page = os.sysconf("SC_PAGE_SIZE")
        total = page * os.sysconf("SC_PHYS_PAGES") >> 20
        try:
            avail = page * os.sysconf("SC_AVPHYS_PAGES") >> 20
        except (ValueError, OSError):
            avail = None
        return int(total), (int(avail) if avail is not None else None)
    except (AttributeError, ValueError, OSError):
        return None, None


_cpu_cache: dict | None = None


def detect() -> dict:
    """Sprzęt: procesor (stały - liczony raz) i pamięć (wolna - przy każdym wywołaniu)."""
    global _cpu_cache
    if _cpu_cache is None:
        logical = os.cpu_count() or 2
        topo = None
        if os.name == "nt":
            try:
                topo = _cpu_topology_windows()
            except Exception:  # noqa: BLE001 - starszy Windows, inna architektura
                topo = None
        if topo is None or topo["logical"] < 1:
            topo = {"physical": None, "logical": logical, "p_cores": None, "e_cores": None,
                    "p_threads": None, "e_threads": None, "hybrid": False}
        _cpu_cache = dict(topo, cpu=_cpu_name())
    total, avail = memory_mb()
    return dict(_cpu_cache, ram_total_mb=total, ram_free_mb=avail, time=time.time())


# ------------------------------------------------------------------ profile (czyste funkcje)

def _round_hash(mb: float) -> int:
    mb = int(mb)
    if mb >= HASH_STEP * 2:
        mb -= mb % HASH_STEP
    return max(HASH_MIN_MB, min(HASH_MAX_PROC_MB, mb))


def _split(threads: int) -> tuple[int, int]:
    """(procesy, wątki na proces) dla łącznej liczby wątków: ok. PROC_THREADS wątków na proces."""
    threads = max(1, threads)
    k = max(1, min(MAX_PROCESSES, round(threads / PROC_THREADS)))
    return k, max(1, threads // k)


def _free_ram(hw: dict, engine_hash_mb: int = 0) -> int:
    """Pamięć do rozdzielenia: wolna + Hash działającego już silnika (ją też zwolnimy/użyjemy)."""
    total = hw.get("ram_total_mb") or 0
    free = hw.get("ram_free_mb")
    if free is None:
        free = total // 2 if total else 4096
    return max(256, min(total or 10 ** 9, free + max(0, engine_hash_mb)))


def presets(hw: dict, engine_hash_mb: int = 0) -> dict[str, dict]:
    """Gotowe profile dla tego sprzętu. ``engine_hash_mb`` - Hash silnika, który już działa
    (pamięć zajęta przez niego wróci do puli). Czysta funkcja słownika ``hw``."""
    logical = max(1, int(hw.get("logical") or 2))
    free = _free_ram(hw, engine_hash_mb)
    out = {}
    # Maksymalne: wszystkie wątki, ~6 wątków na proces, ~45% wolnej pamięci na Hash
    k, t = _split(logical)
    out["max"] = {"processes": k, "threads": t, "hash_mb": _round_hash(free * HASH_SHARE["max"] / k),
                  "priority": "normal"}
    # Średnie: połowa wątków (przy procesorze hybrydowym - nie więcej niż wątki rdzeni P)
    half = max(1, logical // 2)
    if hw.get("hybrid") and hw.get("p_threads"):
        half = max(1, min(half, int(hw["p_threads"])))
    k, t = (2, max(1, half // 2)) if half >= 4 else (1, half)
    out["medium"] = {"processes": k, "threads": t, "hash_mb": _round_hash(free * HASH_SHARE["medium"] / k),
                     "priority": "normal"}
    # Niskie: jeden proces, 2-4 wątki, mały Hash, niższy priorytet (komputer zostaje do pracy)
    t = max(1, min(4, max(2, logical // 6), logical))
    out["low"] = {"processes": 1, "threads": t, "hash_mb": _round_hash(min(512, free * HASH_SHARE["low"])),
                  "priority": "below_normal"}
    for name, d in out.items():
        d.update(profile=name, label=LABELS[name])
    return out


def validate(custom: dict, hw: dict) -> tuple[dict, list[str]]:
    """Ustawienia własne przycięte do granic sprzętu: procesy × wątki ≤ wątki logiczne,
    łączny Hash ≤ HASH_RAM_LIMIT RAM. Zwraca (poprawione ustawienia, lista uwag)."""
    logical = max(1, int(hw.get("logical") or 2))
    total = hw.get("ram_total_mb") or 0
    notes: list[str] = []

    def num(key, default):
        try:
            return int(custom.get(key, default))
        except (TypeError, ValueError):
            notes.append(f"niepoprawna wartość: {key}")
            return default

    k = max(1, min(MAX_PROCESSES, num("processes", 1)))
    t = max(1, num("threads", 1))
    if k > logical:
        k = logical
        notes.append(f"procesów najwyżej {logical} (wątki logiczne)")
    if k * t > logical:
        t = max(1, logical // k)
        notes.append(f"procesy × wątki najwyżej {logical} – wątki na proces zmniejszone do {t}")
    h = max(HASH_MIN_MB, min(HASH_MAX_PROC_MB, num("hash_mb", 256)))
    if total and k * h > HASH_RAM_LIMIT * total:
        h = _round_hash(HASH_RAM_LIMIT * total / k)
        notes.append(f"łączny Hash najwyżej {int(HASH_RAM_LIMIT * 100)}% RAM – Hash na proces zmniejszony do {h} MB")
    pr = custom.get("priority", "normal")
    if pr not in PRIORITIES:
        pr = "normal"
    return {"processes": k, "threads": t, "hash_mb": h, "priority": pr}, notes


def effective(cfg: dict, hw: dict, engine_hash_mb: int = 0) -> dict:
    """Profil, który zostanie użyty: gotowy (``load_profile``) albo własny (``load_custom``)."""
    name = cfg.get("load_profile") or DEFAULT_PROFILE
    if name == "custom":
        d, notes = validate(cfg.get("load_custom") or {}, hw)
        d.update(profile="custom", label=LABELS["custom"], notes=notes)
    else:
        if name not in PROFILES:
            name = DEFAULT_PROFILE
        d = dict(presets(hw, engine_hash_mb)[name])
    d["total_threads"] = d["processes"] * d["threads"]
    d["total_hash_mb"] = d["processes"] * d["hash_mb"]
    return d


def summary(d: dict, hw: dict) -> str:
    """„X z Y wątków, Z GB z W GB RAM” (do opisu w oknie i w statystykach szukania)."""
    tot = hw.get("ram_total_mb") or 0
    gb = d["total_hash_mb"] / 1024
    return (f"{d['total_threads']} z {hw.get('logical') or '?'} wątków, "
            f"{gb:.1f} GB z {tot / 1024:.0f} GB RAM" if tot else
            f"{d['total_threads']} z {hw.get('logical') or '?'} wątków, {gb:.1f} GB Hash")
