"use strict";
// ChessPrep - dodatki (przegląd 18.12.2026, pkt 5): zadania Lichess i motywy kary na kartach
// pułapek, widoczność kary, tabela „praktycznie vs silnik”, dossier przeciwnika z planem szukań,
// filtry książek przeciwnika, model DSC. Korzysta z globalnych funkcji app.js (state, api, esc,
// renderTraps, keepFn, syncResults, loadLine, searchParams…) - owija je, nie zmienia app.js.

(() => {
  const X = {
    resId: null, puz: null, motifs: null, vis: {}, visBusy: new Set(),
    motif: localStorage.getItem("x-motif") || "",
    dossier: null, dossierRoot: null, dossierTimer: null, puzTimer: null,
  };
  const pct = (x) => (typeof pctStr === "function" ? pctStr(x) : (x * 100).toFixed(1) + "%");
  const e = (s) => (typeof esc === "function" ? esc(s) : String(s ?? ""));

  // ---------------------------------------------------------------- dane do wyniku
  function ensureData(res) {
    if (!res || !res.id || X.resId === res.id) return;
    X.resId = res.id;
    X.puz = X.motifs = null;
    X.vis = {};
    const id = res.id;
    api(`/api/x/search/${id}/motifs`).then((r) => { if (X.resId === id) { X.motifs = r; afterData(); } }).catch(() => {});
    api(`/api/x/search/${id}/puzzles`).then((r) => { if (X.resId === id) { X.puz = r; decorateTraps(); } }).catch(() => {});
    api(`/api/x/search/${id}/visibility`).then((r) => { if (X.resId === id) { X.vis = r || {}; decorateTraps(); } }).catch(() => {});
  }

  function afterData() {
    // filtr motywu działa dopiero, gdy są motywy - wtedy przerysuj listę
    if (X.motif && typeof renderResults === "function") renderResults();
    else decorateTraps();
  }

  // ---------------------------------------------------------------- karty pułapek
  function motifChips(list, labels) {
    return (list || []).map((m) => `<span class="x-chip x-m-${m}" title="Motyw kary (z linii silnika po złym ruchu)">${e(labels[m] || m)}</span>`).join("");
  }

  function puzzleHtml(i) {
    if (!X.puz || !X.puz.available) return "";
    const t = (X.puz.traps || []).find((x) => x.i === i);
    if (!t) return "";
    return t.bad.map((b) => {
      const themes = (b.themes || []).map((x) => x.pl).join(", ");
      const links = (b.ids || []).map((p) => `<a href="https://lichess.org/training/${encodeURIComponent(p.id)}" target="_blank" rel="noopener" title="Zadanie ${e(p.id)}: ranking ${p.rating}, rozwiązywane ${p.plays.toLocaleString("pl")}×">${e(p.id)}</a>`).join(" ");
      return `<div class="x-puz" title="Ten sam błąd (pozycja + ruch) zaczyna zadania z bazy Lichess - wpadło się w niego w prawdziwych partiach">
        🧩 <b>${e(b.san)}</b> w zadaniach Lichess: <b>${b.n}×</b> (trudność ~${b.rating}${b.n > 1 ? ` (${b.rating_min}–${b.rating_max})` : ""}${themes ? `, motywy: ${e(themes)}` : ""}) ${links}</div>`;
    }).join("");
  }

  function visHtml(i, t) {
    const d = (t.bad || [])[0];
    if (!d) return "";
    const v = X.vis[`${i}:${d.uci}`];
    if (X.visBusy.has(i)) return '<span class="muted">silnik sprawdza…</span>';
    if (!v) return `<button type="button" class="link x-vis" data-xvis="${i}" title="Płytki silnik sprawdzi, od jakiej głębokości widać Twój pierwszy ruch karzący (albo równie dobry)">czy karę widać?</button>`;
    if (v.error) return `<span class="badtxt">${e(v.error)}</span>`;
    const forcing = v.forcing ? " · szach/bicie" : "";
    return v.visible
      ? `<span class="tag ok" title="Płytki silnik (gł. ${v.depth}) od razu wybiera ${e(v.san)} albo ruch równie dobry – przy szachownicy zobaczysz karę sam">kara widoczna od razu (${e(v.san)}, gł. ${v.depth}${forcing})</span>`
      : `<span class="tag hid" title="Płytki silnik ${v.depth ? `znajduje karę dopiero na gł. ${v.depth}` : `nie znajduje kary do gł. ${v.max_depth}`} – ruch ${e(v.san)} trzeba znać z przygotowania">do zapamiętania (${e(v.san)}, ${v.depth ? `gł. ${v.depth}` : `gł. &gt; ${v.max_depth}`}${forcing})</span>`;
  }

  function motifBar() {
    const M = X.motifs;
    if (!M) return "";
    const cnt = {};
    M.traps.forEach((t) => t.motifs.forEach((m) => (cnt[m] = (cnt[m] || 0) + 1)));
    const keys = Object.keys(M.labels).filter((k) => cnt[k]);
    if (!keys.length) return "";
    return `<div class="x-motifbar small"><span class="muted">Motyw kary:</span>
      <button type="button" class="x-chip ${X.motif ? "" : "on"}" data-xmotif="">wszystkie</button>
      ${keys.map((k) => `<button type="button" class="x-chip x-m-${k} ${X.motif === k ? "on" : ""}" data-xmotif="${k}">${e(M.labels[k])} ${cnt[k]}</button>`).join("")}
      <button type="button" class="link x-vis-all" title="Sprawdź widoczność kary dla wszystkich widocznych pułapek (płytki silnik, kilka sekund na pułapkę)">sprawdź widoczność kar</button></div>`;
  }

  function decorateTraps() {
    const res = state.result;
    const el = document.getElementById("tab-traps");
    if (!res || !el || X.resId !== res.id) return;
    const traps = res.traps || [];
    if (!el.querySelector(".x-motifbar")) {
      const bar = motifBar();
      const tools = el.querySelector(".res-tools");
      if (bar && tools) tools.insertAdjacentHTML("afterend", bar);
    }
    el.querySelectorAll(".trap[data-i]").forEach((card) => {
      const i = +card.dataset.i;
      const t = traps[i];
      if (!t) return;
      const mot = X.motifs && X.motifs.traps[i];
      const html = `${mot && mot.motifs.length ? `<span class="x-chips">${motifChips(mot.motifs, X.motifs.labels)}</span>` : ""}
        <span class="x-visbox">${visHtml(i, t)}</span>${puzzleHtml(i)}`;
      let box = card.querySelector(".x-row");
      if (!box) {
        box = document.createElement("div");
        box.className = "x-row small no-pick";
        const body = card.querySelector(".trap-body") || card;
        body.appendChild(box);
      }
      box.innerHTML = html;
    });
  }

  async function checkVis(i) {
    const res = state.result;
    if (!res || X.visBusy.has(i)) return;
    const t = (res.traps || [])[i];
    if (!t || !t.bad || !t.bad.length) return;
    X.visBusy.add(i);
    decorateTraps();
    try {
      const v = await api(`/api/x/search/${res.id}/visibility`, { method: "POST", body: { i, k: 0 } });
      if (X.resId === res.id) X.vis[`${i}:${t.bad[0].uci}`] = v;
    } catch (err) {
      X.vis[`${i}:${t.bad[0].uci}`] = { error: err.message };
    } finally {
      X.visBusy.delete(i);
      decorateTraps();
    }
  }

  document.addEventListener("click", async (ev) => {
    const tab = document.getElementById("tab-traps");
    if (!tab || !tab.contains(ev.target)) return;
    const v = ev.target.closest("[data-xvis]");
    const m = ev.target.closest("[data-xmotif]");
    const all = ev.target.closest(".x-vis-all");
    if (!v && !m && !all) return;
    ev.preventDefault();
    ev.stopPropagation();
    if (v) return checkVis(+v.dataset.xvis);
    if (m) {
      X.motif = m.dataset.xmotif;
      localStorage.setItem("x-motif", X.motif);
      renderResults();
      return;
    }
    if (all) {
      const ids = [...tab.querySelectorAll(".trap[data-i]")].map((c) => +c.dataset.i);
      for (const i of ids) {
        const t = state.result.traps[i];
        if (t && t.bad && t.bad[0] && !X.vis[`${i}:${t.bad[0].uci}`]) await checkVis(i);
      }
    }
  }, true);

  // ---------------------------------------------------------------- owinięcia funkcji app.js
  if (typeof renderTraps === "function") {
    const orig = renderTraps;
    renderTraps = function (res) {  // eslint-disable-line no-global-assign
      orig(res);
      try { ensureData(res); decorateTraps(); } catch (err) { console.error(err); }
    };
  }
  if (typeof keepFn === "function") {
    const orig = keepFn;
    keepFn = function (kind, f) {  // eslint-disable-line no-global-assign
      const k = f === undefined ? orig(kind) : orig(kind, f);
      if (kind !== "traps" || !X.motif || !X.motifs || !state.result || X.resId !== state.result.id) return k;
      return (i) => k(i) && ((X.motifs.traps[i] || {}).motifs || []).includes(X.motif);
    };
  }
  if (typeof syncResults === "function") {
    const orig = syncResults;
    syncResults = function () {  // eslint-disable-line no-global-assign
      orig();
      try { if (isExtraVisible()) renderPractical(); } catch (err) { console.error(err); }
    };
  }

  // ---------------------------------------------------------------- zakładka „Przygotowanie”
  const panel = () => document.getElementById("tab-extra");
  const isExtraVisible = () => panel() && !panel().classList.contains("hidden");

  document.querySelectorAll(".tab").forEach((b) => b.addEventListener("click", () => {
    const p = panel();
    if (!p) return;
    p.classList.toggle("hidden", b.dataset.tab !== "extra");
    if (b.dataset.tab === "extra") renderExtra();
  }));

  function renderExtra() {
    const p = panel();
    if (!p) return;
    if (!p.dataset.built) {
      p.dataset.built = "1";
      p.innerHTML = `
        <details class="x-sec" open><summary>Praktycznie vs silnik <span class="muted small">(Twoje ruchy w pozycji z szachownicy)</span></summary>
          <div id="x-practical" class="small"></div></details>
        <details class="x-sec" open><summary>Dossier przeciwnika i plan szukań</summary>
          <div class="small muted">Z książki przeciwnika (wczytanej w „Przeciwnik”): gdzie najczęściej dochodzi do pozycji z Tobą na ruchu,
            gdzie wychodzi z teorii (jego ruchu nie ma w partiach mistrzowskich ani w bazie) i gdzie naprawdę się mylił (płytki silnik).
            Punkty startu można od razu dodać do kolejki szukań (z bieżącymi ustawieniami).</div>
          <div class="row left x-form">
            <label>Przeciwnik <select id="x-d-opp"></select></label>
            <label>Gram <select id="x-d-color"><option value="white">białymi</option><option value="black">czarnymi</option></select></label>
            <label class="inline"><input type="checkbox" id="x-d-here"> od pozycji z szachownicy</label>
            <label class="inline"><input type="checkbox" id="x-d-theory" checked> teoria (masters)</label>
            <label class="inline"><input type="checkbox" id="x-d-engine" checked> błędy (silnik)</label>
            <button type="button" id="x-d-run">Przygotuj dossier</button>
          </div>
          <div id="x-dossier" class="small"></div></details>
        <details class="x-sec"><summary>Baza zadań Lichess</summary><div id="x-puzzles" class="small"></div></details>
        <details class="x-sec"><summary>Model DSC-23M</summary><div id="x-models" class="small"></div></details>`;
      p.querySelector("#x-d-run").onclick = runDossier;
      p.addEventListener("click", onPanelClick);
      fillOpponents();
      loadPuzzleStatus();
      loadModels();
    }
    const col = document.getElementById("p-color");
    if (col) p.querySelector("#x-d-color").value = col.value;
    renderPractical();
    if (X.dossier) renderDossier(X.dossier);
  }

  // ---------------------------------------------------------------- praktycznie vs silnik
  function analysedUnder(n) {
    let k = 0;
    const st = [n];
    while (st.length) {
      const x = st.pop();
      if (x.transposition) continue;
      if (typeof treeAnalysed === "function" ? treeAnalysed(x) : (x.children || []).length) k++;
      for (const c of x.children || []) st.push(c);
    }
    return k;
  }

  function renderPractical() {
    const box = document.getElementById("x-practical");
    if (!box) return;
    const res = state.result;
    if (!res || !res.tree) { box.innerHTML = '<p class="muted">Otwórz wyniki wyszukiwania.</p>'; return; }
    const color = res.params.color;
    let node = null;
    let note = "";
    const key = posKey(curFen());
    if (posKey(res.tree.fen) === key) node = res.tree;
    else node = resIndex(res).tree.get(key) || null;
    if (!node || !node.mine || !(node.children || []).length) {
      note = node ? (node.mine ? "Ta pozycja nie była rozwijana – " : "Na ruchu przeciwnik – ") : "Pozycji z szachownicy nie ma w drzewie – ";
      note += "pokazuję pozycję szukania.";
      node = res.tree;
    }
    const path = node === res.tree ? [] : treePath(res, node);
    const kids = (node.children || []).filter((c) => c.eval !== null && c.eval !== undefined);
    if (!kids.length) { box.innerHTML = '<p class="muted">Brak ocenionych ruchów.</p>'; return; }
    const bestEng = kids.reduce((a, c) => (c.eval > a.eval ? c : a), kids[0]);
    const bestEv = kids.reduce((a, c) => ((c.ev ?? -1) > (a.ev ?? -1) ? c : a), kids[0]);
    const total = analysedUnder(node) || 1;
    const traps = res.traps || [];
    const fen = node.fen;
    const rows = kids.slice().sort((a, b) => (b.ev ?? 0) - (a.ev ?? 0)).map((c) => {
      const pre = path.concat(c.uci);
      const under = traps.map((t, i) => [t, i]).filter(([t]) => pre.every((u, j) => t.line_uci[j] === u));
      const sum100 = under.reduce((a, [t]) => a + (t.per100 || 0), 0);
      const best = under.reduce((a, x) => (!a || (x[0].per100 || 0) > (a[0].per100 || 0) ? x : a), null);
      const net = under.map(([t]) => t.line_net).find((n) => n && n.at && n.at.replace(/^\d+\.+(…)?/, "") === c.san);
      const d100 = c.ev != null && bestEng.ev != null ? (c.ev - bestEng.ev) * 100 : null;
      const share = analysedUnder(c) / total;
      const tags = [c === bestEng ? '<span class="tag ok" title="Najlepszy ruch według silnika">silnik</span>' : "",
        c === bestEv && c !== bestEng ? '<span class="tag tn" title="Najwyższy oczekiwany wynik przeciw ludziom">praktycznie</span>' : ""].join(" ");
      return `<tr>
        <td class="l"><b>${e(mvNo(fen, c.san))}</b> ${tags}</td>
        <td>${fmtEval(myToWhite(c.eval, color))}</td>
        <td title="Oczekiwany wynik przeciw ludziom z wybranego rankingu (model + partie)">${c.ev != null ? pct(c.ev) : "?"}</td>
        <td class="${d100 > 0.05 ? "goodtxt" : d100 < -0.05 ? "costtxt" : ""}" title="Różnica oczekiwanego wyniku względem ruchu silnika, w punktach na 100 partii od tej pozycji">${d100 == null ? "" : (d100 >= 0 ? "+" : "") + d100.toFixed(1)}</td>
        <td title="${net ? `Netto pierwszego odejścia od najlepszego ruchu (${e(net.at)} zamiast ${e(net.best)}), z wszystkimi pułapkami po nim` : ""}">${net ? (net.per100 >= 0 ? "+" : "") + net.per100.toFixed(2) : ""}</td>
        <td>${under.length || ""}${under.length ? ` <span class="muted">(+${sum100.toFixed(sum100 < 1 ? 2 : 1)})</span>` : ""}</td>
        <td class="l">${best ? `<button type="button" class="link" data-xtrap="${best[1]}" title="Pokaż tę pułapkę na szachownicy">${e(best[0].line.slice(path.length).slice(0, 6).join(" "))}${best[0].line.length - path.length > 6 ? "…" : ""}</button> <span class="muted">+${(best[0].per100 || 0).toFixed(2)}</span>` : ""}</td>
        <td><span class="bar" style="width:${Math.max(1, Math.round(40 * share))}px"></span> ${pct(share)}</td></tr>`;
    }).join("");
    box.innerHTML = `${note ? `<p class="muted">${e(note)}</p>` : ""}
      <p class="muted">Pozycja: <b>${path.length ? e(movesText(res.params.fen, pathSans(res, path))) : "pozycja szukania"}</b>, dojście ${typeof reachStr === "function" ? reachStr(node.reach) : pct(node.reach || 0)}.
      Oceny z Twojej perspektywy pokazane jak zwykle (z perspektywy białych).</p>
      <table class="x-table"><tr><th class="l">ruch</th><th>ocena</th><th>wynik vs ludzie</th><th title="pkt / 100 partii względem ruchu silnika">Δ /100</th>
        <th title="Netto odejścia od najlepszego ruchu (z pułapek)">netto</th><th title="Liczba pułapek poniżej (suma pkt/100 od pozycji szukania)">pułapki</th>
        <th class="l">najlepsza pułapka poniżej</th><th title="Udział w przeanalizowanych pozycjach od tej pozycji">budżet</th></tr>${rows}</table>`;
  }

  function pathSans(res, path) {
    const out = [];
    let n = res.tree;
    for (const u of path) {
      n = (n.children || []).find((c) => c.uci === u);
      if (!n) break;
      out.push(n.san);
    }
    return out;
  }

  // ---------------------------------------------------------------- dossier
  async function fillOpponents() {
    const sel = document.getElementById("x-d-opp");
    if (!sel) return;
    try {
      const r = await api("/api/opponents");
      const cur = (document.getElementById("p-opponent") || {}).value || sel.value;
      sel.innerHTML = r.books.length ? r.books.map((b) => `<option value="${e(b.key)}">${e(b.name)} · ${e(b.source_label)} · ${b.games} partii${b.format === 2 ? "" : " (stary format)"}</option>`).join("")
        : '<option value="">— wczytaj przeciwnika w „Przeciwnik” —</option>';
      if (cur && r.books.some((b) => b.key === cur)) sel.value = cur;
    } catch (_) {}
  }

  async function runDossier() {
    const key = document.getElementById("x-d-opp").value;
    const out = document.getElementById("x-dossier");
    if (!key) { out.innerHTML = '<span class="badtxt">Najpierw wczytaj przeciwnika (sekcja „Przeciwnik” w ustawieniach szukania).</span>'; return; }
    const here = document.getElementById("x-d-here").checked;
    X.dossierRoot = here ? { startFen: state.startFen, moves: state.moves.slice(0, state.cursor).map((m) => m.uci), fen: curFen() }
      : { startFen: START, moves: [], fen: START };
    try {
      await api("/api/x/dossier", { method: "POST", body: {
        key, color: document.getElementById("x-d-color").value, fen: here ? curFen() : null,
        theory: document.getElementById("x-d-theory").checked, engine: document.getElementById("x-d-engine").checked } });
    } catch (err) { out.innerHTML = `<span class="badtxt">${e(err.message)}</span>`; return; }
    pollDossier();
  }

  async function pollDossier() {
    clearTimeout(X.dossierTimer);
    let s;
    try { s = await api("/api/x/dossier"); } catch (_) { return; }
    const out = document.getElementById("x-dossier");
    if (s.running) {
      out.innerHTML = `${e(s.message)}${s.progress != null ? `<div class="progress"><div style="width:${Math.round(s.progress * 100)}%"></div></div>` : ""}`;
      X.dossierTimer = setTimeout(pollDossier, 1200);
      return;
    }
    if (s.error) { out.innerHTML = `<span class="badtxt">${e(s.error)}</span>`; return; }
    if (s.result) { X.dossier = s.result; renderDossier(s.result); }
  }

  function lineOf(it, rootFen) {
    if (it.line && it.line.length) return e(movesText(rootFen, it.line));
    return `<span class="muted" title="${e(it.fen)}">pozycja (bez drogi – stara książka)</span>`;
  }

  function itemRow(it, i, rootFen, extra = "") {
    return `<tr><td class="l">${lineOf(it, rootFen)}</td><td>${it.n}× <span class="muted">(${pct(it.share || 0)})</span></td>
      <td class="l">${extra}</td>
      <td class="l nowrap"><button type="button" class="link" data-xshow="${i}" title="Pokaż na szachownicy">pokaż</button> ·
      <button type="button" class="link" data-xqueue="${i}" title="Dodaj szukanie od tej pozycji do kolejki (bieżące ustawienia, ten przeciwnik)">do kolejki</button></td></tr>`;
  }

  function renderDossier(d) {
    const out = document.getElementById("x-dossier");
    if (!out) return;
    const rootFen = d.root;
    X.items = [];
    const add = (it) => { X.items.push(it); return X.items.length - 1; };
    const plan = d.plan.map((p) => itemRow(p, add(p), rootFen, p.why.map(e).join(" · "))).join("");
    const freq = d.frequent.map((p) => itemRow(p, add(p), rootFen)).join("");
    const left = d.left_theory.map((p) => itemRow(p, add(p), rootFen, `${e(p.san)} – brak w ${p.theory_games.toLocaleString("pl")} partiach teorii; jego wynik ${pct(p.score)}`)).join("");
    const errs = d.errors.map((p) => itemRow(p, add(p), rootFen, `<span class="badmv">${e(p.san)}</span> traci ${(p.loss * 100).toFixed(0)}% (lepsze ${e(p.best_san)}); jego wynik ${pct(p.score)}`)).join("");
    const o = d.opponent || {};
    const flt = [o.speeds ? o.speeds.join(", ") : "wszystkie tempa", o.since ? `od ${o.since}` : "", o.half_life ? `waga świeżości ${o.half_life} dni` : ""].filter(Boolean).join(" · ");
    const head = `<tr><th class="l">linia</th><th>partii</th><th class="l"></th><th></th></tr>`;
    out.innerHTML = `<p class="muted">${e(o.name || "")} (${e(o.source_label || "")}, ${flt}): ${d.games} partii ${d.color === "white" ? "czarnymi" : "białymi"}.
      ${d.has_paths ? "" : '<br><span class="warntxt">Stara książka – bez dróg do pozycji. Wczytaj przeciwnika ponownie, żeby mieć linie i szukanie od bieżącej pozycji.</span>'}
      ${d.checked.theory ? "" : " Bez sprawdzania teorii."} ${d.checked.engine ? "" : " Bez sprawdzania błędów silnikiem."}</p>
      <h4>Plan: najlepsze punkty startu</h4><table class="x-table">${head}${plan || '<tr><td class="muted">brak</td></tr>'}</table>
      <details><summary>Najczęstsze pozycje z Tobą na ruchu (${d.frequent.length})</summary><table class="x-table">${head}${freq}</table></details>
      <details><summary>Wychodzi z teorii (${d.left_theory.length})</summary><table class="x-table">${head}${left || '<tr><td class="muted">nic nie znaleziono</td></tr>'}</table></details>
      <details><summary>Jego błędy (${d.errors.length})</summary><table class="x-table">${head}${errs || '<tr><td class="muted">nic nie znaleziono</td></tr>'}</table></details>`;
  }

  async function showItem(it) {
    const root = X.dossierRoot || { startFen: START, moves: [] };
    let startFen, moves;
    if (it.path) { startFen = root.startFen; moves = root.moves.concat(it.path); }
    else { startFen = it.fen; moves = []; }
    const r = await api("/api/line", { method: "POST", body: { fen: startFen, moves } });
    state.startFen = startFen;
    state.moves = r.moves;
    state.cursor = r.moves.length;
    state.arrows = [];
    refresh();
  }

  async function queueItem(it, btn) {
    const d = X.dossier;
    const root = X.dossierRoot || { startFen: START, moves: [] };
    const p = searchParams();
    p.fen = it.fen;
    p.color = d.color;
    p.opponent = (d.opponent || {}).key || p.opponent;
    p.resume_of = "";
    if (it.path) { p.pre_fen = root.startFen; p.pre_moves = root.moves.concat(it.path); }
    else { p.pre_fen = it.fen; p.pre_moves = []; }
    try {
      const info = await api("/api/search", { method: "POST", body: { params: p } });
      localStorage.setItem("hist-" + info.id, JSON.stringify({ startFen: p.pre_fen, moves: p.pre_moves }));
      btn.textContent = "✓ w kolejce";
      btn.disabled = true;
      if (typeof loadSaved === "function") loadSaved();
      else if (typeof refreshQueue === "function") refreshQueue();
    } catch (err) { btn.textContent = "błąd: " + err.message; }
  }

  async function onPanelClick(ev) {
    const t = ev.target.closest("[data-xshow],[data-xqueue],[data-xtrap],[data-xact]");
    if (!t) return;
    ev.preventDefault();
    if (t.dataset.xshow !== undefined) return showItem(X.items[+t.dataset.xshow]);
    if (t.dataset.xqueue !== undefined) return queueItem(X.items[+t.dataset.xqueue], t);
    if (t.dataset.xtrap !== undefined) {
      const tr = state.result.traps[+t.dataset.xtrap];
      return loadLine(state.result, tr.line_uci, arrowsFor(tr.good, tr.bad));
    }
    const act = t.dataset.xact;
    if (act === "puz-pick") return pickPuzzles();
    if (act === "puz-cancel") { await api("/api/x/puzzles/cancel", { method: "POST" }); return; }
    if (act === "puz-tags") return puzzleTags();
    if (act === "dsc-select") return selectDsc();
  }

  // ---------------------------------------------------------------- baza zadań
  async function loadPuzzleStatus() {
    clearTimeout(X.puzTimer);
    const box = document.getElementById("x-puzzles");
    if (!box) return;
    let s;
    try { s = await api("/api/x/puzzles/status"); } catch (_) { return; }
    const dl = `<a href="${e(s.url)}" target="_blank" rel="noopener">database.lichess.org</a>`;
    let html = `<p class="muted">Pobierz plik <b>lichess_db_puzzle.csv.zst</b> (ok. 250 MB) ze strony ${dl} i wskaż go tutaj.
      Import trwa kilka minut; zapisujemy zadania z pozycji do ${s.max_fullmove}. ruchu. Potem karty pułapek pokazują,
      ile razy ten sam błąd zaczyna zadanie Lichess (czyli zdarzył się w prawdziwych partiach), jego trudność i motywy.</p>`;
    if (!s.zst) html += '<p class="warntxt">Brak pakietu do plików .zst – rozpakuj plik (np. 7-Zip) i wskaż .csv.</p>';
    if (s.running) {
      html += `<div>${e(s.message)}<div class="progress"><div style="width:${Math.round((s.progress || 0) * 100)}%"></div></div>
        <button type="button" class="small danger" data-xact="puz-cancel">Przerwij</button></div>`;
      X.puzTimer = setTimeout(loadPuzzleStatus, 1500);
    } else {
      if (s.error) html += `<p class="badtxt">${e(s.error)}</p>`;
      else if (s.message) html += `<p class="goodtxt">${e(s.message)}</p>`;
      html += s.available
        ? `<p>Baza: <b>${s.count.toLocaleString("pl")}</b> zadań (z ${s.total.toLocaleString("pl")}) · ${e(s.file)} · ${e(s.date)}</p>`
        : "<p>Baza zadań nie jest zaimportowana.</p>";
      html += `<div class="row left"><button type="button" class="small" data-xact="puz-pick">${s.available ? "Importuj ponownie…" : "Wybierz plik i importuj…"}</button>
        ${s.available ? '<button type="button" class="small ghost" data-xact="puz-tags" title="Tagi debiutów z bazy zadań dla rodziny pozycji z szachownicy – warianty bogate w zadania to dobre punkty startu">Warianty z zadaniami dla tej pozycji</button>' : ""}</div>
        <div id="x-puz-tags"></div>`;
      if (X.wasRunning && X.resId) { X.resId = null; if (state.result) ensureData(state.result); }
    }
    X.wasRunning = s.running;
    box.innerHTML = html;
  }

  async function pickPuzzles() {
    let path;
    try { ({ path } = await api("/api/x/puzzles/pick", { method: "POST" })); } catch (err) { alert(err.message); return; }
    if (!path) return;
    try { await api("/api/x/puzzles/import", { method: "POST", body: { path } }); }
    catch (err) { document.getElementById("x-puzzles").insertAdjacentHTML("beforeend", `<p class="badtxt">${e(err.message)}</p>`); return; }
    loadPuzzleStatus();
  }

  async function puzzleTags() {
    const box = document.getElementById("x-puz-tags");
    const fens = [state.startFen].concat(state.moves.slice(0, state.cursor).map((m) => m.fen));
    if (state.result) fens.unshift(state.result.params.fen);
    let r;
    try { r = await api("/api/x/puzzles/openings", { method: "POST", body: { fens } }); } catch (err) { box.textContent = err.message; return; }
    if (!r.name) { box.innerHTML = '<p class="muted">Nie znam nazwy debiutu tej pozycji (nazwy biorą się z pamięci explorera Lichess – pokaż pozycję z włączonym Lichess).</p>'; return; }
    box.innerHTML = `<p>Rodzina: <b>${e(r.name)}</b></p><table class="x-table"><tr><th class="l">wariant (tag Lichess)</th><th>zadań</th><th>śr. trudność</th></tr>
      ${r.tags.map((t) => `<tr class="${t.current ? "x-cur" : ""}"><td class="l"><a href="https://lichess.org/training/${encodeURIComponent(t.tag)}" target="_blank" rel="noopener" title="Zadania z tego wariantu na Lichess">${e(t.name)}</a></td><td>${t.n.toLocaleString("pl")}</td><td>${t.rating ?? ""}</td></tr>`).join("")}</table>`;
  }

  // ---------------------------------------------------------------- model DSC
  async function loadModels() {
    const box = document.getElementById("x-models");
    if (!box) return;
    let r;
    try { r = await api("/api/x/models"); } catch (_) { return; }
    box.innerHTML = `<p class="muted">DSC-23M (ChessDS, 2026) – model ruchów uczony na partiach klasycznych OTB. Pomiar na Twojej bazie
      (2000 pozycji z TeraBazy, rankingi 1400–2700, docs/DSC-vs-Maia3.md): lepiej niż Maia-3 79M przewiduje zagrany ruch w każdym
      przedziale rankingu (top-1 56% wobec 53%), a pozycje, w których ludzie się mylą, rozpoznaje tak samo dobrze. Dlatego ustawienie
      „automatycznie” używa go przy partiach klasycznych (Masters, baza lokalna, kalibracja), a Mai-3 przy statystykach graczy Lichess –
      na partiach online DSC nie był sprawdzany. Używamy tylko jego rozkładu ruchów. Ma osobną kalibrację (klucz „dsc-23m”).
      Kod GPL-3.0, wagi CC BY 4.0 (Albert W. Hamood / ChessDS).</p>
      ${r.dsc_installed
        ? `<p class="goodtxt">Pakiet zainstalowany. Wagi (~90 MB) pobierają się do models/dsc przy pierwszym użyciu.</p>
           <button type="button" class="small" data-xact="dsc-select" title="Także przy statystykach graczy Lichess (zamiast „automatycznie”)">Używaj DSC-23M zawsze</button>`
        : `<p>Pakiet nie jest zainstalowany. Instalacja (w folderze programu, potem uruchom program ponownie):</p><pre class="x-pre">${e(r.dsc_install)}</pre>`}
      <div id="x-dsc-msg" class="small"></div>`;
  }

  async function selectDsc() {
    const msg = document.getElementById("x-dsc-msg");
    try {
      const r = await api("/api/settings", { method: "POST", body: { human_model: "dsc-23m" } });
      msg.textContent = "Model: " + r.human_model;
      const sel = document.getElementById("set-human");
      if (sel) sel.value = "dsc-23m";
    } catch (err) { msg.textContent = err.message; }
  }

  function addDscOption() {
    const sel = document.getElementById("set-human");
    if (sel && !sel.querySelector('option[value="dsc-23m"]')) {
      const o = document.createElement("option");
      o.value = "dsc-23m";
      o.textContent = "DSC-23M (zawsze, także gracze Lichess)";
      sel.appendChild(o);
    }
  }

  // ---------------------------------------------------------------- filtry książki przeciwnika
  function addOpponentFilters() {
    const src = document.getElementById("opp-source");
    if (src && !src.querySelector('option[value="lichess_explorer"]')) {
      const o = document.createElement("option");
      o.value = "lichess_explorer";
      o.textContent = "Lichess – explorer (drzewo debiutów, szybko)";
      src.insertBefore(o, src.children[1] || null);
    }
    const max = document.getElementById("opp-max");
    if (!max || document.getElementById("x-opp-flt")) return;
    const speeds = ["bullet", "blitz", "rapid", "classical", "correspondence"];
    const names = { bullet: "bullet", blitz: "blitz", rapid: "rapid", classical: "klasyczne", correspondence: "koresp." };
    const saved = JSON.parse(localStorage.getItem("x-opp-flt") || "null") || { speeds, since: "", half: 365 };
    max.closest("label").insertAdjacentHTML("afterend", `<div id="x-opp-flt" class="small">
      <div title="Tylko partie w tych tempach (z nagłówka TimeControl / API; partie bez tempa zostają)">Tempo:
        ${speeds.map((s) => `<label class="inline"><input type="checkbox" class="x-opp-speed" value="${s}" ${saved.speeds.includes(s) ? "checked" : ""}> ${names[s]}</label>`).join(" ")}</div>
      <label class="inline" title="Tylko partie od tego miesiąca (puste = wszystkie)">Od <input id="x-opp-since" type="month" value="${e(saved.since)}"></label>
      <label class="inline" title="Waga świeżości: partia sprzed tylu dni liczy się w rozkładzie jego ruchów w połowie (0 = wszystkie równo)">Waga świeżości (dni) <input id="x-opp-half" type="number" min="0" max="5000" step="30" value="${saved.half}" style="width:70px"></label>
    </div>`);
    const btn = document.getElementById("btn-opp-load");
    if (btn) {
      btn.onclick = async () => {
        const flt = {
          speeds: [...document.querySelectorAll(".x-opp-speed")].filter((c) => c.checked).map((c) => c.value),
          since: document.getElementById("x-opp-since").value || "",
          half: +document.getElementById("x-opp-half").value || 0,
        };
        localStorage.setItem("x-opp-flt", JSON.stringify(flt));
        try {
          await api("/api/x/opponent/load", { method: "POST", body: {
            source: document.getElementById("opp-source").value, name: document.getElementById("opp-name").value,
            max_games: +max.value, speeds: flt.speeds, since: flt.since || null, half_life: flt.half } });
          if (typeof pollOpponent === "function") pollOpponent();
          setTimeout(fillOpponents, 3000);
        } catch (err) {
          document.getElementById("opp-status").innerHTML = `<span class="badtxt">${e(err.message)}</span>`;
        }
      };
    }
  }

  addDscOption();
  addOpponentFilters();
  if (state.result) { ensureData(state.result); decorateTraps(); }
})();
