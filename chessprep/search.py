"""Szukanie linii nowych i grywalnych oraz takich, w których przeciwnik ma trudne ruchy.

Idea
----
Budujemy drzewo od zadanej pozycji:

* **nasz ruch** - ruchy silnika (MultiPV) mieszczące się w progu oceny (``min_eval``)
  i nie gorsze od najlepszego o więcej niż ``max_drop``. W pozycjach "teoretycznych"
  (dużo partii) bierzemy więcej linii silnika, żeby wyłapać rzadkie, ale dobre ruchy
  (nowinki: strata ≤ ``novelty_max_loss`` względem najlepszego; rzadkie = ≤ ``novelty_max_games``
  partii albo ≤ ``novelty_max_share`` udziału w partiach z tej pozycji);
* **ruch przeciwnika** - ruchy, które ludzie z zakresu rankingu faktycznie grają
  (Maia zmieszana ze statystykami partii, a gdy wczytano przeciwnika - z jego własnymi
  ruchami) + najlepsze ruchy silnika. Wszystkie oceniamy jednym przeszukaniem MultiPV,
  więc oceny są porównywalne.

Miary w pozycji przeciwnika (szansa wygranej = krzywa Lichess z centypionów):

* ``loss(m)``  - ile szansy wygranej przeciwnik oddaje ruchem m względem najlepszego;
  ruch z ``loss ≥ MISTAKE`` (10%) to błąd,
* ``error``    - jaki odsetek ludzi zagra tu błąd; w pozycjach bez partii przewidywanie
  modelu jest kalibrowane (``calibration.py``), bo Maia przeszacowuje wysokie wartości,
* ``trick``    - oczekiwana strata przeciwnika: Σ p(m)·loss(m) po błędach,
* ``ev``       - oczekiwany wynik (szansa wygranej) przy ludzkiej grze przeciwnika i naszej
  najlepszej grze (expectimax po drzewie); ``gain`` = ev - wynik przy najlepszej obronie,
* **trudny moment** - ``error ≥ hard_error`` i dobry ruch nie jest oczywisty
  (nie jest odbiciem, wymuszoną ucieczką z szacha, ani ruchem, który model uważa
  za naturalny ≥ ``obvious_p``); **jedyny ruch** - tylko jeden ruch nie jest błędem,
* **głębokość ukrycia** - najmniejsza głębokość, na której silnik widzi, że zły ruch jest
  błędem (Biswas-Regan; "ukryta" = głębiej niż 6).

Kolejność rozwijania: best-first po średniej geometrycznej szansy dotarcia warunkowej
(przeciwnik gra dobrze) i bezwarunkowej, z limitem udziału jednej rodziny wariantów
w budżecie. Transpozycje (ta sama pozycja po tej samej liczbie półruchów) są jednym węzłem.
Głębokość silnika może zależeć od szansy dotarcia (``depth_min`` .. ``depth``).

Wyniki: pułapki, trudne linie, nowinki. Najlepsze z każdej grupy są weryfikowane na
większej głębokości: nasze ruchy na ścieżce, a w pułapkach także to, czy błąd przeciwnika
nadal jest błędem.
"""
from __future__ import annotations

import heapq
import itertools
import json
import math
import threading
import time
import traceback
import uuid
from collections import Counter, deque
from dataclasses import asdict, dataclass, field

import chess

from . import calibration as calib_mod
from . import codever
from . import engine as engine_mod
from . import explorer as explorer_mod
from . import human as human_mod
from . import opponent as opponent_mod
from .config import DATA_DIR

WIN_K = 0.00368208          # krzywa Lichess: cp -> szansa wygranej
MISTAKE = 0.10              # spadek szansy wygranej od tej wartości = błąd (jak "mistake" na Lichess)
MIN_ERROR_CHANCE = 0.08     # pułapka = co najmniej tyle ludzi popełnia tu błąd
WINNING_CP = 300            # od tej oceny uznajemy pozycję za wygraną - nie rozwijamy dalej
POPULAR_MISTAKE_P = 0.10    # błąd przeciwnika grany tak często (a my jeszcze nie wygrywamy) rozwijamy
                            # dalej - to częsta linia, którą trzeba znać (np. 5.Nxf7 w Traxlerze)
PRIOR_GAMES = 25            # ile partii "jest warta" Maia przy mieszaniu ze statystykami
SHALLOW_DEPTH = 6           # błąd widoczny do tej głębokości = "nie ukryty"
HIDDEN_DEPTHS = (2, 4, 6, 8, 10, 12, 14, 16)
QUICK_HIDDEN = 10           # w trakcie szukania głębokość ukrycia sprawdzamy do tej głębokości
QUEUE_REACH_EVERY = 5 * 60  # co tyle sekund dokładne dojście dla pozycji w kolejce (transpozycje)
VERIFY_COST = 1.8      # ile razy drożej wychodzi każdy dodatkowy półruch głębokości weryfikacji (pomiar: 1,6-2)
VERIFY_ITEM_ANALYSES = 3  # ile analiz na głębokości weryfikacji kosztuje średnio jeden wynik (szacunek)
REVERIFY_GOOD, REVERIFY_BAD = 2, 3  # ponowna ocena błędu: tyle najczęstszych dobrych i złych ruchów
MIN_ALLOW = 3          # najmniejszy przydział poddrzewa (pozycje), zanim zacznie ustępować innym
MY_LOSS_SCALE = 40.0   # cp: waga naszego ruchu spada e-krotnie przy takiej stracie względem najlepszego
FAIR_FROM = 100        # od tylu przeanalizowanych pozycji działa rozdział budżetu na rozgałęzienia
OVERUSE = 1.05         # tyle razy przydziału wolno poddrzewu zużyć, zanim ustąpi innym
REBALANCE_EVERY = 20   # co tyle rozwinięć kolejka jest budowana od nowa (przydziały się zmieniają)
TWO_PHASE_MARGIN = 40  # cp zapasu przy płytkim przeglądzie nowinek (ocena może się zmienić z głębokością)
MAIN_LINE_COST = 30    # cp: linia główna = nasze ruchy oddają łącznie najwyżej tyle względem najlepszych
MAIN_OPP_LOSS = 0.03   # ... a ruchy przeciwnika na drodze tracą najwyżej tyle szansy (praktycznie najlepsze)
NARROW_GOOD = 2        # „wąski” moment: najwyżej tyle dobrych ruchów (policzonych dokładnie)
NARROW_MAX_GOOD_P = 0.85  # ... i ludzie razem grają je rzadziej niż tak często - inaczej to oczywiste ruchy
DEEP_NARROW_BONUS = 3.0   # pogłębianie: priorytet = dojście × tyle za każdy dokładny ruch na drodze
DEEP_REACH_FLOOR = 0.1    # ... nie schodzi niżej niż min_reach × tyle (pozycje praktycznie nieosiągalne)
DEEP_EXTRA_PLIES = 6      # ... i najwyżej tyle półruchów poza najgłębsze miejsce zwykłego szukania
DEEP_WINDOW_PLIES = 4     # ... tylko do tylu półruchów za ostatnim dokładnym ruchem na drodze (bez nowego
                          # dokładnego ruchu linia dalej nie jest pogłębiana - inaczej całe poddrzewo)
DEEP_MY_TOL = 10          # ... z naszych pozycji tylko nasz najlepszy ruch (najwyżej tyle cp gorszy)
DEEP_ROOT_MARGIN = 0.12   # ... dokładny ruch liczy się, gdy najlepszy zły ruch traci co najmniej tyle
                          # (jedna ocena tuż przy progu MISTAKE bywa obalana przez weryfikację)
DEEP_FAMILY_SHARE = 1 / 3  # ... jedna rodzina (4 półruchy) najwyżej taka część budżetu pogłębiania ...
DEEP_FAMILY_REACH = 4.0   # ... i najwyżej tyle × jej udział w dojściu (wśród rodzin w drzewie) ...
DEEP_FAMILY_MIN = 10      # ... ale zawsze co najmniej tyle pozycji
DEEP_FAMILY_PLIES = 4     # rodzina w pogłębianiu = pierwsze tyle półruchów
DEEP_ROOT_CHECK_MIN = 15  # weryfikacja sprawdza dokładne ruchy, pod którymi pogłębiono co najmniej tyle pozycji ...
DEEP_ROOT_CHECK_N = 8     # ... najwyżej tyle (od największej liczby pozycji)
DEPTH_FULL_REACH = 0.10   # głębokość silnika: pełna (depth) od takiego dojścia ...
DEPTH_MID_REACH = 0.01    # ... depth - DEPTH_MID_DROP od takiego ...
DEPTH_MID_DROP = 2
DEPTH_LOW_REACH = 0.001   # ... a niżej coraz płycej, do depth_min przy takim dojściu
OPP_FULL_P = 0.05         # ruchy przeciwnika rzadsze niż tyle: ocena płytsza (_shallow_extras), pełna
                          # głębokość tylko dla częstszych i najlepszego ruchu silnika
REVERIFY_NEAR_LOSS = 0.15  # ponowna ocena błędu: także wszystkie ruchy ze stratą poniżej tyle ...
REVERIFY_NEAR_P = 0.03     # ... grane co najmniej tak często (mogą zmienić najlepszy ruch)
SAVE_RETRIES = 10          # zapis wyników: tyle prób podmiany pliku (Windows: plik czytany przez kogoś)
HARD_PREFIX_PLIES = 12    # trudne linie: wspólny początek tej długości = ta sama linia ...
HARD_PREFIX_QUOTA = 2     # ... i z niej najwyżej tyle wyników
RESULT_REACH_FLOOR = 0.1  # wyniki z dojściem < min_reach × tyle: pułapki rzadkie najwyżej po kilka
                          # z rodziny, trudne linie wcale (zob. collect_traps, collect_hard_lines)
POP_MIN_GAMES = 20     # tyle partii w naszej pozycji, żeby ocenić, jak często ludzie grają nasz ruch
MAX_NODES = 300_000    # twardy limit wielkości drzewa (pamięć: ok. 8 KB na węzeł)
_STOP = object()       # wybór pozycji: kolejka pusta po przebudowie (koniec etapu)
MAX_ERRORS = 5         # tyle błędów z rzędu przy rozwijaniu pozycji (poza silnikiem) kończy szukanie
REPETITION_PLIES = 8   # powtórzenie pozycji z tylu ostatnich półruchów = remis, gałąź się kończy
OPP_PRIOR = 3               # waga statystyk przeciwnika: n / (n + OPP_PRIOR)
CHECKPOINT_EVERY = 15 * 60  # zapis wyników częściowych (s)
MIN_TIME_LEFT = 5 * 60      # tryb "do godziny": tyle czasu musi zostać, gdy szukanie wychodzi z kolejki


def win_chance(cp: float) -> float:
    cp = max(-2000, min(2000, cp))
    return 1 / (1 + math.exp(-WIN_K * cp))


class VerifyTimeout(Exception):
    """Weryfikacja przekroczyła twardy limit czasu (analiza przerwana albo nie zaczęta)."""


@dataclass
class SearchParams:
    fen: str = chess.STARTING_FEN
    color: str = "white"            # nasz kolor
    min_eval: int = -50             # minimalna ocena z NASZEJ perspektywy (cp)
    max_drop: int = 120             # maks. strata naszego ruchu względem najlepszego (cp)
    elo_min: int = 1600
    elo_max: int = 2000
    max_plies: int = 12             # głębokość drzewa (półruchy od pozycji startowej)
    budget: int = 120               # ile pozycji przeanalizować (0 = bez limitu, w trybie do godziny)
    my_candidates: int = 4          # MultiPV w naszych węzłach
    opp_coverage: float = 0.85
    opp_max_replies: int = 4
    depth: int = 16                 # głębokość silnika w trakcie szukania (ważne gałęzie)
    depth_min: int = 0              # głębokość w mało prawdopodobnych gałęziach (0 = jak depth)
    verify_depth: int = 21          # głębokość weryfikacji wyników
    verify_minutes: int = 0         # limit czasu weryfikacji w trybie liczby pozycji (0 = bez limitu)
    opp_extra_shallow: bool = True  # rzadsze ruchy przeciwnika (poza opp_max_replies) oceniane płycej
    novelty_two_phase: bool = True  # nowinki w teorii: najpierw płytko wszystkie, głęboko obiecujące
    my_two_phase: bool = True       # nasze pozycje: płytki przegląd kandydatów, głęboko tylko te w progach
    use_lichess: bool = True
    lichess_source: str = "players"  # "players" | "masters" | "both"
    use_local_db: bool = True
    speeds: list = field(default_factory=lambda: ["blitz", "rapid", "classical"])
    # nowinki
    novelty_max_loss: int = 50      # nowinka może być gorsza od najlepszego ruchu najwyżej o tyle (cp)
    novelty_max_games: int = 10     # "rzadko grane" = najwyżej tyle partii z tym ruchem ...
    novelty_max_share: float = 0.02  # ... albo najwyżej taki udział w partiach z tej pozycji
    theory_min_games: int = 50      # pozycja jest "teorią", gdy ma co najmniej tyle partii
    novelty_multipv: int = 8        # ile linii silnika sprawdzać w pozycjach teoretycznych
    # trudne momenty
    hard_error: float = 0.25        # trudny moment = co najmniej tyle ludzi się tu myli
    obvious_p: float = 0.5          # dobry ruch z p(Maia) ≥ tyle uznajemy za oczywisty
    # ranking i kolejność
    min_reach: float = 0.002        # pułapki z mniejszą szansą dojścia idą na koniec ("rzadkie")
    family_quota: int = 4           # tyle wyników z jednej rodziny, zanim pokażemy kolejne z niej
    family_share: float = 0.5       # maks. udział jednej rodziny wariantów w budżecie
    precision_share: float = 0.15   # część budżetu na końcowe pogłębianie linii głównych z dokładnymi ruchami (0 = bez)
    precision_boost: float = 1.5    # premia (przydział i priorytet) za dokładne ruchy przeciwnika w linii głównej (1 = bez)
    spread: float = 0.7             # rozdział budżetu na rozgałęzienia: udział ~ p^spread (0 = wyłączony)
    # tryb "do godziny"
    deadline: float = 0.0           # znacznik czasu (s) końca szukania; 0 = liczba pozycji
    # historia partii (ruchy od pre_fen do fen) i przeciwnik
    pre_fen: str = ""
    pre_moves: list = field(default_factory=list)
    opponent: str = ""              # klucz książki przeciwnika (opponent.book_key)
    resume_of: str = ""             # id szukania, które to kontynuuje (te same ustawienia, pamięć ocen)

    @property
    def side(self) -> chess.Color:
        return chess.WHITE if self.color == "white" else chess.BLACK


class Node:
    __slots__ = ("id", "board", "parent", "move", "san", "reach", "prio", "children",
                 "expanded", "my_cp", "best_cp", "lines", "policy", "move_info", "trick",
                 "value", "local_games", "lichess_games", "terminal", "verified", "prob",
                 "error", "p_good", "only_move", "moment", "hidden", "move_games", "novelty",
                 "ply", "creach", "parents", "edge_p", "ev", "refuted", "reverified", "hidden_depth",
                 "calibrated", "err_raw", "family", "opp_games", "src_games", "maia_p", "games_total",
                 "edge_cp", "err_model", "err_games", "hidden_checked", "hidden_max",
                 "lichess_skipped", "cal_ver", "share", "used", "w", "bpar", "n_good", "good_exact")

    _ids = itertools.count()

    def __init__(self, board: chess.Board, parent: "Node | None" = None, move: chess.Move | None = None,
                 reach: float = 1.0, prob: float = 1.0, prio: float = 1.0, creach: float = 1.0):
        self.id = next(Node._ids)
        self.board = board
        self.parent = parent             # pierwszy rodzic (wyznacza linię)
        self.move = move
        self.san = parent.board.san(move) if parent is not None and move is not None else ""
        self.ply = parent.ply + 1 if parent is not None else 0
        self.reach = reach               # szansa dotarcia przy naturalnej grze przeciwnika
        self.creach = creach             # j.w., ale zakładając, że przeciwnik gra dobre ruchy
        self.prio = prio
        self.prob = prob                 # p(ruch) gdy to był ruch przeciwnika, inaczej 1
        self.parents: list[tuple[Node, str]] = [(parent, move.uci())] if parent is not None else []
        self.children: dict[str, Node] = {}
        self.edge_p: dict[str, float] = {}  # p(ruch) dla każdej krawędzi do dziecka
        self.edge_cp: dict[str, int | None] = {}  # ocena ruchu z przeszukania w TEJ pozycji (koszt)
        self.expanded = False
        self.my_cp: int | None = None    # ocena pozycji z naszej perspektywy
        self.best_cp: int | None = None
        self.lines: list = []
        self.policy: dict[str, float] = {}
        self.maia_p: dict[str, float] = {}
        self.move_info: list[dict] = []  # (węzeł przeciwnika) ruchy z p, oceną i stratą
        self.trick = 0.0
        self.value = 0.0
        self.ev: float | None = None
        self.local_games: int | None = None
        self.lichess_games: int | None = None
        self.games_total = 0
        self.terminal = ""
        self.verified: bool | None = None
        self.refuted = False             # weryfikacja: "błąd" przeciwnika nie jest błędem
        self.reverified = False
        self.hidden_depth: int | None = None
        self.calibrated = False
        self.err_raw: float | None = None
        self.err_model: float | None = None   # odsetek błędów wg samego modelu (bez partii)
        self.err_games: float | None = None   # odsetek błędów w partiach (gdy są)
        self.hidden_checked = False            # głębokość ukrycia sprawdzona
        self.hidden_max: int | None = None     # do jakiej głębokości (gdy hidden_depth = None)
        self.lichess_skipped = False           # Lichess nie pytany (poprzednia pozycja bez partii)
        self.cal_ver = -1                      # wersja krzywej kalibracji użyta w tej pozycji
        self.error = 0.0
        self.p_good = 1.0
        self.only_move = False
        self.moment: dict | None = None  # opis trudnego momentu (węzeł przeciwnika)
        self.hidden = False
        self.move_games: dict[str, int] = {}  # ile partii z każdym ruchem
        self.src_games: dict[str, tuple] = {}  # (lokalnie, Lichess) dla każdego ruchu
        self.novelty: dict | None = None      # (węzeł po naszym ruchu) opis nowinki
        self.family = ""
        self.opp_games = 0
        self.share = 1.0 if parent is None else -1.0  # docelowy udział budżetu poddrzewa (ustawia rodzic)
        self.used = 0                                  # pozycje przeanalizowane w poddrzewie
        self.w = 1.0                                   # waga wśród rodzeństwa przy podziale budżetu
        self.bpar = parent                             # rodzic budżetowy: niezmienny (parent bywa przepinany)
        self.n_good = 0                                # (węzeł przeciwnika) liczba dobrych ruchów
        self.good_exact = False                        # ... policzona dokładnie (pozostałe to błędy)

    def path(self) -> list["Node"]:
        out, p = [], self
        while p is not None:
            out.append(p)
            p = p.parent
        return out[::-1]

    @property
    def games(self) -> int | None:
        vals = [g for g in (self.local_games, self.lichess_games) if g is not None]
        return sum(vals) if vals else None


