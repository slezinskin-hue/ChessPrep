"""Odtwarzanie zapisanych szukań przez logikę budżetu ``Searcher`` - bez silnika i bez Mai.

Po co: zmiany w rozdziale budżetu (przydziały, kolejka, pogłębianie) można sprawdzić w kilka sekund
na WSZYSTKICH zapisanych szukaniach, a nie na jednym wariancie. Drzewo z pliku wyników
(``data/searches/*.json``) jest „wyrocznią”: rozwinięcie pozycji zwraca te same ruchy, które
znalazło prawdziwe szukanie (nasze ruchy z ocenami z pamięci ocen silnika, ruchy przeciwnika
z zapisanymi p i stratami). Pozycje, których prawdziwe szukanie nie rozwinęło, kończą gałąź
(``replay-open``) - liczą się do budżetu, ale nie mają dzieci.

Uruchomienie (z katalogu projektu)::

    .venv\\Scripts\\python tests\\replay_budget.py                 # wszystkie zapisane szukania
    .venv\\Scripts\\python tests\\replay_budget.py 1098b3655b      # wybrane
    .venv\\Scripts\\python tests\\replay_budget.py --module stary_search.py   # porównanie z inną wersją
    .venv\\Scripts\\python tests\\replay_budget.py 1098b3655b \\
        --set-loss "cxd4 Nxd4 Qb6 Na4 Qa5+:c2c3=0.101"           # stan sprzed weryfikacji

Wypisuje udziały rodzin (pierwsze 4 półruchy) w prawdziwym szukaniu i w odtworzeniu, liczbę
pogłębionych pozycji i rodziny, w których pogłębianie przekracza ``RATIO_LIMIT``× udział w dojściu.
"""
from __future__ import annotations

import argparse
import collections
import glob
import importlib.util
import json
import math
import os
import pathlib
import sqlite3
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.setrecursionlimit(20000)

import chess  # noqa: E402

from chessprep import search as S  # noqa: E402

SEARCH_DIR = ROOT / "data" / "searches"
EVAL_DIR = ROOT / "data" / "evals"
FAMILY_PLIES = 4          # rodzina = pierwsze tyle półruchów od pozycji startowej
RATIO_LIMIT = 5.0         # pogłębianie rodziny > tyle × jej udział w dojściu = zalewanie
RATIO_MIN_COUNT = 20      # ... sprawdzane dla rodzin z co najmniej tyloma pogłębionymi pozycjami
RATIO_MIN_SHARE = 0.05    # ... i co najmniej takim udziałem w pogłębianiu


def load_module(path: str | None):
    """Moduł search z innego pliku (np. kopia sprzed zmiany) - jako ``chessprep.<nazwa>``, żeby
    działały importy względne."""
    if not path:
        return S
    name = "chessprep._replay_" + pathlib.Path(path).stem.replace("-", "_")
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    mod.__package__ = "chessprep"
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class Evals:
    """Oceny naszych ruchów z pamięci ocen silnika (tylko odczyt; wszystkie bazy po kolei)."""

    def __init__(self, paths: list[str] | None = None):
        paths = paths if paths is not None else sorted(glob.glob(str(EVAL_DIR / "*.sqlite")),
                                                       key=os.path.getsize, reverse=True)
        self.cons = []
        for p in paths:
            try:
                self.cons.append(sqlite3.connect(f"file:{p}?mode=ro", uri=True))
            except sqlite3.Error:
                pass

    def lines(self, epd: str) -> dict[str, int]:
        """{uci: cp z perspektywy białych} - dla każdego ruchu ocena z największej głębokości."""
        for con in self.cons:
            try:
                rows = con.execute("SELECT depth, lines FROM evals WHERE fen=? AND root NOT LIKE '@%'",
                                   (epd,)).fetchall()
            except sqlite3.Error:
                continue
            best: dict[str, tuple[int, int]] = {}
            for dep, ls in rows:
                for ln in json.loads(ls):
                    if ln.get("cp") is None:
                        continue
                    if ln["move"] not in best or dep > best[ln["move"]][1]:
                        best[ln["move"]] = (ln["cp"], dep)
            if best:
                return {u: v[0] for u, v in best.items()}
        return {}


def _san_key(path_sans: list[str]) -> str:
    return " ".join(path_sans[:FAMILY_PLIES])


def walk_saved(tree: dict):
    """(węzeł, SAN-y drogi) po zapisanym drzewie, bez transpozycji."""
    st = [(tree, [])]
    while st:
        n, path = st.pop()
        if n.get("transposition"):
            continue
        yield n, path
        for c in n.get("children", []):
            st.append((c, path + [c["san"]]))


def _expanded(j: dict) -> bool:
    return bool(j.get("children") or j.get("moves_info") or j.get("terminal"))


def real_families(data: dict) -> collections.Counter:
    """Rozwinięte pozycje prawdziwego szukania per rodzina."""
    out: collections.Counter = collections.Counter()
    for n, path in walk_saved(data["tree"]):
        if _expanded(n):
            out[_san_key(path)] += 1
    return out



def parse_set_loss(specs: list[str], tree: dict) -> dict[str, dict[str, float]]:
    """``"SAN SAN ...:uci=strata"`` -> {epd: {uci: strata}} (podmiana straty ruchu przeciwnika)."""
    out: dict[str, dict[str, float]] = {}
    for spec in specs or []:
        path, _, mv = spec.rpartition(":")
        uci, _, loss = mv.partition("=")
        n = tree
        for san in path.split():
            n = next(c for c in n["children"] if c["san"] == san and not c.get("transposition"))
        out.setdefault(chess.Board(n["fen"]).epd(), {})[uci] = float(loss)
    return out


class _Maia:
    name = "fake"
    label = "fake"
    error = None

    def probs(self, *a, **k):
        return {}


class _Stats:
    class lichess:
        enabled = False
        error = None
        available = False

    class local:
        available = False


class _Eng:
    stop = None
    name = "replay"
    _times: list = []