class HumanPolicy:
    """Model ludzkich ruchów zmieszany ze statystykami partii z wybranego zakresu rankingu
    (i, jeśli wczytano przeciwnika, z jego własnymi ruchami)."""

    def __init__(self, params: SearchParams, maia, stats: explorer_mod.Stats,
                 book: opponent_mod.Book | None = None):
        self.p = params
        self.maia = maia
        self.stats = stats
        self.book = book
        self.truncated_below: int | None = None
        self.ctx = human_mod.context_for(params.use_local_db, params.use_lichess, params.lichess_source,
                                         params.speeds)

    def counts(self, board: chess.Board, skip_local: bool = False, skip_lichess: bool = False):
        """-> (partie per ruch razem, partie lokalnie, partie Lichess, {ruch: (lokalnie, Lichess)})

        ``skip_*``: poprzednia pozycja nie ma partii w tym źródle, więc ta też nie ma (bez zapytania)."""
        merged: dict[str, int] = {}
        src: dict[str, list] = {}
        local_total = lichess_total = None
        self.truncated_below = None  # (ostatnie zapytanie) Lichess obciął listę ruchów: brakujące < tyle partii
        if self.p.use_local_db and self.stats.local.available:
            if skip_local:
                local_total = 0
            else:
                r = self.stats.local.query(board, self.p.elo_min, self.p.elo_max)
                if not r.get("beyond_index"):
                    local_total = r["total"]
                    for m in r["moves"]:
                        merged[m.uci] = merged.get(m.uci, 0) + m.games
                        src.setdefault(m.uci, [0, 0])[0] += m.games
        if self.p.use_lichess and self.stats.lichess.enabled:
            r = ({"available": True, "total": 0, "moves": []} if skip_lichess else
                 self.stats.lichess_query(board, self.p.elo_min, self.p.elo_max, self.p.speeds,
                                          self.p.lichess_source))
            # lista ruchów obcięta do limitu (explorer): ruchu spoza listy nie wolno uznać za
            # nigdy niegrany - ma najwyżej tyle partii co najrzadszy ruch z listy
            self.truncated_below = (None if r.get("complete", True) or not r.get("available")
                                    else r.get("min_games") or None)
            if r["available"]:
                lichess_total = r["total"]
                for m in r["moves"]:
                    merged[m["uci"]] = merged.get(m["uci"], 0) + m["games"]
                    src.setdefault(m["uci"], [0, 0])[1] += m["games"]
        return merged, local_total, lichess_total, {u: tuple(v) for u, v in src.items()}

    def __call__(self, board: chess.Board, history: list[chess.Board] | None = None,
                 skip_local: bool = False, skip_lichess: bool = False):
        """-> (rozkład ruchów, rozkład modelu, partie per ruch, partie lokalnie, partie Lichess,
        partie przeciwnika z tą pozycją)"""
        maia = self.maia.probs(board, self.p.elo_min, self.p.elo_max, history, self.ctx)
        counts, lt, lit, _ = self.counts(board, skip_local, skip_lichess)
        n = sum(counts.values())
        legal = {m.uci() for m in board.legal_moves}
        if not maia:  # brak modelu - same statystyki albo rozkład równomierny
            maia = {u: 1 / len(legal) for u in legal} if legal else {}
        if n == 0:
            out = dict(maia)
        else:
            out = {u: (counts.get(u, 0) + PRIOR_GAMES * maia.get(u, 0.0)) / (n + PRIOR_GAMES) for u in legal}
        opp_n = 0
        if self.book is not None and board.turn != self.p.side:
            opp_n, od = self.book.dist(board)
            if od:
                lam = opp_n / (opp_n + OPP_PRIOR)
                out = {u: (1 - lam) * out.get(u, 0.0) + lam * od.get(u, 0.0) for u in legal}
        s = sum(out.values()) or 1.0
        out = {u: v / s for u, v in sorted(out.items(), key=lambda kv: -kv[1])}
        return out, maia, counts, lt, lit, opp_n


class Job:
    def __init__(self, params: SearchParams):
        self.id = uuid.uuid4().hex[:10]
        self.params = params
        self.status = "queued"
        self.message = ""
        self.progress = 0
        self.total = params.budget
        self.started = time.time()
        self.finished: float | None = None
        self.load: dict | None = None       # profil obciążenia (procesy/wątki/Hash), gdy szukanie ruszy
        self.cancel = threading.Event()     # przerwij od razu (bez weryfikacji)
        self.finish = threading.Event()     # zakończ szukanie, ale zweryfikuj wyniki
        self.on_checkpoint = None           # zapis wyników częściowych
        self.result: dict | None = None
        self.error: str | None = None
        self.saved_as: str | None = None    # id pliku awaryjnego, gdy zapis pod własnym id się nie udał
        self.verify_eta: float | None = None  # szacowany czas weryfikacji (s), ustawia Searcher

    def info(self) -> dict:
        elapsed = (self.finished or time.time()) - self.started
        eta = None
        if self.status == "running":
            if self.params.deadline:
                eta = max(0.0, self.params.deadline - time.time())
            elif self.progress and self.total:
                eta = elapsed / self.progress * max(0, self.total - self.progress)
        return {"id": self.id, "status": self.status, "message": self.message,
                "progress": self.progress, "total": self.total, "elapsed": round(elapsed),
                "eta": round(eta) if eta is not None else None, "error": self.error,
                "deadline": self.params.deadline or None, "finishing": self.finish.is_set(),
                "verify_eta": round(self.verify_eta) if self.verify_eta is not None else None,
                "saved_as": self.saved_as, "load": self.load}


def _is_recapture(board: chess.Board, move: chess.Move, last: chess.Move | None) -> bool:
    return last is not None and board.is_capture(move) and move.to_square == last.to_square


def _follow_mistake(d: dict) -> bool:
    """Czy rozwijać dalej błąd przeciwnika: zwykle nie (już się pomylił), chyba że to częsty ruch,
    po którym nie mamy jeszcze wygranej - wtedy to my musimy znać, co dalej (np. 5.Nxf7 w Traxlerze)."""
    return d["p"] >= POPULAR_MISTAKE_P and d["cp"] < WINNING_CP


def _obvious_good(good: list[dict], p_good: float) -> bool:
    """Dobre ruchy są oczywiste, gdy ludzie razem grają je prawie zawsze - wg rozkładu ruchów
    (partie + model, po kalibracji) albo wg samego modelu."""
    maia = sum(d.get("maia", 0.0) or 0.0 for d in good)
    return p_good >= NARROW_MAX_GOOD_P or maia >= NARROW_MAX_GOOD_P


def _cap(items: list, keyf, quota: int) -> list:
    """Najwyżej ``quota`` elementów z każdej grupy (reszta odpada), kolejność bez zmian."""
    out, cnt = [], Counter()
    for it in items:
        k = keyf(it)
        if cnt[k] < quota:
            cnt[k] += 1
            out.append(it)
    return out


def _diversify(items: list, keyf, quota: int) -> list:
    """Najpierw najwyżej ``quota`` elementów z każdej grupy, potem reszta w tej samej kolejności."""
    if quota <= 0:
        return list(items)
    first, rest, cnt = [], [], Counter()
    for it in items:
        k = keyf(it)
        if cnt[k] < quota:
            cnt[k] += 1
            first.append(it)
        else:
            rest.append(it)
    return first + rest