def replay(data: dict, mod=S, evals: Evals | None = None, budget: int | None = None,
           precision_share: float | None = None, set_loss: dict | None = None,
           refresh: float | None = None) -> dict:
    """Odtworzenie jednego szukania. Zwraca słownik z Searcherem (``sr``), liczbą analiz,
    rozwinięciami per rodzina (całość i samo pogłębianie) i brakami w zapisanym drzewie."""
    P = data["params"]
    p = mod.SearchParams(**{k: v for k, v in P.items() if k in mod.SearchParams.__dataclass_fields__})
    p.deadline = 0
    p.opponent = ""
    p.budget = budget or data.get("analysed") or 1
    if precision_share is not None:
        p.precision_share = precision_share
    sr = mod.Searcher(p, eng=_Eng(), maia=_Maia(), stats=_Stats())
    sr.calib.save = lambda: None
    side = p.side
    sgn = 1 if side == chess.WHITE else -1
    evals = evals or Evals([])
    set_loss = set_loss or {}
    idx: dict[tuple[str, int], dict] = {}
    for n, _ in walk_saved(data["tree"]):
        idx[(chess.Board(n["fen"]).epd(), n["ply"])] = n
    missing: collections.Counter = collections.Counter()

    def lookup(node):
        sr.analysed += 1
        sr.fam_count[node.family] += 1
        j = idx.get((node.board.epd(), node.ply))
        if j is None or not _expanded(j):
            missing["mine" if node.board.turn == side else "opp"] += 1
            node.terminal = "replay-open"
            return None
        if j.get("terminal"):
            node.terminal = j["terminal"]
            return None
        return j

    def mine(node):
        j = lookup(node)
        if j is None:
            return []
        kids = j.get("children", [])
        cps = {u: sgn * v for u, v in evals.lines(node.board.epd()).items()}
        for c in kids:  # brak w pamięci ocen: ocena dziecka z pliku wyników
            if c["uci"] not in cps and c.get("eval") is not None:
                cps[c["uci"]] = c["eval"]
        best = max(cps.values()) if cps else 0
        node.best_cp = node.my_cp = best
        order = sorted(cps, key=lambda u: -cps[u])
        out = []
        for c in kids:
            u = c["uci"]
            cp = cps.get(u, best - 30)
            i = order.index(u) if u in order else 9
            mult = 1.0 if i < p.my_candidates else (0.4 if c.get("novelty") else 0.25)
            ch = sr._add_child(node, chess.Move.from_uci(u), 1.0, 1.0, mult, cp)
            if ch is not None:
                if ch.bpar is node and ch.share < 0:
                    ch.w = mult * math.exp(-(best - cp) / mod.MY_LOSS_SCALE)
                out.append(ch)
        return out

    def opp(node):
        j = lookup(node)
        if j is None:
            return []
        mi = {m["uci"]: dict(m) for m in j.get("moves_info") or []}
        for u, loss in set_loss.get(node.board.epd(), {}).items():
            if u in mi:
                mi[u]["loss"] = loss
        good = [m for m in mi.values() if m["loss"] < mod.MISTAKE]
        bad = [m for m in mi.values() if m["loss"] >= mod.MISTAKE]
        node.move_info = list(mi.values())
        node.p_good = sum(m["p"] for m in good) or 1.0
        node.error = sum(m["p"] for m in bad)
        node.n_good = len(good)
        node.good_exact = bool(bad) or len(mi) >= node.board.legal_moves.count()
        node.best_cp = node.my_cp = min((m["cp"] for m in good), default=0)
        out = []
        for c in j.get("children", []):
            u = c["uci"]
            m = mi.get(u, {"p": c["prob"], "loss": 0.0})
            pr = m["p"]
            mistake = m["loss"] >= mod.MISTAKE
            cond = pr / node.p_good if not mistake else pr
            ch = sr._add_child(node, chess.Move.from_uci(u), pr, max(cond, 0.05), 1.0, m.get("cp"))
            if ch is not None:
                out.append(ch)
        return out

    sr._expand_mine, sr._expand_opponent = mine, opp
    sr.results = lambda verify, rarity=True: {}
    if refresh is not None:
        mod.QUEUE_REACH_EVERY = refresh

    # pogłębione pozycje per rodzina (działa też ze starszymi wersjami modułu, bez telemetrii)
    deep: collections.Counter = collections.Counter()
    state = {"in": False}
    real_deepen, real_safe = sr._deepen, sr._safe_expand

    def deepen(tie):
        state["in"] = True
        try:
            return real_deepen(tie)
        finally:
            state["in"] = False

    def safe(node):
        if state["in"]:
            deep[_san_key([x.san for x in node.path()[1:]])] += 1
        return real_safe(node)

    sr._deepen, sr._safe_expand = deepen, safe
    t0 = time.time()
    sr.run()
    fams: collections.Counter = collections.Counter()
    for n in sr.nodes.values():
        if n.expanded:
            fams[_san_key([x.san for x in n.path()[1:]])] += 1
    # udział rodzin w dojściu: p ruchów przeciwnika, nasze ruchy wagami budżetu (suma = 1); ta sama
    # funkcja co limit rodziny w pogłębianiu, liczona z bieżącego modułu (działa i dla starszych)
    reach = S.Searcher._family_reach_shares(sr)
    return {"sr": sr, "analysed": sr.analysed, "deepened": sr.counts.get("deepened", 0), "reach": reach,
            "deep_budget": max(1, round(p.budget * p.precision_share)),
            "families": fams, "deep_families": deep, "missing": dict(missing),
            "seconds": round(time.time() - t0, 1)}


def flooding(rep: dict, reach: dict[str, float]) -> list[tuple[str, int, float, float]]:
    """Rodziny, w których pogłębianie przekracza RATIO_LIMIT × udział rodziny w dojściu:
    [(rodzina, pogłębione, udział w budżecie pogłębiania, udział w dojściu)]. Udział liczony od
    budżetu pogłębiania (precision_share), a nie od faktycznie pogłębionych - przy kilku
    pogłębionych pozycjach jedna rodzina ze 100% to nie zalewanie."""
    deep = rep["deep_families"]
    tot = max(sum(deep.values()), rep.get("deep_budget", 1))
    rtot = sum(reach.values()) or 1.0
    out = []
    for k, c in deep.items():
        share = c / tot
        if c < RATIO_MIN_COUNT or share < RATIO_MIN_SHARE:
            continue
        rs = reach.get(k, 0.0) / rtot
        if share > RATIO_LIMIT * rs:
            out.append((k, c, share, rs))
    return sorted(out, key=lambda t: -t[2])


def report(sid: str, data: dict, rep: dict, top: int = 6) -> dict:
    real = real_families(data)
    reach = rep["reach"]
    tot_r, tot_p = sum(real.values()) or 1, sum(rep["families"].values()) or 1
    real_deep = ((data.get("stats") or {}).get("telemetry") or {}).get("counts", {}).get("deepened")
    print(f"== {sid}: analysed {data.get('analysed')} | odtworzenie {rep['analysed']} ({rep['seconds']} s), "
          f"braki {rep['missing']} | pogłębione: prawdziwe {real_deep}, odtworzenie {rep['deepened']} "
          f"(budżet pogłębiania {rep['deep_budget']})")
    rows = sorted(set(real) | set(rep["families"]), key=lambda k: -max(real[k], rep["families"][k]))[:top]
    rows += [k for k, _ in rep["deep_families"].most_common(3) if k not in rows]
    rtot = sum(reach.values()) or 1.0
    dtot = max(sum(rep["deep_families"].values()), rep["deep_budget"])
    for k in rows:
        print("   %-34s prawdziwe %5.1f%%  odtworzenie %5.1f%%  pogłębianie %5.1f%% budżetu  dojście %5.1f%%"
              % (k or "(start)", 100 * real[k] / tot_r, 100 * rep["families"][k] / tot_p,
                 100 * rep["deep_families"][k] / dtot, 100 * reach.get(k, 0.0) / rtot))
    bad = flooding(rep, reach)
    for k, c, s, rs in bad:
        print(f"   !! zalewanie: {k}: {c} pogłębionych ({100 * s:.1f}% budżetu pogłębiania) "
              f"przy dojściu {100 * rs:.2f}%")
    top_deep = rep["deep_families"].most_common(1)
    return {"id": sid, "deepened": rep["deepened"], "real_deepened": real_deep, "flooding": bad,
            "top_deep": top_deep[0] if top_deep else None,
            "top_deep_share": (top_deep[0][1] / dtot) if top_deep else 0.0, "reach_share":
            (reach.get(top_deep[0][0], 0.0) / rtot) if top_deep else 0.0}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("ids", nargs="*", help="id szukań (domyślnie wszystkie z data/searches)")
    ap.add_argument("--module", help="inny plik search.py (np. kopia sprzed zmiany)")
    ap.add_argument("--budget", type=int, help="budżet (domyślnie jak w prawdziwym szukaniu)")
    ap.add_argument("--precision-share", type=float, help="część budżetu na pogłębianie")
    ap.add_argument("--set-loss", action="append", default=[],
                    help='podmiana straty: "SAN SAN ...:uci=strata" (np. stan sprzed weryfikacji)')
    ap.add_argument("--refresh", type=float, help="QUEUE_REACH_EVERY w sekundach (domyślnie bez zmian)")
    ap.add_argument("--top", type=int, default=6)
    a = ap.parse_args(argv)
    mod = load_module(a.module)
    files = ([SEARCH_DIR / f"{i}.json" for i in a.ids] if a.ids
             else sorted(pathlib.Path(p) for p in glob.glob(str(SEARCH_DIR / "*.json"))))
    if not files:
        print("Brak zapisanych szukań w", SEARCH_DIR)
        return 0
    evals = Evals()
    summary = []
    for f in files:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"== {f.stem}: pominięte ({exc})")
            continue
        if not data.get("tree") or not data.get("analysed"):
            continue
        try:
            sl = parse_set_loss(a.set_loss, data["tree"]) if a.set_loss else None
        except StopIteration:
            sl = None
        rep = replay(data, mod, evals, a.budget, a.precision_share, sl, a.refresh)
        summary.append(report(f.stem, data, rep, a.top))
    print("\n== podsumowanie")
    for s in summary:
        td = s["top_deep"]
        print(f"   {s['id']}: pogłębione {s['deepened']} (prawdziwe {s['real_deepened']}), "
              f"największa rodzina {td[0] if td else '-'} {100 * s['top_deep_share']:.0f}% budżetu "
              f"(dojście {100 * s['reach_share']:.1f}%)"
              f"{'  ZALEWANIE' if s['flooding'] else ''}")
    return 1 if any(s["flooding"] for s in summary) else 0


if __name__ == "__main__":
    sys.exit(main())