class Searcher:
    def __init__(self, params: SearchParams, job: Job | None = None,
                 eng: engine_mod.Engine | None = None, maia=None,
                 stats: explorer_mod.Stats | None = None):
        self.p = params
        self.job = job
        # profil obciążenia (zakładka „Obciążenie”): K procesów silnika liczy K pozycji naraz
        self.load: dict | None = None
        self._own_pool = eng is None
        if eng is None:
            eng, self.load = engine_mod.search_pool()
        elif isinstance(eng, engine_mod.EnginePool):
            self.load = eng.profile or None
        self.eng = eng
        if job is not None:
            job.load = self._load_info()  # profil trwającego szukania (zakładka „Obciążenie”)
        # płytkie analizy (głębokość ukrycia) - osobny mały silnik z czyszczoną pamięcią
        self.eng_shallow = eng if not self._own_pool else engine_mod.shallow()
        self.maia = maia or human_mod.shared(human_mod.context_for(
            params.use_local_db, params.use_lichess, params.lichess_source, params.speeds))
        if hasattr(self.maia, "load"):
            self.maia.load()  # Maia-3, która nie działa, przełącza się tu na Maię-2 (nazwa do kalibracji)
        self.stats = stats or explorer_mod.shared()
        self.book = opponent_mod.shared().get(params.opponent) if params.opponent else None
        self.policy = HumanPolicy(params, self.maia, self.stats, self.book)
        self.side = params.side
        self.analysed = 0
        self.nodes: dict[int, Node] = {}
        self.tt: dict[tuple[str, int], Node] = {}
        self.fam_count: Counter = Counter()
        self.calib = calib_mod.Calibration(
            getattr(self.maia, "name", "maia2"), params.elo_min, params.elo_max,
            calib_mod.source_of(params.use_local_db, params.use_lichess, params.lichess_source))
        self.t0 = time.time()
        self._last_ckpt = time.time()
        self.stats_info: dict = {}
        self.pre_boards = self._pre_boards()
        self._alive_ids: set[int] | None = None
        self._order: list[Node] = []           # węzły posortowane po półruchu (do _mark_alive)
        self.cut_count = 0                     # ile pozycji odcięła weryfikacja naszych ruchów
        self._vcp: dict[int, int] = {}         # oceny pozycji po naszych ruchach z głębokości weryfikacji
        self.engine_error: str | None = None   # silnik przestał działać - szukanie skończone wcześniej
        self._verify_t0: float | None = None   # początek weryfikacji
        self._halted = False                   # szukanie musi się skończyć (przerwanie, awaria silnika)
        self._errors_in_row = 0
        self.limits_hit: set[str] = set()      # które limity zakończyły szukanie (telemetria)
        self.errors: list[str] = []            # błędy przy rozwijaniu pozycji (poza silnikiem)
        self.timing: Counter = Counter()       # czas (s) w częściach szukania (telemetria)
        self.counts: Counter = Counter()       # liczniki zdarzeń (telemetria)
        self.deep_fam: Counter = Counter()     # pogłębione pozycje per rodzina (telemetria, limit rodziny)
        self.deep_roots: Counter = Counter()   # pogłębione pozycje per dokładny ruch, pod którym leżą (id węzła)
        self.deep_root_loss: dict[int, float] = {}  # strata najlepszego złego ruchu w chwili pogłębiania
        self._verify_items = 28                # szacowana liczba wyników do weryfikacji (aktualizuje zapis częściowy)
        self._tele0 = self._tele_snapshot()     # stan liczników na starcie (telemetria = różnica)
        # równoległe rozwijanie (kilka procesów silnika): drzewo zmienia jeden wątek naraz (blokada
        # ``_cv``), silniki liczą równolegle - wątek oddaje blokadę na czas analizy (EnginePool.gate)
        self._cv = threading.Condition(threading.Lock())
        self._inflight = 0                     # ile pozycji jest właśnie rozwijanych (analiza w toku)
        self._busy: set[int] = set()           # ich id (dla _reshare: nadal otwarte)
        self._ckpt_wanted = False              # zapis częściowy czeka, aż skończą się analizy w toku
        self._halt_ev = threading.Event()      # przerwij analizy pozostałych procesów (awaria jednego)
        self._par = 1                          # liczba równoległych wątków rozwijania

    # ------------------------------------------------------------ pomocnicze
    def _pre_boards(self) -> list[chess.Board]:
        p = self.p
        if not p.pre_fen:
            return []
        try:
            b = chess.Board(p.pre_fen)
            out = []
            for u in p.pre_moves:
                out.append(b.copy(stack=False))
                b.push(chess.Move.from_uci(u))
            return out[-8:]
        except (ValueError, AssertionError):
            return []

    def _history(self, node: Node) -> list[chess.Board]:
        boards = [x.board for x in node.path()[:-1]]
        return (self.pre_boards + boards)[-8:]

    def _status(self, msg: str) -> None:
        if self.job:
            self.job.message = msg
            self.job.progress = self.analysed if not self.job.total else min(self.analysed, self.job.total)
            if self._verify_t0 is None:
                self._update_verify_eta()

    def _update_verify_eta(self) -> None:
        """Szacowany czas weryfikacji po szukaniu (``job.verify_eta``, s) - w trybie liczby pozycji
        czas szukania (``eta``) go nie obejmuje. W trybie do godziny None (weryfikacja mieści się
        w czasie do końca)."""
        if not self.job:
            return
        if self.p.deadline:
            self.job.verify_eta = None
            return
        eta = self._verify_items * self._verify_estimate()
        if self.p.verify_minutes:
            eta = min(eta, 60.0 * self.p.verify_minutes)
        self.job.verify_eta = eta

    def _verify_plan(self, lt: int, lh: int, ln: int) -> tuple[int, int, int]:
        """Ile pułapek, linii i nowinek weryfikować (z ``lt``/``lh``/``ln`` wyników)."""
        ct, ch, cn = self._caps()
        return (min(60, lt, max(10, round(0.2 * min(lt, ct)))),
                min(25, lh, max(8, round(0.2 * min(lh, ch)))),
                min(25, ln, max(10, round(0.2 * min(ln, cn)))))

    def _cancelled(self) -> bool:
        return bool(self.job and self.job.cancel.is_set())

    def _finishing(self) -> bool:
        return bool(self.job and self.job.finish.is_set())

    def _stop_expanding(self) -> bool:
        if self._cancelled() or self._finishing():
            return True
        p = self.p
        if p.deadline and time.time() >= self._expand_end():
            return True
        if len(self.nodes) >= MAX_NODES:
            self.limits_hit.add("nodes")
            return True
        # analizy w toku (kilka procesów silnika) też zużyją budżet
        return p.budget > 0 and self.analysed + self._inflight >= p.budget

    def _expand_end(self) -> float:
        """Tryb do godziny: koniec rozwijania pozycji (deadline minus rezerwa na weryfikację)."""
        p = self.p
        total = max(60.0, p.deadline - self.t0)
        reserve = max(600.0, 0.12 * total) if total > 3600 else 0.2 * total  # czas na weryfikację
        # weryfikacja na większej głębokości jest wykładniczo droższa niż szukanie
        extra = max(0, p_depth(p) - p.depth - 3)
        reserve = min(0.4 * total, reserve * VERIFY_COST ** extra)
        return p.deadline - reserve

    def _verify_end(self) -> float | None:
        """Chwila, do której musi skończyć się weryfikacja (None = bez limitu)."""
        if self.p.deadline:
            return self.p.deadline + 300
        if self.p.verify_minutes and self._verify_t0:
            return self._verify_t0 + 60 * self.p.verify_minutes
        return None

    def _verify_time_over(self) -> bool:
        end = self._verify_end()
        return self._cancelled() or bool(end and time.time() > end)

    def _vanalyse(self, board: chess.Board, depth: int, multipv: int = 1,
                  moves: list[chess.Move] | None = None) -> list:
        """Analiza przy weryfikacji z twardym limitem czasu (deadline + 5 min). Gdy czasu brakuje
        albo silnik nie zdążył osiągnąć głębokości, rzuca VerifyTimeout i wynik jest odrzucany
        (nie wolno mieszać płytszych ocen z głębokimi)."""
        if self._verify_time_over():
            raise VerifyTimeout()
        end = self._verify_end()
        left = None
        if end:
            left = end - time.time()
            if left <= 0:
                raise VerifyTimeout()
        cut_before = getattr(self.eng, "truncated", 0)
        lines = self.eng.analyse(board, depth=depth, multipv=multipv, moves=moves, max_time=left)
        if left is not None and getattr(self.eng, "truncated", 0) > cut_before:
            raise VerifyTimeout()  # limit czasu skończył analizę przed żądaną głębokością
        return lines

    def my_cp(self, line: engine_mod.Line) -> int:
        return line.cp_for(self.side)

    def _line_text(self, node: Node) -> str:
        return " ".join(n.san for n in node.path()[1:]) or "(start)"

    def node_depth(self, node: Node) -> int:
        """Głębokość silnika od dojścia: pełna (``depth``) od DEPTH_FULL_REACH, ``depth`` -
        DEPTH_MID_DROP od DEPTH_MID_REACH, niżej coraz płycej (log dojścia) do ``depth_min`` przy
        DEPTH_LOW_REACH. Bez ``depth_min`` (0 albo ≥ depth) zawsze pełna. Każdy półruch głębokości
        to ok. 1,4-1,8× czasu, a większość pozycji ma małe dojście."""
        p = self.p
        lo = p.depth_min if 0 < p.depth_min < p.depth else p.depth
        if lo >= p.depth:
            return p.depth
        r = max(node.reach, 1e-9)
        if r >= DEPTH_FULL_REACH:
            return p.depth
        mid = max(lo, p.depth - DEPTH_MID_DROP)
        if r >= DEPTH_MID_REACH:
            return mid
        if r <= DEPTH_LOW_REACH:
            return lo
        t = math.log10(r / DEPTH_LOW_REACH) / math.log10(DEPTH_MID_REACH / DEPTH_LOW_REACH)  # 0..1
        return int(round(lo + t * (mid - lo)))

    @staticmethod
    def _prio(creach: float, reach: float) -> float:
        return math.sqrt(max(creach, 1e-12) * max(reach, 1e-12))

    def _add_child(self, parent: Node, mv: chess.Move, pr: float, cond: float, mult: float,
                   my_cp: int | None, novelty: dict | None = None) -> Node | None:
        """Dziecko węzła; gdy ta sama pozycja już jest w drzewie (transpozycja) - łączymy węzły.
        Zwraca węzeł do wstawienia do kolejki albo None."""
        u = mv.uci()
        nb = parent.board.copy(stack=False)
        nb.push(mv)
        key = (nb.epd(), parent.ply + 1)
        reach = parent.reach * pr
        creach = parent.creach * cond * mult
        parent.edge_p[u] = pr
        parent.edge_cp[u] = my_cp
        ex = self.tt.get(key)
        if ex is not None:
            if ex is parent or ex.parent is None:
                return None
            parent.children[u] = ex
            ex.parents.append((parent, u))
            # Priorytet w trakcie szukania: maksimum po drogach (nigdy zawyżone). Suma liczyłaby
            # kilka razy drogi wymagające różnych kolejności NASZYCH ruchów (zagramy tylko jedną);
            # dokładne dojście liczy compute_reach().
            prev_reach = ex.reach
            ex.reach = max(ex.reach, reach)
            ex.creach = max(ex.creach, creach)
            if not ex.expanded and ex.used == 0 and reach > 2 * prev_reach and ex.bpar is not parent:
                # nowa droga jest dużo bardziej prawdopodobna: budżet tej pozycji rozliczamy w jej
                # poddrzewie, a nie w rzadkiej gałęzi, która ją pierwsza znalazła
                ex.bpar, ex.share, ex.w = parent, -1.0, 1.0
                self.counts["bpar_moved"] += 1
                ex.prio = self._prio(ex.creach, ex.reach)
                return ex
            new = self._prio(ex.creach, ex.reach)
            if not ex.expanded and new > ex.prio * 1.01:
                ex.prio = new
                return ex
            return None
        child = Node(nb, parent, mv, reach, prob=pr, creach=creach)
        child.prio = self._prio(creach, reach)
        child.my_cp = my_cp
        child.novelty = novelty
        child.family = parent.family if parent.ply >= 2 else (parent.family + " " + u).strip()
        self.tt[key] = child
        self.nodes[child.id] = child
        parent.children[u] = child
        return child

    # ------------------------------------------------------------ rozwijanie
    def expand(self, node: Node) -> list[Node]:
        node.expanded = True
        b = node.board
        if b.is_game_over():
            node.terminal = b.result()
            return []
        if self._is_repetition(node):
            node.terminal = "powtórzenie"
            node.my_cp = node.best_cp = 0
            self.counts["repetitions"] += 1
            return []
        before = self.analysed
        out = self._expand_mine(node) if b.turn == self.side else self._expand_opponent(node)
        self._assign_shares(node, out)
        if b.turn != self.side:
            self._precision_boost(node, out)
        spent = self.analysed - before
        if spent:
            x = node
            while x is not None:
                x.used += spent
                x = x.bpar
        return out

    @staticmethod
    def _is_repetition(node: Node) -> bool:
        """Ta sama pozycja była już na drodze w ostatnich półruchach (bez bić i ruchów pionami
        pomiędzy) - np. wieczny szach. Dalej nie ma czego szukać: remis."""
        if node.board.halfmove_clock < 4:
            return False
        epd = node.board.epd()
        x, k = node.parent, 0
        while x is not None and k < min(REPETITION_PLIES, node.board.halfmove_clock):
            if x.board.epd() == epd:
                return True
            x, k = x.parent, k + 1
        return False

    # ---------------------------------------------- rozdział budżetu na rozgałęzienia
    def _assign_shares(self, node: Node, kids: list[Node]) -> None:
        """Docelowy udział budżetu dla poddrzew dzieci: na ruchu przeciwnika ~ p^spread (rzadsze
        ruchy dostają więcej, niż wynikałoby z samego p, ale nadal mniej od częstych), na naszym ruchu
        po równo (nasze kandydaty z mniejszą wagą dla ruchów spoza top N). Udział dziecka zależy tylko
        od pierwszego rodzica (transpozycje nie dzielą budżetu drugi raz)."""
        spread = self.p.spread
        new = [c for c in kids if c.bpar is node and c.share < 0]
        if not new:
            return
        if spread > 0 and node.board.turn != self.side:
            edge = {c.id: node.edge_p.get(u, c.prob) for u, c in node.children.items()}
            for c in new:
                c.w = max(edge.get(c.id, c.prob), 1e-4) ** spread
        # na naszym ruchu waga c.w ustawiona przy tworzeniu (_expand_mine): mult · exp(-strata/skala)
        tot = sum(c.w for c in new) or 1.0
        for c in new:
            c.share = node.share * c.w / tot

    def _reshare(self) -> None:
        """Przydział wyczerpanych poddrzew wraca do rodzeństwa: poddrzewo bez żadnej pozycji do
        rozwinięcia (koniec głębokości, mat, wymuszona linia) dostaje przydział równy temu, co
        zużyło, a resztę przydziału rodzica dzielą wagami poddrzewa, które nadal można rozwijać."""
        n_total = max(self.analysed, 1)
        # rodzic budżetowy ma zawsze o 1 półruch mniej (klucz transpozycji zawiera półruch)
        nodes = sorted(self.nodes.values(), key=lambda x: (x.ply, x.id))
        kids: dict[int, list[Node]] = {}
        for x in nodes:
            if x.bpar is not None:
                kids.setdefault(x.bpar.id, []).append(x)
        is_open: dict[int, bool] = {}
        for x in reversed(nodes):
            is_open[x.id] = ((not x.expanded and x.ply < self.p.max_plies) or x.id in self._busy
                             or any(is_open[c.id] for c in kids.get(x.id, ())))
        for x in nodes:
            ks = kids.get(x.id)
            if not ks:
                continue
            opened = [c for c in ks if is_open[c.id]]
            frozen = 0.0
            for c in ks:
                if not is_open[c.id]:
                    c.share = c.used / n_total
                    frozen += c.share
            tot = sum(c.w for c in opened)
            if tot > 0:
                rest = max(0.0, x.share - frozen)
                for c in opened:
                    c.share = rest * c.w / tot

    def _overuse(self, node: Node) -> float:
        """Największe przekroczenie przydziału budżetu przez przodków węzła (1.0 = dokładnie
        przydział). 0 przy wyłączonym rozdziale albo na początku szukania."""
        if self.p.spread <= 0 or self.analysed < self._fair_from():
            return 0.0
        n = self.analysed
        worst = 0.0
        a = node.bpar
        while a is not None:
            if a.share >= 0:
                # przydział co najmniej MIN_ALLOW pozycji: drobne gałęzie dostają kilka pozycji,
                # zanim zaczną ustępować (bez tego ułamek pozycji = przekroczenie od razu)
                r = a.used / max(a.share * n, MIN_ALLOW)
                if r > worst:
                    worst = r
            a = a.bpar
        return worst

    def _fair_from(self) -> int:
        """Od ilu przeanalizowanych pozycji działa rozdział (przy małym budżecie wcześniej)."""
        b = self.p.budget
        return min(FAIR_FROM, max(20, b // 5)) if b > 0 else FAIR_FROM

    def _qkey(self, node: Node) -> tuple[int, float]:
        """Klucz w kolejce: najpierw pozycje, których przodkowie nie przekroczyli przydziału
        (wg priorytetu), potem reszta (priorytet osłabiony o kwadrat przekroczenia)."""
        r = self._overuse(node)
        p = self.p
        if p.family_share < 1 and node.family and self.analysed > self._fair_from():
            # limit rodziny (pierwszy ruch + odpowiedź) jako jeszcze jeden przydział
            r = max(r, self.fam_count[node.family] / (p.family_share * self.analysed))
        if r > OVERUSE:
            return 1, -node.prio / (r * r)
        return 0, -node.prio

    @staticmethod
    def _skip_sources(node: Node) -> tuple[bool, bool]:
        """Czy można pominąć zapytanie do Lichess: każda poprzednia pozycja w drzewie ma tam 0 partii.
        (Prawie zawsze wtedy ta też ma 0; wyjątek to transpozycja spoza drzewa - dla wyników
        dopytujemy w _fill_rarity.) Baza lokalna jest pytana zawsze - to ułamek milisekundy."""
        pars = [par for par, _ in node.parents]
        skip = bool(pars) and all(par.lichess_games == 0 for par in pars)
        node.lichess_skipped = skip
        return False, skip

    def _expand_mine(self, node: Node) -> list[Node]:
        p = self.p
        counts, lt, lit, src = self.policy.counts(node.board, *self._skip_sources(node))
        node.move_games, node.local_games, node.lichess_games, node.src_games = counts, lt, lit, src
        trunc = getattr(self.policy, "truncated_below", None)
        total = node.games or 0
        theory = total >= p.theory_min_games
        multipv = max(p.my_candidates, p.novelty_multipv if theory else 0)
        depth = self.node_depth(node)
        if p.novelty_two_phase and multipv > p.my_candidates and depth > 12:
            lines = self._two_phase(node.board, depth, multipv)
        elif p.my_two_phase and multipv > 1 and depth > 12:
            lines = self._two_phase_mine(node.board, depth, multipv)
        else:
            lines = self.eng.analyse(node.board, depth=depth, multipv=multipv)
        self.analysed += 1
        self.fam_count[node.family] += 1
        if not lines:
            return []
        node.lines = lines
        best = self.my_cp(lines[0])
        node.best_cp = node.my_cp = best
        if best < p.min_eval:
            node.terminal = "poniżej progu"
            return []
        if best >= WINNING_CP:
            node.terminal = "wygrana"
            return []
        out = []
        for i, line in enumerate(lines):
            cp = self.my_cp(line)
            if cp < p.min_eval or best - cp > p.max_drop:
                continue
            games = counts.get(line.move, 0)
            share = games / total if total else 0.0
            rare = games <= p.novelty_max_games or (total > 0 and share <= p.novelty_max_share)
            is_novelty = theory and rare and best - cp <= p.novelty_max_loss
            mv = chess.Move.from_uci(line.move)
            # dodatkowe ruchy spoza top N (w pozycjach teoretycznych: boczne warianty i nowinki)
            # dostają niższy priorytet, żeby nie rozpraszać budżetu
            mult = 1.0 if i < p.my_candidates else (0.4 if is_novelty else 0.25)
            nov = None
            if is_novelty:
                loc, lich = src.get(line.move, (0, 0))
                nov = {"games": games, "parent_games": total, "share": round(share, 4),
                       "local": loc, "lichess": lich, "best_cp": best,
                       "best_move": lines[0].move, "loss": best - cp, "tn": games == 0}
                if trunc and not lich:
                    # Lichess podał tylko część ruchów (limit listy), a tego wśród nich nie ma: mógł
                    # być grany, tylko rzadziej niż najrzadszy z listy - to nie TN
                    nov["tn"] = False
                    nov["games_lt"] = trunc
                    self.counts["tn_truncated"] += 1
            child = self._add_child(node, mv, 1.0, 1.0, mult, cp, nov)
            if child is not None:
                if child.bpar is node and child.share < 0:
                    child.w = mult * math.exp(-(best - cp) / MY_LOSS_SCALE)
                out.append(child)
        return out

    def _expand_opponent(self, node: Node) -> list[Node]:
        p = self.p
        b = node.board
        t0 = time.time()
        policy, maia, counts, lt, lit, opp_n = self.policy(b, self._history(node), *self._skip_sources(node))
        self.timing["policy"] += time.time() - t0
        node.policy, node.maia_p, node.move_games = policy, maia, counts
        node.local_games, node.lichess_games, node.opp_games = lt, lit, opp_n
        node.games_total = sum(counts.values())
        depth = self.node_depth(node)
        # płytszy przegląd tylko po to, by znać najlepsze ruchy silnika; dokładne oceny niżej
        lines = self.eng.analyse(b, depth=max(10, depth - 4), multipv=3)
        self.analysed += 1
        self.fam_count[node.family] += 1
        if not lines:
            return []
        node.lines = lines
        evals: dict[str, int] = {l.move: self.my_cp(l) for l in lines}
        pvs: dict[str, list[str]] = {l.move: l.pv for l in lines}
        chosen, cum = [], 0.0
        for u, pr in policy.items():
            if len(chosen) >= p.opp_max_replies + 2 or (cum >= p.opp_coverage and len(chosen) >= 1):
                break
            chosen.append(u)
            cum += pr
        # Wszystkie kandydaty (ludzkie + najlepsze silnika) oceniamy JEDNYM przeszukaniem
        # MultiPV z ograniczeniem do tych ruchów - wtedy oceny są ze sobą porównywalne.
        cands = list(dict.fromkeys(chosen + [l.move for l in lines]))
        # Na pełnej głębokości: ruchy, które mogą wejść do drzewa (najczęstsze + najlepszy silnika).
        # Rzadsze ruchy liczą się tylko do odsetka błędów - wystarczy im ocena z płytszego
        # przeszukania, przesunięta o różnicę ocen najlepszego ruchu między głębokościami.
        # Pełna głębokość tylko dla ruchów granych co najmniej OPP_FULL_P i najlepszego ruchu silnika;
        # rzadsze (nawet wśród opp_max_replies) idą płycej, z przesunięciem ocen jak wyżej.
        main = list(dict.fromkeys([u for u in chosen[:p.opp_max_replies] if policy.get(u, 0.0) >= OPP_FULL_P]
                                  + [lines[0].move]))
        if p.opp_extra_shallow:
            self.counts["opp_rare_shallow"] += sum(1 for u in chosen[:p.opp_max_replies] if u not in main)
        extra = [u for u in cands if u not in main] if p.opp_extra_shallow else []
        if not p.opp_extra_shallow:
            main = cands
        if len(main) > 1 or extra:
            full = self.eng.analyse(b, depth=depth, multipv=len(main),
                                    moves=[chess.Move.from_uci(u) for u in main])
            if full:
                evals = {l.move: self.my_cp(l) for l in full}
                pvs.update({l.move: l.pv for l in full})
                if extra:
                    self._shallow_extras(b, depth, lines[0].move, extra, evals, pvs)
        self._score_opponent(node, evals, pvs)

        # dane do kalibracji modelu: pozycje z partiami (ta sama definicja błędu co przy stosowaniu)
        if (node.games_total >= calib_mod.MIN_GAMES and not opp_n and node.err_games is not None
                and node.err_model and any(d["loss"] >= MISTAKE for d in node.move_info)):
            self.calib.add(node.err_model, node.err_games, b.epd())

        if node.best_cp >= WINNING_CP:
            node.terminal = "wygrana"
            return []
        out = []
        replies = 0
        for d in node.move_info:
            u = d["uci"]
            mistake = d["loss"] >= MISTAKE and not d["best"]
            if mistake and not _follow_mistake(d):
                continue
            if not d["best"] and replies >= p.opp_max_replies:
                continue
            if d["cp"] < p.min_eval:
                continue  # nie powinno się zdarzyć (minimax), ale na wszelki wypadek
            pr = d["p"]
            cond = pr / node.p_good if not mistake else pr
            child = self._add_child(node, chess.Move.from_uci(u), pr, max(cond, 0.05), 1.0, d["cp"])
            if child is not None:
                out.append(child)
            replies += 1
        return out

    def _two_phase_mine(self, b: chess.Board, depth: int, multipv: int) -> list:
        """Nasze MultiPV (poza teorią) dwufazowo: płytki przegląd kandydatów, na pełnej głębokości
        najlepszy i ruchy, które z zapasem TWO_PHASE_MARGIN mieszczą się w ``min_eval`` / ``max_drop``.
        Średnio odpada ~1/3 linii (ruchy, których i tak nie rozwijamy); pomiar: ~12% mniej czasu."""
        p = self.p
        quick = self.eng.analyse(b, depth=max(10, depth - 6), multipv=multipv)
        if not quick:
            return quick
        best = self.my_cp(quick[0])
        keep = [l.move for i, l in enumerate(quick)
                if i == 0 or (self.my_cp(l) >= p.min_eval - TWO_PHASE_MARGIN
                              and best - self.my_cp(l) <= p.max_drop + TWO_PHASE_MARGIN)]
        if len(keep) == len(quick):
            return self.eng.analyse(b, depth=depth, multipv=multipv)
        self.counts["my_two_phase_dropped"] += len(quick) - len(keep)
        return self.eng.analyse(b, depth=depth, multipv=len(keep),
                                moves=[chess.Move.from_uci(u) for u in keep])

    def _two_phase(self, b: chess.Board, depth: int, multipv: int) -> list:
        """Szerokie MultiPV (nowinki w teorii) dwufazowo: najpierw wszystkie kandydaty płytko,
        potem na pełnej głębokości tylko te, które mają szansę zmieścić się w progach. Każda
        dodatkowa linia MultiPV zabiera moc pozostałym, więc tak jest kilka razy taniej."""
        p = self.p
        quick = self.eng.analyse(b, depth=max(10, depth - 6), multipv=multipv)
        if len(quick) <= p.my_candidates:
            return self.eng.analyse(b, depth=depth, multipv=multipv)
        best = self.my_cp(quick[0])
        margin = TWO_PHASE_MARGIN
        keep = [l.move for i, l in enumerate(quick)
                if i < p.my_candidates or (self.my_cp(l) >= p.min_eval - margin
                                           and best - self.my_cp(l) <= max(p.max_drop, p.novelty_max_loss) + margin)]
        self.counts["two_phase_dropped"] += len(quick) - len(keep)
        return self.eng.analyse(b, depth=depth, multipv=len(keep),
                                moves=[chess.Move.from_uci(u) for u in keep])

    def _shallow_extras(self, b: chess.Board, depth: int, best: str, extra: list[str],
                        evals: dict[str, int], pvs: dict[str, list[str]]) -> None:
        """Rzadsze ruchy przeciwnika: jedna płytsza analiza MultiPV (te ruchy + najlepszy), oceny
        przesunięte tak, żeby najlepszy ruch miał ocenę z pełnej głębokości (porównywalne straty)."""
        d = max(10, depth - 4)
        sh = self.eng.analyse(b, depth=d, multipv=len(extra) + 1,
                              moves=[chess.Move.from_uci(u) for u in extra + [best]])
        ev = {l.move: self.my_cp(l) for l in sh}
        if best not in ev or best not in evals:
            return
        shift = evals[best] - ev[best]
        for l in sh:
            if l.move != best:
                evals[l.move] = ev[l.move] + shift
                pvs.setdefault(l.move, l.pv)
        self.counts["shallow_extras"] += len(extra)

    def _score_opponent(self, node: Node, evals: dict[str, int], pvs: dict[str, list[str]],
                        shallow: bool = True) -> None:
        """Straty, odsetek błędów, kalibracja i trudny moment w pozycji przeciwnika."""
        b = node.board
        policy = node.policy
        best_u = min(evals, key=evals.get)  # przeciwnik minimalizuje naszą ocenę
        opp_best = evals[best_u]
        node.best_cp = node.my_cp = opp_best
        wc_best = win_chance(opp_best)
        info = []
        for u, cp in sorted(evals.items(), key=lambda kv: -policy.get(kv[0], 0)):
            loss = max(0.0, win_chance(cp) - wc_best)
            d = {"uci": u, "san": b.san(chess.Move.from_uci(u)), "p": round(policy.get(u, 0.0), 4),
                 "maia": round(node.maia_p.get(u, 0.0), 4), "games": node.move_games.get(u, 0),
                 "cp": cp, "loss": round(loss, 4), "best": u == best_u}
            if loss >= MISTAKE:  # jak ukarać błąd: linia silnika po złym ruchu
                d["pv"] = refutation(b, pvs.get(u, []))
            info.append(d)
        # Czy pozostałe (nieocenione) ruchy też są błędami? Tak, jeśli drugi najlepszy ruch
        # silnika (spośród ocenionych są wszystkie z top-3) jest już błędem.
        ranked = sorted(info, key=lambda d: d["loss"])
        others_bad = len(ranked) >= 2 and ranked[1]["loss"] >= MISTAKE
        rest = max(0.0, 1 - sum(d["p"] for d in info))
        error = sum(d["p"] for d in info if d["loss"] >= MISTAKE) + (rest if others_bad else 0.0)
        node.err_raw = round(error, 4)
        node.calibrated = False
        bad_now = [d for d in info if d["loss"] >= MISTAKE]
        good_now = [d for d in info if d["loss"] < MISTAKE]
        # błąd wg samego modelu i wg partii - ta sama definicja (z resztą nieocenionych ruchów)
        mp = node.maia_p
        err_model = sum(mp.get(d["uci"], 0.0) for d in bad_now)
        if others_bad:
            err_model += max(0.0, 1 - sum(mp.get(d["uci"], 0.0) for d in info))
        node.err_model = err_model = min(1.0, err_model)
        mg = node.move_games
        if node.games_total:
            bad_g = (node.games_total - sum(mg.get(d["uci"], 0) for d in good_now) if others_bad
                     else sum(mg.get(d["uci"], 0) for d in bad_now))
            node.err_games = max(0.0, min(1.0, bad_g / node.games_total))
        else:
            node.err_games = None
        # Głębokość ukrycia (czy silnik widzi błąd od razu) - potrzebna do kalibracji: silni
        # gracze rzadko popełniają błędy widoczne płytko.
        if (shallow and not node.hidden_checked and error >= MIN_ERROR_CHANCE
                and bad_now and good_now):
            bm = max(bad_now, key=lambda d: d["p"])["uci"]
            gm = min(good_now, key=lambda d: d["loss"])["uci"]
            node.hidden_depth = self._find_hidden_depth(b, gm, bm, QUICK_HIDDEN)
            node.hidden_checked = True
            node.hidden_max = QUICK_HIDDEN
            node.hidden = node.hidden_depth is None or node.hidden_depth > SHALLOW_DEPTH
        # Model przeszacowuje odsetki błędów - skalujemy krzywą kalibracji (zob. calibration.py).
        node.cal_ver = self.calib.version
        scale_bad = 1.0
        if node.opp_games < 5 and error > 0 and err_model > 0:
            # Kalibrujemy tylko część pochodzącą z modelu: rozkład to mieszanka partii (waga n)
            # i modelu (waga PRIOR_GAMES), więc poprawka modelu liczy się z wagą modelu.
            w_model = PRIOR_GAMES / (node.games_total + PRIOR_GAMES)
            cal = max(0.0, error - w_model * (err_model - self.calib.apply(err_model, self._hidden_class(node))))
            if cal < error - 1e-4:
                scale_bad = cal / error
                scale_good = (1 - cal) / max(1e-9, 1 - error)
                for d in info:
                    d["p"] = round(d["p"] * (scale_bad if d["loss"] >= MISTAKE else scale_good), 4)
                error = cal
                node.calibrated = True
        trick = sum(d["p"] * d["loss"] for d in info if d["loss"] >= MISTAKE)
        if others_bad:  # masa nieocenionych ruchów to też błędy - doliczamy minimalną stratę
            trick += rest * scale_bad * ranked[1]["loss"]
        good = [d for d in info if d["loss"] < MISTAKE]
        bad = [d for d in info if d["loss"] >= MISTAKE]
        node.move_info = info
        node.trick = trick
        node.error = error
        node.p_good = max(1e-6, sum(d["p"] for d in good))
        node.only_move = len(good) == 1 and others_bad
        # ile dobrych ruchów ma przeciwnik; dokładnie, gdy reszta nieocenionych to na pewno błędy
        # Dokładnie wiadomo też, gdy k-ty najlepszy ruch silnika (płytki przegląd MultiPV) jest już
        # błędem - wszystkie nieocenione ruchy są od niego gorsze - albo gdy oceniono wszystkie ruchy.
        exact = bool(others_bad) or len(info) >= b.legal_moves.count()
        top = [l.move for l in (node.lines or [])]
        if not exact and len(top) >= 3:
            lossu = {d["uci"]: d["loss"] for d in info}
            exact = lossu.get(top[-1], 0.0) >= MISTAKE
        node.n_good, node.good_exact = len(good), exact
        for d in info:  # p krawędzi do dzieci po kalibracji
            if d["uci"] in node.children:
                node.edge_p[d["uci"]] = d["p"]
        node.moment = None
        self._classify_moment(node, good, bad, shallow)

    def _classify_moment(self, node: Node, good: list[dict], bad: list[dict], shallow: bool = True) -> None:
        """Czy to trudny moment dla przeciwnika i dlaczego."""
        p = self.p
        b = node.board
        if not bad or node.error < MIN_ERROR_CHANCE:
            return
        if node.error < p.hard_error:
            return
        # przy kilku dobrych ruchach "trudny wybór" dopiero, gdy myli się większość ludzi;
        # wyjątek: "wąski" moment - najwyżej NARROW_GOOD dobrych ruchów, reszta to na pewno błędy
        narrow = node.good_exact and node.n_good <= NARROW_GOOD
        if not node.only_move and not narrow and node.error < max(0.5, p.hard_error):
            return
        legal = b.legal_moves.count()
        reasons_obvious = []
        if node.only_move:
            g = good[0]
            mv = chess.Move.from_uci(g["uci"])
            if legal == 1:
                reasons_obvious.append("jedyny legalny ruch")
            if b.is_check() and legal <= 3:
                reasons_obvious.append("wymuszona ucieczka z szacha")
            if _is_recapture(b, mv, node.move):
                reasons_obvious.append("odbicie")
            if g["maia"] >= p.obvious_p:
                reasons_obvious.append("naturalny ruch")
        else:
            # kilka dobrych ruchów - trudne tylko, gdy żaden nie jest naturalny
            if max((d["maia"] for d in good), default=0) >= p.obvious_p:
                reasons_obvious.append("naturalny ruch")
            # ... i gdy razem nie są oczywiste (np. dwa ruchy, które ludzie grają prawie zawsze)
            if _obvious_good(good, node.p_good):
                reasons_obvious.append("oczywiste ruchy")
        if reasons_obvious:
            return
        bad_sorted = sorted(bad, key=lambda d: -d["p"])
        node.moment = {
            "type": "only" if node.only_move else "narrow" if narrow else "hard",
            "error": round(node.error, 4),
            "n_good": node.n_good, "good_exact": node.good_exact, "legal": legal,
            "good": [{"san": d["san"], "uci": d["uci"], "p": d["p"], "cp": d["cp"]} for d in good],
            "bad": [{"san": d["san"], "uci": d["uci"], "p": d["p"], "cp": d["cp"], "pv": d.get("pv")}
                    for d in bad_sorted[:3]],
            "hidden": node.hidden,
            "hidden_depth": node.hidden_depth, "hidden_max": node.hidden_max,
            "calibrated": node.calibrated, "games": node.games_total,
            "confidence": self.confidence(node),
        }

    # ------------------------------------------------------------ wartości
    def _sorted_nodes(self) -> list[Node]:
        if len(self._order) != len(self.nodes):
            self._order = sorted(self.nodes.values(), key=lambda n: n.ply)
        return self._order

    @staticmethod
    def _live_parents(n: Node) -> list[tuple[Node, str]]:
        return [(par, u) for par, u in n.parents if par.children.get(u) is n]

    def compute_reach(self, reparent: bool = False) -> set[int]:
        """Szansa dotarcia przy naszej najlepszej strategii.

        Bez transpozycji to iloczyn p ruchów przeciwnika na drodze. Gdy do pozycji prowadzi kilka
        dróg, nie wolno ich po prostu sumować: drogi różniące się kolejnością NASZYCH ruchów to
        alternatywy (zagramy jedną), a sumują się tylko drogi różniące się ruchami przeciwnika.
        Dla takich pozycji liczymy dojście dokładnie (_exact_reach), dla pozostałych wystarczy
        przejście w przód."""
        alive = self._alive_ids
        multi: set[int] = set()
        for n in self._sorted_nodes():
            if n.parent is None:
                n.reach = 1.0
                continue
            live = [(par, u) for par, u in self._live_parents(n) if alive is None or par.id in alive]
            if not live:
                continue
            if len(live) > 1 or any(par.id in multi for par, _ in live):
                multi.add(n.id)
            # przybliżenie (dolne oszacowanie): najlepsza pojedyncza droga
            n.reach = max(par.reach * (1.0 if par.board.turn == self.side else par.edge_p.get(u, 1.0))
                          for par, u in live)
        for n in self.nodes.values():
            if n.id in multi and self._reach_matters(n) and (alive is None or n.id in alive):
                n.reach = self._exact_reach(n, reparent)
        return multi

    def _reach_matters(self, n: Node) -> bool:
        """Węzły, których dojście trafia do wyników (pułapki, momenty, nowinki)."""
        return (n.moment is not None or n.novelty is not None
                or (n.board.turn != self.side and n.expanded and n.error >= MIN_ERROR_CHANCE))

    def _exact_reach(self, target: Node, reparent: bool = False) -> float:
        """Dojście do ``target`` przy najlepszej dla nas strategii: programowanie dynamiczne po
        przodkach (na naszym ruchu maksimum, na ruchu przeciwnika suma p · wartość).

        ``reparent``: pokazywana linia celu (pierwszy rodzic) ma iść tą kolejnością NASZYCH ruchów,
        której dotyczy dojście - wtedy koszt, „netto” i weryfikacja dotyczą tej samej drogi."""
        alive = self._alive_ids
        anc: dict[int, Node] = {target.id: target}
        stack = [target]
        while stack:
            x = stack.pop()
            for par, _ in self._live_parents(x):
                if par.id not in anc and (alive is None or par.id in alive):
                    anc[par.id] = par
                    stack.append(par)
        val: dict[int, float] = {target.id: 1.0}
        for x in sorted(anc.values(), key=lambda n: -n.ply):
            if x is target:
                continue
            if x.board.turn == self.side:
                v = max((val.get(c.id, 0.0) for c in x.children.values() if c.id in anc), default=0.0)
            else:
                v = sum(x.edge_p.get(u, c.prob) * val.get(c.id, 0.0)
                        for u, c in x.children.items() if c.id in anc)
            val[x.id] = v
        if reparent:
            self._follow_best(target, anc, val)
        return min(1.0, val.get(self.root.id, 0.0))

    def _follow_best(self, target: Node, anc: dict[int, Node], val: dict[int, float]) -> None:
        """Ustawia linię celu wzdłuż najlepszej strategii (na naszym ruchu najlepsza kontynuacja,
        na ruchu przeciwnika najbardziej prawdopodobna droga). Węzłów z opisem nowinki nie ruszamy
        (opis dotyczy ruchu z konkretnej pozycji)."""
        steps, x = [], self.root
        while x is not target:
            opts = [(u, c) for u, c in x.children.items() if c.id in anc]
            if not opts:
                return
            if x.board.turn == self.side:
                u, c = max(opts, key=lambda uc: val.get(uc[1].id, 0.0))
            else:
                u, c = max(opts, key=lambda uc: x.edge_p.get(uc[0], uc[1].prob) * val.get(uc[1].id, 0.0))
            steps.append((x, u, c))
            x = c
        if any(c.parent is not a and c.novelty is not None for a, _, c in steps):
            return
        for a, u, c in steps:
            if c.parent is not a:
                c.parent, c.move = a, chess.Move.from_uci(u)
                c.san = a.board.san(c.move)
                c.prob = a.edge_p.get(u, c.prob)

    def _refresh_queue(self) -> list[Node]:
        """Dokładne dojście dla nierozwiniętych pozycji z transpozycjami (w trakcie szukania bierzemy
        maksimum po drogach, które zaniża pozycje osiągalne różnymi ruchami przeciwnika).
        Zwraca węzły, którym wzrósł priorytet."""
        multi = self.compute_reach()
        out = []
        for n in self.nodes.values():
            if n.expanded or n.id not in multi or n.ply >= self.p.max_plies:
                continue
            n.reach = max(n.reach, self._exact_reach(n))
            new = self._prio(n.creach, n.reach)
            if new > n.prio * 1.01:
                n.prio = new
                out.append(n)
        return out

    def backup(self) -> None:
        memo: dict[int, float] = {}

        def val(n: Node) -> float:
            if n.id in memo:
                return memo[n.id]
            memo[n.id] = 0.0
            if not n.children:
                v = n.trick
            elif n.board.turn == self.side:
                best_val = -1.0
                wc_best = win_chance(n.best_cp if n.best_cp is not None else 0)
                for c in n.children.values():
                    best_val = max(best_val, val(c) - max(0.0, wc_best - win_chance(c.my_cp or 0)))
                v = max(0.0, best_val)
            else:
                v = n.trick + sum(n.edge_p.get(u, c.prob) * val(c) for u, c in n.children.items())
            n.value = v
            memo[n.id] = v
            return v

        val(self.root)

    def compute_ev(self) -> None:
        """Oczekiwany wynik (szansa wygranej z naszej perspektywy) przy ludzkiej grze
        przeciwnika i naszej najlepszej grze - expectimax po drzewie."""
        memo: dict[int, float] = {}
        mine_res = {"1-0": 1.0 if self.side == chess.WHITE else 0.0,
                    "0-1": 1.0 if self.side == chess.BLACK else 0.0, "1/2-1/2": 0.5}

        def ev(n: Node) -> float:
            if n.id in memo:
                return memo[n.id]
            memo[n.id] = win_chance(n.my_cp or 0)
            if n.terminal in mine_res:
                v = mine_res[n.terminal]
            elif n.board.turn == self.side:
                vals = [ev(c) for c in n.children.values()]
                v = max(vals) if vals else win_chance(n.my_cp if n.my_cp is not None else 0)
            elif not n.move_info:
                v = win_chance(n.my_cp or 0)
            else:
                s = tot = 0.0
                for d in n.move_info:
                    c = n.children.get(d["uci"])
                    s += d["p"] * (ev(c) if c is not None else win_chance(d["cp"]))
                    tot += d["p"]
                rest = max(0.0, 1 - tot)
                if rest:
                    ranked = sorted(n.move_info, key=lambda d: d["loss"])
                    worst_for_them = ranked[1]["cp"] if len(ranked) >= 2 and ranked[1]["loss"] >= MISTAKE \
                        else (n.best_cp or 0)
                    s += rest * win_chance(worst_for_them)
                v = s
            n.ev = v
            memo[n.id] = v
            return v

        ev(self.root)

    def gain(self, n: Node) -> float:
        """Ile oczekiwanego wyniku dają nam ludzkie błędy w tej pozycji (vs najlepsza obrona)."""
        if n.ev is None or n.best_cp is None:
            return 0.0
        return n.ev - win_chance(n.best_cp)

    def cost(self, n: Node) -> int:
        """Ile oddajemy (cp) naszymi ruchami na drodze do pozycji względem najlepszych ruchów silnika."""
        c = 0
        for x in n.path()[1:]:
            par = x.parent
            cp = par.edge_cp.get(x.move.uci())  # ta sama analiza co best_cp - porównywalne
            if par.board.turn == self.side and par.best_cp is not None and cp is not None:
                c += max(0, par.best_cp - cp)
        return c

    def _precision_boost(self, node: Node, kids: list[Node]) -> None:
        """Kierowanie szukania w linie główne, w których przeciwnik musi grać dokładnie: gdy ta
        pozycja przeciwnika ma 1-2 dobre ruchy, a droga do niej jest poprawna komputerowo (nasz
        koszt ≤ MAIN_LINE_COST), jej poddrzewo dostaje większy przydział budżetu (waga ``w``
        u rodzica - działa od najbliższego ``_reshare``), a dzieci wyższy priorytet. Premie się
        kumulują: każdy kolejny dokładny ruch w linii pcha szukanie dalej w głąb."""
        k = self.p.precision_boost
        if k <= 1 or not self._is_narrow(node) or self.cost(node) > MAIN_LINE_COST:
            return
        node.w *= k
        for c in kids:
            if c.bpar is node:
                c.creach = min(1.0, c.creach * k)
                c.prio = self._prio(c.creach, c.reach)
        self.counts["precision_boost"] += 1

    def _is_narrow(self, x: Node) -> bool:
        """Decyzja przeciwnika z 1-2 dobrymi ruchami (policzonymi dokładnie), niewymuszona
        i nieoczywista: gdy ludzie i tak prawie zawsze grają któryś z dobrych ruchów (łącznie
        ≥ NARROW_MAX_GOOD_P) albo Maia daje któremuś z nich ≥ ``obvious_p`` (domyślnie 50%),
        żadna to dokładność - nawet jeśli dobre są tylko dwa."""
        if not x.expanded or not x.move_info or not x.good_exact or x.n_good > NARROW_GOOD or x.refuted:
            return False
        legal = x.board.legal_moves.count()
        if legal == 1 or (x.board.is_check() and legal <= 3):
            return False
        good = [d for d in x.move_info if d["loss"] < MISTAKE]
        if _obvious_good(good, x.p_good) or max((d.get("maia", 0.0) or 0.0 for d in good), default=0) >= self.p.obvious_p:
            return False  # któryś dobry ruch jest naturalny (Maia ≥ obvious_p) - to nie dokładność
        # samo odbicie figury to żadna dokładność
        return not (len(good) == 1 and _is_recapture(x.board, chess.Move.from_uci(good[0]["uci"]), x.move))

    def _narrow_moment(self, x: Node) -> dict:
        """Opis wąskiej decyzji (jak trudny moment) dla linii głównych z serią dokładnych ruchów."""
        good = [d for d in x.move_info if d["loss"] < MISTAKE]
        bad = sorted((d for d in x.move_info if d["loss"] >= MISTAKE), key=lambda d: -d["p"])
        return {"type": "only" if x.n_good == 1 else "narrow", "error": round(x.error, 4),
                "n_good": x.n_good, "good_exact": True, "legal": x.board.legal_moves.count(),
                "easy": True,
                "good": [{"san": d["san"], "uci": d["uci"], "p": d["p"], "cp": d["cp"]} for d in good],
                "bad": [{"san": d["san"], "uci": d["uci"], "p": d["p"], "cp": d["cp"], "pv": d.get("pv")}
                        for d in bad[:3]],
                "hidden": x.hidden, "hidden_depth": x.hidden_depth, "hidden_max": x.hidden_max,
                "calibrated": x.calibrated, "games": x.games_total, "confidence": self.confidence(x)}

    def _through_mistake(self, n: Node) -> bool:
        """Czy droga do pozycji prowadzi przez błąd przeciwnika (rozwijany, bo częsty)."""
        for x in n.path()[1:]:
            par = x.parent
            if par.board.turn == self.side or not par.move_info:
                continue
            u = x.move.uci()
            d = next((d for d in par.move_info if d["uci"] == u), None)
            if d is not None and d["loss"] >= MISTAKE and not d.get("best"):
                return True
        return False

    def precision(self, n: Node) -> dict:
        """Jak dokładnie musi grać przeciwnik na drodze do pozycji.

        * ``main`` - linia główna: nasze ruchy łącznie najwyżej MAIN_LINE_COST cp gorsze od
          najlepszych, a ruchy przeciwnika praktycznie najlepsze (strata ≤ MAIN_OPP_LOSS) - wariant
          poprawny komputerowo, do którego dochodzi się bez niczyjego błędu,
        * ``only`` / ``narrow`` - ile decyzji przeciwnika miało 1 / ≤ NARROW_GOOD dobrych ruchów
          (policzonych dokładnie; ruchy wymuszone - jedyny legalny, ucieczka z szacha - się nie liczą),
        * ``streak`` - najdłuższa seria kolejnych takich decyzji przeciwnika,
        * ``exact_p`` - szansa, że przeciwnik znajdzie wszystkie dobre ruchy na drodze (Π p dobrych)."""
        main = self.cost(n) <= MAIN_LINE_COST
        only = narrow = streak = run = 0
        exact_p = 1.0
        path = n.path()
        # decyzje przeciwnika: na drodze (z ruchem, który zagrał) i sama pozycja końcowa
        steps = [(x.parent, x.move.uci()) for x in path[1:]] + [(n, None)]
        for par, u in steps:
            if par.board.turn == self.side or not par.move_info:
                continue
            d = next((d for d in par.move_info if d["uci"] == u), None) if u else None
            if d is not None and d["loss"] > MAIN_OPP_LOSS:
                main = False
            exact_p *= max(0.0, par.p_good)
            if self._is_narrow(par):
                narrow += 1
                only += par.n_good == 1
                run += 1
                streak = max(streak, run)
            else:
                run = 0
        return {"main": main, "only": only, "narrow": narrow, "streak": streak, "exact_p": exact_p}

    def line_net(self, n: Node) -> dict | None:
        """Czy opłaca się pierwsze odejście od najlepszego ruchu silnika na drodze do pozycji:
        oczekiwany wynik po naszym ruchu (z WSZYSTKIMI ludzkimi błędami w poddrzewie) minus
        oczekiwany wynik po najlepszym ruchu, w punktach na 100 partii od pozycji startowej.
        Jedno odejście „kupuje” wszystkie pułapki pod nim, więc liczymy je dla odejścia,
        a nie dla każdej pułapki osobno."""
        for x in n.path()[1:]:
            par = x.parent
            if par.board.turn != self.side or not par.lines or par.best_cp is None:
                continue
            u, best_u = x.move.uci(), par.lines[0].move
            if u == best_u:
                continue
            cp = par.edge_cp.get(u)
            ev_x = x.ev if x.ev is not None else win_chance(cp if cp is not None else (x.my_cp or 0))
            ev_best = win_chance(par.best_cp)
            bc = par.children.get(best_u)
            if bc is not None and bc.ev is not None:
                ev_best = max(ev_best, bc.ev)
            b = par.board
            num = f"{b.fullmove_number}." if b.turn == chess.WHITE else f"{b.fullmove_number}..."
            return {"per100": round(100 * par.reach * (ev_x - ev_best), 3), "at": num + x.san,
                    "best": num + b.san(chess.Move.from_uci(best_u))}
        return None

    def pop_reach(self, n: Node) -> float | None:
        """Jak często przeciwnik z tej populacji w ogóle widzi tę pozycję na szachownicy: na naszych
        ruchach liczy się, jak często grają je ludzie (partie), a nie nasz wybór. Duża różnica
        względem dojścia = asymetria przygotowania (my wybieramy tę linię, on spotyka ją rzadko).
        None, gdy w którejś naszej pozycji jest za mało partii, żeby to ocenić."""
        r = 1.0
        for x in n.path()[1:]:
            par, u = x.parent, x.move.uci()
            if par.board.turn == self.side:
                tot = sum(par.move_games.values())
                if tot < POP_MIN_GAMES:
                    return None
                r *= par.move_games.get(u, 0) / tot
            else:
                r *= par.edge_p.get(u, x.prob)
        return round(r, 6)

    def confidence(self, n: Node) -> str:
        """Skąd wiemy, że ludzie tu się mylą: "games" - z partii, "hidden" - model, błąd ukryty,
        "shallow" - model, a silnik widzi błąd od razu (silni gracze rzadko go popełniają),
        "model" - sam model, ukrycia nie sprawdzano."""
        if n.games_total >= calib_mod.MIN_GAMES:
            return "games"
        if not n.hidden_checked:
            return "model"
        return "hidden" if n.hidden else "shallow"

    # ------------------------------------------------------------ główna pętla
    def run(self) -> dict:
        p = self.p
        root = Node(chess.Board(p.fen))
        self.root = root
        self.nodes[root.id] = root
        self.tt[(root.board.epd(), 0)] = root
        tie = itertools.count()
        self._tie = tie
        self._heap: list = [(0, -1.0, 0, next(tie), root)]
        self._demotes = 0
        self._expansions = 0
        self._errors_in_row = 0
        self._halted = False
        self._last_refresh = time.time()
        self._par = self.eng.size if isinstance(self.eng, engine_mod.EnginePool) else 1
        if self.job:  # „Przerwij” i „Zakończ” przerywają też bieżącą analizę silnika
            self.eng.stop = engine_mod.any_event(self.job.cancel, self.job.finish, self._halt_ev)
        res = None
        try:
            if self._par > 1:
                self.eng.parallel(True)
            for phase in ("main", "rest"):
                main = phase == "main"
                self._drive(self._main_pick, self._main_after, empty=lambda: not self._heap,
                            over=lambda main=main: self._stop_expanding() or (main and self._main_phase_over()))
                if main and not self._halted and self._heap and not self._stop_expanding():
                    # pogłębianie linii głównych; gdy nie ma takich linii, budżet wraca do szukania
                    if self._deepen(tie):
                        break
                    if self._halted:
                        break
                    continue
                break
            if not self._heap:
                self.limits_hit.add("tree_done")
            if self._par > 1:  # weryfikacja: jeden proces na wszystkich wątkach profilu
                self.eng.parallel(False)
            # weryfikację przerywa tylko „Przerwij” („Zakończ i zweryfikuj” ma ją wykonać)
            self.eng.stop = engine_mod.any_event(self.job.cancel) if self.job else None
            res = self.results(verify=not self._cancelled() and not self.engine_error)
        finally:
            self.eng.stop = None
            if self._par > 1:
                self.eng.gate = None
                self.eng.parallel(False)
            if self._own_pool and isinstance(self.eng, engine_mod.EnginePool):
                self.eng.close_extra()
        self.calib.save()
        return res

    # ---------------------------------------------- pętla rozwijania (1 albo K procesów silnika)
    def _drive(self, pick, after, empty, over) -> None:
        """Rozwijanie pozycji z kolejki etapu, aż ``over()`` albo ``empty()``. ``pick()`` wybiera
        pozycję (None = pomiń wpis, _STOP = koniec), ``after(node, kids)`` wstawia dzieci do
        kolejki i zwraca, czy to miejsce na zapis częściowy. Przy jednym procesie - po kolei;
        przy K procesach - K wątków (``_drive_parallel``)."""
        if self._par > 1:
            self._drive_parallel(pick, after, empty, over)
            return
        while not empty() and not over():
            node = pick()
            if node is _STOP:
                break
            if node is None:
                continue
            kids = self._safe_expand(node)
            if self._halted:
                break
            if after(node, kids):
                self._maybe_checkpoint()

    def _drive_parallel(self, pick, after, empty, over) -> None:
        """K wątków, każdy z własnym procesem silnika. Wybór pozycji, rozwinięcie i wstawienie
        dzieci idą pod blokadą drzewa ``_cv``; wątek oddaje ją tylko na czas analizy silnika
        (EnginePool.gate), więc drzewo zmienia jeden wątek naraz, a silniki liczą równolegle.
        Pusta kolejka przy analizach w toku = czekamy na ich dzieci. Zapis częściowy czeka, aż
        skończą się analizy w toku (spójne drzewo)."""
        cv = self._cv
        pool = self.eng
        pool.gate = cv
        errors: list[BaseException] = []

        def worker(i: int) -> None:
            pool.bind(i)
            try:
                with cv:
                    while True:
                        if self._halted or over():
                            break
                        if self._ckpt_wanted:
                            cv.wait(0.5)
                            continue
                        node = None if empty() else pick()
                        if node is None and empty() or node is _STOP:
                            if self._inflight == 0:
                                break
                            cv.wait(0.5)  # dzieci pozycji w toku mogą jeszcze trafić do kolejki
                            continue
                        if node is None:
                            continue
                        self._inflight += 1
                        self._busy.add(node.id)
                        try:
                            kids = self._safe_expand(node)
                        finally:
                            self._inflight -= 1
                            self._busy.discard(node.id)
                            cv.notify_all()
                        if self._halted:
                            self._halt_ev.set()  # pozostałe procesy przerywają swoje analizy
                            break
                        if after(node, kids) and self._checkpoint_due():
                            self._ckpt_wanted = True
                            try:
                                while self._inflight > 0 and not self._halted:
                                    cv.wait(0.5)
                                self._maybe_checkpoint()
                            finally:
                                self._ckpt_wanted = False
                                cv.notify_all()
            except BaseException as exc:  # noqa: BLE001 - błąd programu: kończymy wszystkie wątki
                traceback.print_exc()
                errors.append(exc)
                self._halted = True
                self._halt_ev.set()
            finally:
                pool.bind(None)
                with cv:
                    cv.notify_all()

        threads = [threading.Thread(target=worker, args=(i,), daemon=True, name=f"search-{i}")
                   for i in range(self._par)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        pool.gate = None
        if errors:
            raise errors[0]

    def _main_pick(self):
        """Następna pozycja z kolejki głównej (odświeżanie dojścia, przebudowa po rozdziale
        budżetu, przesunięcia za przekroczony przydział)."""
        p = self.p
        if time.time() - self._last_refresh > QUEUE_REACH_EVERY:
            self._last_refresh = time.time()
            t0 = time.time()
            for n in self._refresh_queue():
                heapq.heappush(self._heap, (*self._qkey(n), n.ply, next(self._tie), n))
            self.timing["queue"] += time.time() - t0
        every = max(REBALANCE_EVERY, len(self.nodes) // 1000)
        if p.spread > 0 and self._expansions and self._expansions % every == 0:
            self._expansions += 1
            t0 = time.time()
            self._reshare()
            self._heap = [(*self._qkey(n), n.ply, next(self._tie), n) for n in self.nodes.values()
                          if not n.expanded and n.ply < p.max_plies]
            heapq.heapify(self._heap)
            self.timing["queue"] += time.time() - t0
            self.counts["rebuilds"] += 1
            if not self._heap:
                return _STOP
        tier, negp, _, _, node = heapq.heappop(self._heap)
        if node.expanded:
            return None
        if p.spread > 0:
            k = self._qkey(node)
            if k[0] > tier or (k[0] == tier and k[1] > negp * 0.99):
                heapq.heappush(self._heap, (*k, node.ply, next(self._tie), node))  # przydział przekroczony
                self.counts["requeued"] += 1
                return None
        elif (p.family_share < 1 and self.analysed > 100 and node.family
              and self.fam_count[node.family] > p.family_share * self.analysed
              and self._demotes < len(self._heap)):
            # bez rozdziału budżetu: jedna rodzina nie zabierze więcej niż family_share
            heapq.heappush(self._heap, (tier, negp * 0.5, node.ply, next(self._tie), node))
            self._demotes += 1
            return None
        self._demotes = 0
        self._status(f"Analiza: {self._line_text(node)}")
        return node

    def _main_after(self, node: Node, kids: list[Node] | None) -> bool:
        if kids is None:
            return False
        for child in kids:
            if child.ply >= self.p.max_plies:
                continue
            heapq.heappush(self._heap, (*self._qkey(child), child.ply, next(self._tie), child))
        self._expansions += 1
        return True

    def _safe_expand(self, node: Node) -> list[Node] | None:
        """Rozwinięcie z obsługą błędów: None = pozycja z błędem (szukanie idzie dalej);
        ``self._halted`` = trzeba skończyć (przerwanie, silnik padł, za dużo błędów z rzędu)."""
        try:
            kids = self.expand(node)
            self._errors_in_row = 0
            return kids
        except engine_mod.AnalysisStopped:
            node.expanded = False  # przerwane w połowie - pozycja zostaje nierozwinięta
            self._halted = True
        except engine_mod.EngineFailure as exc:
            node.expanded = False
            self.engine_error = str(exc)
            self._status(f"Silnik przestał działać - kończę szukanie bez weryfikacji ({exc})")
            self._halted = True
        except Exception as exc:  # noqa: BLE001 - błąd jednej pozycji nie kończy szukania
            traceback.print_exc()
            node.terminal = "błąd"
            self.errors.append(f"{self._line_text(node)}: {type(exc).__name__}: {exc}")
            self._errors_in_row += 1
            if self._errors_in_row >= MAX_ERRORS:
                self.engine_error = f"{MAX_ERRORS} błędów z rzędu, ostatni: {type(exc).__name__}: {exc}"
                self._halted = True
        return None

    # ---------------------------------------------- pogłębianie linii głównych
    def _main_phase_over(self) -> bool:
        """Czy główne szukanie zużyło swoją część (reszta - ``precision_share`` - idzie na
        pogłębianie linii głównych z dokładnymi ruchami przeciwnika)."""
        sh = self.p.precision_share
        if sh <= 0:
            return False
        if self.p.budget > 0:
            return self.analysed + self._inflight >= self.p.budget * (1 - sh)
        if self.p.deadline:
            end = self._expand_end()
            return time.time() >= self.t0 + (end - self.t0) * (1 - sh)
        return False

    def _deep_root_ok(self, x: Node) -> bool:
        """Dokładny ruch, pod którym wolno pogłębiać: wąska decyzja (``_is_narrow``) z zapasem -
        najlepszy zły ruch traci co najmniej DEEP_ROOT_MARGIN. Strata tuż nad progiem MISTAKE
        (np. 0,101 na gł. 22) często znika przy weryfikacji, a pod jednym takim momentem
        pogłębianie potrafiło zalać całe poddrzewo bocznej gałęzi."""
        if not self._is_narrow(x):
            return False
        bad = [d["loss"] for d in x.move_info if d["loss"] >= MISTAKE]
        return not bad or min(bad) >= DEEP_ROOT_MARGIN

    @staticmethod
    def _deep_family(n: Node) -> str:
        """Rodzina w pogłębianiu: pierwsze DEEP_FAMILY_PLIES półruchów (SAN, po pierwszej drodze)."""
        return " ".join(x.san for x in n.path()[1:DEEP_FAMILY_PLIES + 1])

    def _family_reach_shares(self) -> dict[str, float]:
        """Udział rodzin (DEEP_FAMILY_PLIES półruchów) w dojściu: na ruchu przeciwnika p ruchów, na
        naszym ruchu wagi kandydatów (``w``, jak przy rozdziale budżetu - nasze alternatywy się nie
        sumują). Po drzewie rodziców budżetowych; suma = 1."""
        kids: dict[int, list[Node]] = {}
        for x in self.nodes.values():
            if x.bpar is not None and x.ply <= DEEP_FAMILY_PLIES:
                kids.setdefault(x.bpar.id, []).append(x)
        out: dict[str, float] = {}
        stack = [(self.root, 1.0)]
        while stack:
            x, s = stack.pop()
            ks = kids.get(x.id)
            if x.ply >= DEEP_FAMILY_PLIES or not ks:
                k = Searcher._deep_family(x)
                out[k] = out.get(k, 0.0) + s
                continue
            if x.board.turn == self.side:
                ws = [max(c.w, 0.0) for c in ks]
            else:
                edge = {c.id: u for u, c in x.children.items()}
                ws = [max(x.edge_p.get(edge.get(c.id, ""), c.prob), 0.0) for c in ks]
            tot = sum(ws)
            if tot <= 0:
                out[Searcher._deep_family(x)] = out.get(Searcher._deep_family(x), 0.0) + s
                continue
            for c, w in zip(ks, ws):
                stack.append((c, s * w / tot))
        return out

    def _deep_root(self, n: Node) -> Node | None:
        """Ostatni pewny dokładny ruch przeciwnika (``_deep_root_ok``) na drodze do ``n``."""
        last = None
        for x in n.path()[:-1]:
            if x.board.turn != self.side and self._deep_root_ok(x):
                last = x
        return last

    @staticmethod
    def _min_bad_loss(x: Node) -> float | None:
        bad = [d["loss"] for d in x.move_info if d["loss"] >= MISTAKE]
        return min(bad) if bad else None

    def _deep_info(self, n: Node) -> tuple[int, int] | None:
        """(liczba pewnych dokładnych ruchów przeciwnika na drodze, półruchy od ostatniego z nich)
        albo None, gdy na drodze nie ma żadnego."""
        cnt, last = 0, None
        for x in n.path()[:-1]:
            if x.board.turn != self.side and self._deep_root_ok(x):
                cnt += 1
                last = x
        return None if last is None else (cnt, n.ply - last.ply)

    def _deep_candidate(self, n: Node) -> tuple | None:
        """Klucz kolejki pogłębiania albo None: otwarta pozycja na linii głównej najwyżej
        DEEP_WINDOW_PLIES półruchów za pewnym dokładnym ruchem przeciwnika (``_deep_root_ok``),
        a po naszym ruchu - tylko po naszym najlepszym (± DEEP_MY_TOL cp). Najpierw dojście
        z premią za dokładne ruchy, potem najmniejsza szansa przejścia linii bez błędu."""
        if n.expanded or n.ply >= self.p.max_plies or n.terminal:
            return None
        if n.reach < self.p.min_reach * DEEP_REACH_FLOOR:
            return None
        if n.ply >= getattr(self, "_deep_ply_cap", 10 ** 6):
            return None
        par = n.parent
        if par is not None and par.board.turn == self.side:
            # z naszej pozycji pogłębiamy tylko nasz najlepszy ruch (inaczej każde rozgałęzienie
            # naszych kandydatów mnoży poddrzewo, a w partii zagramy jeden ruch)
            cp, best = par.edge_cp.get(n.move.uci()), par.best_cp
            if cp is None or best is None or best - cp > DEEP_MY_TOL:
                return None
        info = self._deep_info(n)
        if info is None or info[1] > DEEP_WINDOW_PLIES:
            return None
        pr = self.precision(n)
        if not pr["main"]:
            return None
        # dojście z premią za dokładne ruchy: seria dokładnych ruchów idzie głębiej, ale nie
        # wyprzedza bez końca innych linii; okno DEEP_WINDOW_PLIES kończy linię bez nowych
        # dokładnych ruchów (wcześniej klucz nie malał na naszych ruchach - pogłębianie szło
        # wszerz po całym poddrzewie)
        return (-(n.reach * DEEP_NARROW_BONUS ** info[0]), pr["exact_p"])

    def _deep_budget(self) -> int:
        """Szacowana liczba pozycji na pogłębianie (część ``precision_share``)."""
        sh = self.p.precision_share
        if self.p.budget > 0:
            return max(1, self.p.budget - self.analysed)
        return max(1, round(self.analysed * sh / max(1e-9, 1 - sh)))

    def _deepen(self, tie) -> bool:
        """Etap pogłębiania: rozwija linie główne z dokładnymi ruchami w głąb, aż do końca budżetu.
        Jedna rodzina (DEEP_FAMILY_PLIES półruchów) dostaje najwyżej DEEP_FAMILY_SHARE budżetu
        pogłębiania i najwyżej DEEP_FAMILY_REACH × swój udział w dojściu (co najmniej
        DEEP_FAMILY_MIN pozycji). Zwraca False, gdy nie było (albo zabrakło) takich linii - wtedy
        budżet wraca do zwykłego szukania."""
        heap = []
        deepest = max((n.ply for n in self.nodes.values() if n.expanded), default=0)
        self._deep_ply_cap = deepest + DEEP_EXTRA_PLIES
        for n in self.nodes.values():
            k = self._deep_candidate(n)
            if k is not None:
                heap.append((*k, next(tie), n))
        heapq.heapify(heap)
        if not heap:
            return False
        budget = self._deep_budget()
        shares = self._family_reach_shares()
        caps: dict[str, int] = {}

        def cap(fam: str) -> int:
            if fam not in caps:
                share = shares.get(fam)
                if share is None:  # pozycja płycej niż rodzina: najbliższy udział z prefiksu
                    share = (sum(v for k, v in shares.items() if k == fam or k.startswith(fam + " "))
                             if fam else 1.0)
                caps[fam] = max(DEEP_FAMILY_MIN,
                                int(budget * min(DEEP_FAMILY_SHARE, DEEP_FAMILY_REACH * share)))
            return caps[fam]

        self._status("Pogłębianie linii głównych z dokładnymi ruchami przeciwnika…")
        fam_busy: Counter = Counter()   # pozycje rodziny w toku (kilka procesów silnika)
        fam_of: dict[int, str] = {}

        def pick():
            *_, node = heapq.heappop(heap)
            if node.expanded:
                return None
            fam = self._deep_family(node)
            if self.deep_fam[fam] + fam_busy[fam] >= cap(fam):
                self.counts["deep_family_cap"] += 1  # rodzina wyczerpała swoją część pogłębiania
                return None
            fam_busy[fam] += 1
            fam_of[node.id] = fam
            self._status(f"Pogłębianie: {self._line_text(node)}")
            return node

        def after(node: Node, kids: list[Node] | None) -> bool:
            fam = fam_of.pop(node.id)
            fam_busy[fam] -= 1
            self.counts["deepened"] += 1
            self.deep_fam[fam] += 1
            root = self._deep_root(node)
            if root is not None:
                self.deep_roots[root.id] += 1
                if root.id not in self.deep_root_loss:
                    loss = self._min_bad_loss(root)
                    self.deep_root_loss[root.id] = round(loss, 4) if loss is not None else None
            for c in kids or []:
                k = self._deep_candidate(c)
                if k is not None:
                    heapq.heappush(heap, (*k, next(tie), c))
            return True

        self._drive(pick, after, empty=lambda: not heap, over=self._stop_expanding)
        if self._halted:
            return True
        return bool(heap)

    def _checkpoint_due(self) -> bool:
        return bool(self.job and self.job.on_checkpoint and time.time() - self._last_ckpt >= CHECKPOINT_EVERY)

    def _maybe_checkpoint(self) -> None:
        if not self._checkpoint_due():
            return
        self._last_ckpt = time.time()
        try:
            res = self.results(verify=False, rarity=False)
            res["partial"] = True
            self._verify_items = sum(self._verify_plan(len(res.get("traps", [])), len(res.get("hard_lines", [])),
                                                       len(res.get("novelties", []))))
            self._update_verify_eta()
            self.job.on_checkpoint(res)
        except Exception:  # pragma: no cover - zapis częściowy nie może przerwać szukania
            traceback.print_exc()
        finally:
            self._alive_ids = None  # w trakcie szukania nic nie jest odcięte; zbiór byłby nieaktualny

    def _caps(self) -> tuple[int, int, int]:
        a = self.analysed
        return max(40, min(300, a // 8)), max(30, min(150, a // 16)), max(30, min(150, a // 16))

    def _recalibrate(self) -> None:
        """Wszystkie pozycje przeciwnika jedną, ostateczną krzywą kalibracji (z danymi z tego
        szukania) - bez silnika: oceny ruchów i p modelu są zapisane w węzłach."""
        self.calib.refresh()
        ver = self.calib.version
        for n in self.nodes.values():
            if n.board.turn == self.side or not n.expanded or not n.move_info or n.cal_ver == ver:
                continue
            evals = {d["uci"]: d["cp"] for d in n.move_info}
            pvs = {d["uci"]: (d.get("pv") or {}).get("uci", []) for d in n.move_info}
            refuted = n.refuted
            self._score_opponent(n, evals, pvs, shallow=False)
            if refuted:
                n.moment = None

    def _verify_estimate(self) -> float:
        """Szacowany czas (s) weryfikacji jednego wyniku: mediana analizy z szukania × koszt
        większej głębokości."""
        times = list(getattr(self.eng, "_times", []) or [])
        base = sorted(times)[len(times) // 2] if times else 10.0
        extra = max(0, p_depth(self.p) - self.p.depth)
        return max(1.0, base * VERIFY_COST ** extra * VERIFY_ITEM_ANALYSES)

    def _fit_plan(self, nt: int, nh: int, nn: int) -> tuple[int, int, int, float]:
        """Plan weryfikacji dopasowany do czasu, który został (gdy jest limit) - żeby podsumowanie
        nie obiecywało 26 sprawdzonych wyników, gdy zmieści się 4."""
        est = self._verify_estimate()
        end = self._verify_end()
        total = nt + nh + nn
        if not end or not total:
            return nt, nh, nn, est
        cap = max(3, int((end - time.time()) / est))
        if total <= cap:
            return nt, nh, nn, est
        k = cap / total
        fit = [max(1, round(x * k)) if x else 0 for x in (nt, nh, nn)]
        return fit[0], fit[1], fit[2], est

    def _verify_item(self, kind: str, item, ver: dict, nt: int, nh: int) -> None:
        if kind == "traps":
            self._status(f"Weryfikacja pułapki {ver['traps'] + 1}/{nt}: {self._line_text(item)}")
            self.verify_paths([item])
            if self._alive(item) and item.verified is not False:
                self.reverify_opponent(item)
        elif kind == "lines":
            self._status(f"Weryfikacja linii {ver['lines'] + 1}/{nh}")
            node = item["node"]
            self.verify_paths([node])
            if self._alive(node):  # momenty z bieżącej drogi (po odcięciach mogła się zmienić)
                for m in self._line_moments(node, self.precision(node)["main"]):
                    self.reverify_opponent(m)
        else:
            self._verify_novelty(item)

    def results(self, verify: bool, rarity: bool = True) -> dict:
        self._mark_alive()
        self._recalibrate()
        self.compute_reach(reparent=True)
        self.backup()
        self.compute_ev()
        traps, lines, novs = self.collect_traps(), self.collect_hard_lines(), self.collect_novelties()
        ver = {"traps": 0, "lines": 0, "novelties": 0}
        if verify:
            t0 = time.time()
            nt, nh, nn = self._verify_plan(len(traps), len(lines), len(novs))
            self._verify_t0 = time.time()
            nt, nh, nn, est = self._fit_plan(nt, nh, nn)
            ver.update(planned={"traps": nt, "lines": nh, "novelties": nn}, item_estimate=round(est))
            self._status("Weryfikacja najlepszych wyników…")
            # Na przemian pułapka, linia, nowinka (według rankingu): gdy skończy się czas,
            # każda grupa ma sprawdzone swoje najlepsze wyniki.
            work = []
            for i in range(max(nt, nh, nn)):
                if i < nt:
                    work.append(("traps", traps[i]))
                if i < nh:
                    work.append(("lines", lines[i]))
                if i < nn:
                    work.append(("novelties", novs[i]))
            for i, (kind, item) in enumerate(work):
                if self._verify_time_over():
                    ver["interrupted"] = True
                    break
                if self.job:  # pozostały czas weryfikacji (do paska postępu)
                    left = (len(work) - i) * est
                    end = self._verify_end()
                    self.job.verify_eta = max(0.0, min(left, end - time.time())) if end else left
                try:
                    self._verify_item(kind, item, ver, nt, nh)
                except (VerifyTimeout, engine_mod.AnalysisStopped):  # przerwane - nie liczymy
                    ver["interrupted"] = True
                    break
                except engine_mod.EngineFailure as exc:
                    ver["interrupted"] = True
                    self.engine_error = str(exc)
                    break
                if self._verify_time_over():  # przerwane w trakcie - nie liczymy jako sprawdzone
                    ver["interrupted"] = True
                    break
                ver[kind] += 1
            if not ver.get("interrupted"):
                ver["deep_roots"] = self._verify_deep_roots()
            ver["cut"] = self.cut_count
            if self.job:
                self.job.verify_eta = 0.0
            self._mark_alive()
            self.compute_reach()
            self.backup()
            self.compute_ev()
            traps, lines, novs = self.collect_traps(), self.collect_hard_lines(), self.collect_novelties()
            ver["seconds"] = round(time.time() - t0)
        ct, ch, cn = self._caps()
        traps, lines, novs = traps[:ct], lines[:ch], novs[:cn]
        if rarity:  # zapytania do Lichess - nie przy zapisie częściowym
            self._fill_rarity(traps[:60] + [h["node"] for h in lines[:30]])
        n_nodes = len(self.nodes)
        n_trans = sum(max(0, len(n.parents) - 1) for n in self.nodes.values())
        self.stats_info = {"nodes": n_nodes, "transpositions": n_trans, "analysed": self.analysed,
                           "verified": ver, "calibration": self.calib.summary(),
                           "budget_split": self._budget_split(),
                           "budget_mine": self._budget_mine(),
                           "calibration_points": [list(p) for p in self.calib.points],
                           "telemetry": self._telemetry(), "code_version": codever.code_version(),
                           "load": self._load_info(),
                           "elapsed": round(time.time() - self.t0)}
        return self.export(traps, lines, novs)

    def _load_info(self) -> dict | None:
        """Profil obciążenia, z którym liczono (do statystyk wyników)."""
        d = self.load
        if not d:
            return None
        keys = ("profile", "label", "processes", "threads", "hash_mb", "priority", "total_threads",
                "total_hash_mb")
        return {k: d.get(k) for k in keys}

    def _tele_snapshot(self) -> tuple[dict, dict, dict]:
        """Liczniki współdzielonych silników i Lichess (od startu programu)."""
        def get(obj):
            fn = getattr(obj, "telemetry", None)
            try:
                return fn() if callable(fn) else {}
            except Exception:  # noqa: BLE001
                return {}
        return get(self.eng), get(self.eng_shallow), get(getattr(self.stats, "lichess", None))

    def _telemetry(self) -> dict:
        """Na co poszedł czas i co się działo - do wykrywania utykania z danych."""
        now = self._tele_snapshot()
        eng, sh, lich = (_delta(now[i], self._tele0[i]) for i in range(3))
        open_nodes = sum(1 for n in self.nodes.values() if not n.expanded and n.ply < self.p.max_plies)
        tier1 = 0
        if self.p.spread > 0 and open_nodes <= 50_000:
            tier1 = sum(1 for n in self.nodes.values()
                        if not n.expanded and n.ply < self.p.max_plies and self._overuse(n) > OVERUSE)
        return {"engine": eng, "shallow_engine": sh, "lichess": lich,
                "seconds": {k: round(v, 1) for k, v in self.timing.items()},
                "counts": dict(self.counts), "open": open_nodes, "over_share": tier1,
                "deepened_families": [{"line": k, "n": c} for k, c in self.deep_fam.most_common(5)],
                "deep_roots": self._deep_roots_info(),
                "max_ply": max((n.ply for n in self.nodes.values() if n.expanded), default=0),
                "limits": sorted(self.limits_hit), "errors": self.errors[:10],
                "engine_error": self.engine_error}

    def _count_under(self, top: Node) -> Counter:
        """Ile przeanalizowanych pozycji leży pod każdym ruchem z pozycji ``top`` (po pierwszej drodze)."""
        cnt: Counter = Counter()
        firsts = {c.id: u for u, c in top.children.items()}
        for n in self.nodes.values():
            if not n.expanded:
                continue
            x = n
            while x.parent is not None and x.parent is not top:
                x = x.parent
            if x.parent is top and x.id in firsts:
                cnt[firsts[x.id]] += 1
        return cnt

    def _budget_mine(self) -> list[dict]:
        """Nasze pierwsze ruchy (gdy zaczynamy my): ile przeanalizowanych pozycji dostał każdy."""
        r = self.root
        if r.board.turn != self.side or len(r.children) < 2:
            return []
        cnt = self._count_under(r)
        total = sum(cnt.values()) or 1
        return [{"san": r.board.san(chess.Move.from_uci(u)), "analysed": cnt[u],
                 "share": round(cnt[u] / total, 4)}
                for u in sorted(r.children, key=lambda u: -cnt[u])]

    def _budget_split(self) -> list[dict]:
        """Pierwsze ruchy przeciwnika: udział w partiach (p) i w przeanalizowanych pozycjach.
        Gdy zaczynamy my - odpowiedzi na nasz ruch, który dostał najwięcej budżetu (pole ``after``;
        ruch z największą wartością bywa bocznym z kilkoma procentami budżetu)."""
        opp = self.root if self.root.board.turn != self.side else None
        after = None
        if opp is None:  # zaczynamy my - bierzemy pozycję po naszym ruchu z największym budżetem
            cnt = self._count_under(self.root)
            kids = sorted(self.root.children.items(),
                          key=lambda kv: (-cnt[kv[0]], -kv[1].used, -kv[1].value))
            opp = kids[0][1] if kids else None
            after = opp.san if opp is not None else None
        if opp is None or not opp.children:
            return []
        cnt = self._count_under(opp)
        total = sum(cnt.values()) or 1
        out = []
        for u, c in sorted(opp.children.items(), key=lambda kv: -opp.edge_p.get(kv[0], 0)):
            out.append({"san": opp.board.san(chess.Move.from_uci(u)), "p": round(opp.edge_p.get(u, 0), 4),
                        "analysed": cnt[u], "share": round(cnt[u] / total, 4),
                        "target": round(max(c.share, 0.0) / max(opp.share, 1e-12), 4),
                        **({"after": after} if after else {})})
        return out

    # ------------------------------------------------------------ wyniki: pułapki
    def _mark_alive(self) -> None:
        """Które węzły są nadal w drzewie (weryfikacja odcina krawędzie). Węzeł, do którego
        prowadzi kilka dróg (transpozycje), żyje, gdy żyje którakolwiek z nich; jeśli odcięto
        jego pierwszą drogę, linią węzła staje się inna żywa droga."""
        alive: set[int] = {self.root.id}
        for n in self._sorted_nodes():
            if n.parent is None:
                continue
            ok = [(par, u) for par, u in n.parents if par.id in alive and par.children.get(u) is n]
            if not ok:
                continue
            alive.add(n.id)
            if (n.parent, n.move.uci()) not in ok:
                par, u = ok[0]
                n.parent, n.move = par, chess.Move.from_uci(u)
                n.san = par.board.san(n.move)
                n.prob = par.edge_p.get(u, n.prob)
                n.novelty = None  # opis nowinki dotyczył ruchu z poprzedniej pozycji
        self._alive_ids = alive

    def _alive(self, n: Node) -> bool:
        """Węzeł nadal w drzewie (nie odcięty przez weryfikację)."""
        if self._alive_ids is None:
            self._mark_alive()
        return n.id in self._alive_ids

    def _hidden_factor(self, n: Node) -> float:
        if n.hidden_depth is None:
            # sprawdzone do hidden_max i nadal nie widać = ukryte głębiej
            return 0.8 + 0.2 * min(1.0, ((n.hidden_max or QUICK_HIDDEN) + 2) / 12) if n.hidden_checked else 0.9
        return 0.8 + 0.2 * min(1.0, n.hidden_depth / 12)

    def _family_key(self, n: Node, plies: int = 4) -> tuple:
        return tuple(x.move.uci() for x in n.path()[1:plies + 1])

    def collect_traps(self) -> list[Node]:
        cands = [n for n in self.nodes.values()
                 if n.board.turn != self.side and n.expanded and n.verified is not False
                 and not n.refuted and n.error >= MIN_ERROR_CHANCE and n.trick >= 0.01 and self._alive(n)]
        # oczekiwana strata przeciwnika na partię od pozycji startowej (× stopień ukrycia)
        cands.sort(key=lambda n: -(n.reach * n.trick * self._hidden_factor(n)))
        main = [n for n in cands if n.reach >= self.p.min_reach]
        floor = self.p.min_reach * RESULT_REACH_FLOOR
        rare = [n for n in cands if floor <= n.reach < self.p.min_reach]
        tiny = [n for n in cands if n.reach < floor]
        # rzadkie i prawie nieosiągalne: najwyżej family_quota na rodzinę (dłuższy prefiks - po
        # wspólnym długim wejściu to i tak jedna pułapka w kilku wersjach)
        q = max(1, self.p.family_quota)
        tiny_k = lambda n: self._family_key(n, 12)
        tiny = _cap(tiny, tiny_k, max(1, q // 2))
        return (_diversify(main, self._family_key, self.p.family_quota)
                + _cap(_diversify(rare, self._family_key, q), lambda n: self._family_key(n, 8), q) + tiny)

    # ------------------------------------------------------------ wyniki: trudne linie
    def _line_moments(self, n: Node, main: bool) -> list[Node]:
        """Momenty linii: trudny moment (nieobalony) albo - gdy droga to linia główna - wąska
        decyzja przeciwnika (``_is_narrow``)."""
        return [x for x in n.path()
                if (x.moment is not None and not x.refuted) or (main and self._is_narrow(x))]

    def collect_hard_lines(self) -> list[dict]:
        """Ścieżki, na których przeciwnik ma kilka trudnych momentów.

        Wynik = oczekiwana liczba błędów: Σ dojście_k · błąd_k po momentach na ścieżce
        (premia za jedyne ruchy). Późne momenty liczą się mniej, bo rzadko się do nich dochodzi.
        """
        cands = []
        floor = self.p.min_reach * RESULT_REACH_FLOOR
        for n in self.nodes.values():
            if n.refuted or n.verified is False or not self._alive(n):
                continue
            if n.reach < floor:  # praktycznie nieosiągalne - linia z krótszym wejściem wystarczy
                continue
            if self._through_mistake(n):  # przeciwnik już się pomylił - to nie "dokładna gra"
                continue
            if n.moment is not None:
                prec = self.precision(n)
            elif (n.board.turn != self.side and n.expanded and self._is_narrow(n)):
                # linia główna z serią dokładnych ruchów, nawet gdy ruchy nie są "trudne" wg modelu
                prec = self.precision(n)
                if not (prec["main"] and prec["narrow"] >= 2):
                    continue
            else:
                continue
            # jedna definicja momentu w obu przypadkach: trudny moment (nie obalony) albo - w linii
            # głównej - wąska decyzja; nagłówek (liczba dokładnych ruchów) liczy te same momenty
            moments = self._line_moments(n, prec["main"])
            if not moments:
                continue
            narrow_m = [x for x in moments if self._is_narrow(x)]
            prec = dict(prec, narrow=len(narrow_m), only=sum(1 for x in narrow_m if x.n_good == 1),
                        streak=min(prec["streak"], len(narrow_m)))
            survive = 1.0
            for x in moments:
                survive *= max(0.0, 1 - x.error)
            exp_err = sum(x.reach * x.error * (1.15 if x.only_move else 1.0) for x in moments)
            # linia główna (poprawna komputerowo z obu stron) z serią dokładnych ruchów: przeciwnik
            # nie może jej uniknąć "dobrą grą", więc liczy się bardziej
            bonus = 1.0 + (0.25 + 0.1 * prec["streak"] if prec["main"] else 0.0)
            score = exp_err * (1 + 0.1 * (len(moments) - 1)) * bonus
            cands.append({"node": n, "moments": moments, "survive": survive, "score": score,
                          "exp_errors": exp_err, "entry_reach": moments[0].reach, **prec})
        # usuń linie będące prefiksem innej linii z większą liczbą momentów
        ids_with_ext = set()
        for c in cands:
            for x in c["moments"][:-1]:
                ids_with_ext.add(x.id)
        out = [c for c in cands if c["node"].id not in ids_with_ext]
        out.sort(key=lambda c: -c["score"])
        dedup, seen = [], set()
        for c in out:
            key = c["node"].board.epd()
            if key not in seen:
                seen.add(key)
                dedup.append(c)
        dedup = [c for c in dedup if c["score"] > 0]
        out = _cap(_diversify(dedup, lambda c: tuple(x.id for x in c["moments"][:2]), 2),
                   lambda c: tuple(x.id for x in c["moments"][:3]), 3)
        # z jednego wspólnego początku linii najwyżej HARD_PREFIX_QUOTA linii: długie wymuszone
        # warianty (np. zatruty pionek) mają w każdej końcówce inne momenty, ale to jedna linia
        return _cap(out, lambda c: self._family_key(c["node"], HARD_PREFIX_PLIES), HARD_PREFIX_QUOTA)

    # ------------------------------------------------------------ wyniki: nowinki
    def _follow_value(self, n: Node, plies: int = 5) -> float:
        """Oczekiwana strata przeciwnika w kilku ruchach po nowince (szansa liczona od nowinki)."""
        def fv(x: Node, r: float, depth: int) -> float:
            if depth > plies or not x.expanded:
                return 0.0
            if x.board.turn != self.side:
                return r * x.trick + sum(fv(c, r * x.edge_p.get(u, c.prob), depth + 1)
                                         for u, c in x.children.items())
            return max((fv(c, r, depth + 1) for c in x.children.values()), default=0.0)
        return fv(n, 1.0, 0)

    def collect_novelties(self) -> list[Node]:
        out = [n for n in self.nodes.values()
               if n.novelty is not None and n.verified is not False and self._alive(n)]

        def score(n: Node) -> float:
            nv = n.novelty
            theory = min(1.0, math.log10(1 + (nv["parent_games"] or 0)) / 5)  # 100k partii -> 1
            quality = 1 - nv["loss"] / max(1, self.p.novelty_max_loss) * 0.5
            follow = self._follow_value(n)
            out_of_book = n.expanded and (n.games or 0) == 0
            nv["follow"] = round(follow, 4)
            nv["out_of_book"] = bool(out_of_book)
            # N/TN = mało partii; ruch rzadki tylko względnie (mały udział w ogromnej bazie) niżej
            kind = 1.2 if nv["tn"] else 1.0 if nv["games"] <= self.p.novelty_max_games else 0.6
            nv["rare_only"] = nv["games"] > self.p.novelty_max_games
            return theory * quality * (0.15 + 5 * follow) * kind * (1.15 if out_of_book else 1.0)

        for n in out:
            n.novelty["score"] = round(score(n), 4)
        out.sort(key=lambda n: -n.novelty["score"])
        dedup, seen = [], set()
        for n in out:
            key = n.board.epd()
            if key not in seen:
                seen.add(key)
                dedup.append(n)
        return _diversify(dedup, lambda n: self._family_key(n), self.p.family_quota)

    # ------------------------------------------------------------ weryfikacja
    def _verify_node(self, n: Node, cache: dict) -> bool:
        """Pozycja po naszym ruchu - ocena na głębokości weryfikacji musi trzymać próg."""
        if n.id in cache:
            return cache[n.id]
        self._status(f"Weryfikacja: {self._line_text(n)}")
        lines = self._vanalyse(n.board, p_depth(self.p), 1)
        cp = self.my_cp(lines[0]) if lines else (0 if not n.board.is_checkmate() else 10 ** 5)
        self._vcp[n.id] = cp
        if not n.move_info:  # pozycja przeciwnika z ocenami ruchów zachowuje oceny z jednej głębokości
            n.my_cp = cp
        ok = cp >= self.p.min_eval
        cache[n.id] = ok
        n.verified = ok
        return ok

    def _cut(self, n: Node) -> None:
        """Usuń pozycję z drzewa: wszystkie krawędzie do niej (każdą kolejnością ruchów)."""
        for par, u in n.parents:
            if par.children.get(u) is n:
                del par.children[u]

    def verify_paths(self, targets: list[Node]) -> None:
        cache: dict[int, bool] = {}
        for t in targets:
            # zła pozycja jest odcinana wszędzie; gdy do celu prowadzi inna droga
            # (transpozycja), sprawdzamy także ją
            for _ in range(5):
                if self._verify_time_over():
                    raise VerifyTimeout()
                if not self._alive(t):
                    t.verified = False
                    break
                cut = False
                for n in t.path()[1:]:
                    if n.parent.board.turn != self.side:
                        continue  # sprawdzamy tylko pozycje po NASZYCH ruchach
                    if not self._verify_node(n, cache):
                        self._cut(n)
                        self.cut_count += 1
                        self._mark_alive()
                        cut = True
                        break
                if not cut:
                    if t.verified is not False:
                        t.verified = True
                    break

    def _verify_deep_roots(self) -> int:
        """Ponowna ocena (głębokość weryfikacji) dokładnych ruchów, pod którymi pogłębianie
        rozwinęło najwięcej pozycji - żeby wynik pokazał, czy ten czas poszedł na prawdziwy
        wąski moment (francuska 1098b3655b: 9.Na4 Qa5+ „jedyny ruch” na gł. 22, odrzucony na 25)."""
        done = 0
        for nid, cnt in self.deep_roots.most_common(DEEP_ROOT_CHECK_N):
            if cnt < DEEP_ROOT_CHECK_MIN:
                break
            x = self.nodes.get(nid)
            if x is None or x.reverified:
                continue
            if self._verify_time_over():
                break
            self._status(f"Weryfikacja pogłębianego momentu: {self._line_text(x)}")
            try:
                self.reverify_opponent(x)
            except (VerifyTimeout, engine_mod.AnalysisStopped):
                break
            except engine_mod.EngineFailure as exc:
                self.engine_error = str(exc)
                break
            done += 1
        return done

    def _deep_roots_info(self) -> list[dict]:
        """Dokładne ruchy, pod którymi pogłębiano (najwięcej pozycji): czy weryfikacja je potwierdziła.
        ``status``: ok / rejected (po ponownej ocenie to już nie wąska decyzja) / unchecked."""
        out = []
        for nid, cnt in self.deep_roots.most_common(12):
            x = self.nodes.get(nid)
            if x is None:
                continue
            if not x.reverified:
                status = "unchecked"
            elif x.refuted or not self._is_narrow(x):
                status = "rejected"
            else:
                status = "ok"
            after = self._min_bad_loss(x) if x.reverified else None
            out.append({"line": [y.san for y in x.path()[1:]],
                        "line_uci": [y.move.uci() for y in x.path()[1:]],
                        "n": cnt, "status": status, "loss_before": self.deep_root_loss.get(nid),
                        "loss_after": round(after, 4) if after is not None else None})
        return out

    def reverify_opponent(self, n: Node) -> None:
        """Czy "błąd" przeciwnika nadal jest błędem na głębokości weryfikacji + głębokość ukrycia."""
        if n.reverified or not n.move_info:
            return
        if self._verify_time_over():
            raise VerifyTimeout()
        # Ponownie oceniamy tylko ruchy, które decydują o wyniku: najlepszy, najczęstsze dobre
        # i najczęstsze złe (MultiPV 3-6 zamiast wszystkich ~10). Reszta zostaje z oceną z szukania.
        good = sorted((d for d in n.move_info if d["loss"] < MISTAKE), key=lambda d: -d["p"])
        bad = sorted((d for d in n.move_info if d["loss"] >= MISTAKE), key=lambda d: -d["p"])
        best = [d for d in n.move_info if d.get("best")]
        # ... oraz wszystkie ruchy bliskie najlepszemu i grane - każdy z nich może okazać się
        # najlepszy na większej głębokości (płytka ocena nie może wygrać z głęboką)
        near = [d for d in n.move_info if d["loss"] < REVERIFY_NEAR_LOSS and d["p"] >= REVERIFY_NEAR_P]
        cands = list(dict.fromkeys(d["uci"] for d in best + good[:REVERIFY_GOOD] + bad[:REVERIFY_BAD] + near))
        if len(cands) >= 2:
            lines = self._vanalyse(n.board, p_depth(self.p), len(cands),
                                   [chess.Move.from_uci(u) for u in cands])
            n.reverified = True
            if lines:
                evals = {l.move: self.my_cp(l) for l in lines}
                pvs = {l.move: l.pv for l in lines}
                # ruchy bez nowej oceny: stara ocena przesunięta o zmianę oceny poprzednio najlepszego
                # ruchu (jak w _shallow_extras) - straty zostają porównywalne, a stary ruch nie
                # wyprzedzi przeliczonych tylko dlatego, że liczono go płycej
                old_best = best[0] if best else None
                shift = (evals[old_best["uci"]] - old_best["cp"]
                         if old_best is not None and old_best["uci"] in evals else 0)
                for d in n.move_info:
                    evals.setdefault(d["uci"], d["cp"] + shift)
                # bez płytkiej analizy - ukrycie liczy dokładniej _hidden_depth niżej
                self._score_opponent(n, evals, pvs, shallow=False)
        n.reverified = True
        if n.error < MIN_ERROR_CHANCE or not any(d["loss"] >= MISTAKE for d in n.move_info):
            n.refuted = True
            n.moment = None
            return
        self._hidden_depth(n)
        if n.moment is not None:
            n.moment["hidden"] = n.hidden
            n.moment["hidden_depth"] = n.hidden_depth
            n.moment["hidden_max"] = n.hidden_max

    def _find_hidden_depth(self, board: chess.Board, gm: str, bm: str, max_depth: int) -> int | None:
        return find_hidden_depth(self.eng_shallow, board, gm, bm, max_depth)

    @staticmethod
    def _hidden_class(n: Node) -> str | None:
        """"shallow" - silnik widzi błąd do głębokości 6, "deep" - głębiej, None - nie sprawdzano."""
        if not n.hidden_checked:
            return None
        return "shallow" if n.hidden_depth is not None and n.hidden_depth <= SHALLOW_DEPTH else "deep"

    def _hidden_depth(self, n: Node) -> None:
        """Pełna głębokość ukrycia (do głębokości weryfikacji) najczęstszego złego ruchu."""
        bad = [d for d in n.move_info if d["loss"] >= MISTAKE]
        good = [d for d in n.move_info if d["loss"] < MISTAKE]
        if not bad or not good:
            return
        bm = max(bad, key=lambda d: d["p"])["uci"]
        gm = min(good, key=lambda d: d["loss"])["uci"]
        top = max([d for d in HIDDEN_DEPTHS if d < p_depth(self.p)], default=HIDDEN_DEPTHS[0])
        n.hidden_depth = self._find_hidden_depth(n.board, gm, bm, top)
        n.hidden_max = top
        n.hidden = n.hidden_depth is None or n.hidden_depth > SHALLOW_DEPTH
        n.hidden_checked = True

    def _verify_novelty(self, n: Node) -> None:
        self.verify_paths([n])
        if n.verified is False or not self._alive(n) or n.novelty is None:
            return
        parent = n.parent
        self._status(f"Weryfikacja nowinki: {self._line_text(n)}")
        best = self._vanalyse(parent.board, p_depth(self.p), 1)
        my = self._vcp.get(n.id, n.my_cp)
        if best and my is not None:
            best_cp = self.my_cp(best[0])
            loss = max(0, best_cp - my)
            n.novelty.update({"best_cp": best_cp, "best_move": best[0].move, "loss": loss, "checked": True})
            if loss > self.p.novelty_max_loss:
                n.verified = False
                n.novelty["rejected"] = True

    def verify_novelties(self, novs: list[Node]) -> int:
        done = 0
        for n in novs:
            try:
                self._verify_novelty(n)
            except VerifyTimeout:
                break
            done += 1
        return done

    def _fill_rarity(self, nodes: list[Node]) -> None:
        seen = set()
        for t in nodes:
            for n in t.path():
                known = n.local_games is not None or n.lichess_games is not None
                if n.id in seen or (known and not n.lichess_skipped):
                    continue
                seen.add(n.id)
                _, n.local_games, n.lichess_games, _ = self.policy.counts(n.board)
                n.lichess_skipped = False

    # ------------------------------------------------------------ eksport
    def _node_json(self, n: Node, parent: Node | None = None, u: str | None = None) -> dict:
        data = {
            "id": n.id, "san": n.san, "uci": n.move.uci() if n.move else "", "fen": n.board.fen(),
            "ply": n.ply, "reach": round(n.reach, 5), "prob": round(n.prob, 4),
            "eval": n.my_cp, "trick": round(n.trick, 4), "value": round(n.value, 4),
            "ev": round(n.ev, 4) if n.ev is not None else None,
            "error": round(n.error, 4), "only_move": n.only_move, "moment": n.moment,
            "hidden": n.hidden, "hidden_depth": n.hidden_depth, "novelty": n.novelty,
            "local_games": n.local_games, "lichess_games": n.lichess_games,
            "terminal": n.terminal, "verified": n.verified, "refuted": n.refuted,
            "calibrated": n.calibrated, "moves_info": n.move_info,
            "mine": n.board.turn == self.side,
        }
        if parent is not None and n.parent is not parent:
            # transpozycja: ten sam węzeł jest już w drzewie inną drogą
            mv = chess.Move.from_uci(u)
            data.update(uci=u, san=parent.board.san(mv), prob=round(parent.edge_p.get(u, 1.0), 4),
                        transposition=True, children=[])
            return data
        data["children"] = [self._node_json(c, n, cu)
                            for cu, c in sorted(n.children.items(), key=lambda kv: -kv[1].value)]
        return data

    @staticmethod
    def _path_json(n: Node) -> dict:
        path = n.path()
        return {"line": [x.san for x in path[1:]], "line_uci": [x.move.uci() for x in path[1:]]}

    def _opp_info(self, n: Node, bad: set[str]) -> dict | None:
        return self.book.info(n.board, bad) if self.book is not None else None

    def export(self, traps: list[Node], hard_lines: list[dict], novelties: list[Node]) -> dict:
        trap_list = []
        for t in traps:
            good = [d for d in t.move_info if d["loss"] < MISTAKE]
            bad = [d for d in t.move_info if d["loss"] >= MISTAKE]
            g = self.gain(t)
            trap_list.append({
                "node": t.id, "fen": t.board.fen(), **self._path_json(t),
                "reach": round(t.reach, 5), "trick": round(t.trick, 4),
                "error_chance": round(t.error, 4), "error_raw": t.err_raw, "calibrated": t.calibrated,
                "games_total": t.games_total,
                "only_move": t.only_move, "hidden": t.hidden, "hidden_depth": t.hidden_depth,
                "hard": t.moment is not None, "rare": t.reach < self.p.min_reach,
                "good": good, "bad": bad, "eval": t.my_cp, "verified": t.verified,
                "reverified": t.reverified, "cost": self.cost(t),
                "ev": round(t.ev, 4) if t.ev is not None else None, "gain": round(g, 4),
                "per100": round(t.reach * g * 100, 3),
                "line_net": self.line_net(t), "hidden_max": t.hidden_max,
                "pop_reach": self.pop_reach(t),
                "confidence": self.confidence(t),
                "local_games": t.local_games, "lichess_games": t.lichess_games,
                "opponent": self._opp_info(t, {d["uci"] for d in bad}),
            })
        hard_list = []
        for h in hard_lines:
            n = h["node"]
            moments = []
            for x in h["moments"]:
                moments.append({**(x.moment or self._narrow_moment(x)), "ply": x.ply, "fen": x.board.fen(),
                                "reach": round(x.reach, 5), **self._path_json(x)})
            hard_list.append({"node": n.id, "fen": n.board.fen(), **self._path_json(n),
                              "moments": moments, "survive": round(h["survive"], 4),
                              "entry_reach": round(h["entry_reach"], 5),
                              "exp_errors": round(h["exp_errors"], 4),
                              "score": round(h["score"], 5), "verified": n.verified,
                              "reverified": all(x.reverified for x in h["moments"]),
                              "cost": self.cost(n), "main": h["main"], "only_moves": h["only"],
                              "narrow_moves": h["narrow"], "streak": h["streak"],
                              "exact_p": round(h["exact_p"], 4),
                              "local_games": n.local_games, "lichess_games": n.lichess_games})
        nov_list = []
        for n in novelties:
            parent = n.parent
            nv = n.novelty
            best_san = ""
            try:
                best_san = parent.board.san(chess.Move.from_uci(nv["best_move"]))
            except (ValueError, KeyError):
                pass
            # co dalej: najczęstsze odpowiedzi przeciwnika i najlepsza pułapka w poddrzewie
            replies = sorted(n.move_info, key=lambda d: -d["p"])[:3] if n.expanded else []
            follow_trap = None
            stack = list(n.children.values())  # sama nowinka ma osobne pole "error"
            seen = set()
            while stack:
                x = stack.pop()
                if x.id in seen:
                    continue
                seen.add(x.id)
                if (x.board.turn != self.side and x.trick >= 0.01 and x.error >= MIN_ERROR_CHANCE
                        and not x.refuted):
                    if follow_trap is None or x.trick * x.reach > follow_trap.trick * follow_trap.reach:
                        follow_trap = x
                stack.extend(x.children.values())
            nov_list.append({
                "node": n.id, "fen": n.board.fen(), "parent_fen": parent.board.fen(),
                **self._path_json(n), "san": n.san, "eval": n.my_cp,
                "best_san": best_san, "best_cp": nv["best_cp"], "loss": nv["loss"],
                "games": nv["games"], "parent_games": nv["parent_games"], "tn": nv["tn"],
                "games_lt": nv.get("games_lt"),
                "share": nv.get("share"), "local": nv.get("local"), "lichess": nv.get("lichess"),
                "rare_only": nv.get("rare_only", False),
                "follow": nv.get("follow"), "out_of_book": nv.get("out_of_book"),
                "score": nv.get("score"), "verified": n.verified, "checked": nv.get("checked", False),
                "value": round(n.value, 4),
                "error": round(n.error, 4), "trick": round(n.trick, 4),
                "reach": round(n.reach, 5),
                "replies": replies,
                "follow_trap": ({**self._path_json(follow_trap), "trick": round(follow_trap.trick, 4),
                                 "error": round(follow_trap.error, 4)} if follow_trap else None),
            })
        opp_meta = self.book.meta if self.book is not None else None
        return {"params": asdict(self.p), "analysed": self.analysed, "code_version": codever.code_version(),
                "engine": self.eng.name, "maia": getattr(self.maia, "error", None) is None,
                "human_model": getattr(self.maia, "label", "Maia-2"),
                "lichess_error": self.stats.lichess.error,
                "stats": self.stats_info, "opponent": opp_meta,
                "traps": trap_list, "hard_lines": hard_list, "novelties": nov_list,
                "tree": self._node_json(self.root)}


def find_hidden_depth(eng: engine_mod.Engine, board: chess.Board, gm: str, bm: str,
                      max_depth: int) -> int | None:
    """Najmniejsza głębokość (do ``max_depth``), na której silnik widzi, że ruch ``bm`` strony
    na ruchu jest błędem względem ``gm``; None = nie widzi do tej głębokości. Każda analiza
    z czystą pamięcią silnika i bez głębszych zapisów z pamięci ocen (``exact``)."""
    mover = board.turn
    moves = [chess.Move.from_uci(gm), chess.Move.from_uci(bm)]
    for d in HIDDEN_DEPTHS:
        if d > max_depth:
            break
        ls = eng.analyse(board, depth=d, multipv=2, moves=moves, exact=True)
        ev = {l.move: l.cp_for(mover) for l in ls}
        if gm in ev and bm in ev and win_chance(ev[gm]) - win_chance(ev[bm]) >= MISTAKE:
            return d
    return None


REFUTATION_PLIES = 10  # zły ruch + kara; parzyste, żeby ostatni ruch należał do nas, a nie do przeciwnika


def refutation(board: chess.Board, pv: list[str], plies: int = REFUTATION_PLIES) -> dict | None:
    """Linia silnika zaczynająca się od złego ruchu -> {"uci": [...], "san": [...]}."""
    b = board.copy(stack=False)
    uci, san = [], []
    for u in pv[:plies]:
        try:
            mv = chess.Move.from_uci(u)
        except ValueError:
            break
        if mv not in b.legal_moves:
            break
        san.append(b.san(mv))
        uci.append(u)
        b.push(mv)
    return {"uci": uci, "san": san} if len(uci) >= 2 else None


_ABSOLUTE = {"hash_mb", "threads", "processes"}  # pola telemetrii silnika, które są ustawieniem, a nie licznikiem


def _delta(now: dict, start: dict) -> dict:
    """Liczniki z tego szukania: różnica liczb, pozostałe pola bez zmian."""
    return {k: (v - start.get(k, 0) if isinstance(v, (int, float)) and not isinstance(v, bool)
                and k not in _ABSOLUTE else v)
            for k, v in now.items()}


def p_depth(p: SearchParams) -> int:
    return max(p.verify_depth, p.depth)


def validate_history(params: SearchParams) -> None:
    """Ruchy od pre_fen muszą prowadzić do pozycji wyszukiwania - inaczej je pomijamy."""
    if not params.pre_fen:
        params.pre_moves = []
        return
    try:
        b = chess.Board(params.pre_fen)
        for u in params.pre_moves:
            mv = chess.Move.from_uci(u)
            if not b.is_legal(mv):
                raise ValueError(u)
            b.push(mv)
        if b.epd() != chess.Board(params.fen).epd():
            raise ValueError("inna pozycja")
    except (ValueError, AssertionError):
        params.pre_fen, params.pre_moves = "", []


# ---------------------------------------------------------------- zadania w tle

class JobManager:
    """Wyszukiwania w tle; jedno naraz (jeden silnik), kolejne czekają w kolejce."""

    def __init__(self):
        self.jobs: dict[str, Job] = {}
        self._queue: deque[Job] = deque()      # kolejka FIFO, obsługuje ją jeden wątek
        self._cv = threading.Condition()
        self._worker: threading.Thread | None = None
        self.dir = DATA_DIR / "searches"
        self.dir.mkdir(parents=True, exist_ok=True)
        self._meta: dict[str, tuple] = {}       # plik -> ((mtime, rozmiar), opis)

    def start(self, params) -> Job:
        if isinstance(params, SearchParams):
            validate_history(params)
        job = Job(params)
        job.on_checkpoint = lambda res, j=job: self._save(j, res)
        self.jobs[job.id] = job
        with self._cv:
            self._queue.append(job)
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(target=self._loop, daemon=True)
                self._worker.start()
            self._cv.notify()
        return job

    def cancel(self, job: Job) -> None:
        job.cancel.set()
        with self._cv:
            if job.status == "queued":  # jeszcze nie ruszyło - wyjmij z kolejki od razu
                try:
                    self._queue.remove(job)
                except ValueError:
                    pass
                job.status = "cancelled"
                job.finished = time.time()

    def _loop(self) -> None:
        while True:
            with self._cv:
                while not self._queue:
                    self._cv.wait()
                job = self._queue.popleft()
                if job.status != "queued":
                    continue
                job.status = "running"
            self._run(job)

    def _save(self, job: Job, res: dict) -> None:
        """Zapis wyników: plik tymczasowy i podmiana. Na Windows podmiana nie przejdzie, gdy ktoś
        akurat czyta plik (okno wyników, antywirus) - ponawiamy jak calibration._write. Gdy
        nadal się nie da, wyniki końcowe idą do pliku o innej nazwie (po 24 h szukania nie wolno
        zostać z samym zapisem częściowym)."""
        res["id"] = job.id
        res["created"] = time.strftime("%Y-%m-%d %H:%M")
        res.setdefault("code_version", codever.code_version())
        text = json.dumps(res, ensure_ascii=False)
        target = self.dir / f"{job.id}.json"
        tmp = self.dir / f"{job.id}.tmp"
        err: Exception | None = None
        try:
            tmp.write_text(text, encoding="utf-8")
            for i in range(SAVE_RETRIES):
                try:
                    tmp.replace(target)
                    return
                except PermissionError as exc:
                    err = exc
                    time.sleep(0.2 * (i + 1))
        except OSError as exc:
            err = exc
        if res.get("partial"):
            raise err or OSError("zapis nieudany")  # zapis częściowy: następny checkpoint spróbuje znowu
        alt_id = f"{job.id}-{time.strftime('%H%M%S')}"
        alt = self.dir / f"{alt_id}.json"
        alt.write_text(json.dumps(dict(res, id=alt_id, saved_as_of=job.id), ensure_ascii=False),
                       encoding="utf-8")
        print(f"[search] Nie udało się zapisać {target.name} ({err}); wyniki zapisane jako {alt.name}")
        job.saved_as = alt_id

    def _run(self, job: Job) -> None:
        job.started = time.time()
        dl = job.params.deadline
        if dl and dl - job.started < MIN_TIME_LEFT:
            # czekało w kolejce za długo - przy tak krótkim czasie nic sensownego nie wyjdzie
            job.status = "error"
            job.error = (f"Godzina końca ({time.strftime('%H:%M', time.localtime(dl))}) minęła albo jest "
                         "za blisko, zanim szukanie wyszło z kolejki")
            job.finished = time.time()
            return
        try:
            if getattr(job.params, "kind", "search") == "calibration":
                from . import calibrate_db
                job.result = calibrate_db.run(job)
                job.status = "cancelled" if job.cancel.is_set() else "done"
                return
            res = Searcher(job.params, job).run()
            res["partial"] = False
            job.result = res  # przed zapisem: wyniki są w pamięci, nawet gdy zapis się nie uda
            try:
                self._save(job, res)
            except Exception as exc:  # noqa: BLE001 - wyniki zostają w pamięci (okno je pokaże)
                traceback.print_exc()
                job.message = f"Nie udało się zapisać wyników na dysk: {type(exc).__name__}: {exc}"
            job.status = "cancelled" if job.cancel.is_set() else "done"
        except Exception as exc:  # pragma: no cover
            traceback.print_exc()
            job.status = "error"
            job.error = f"{type(exc).__name__}: {exc}"
        finally:
            job.finished = time.time()

    def queued(self) -> list[Job]:
        return [j for j in self.jobs.values() if j.status == "queued"]

    def saved(self) -> list[dict]:
        """Lista zapisanych wyszukiwań. Opis każdego pliku jest pamiętany (do zmiany pliku),
        żeby nie parsować za każdym razem wszystkich wyników (po kilkanaście MB)."""
        out = []
        running = self._running_ids()
        for f in sorted(self.dir.glob("*.json"), key=lambda f: -f.stat().st_mtime):
            try:
                st = f.stat()
                sig = (st.st_mtime_ns, st.st_size)
                hit = self._meta.get(f.name)
                if hit is None or hit[0] != sig:
                    d = json.loads(f.read_text(encoding="utf-8"))
                    pr = d.get("params", {})
                    meta = {"id": d.get("id", f.stem), "created": d.get("created"), "fen": pr.get("fen"),
                            "color": pr.get("color"), "traps": len(d.get("traps", [])),
                            "hard": len(d.get("hard_lines", [])), "novelties": len(d.get("novelties", [])),
                            "elo": f"{pr.get('elo_min')}-{pr.get('elo_max')}",
                            "partial_flag": bool(d.get("partial")),
                            "opponent": (d.get("opponent") or {}).get("name")}
                    hit = self._meta[f.name] = (sig, meta)
            except (OSError, json.JSONDecodeError):
                continue
            meta = dict(hit[1])
            meta["partial"] = meta.pop("partial_flag") and meta["id"] not in running
            out.append(meta)
        return out

    def _running_ids(self) -> set:
        return {j.id for j in self.jobs.values() if j.status in ("queued", "running")}

    def load(self, job_id: str) -> dict | None:
        job = self.jobs.get(job_id)
        if job is not None and job.result is not None and job.saved_as:
            return job.result  # plik pod własnym id to stary zapis częściowy (zapis końcowy się nie udał)
        f = self.dir / f"{job_id}.json"
        if f.exists():
            return json.loads(f.read_text(encoding="utf-8"))
        return job.result if job else None

    def delete(self, job_id: str) -> None:
        f = self.dir / f"{job_id}.json"
        if f.exists():
            f.unlink()
