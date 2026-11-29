// Shared screener UI: theme, status badge, returns table (tabs, search, sort) and live updates.
export const PERIODS = ["7D", "15D", "1M", "3M", "6M", "1Y", "2Y", "3Y", "5Y"];
const TABS = ["All", "Broad Market", "Sector", "Thematic", "Strategy / Factor", "Debt"];
const COLUMNS = [["category", "Category"], ["name", "Index"], ["gap", "Gap %"], ["day", "Day %"],
  ...PERIODS.map((p) => [p, p])];
const VALUE_COLS = ["gap", "day", ...PERIODS];
const EQUITY_NOTE = "Price index returns from Kite (excluding dividends). 1Y and shorter are plain returns; 2Y, 3Y and 5Y are annualised (CAGR).";
const DEBT_NOTE = "Rows marked '· NAV' use the tracking fund's NAV (previous business day) and have no Gap %. Bharat Bond, 10 Yr and 8-13 Yr G-Sec rows are live from Kite.";

export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key.startsWith("on") && typeof value === "function") node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : String(value));
  }
  for (const child of children) if (child !== null && child !== undefined) node.append(child);
  return node;
}

export function fmtPct(val) {
  if (val === null || val === undefined || Number.isNaN(val)) return { text: "—", cls: "muted" };
  if (Math.abs(val) < 0.00005) return { text: "0.00%", cls: "muted" };
  const pct = (val * 100).toFixed(2);
  return val > 0 ? { text: `+${pct}%`, cls: "pos" } : { text: `${pct}%`, cls: "neg" };
}

function setPct(cell, val) {
  const f = fmtPct(val);
  cell.textContent = f.text;
  cell.className = `td num ${f.cls}`;
}

export function initTheme() {
  const btn = document.getElementById("themeToggleBtn");
  let theme = "dark";
  try { theme = localStorage.getItem("screener_theme") || "dark"; } catch { /* storage blocked */ }
  const apply = (t) => {
    theme = t;
    try { localStorage.setItem("screener_theme", t); } catch { /* storage blocked */ }
    document.body.classList.toggle("light-mode", t === "light");
    if (btn) btn.textContent = t === "light" ? "🌙 Dark" : "☀️ Light";
  };
  if (btn) btn.addEventListener("click", () => apply(theme === "light" ? "dark" : "light"));
  apply(theme);
}

export function setStatus(state, message, updatedAt) {
  const dot = document.getElementById("statusDot");
  const text = document.getElementById("statusText");
  const banner = document.getElementById("offlineBanner");
  if (text) text.textContent = message || state;
  if (dot) {
    const cls = state === "live" ? "dot-live" : (state === "busy" || state === "reconnecting") ? "dot-wait" : "dot-off";
    dot.className = `status-dot ${cls}`;
  }
  if (banner) {
    banner.hidden = state === "live";
    banner.textContent = state === "live" ? "" : (message || "Live prices are not available right now.");
  }
  if (updatedAt) {
    const u = document.getElementById("lastUpdated");
    if (u) u.textContent = updatedAt;
  }
}

export function createScreener({ mount, onRowClick = null }) {
  const state = { rows: [], byId: new Map(), tab: "All", query: "", sortCol: "1Y", sortAsc: false };
  const listeners = [];

  const tabButtons = TABS.map((t) => el("button", {
    class: "tab-btn", type: "button", role: "tab", "data-tab": t, text: t,
    onclick: () => { state.tab = t; render(); },
  }));
  const search = el("input", {
    class: "input search", type: "search", placeholder: "Search index…", "aria-label": "Search index",
    oninput: (e) => { state.query = e.target.value.trim().toLowerCase(); render(); },
  });
  const sortIcons = new Map();
  const headRow = el("tr");
  for (const [col, label] of COLUMNS) {
    const numeric = col !== "category" && col !== "name";
    const icon = el("span", { class: "sort-icon" });
    sortIcons.set(col, icon);
    headRow.append(el("th", {
      class: numeric ? "th num" : "th", scope: "col",
      onclick: () => {
        if (state.sortCol === col) state.sortAsc = !state.sortAsc;
        else { state.sortCol = col; state.sortAsc = !numeric; }
        render();
      },
    }, `${label} `, icon));
  }
  const tbody = el("tbody");
  const rowCount = el("span", { class: "mono" });
  const footNote = el("span");
  mount.replaceChildren(
    el("section", { class: "filter-bar" }, el("div", { class: "tabs", role: "tablist" }, ...tabButtons), search),
    el("div", { class: "table-wrap" }, el("table", { class: "screener" }, el("thead", {}, headRow), tbody)),
    el("footer", { class: "footer-bar" }, footNote, rowCount),
  );

  function sortValue(r, col) {
    if (col === "category") return r.category;
    if (col === "name") return r.name;
    return r.returns ? r.returns[col] : null;
  }

  function visibleRows() {
    const q = state.query;
    return state.rows.filter((r) => {
      if (state.tab === "All") { if (r.tab !== "equity") return false; }
      else if (state.tab === "Debt") { if (r.tab !== "debt") return false; }
      else if (r.category !== state.tab) return false;
      return !q || r.name.toLowerCase().includes(q) || r.id.toLowerCase().includes(q)
        || r.category.toLowerCase().includes(q);
    }).sort((a, b) => {
      const va = sortValue(a, state.sortCol);
      const vb = sortValue(b, state.sortCol);
      const na = va === null || va === undefined;
      const nb = vb === null || vb === undefined;
      if (na && nb) return 0;
      if (na) return 1;
      if (nb) return -1;
      if (typeof va === "string") return state.sortAsc ? va.localeCompare(vb) : vb.localeCompare(va);
      return state.sortAsc ? va - vb : vb - va;
    });
  }

  function buildRow(r, i) {
    const tr = el("tr", { class: i % 2 ? "row-odd" : "row-even", "data-id": r.id });
    const name = el("td", { class: "td cell-name", title: r.note || "" }, r.name);
    if (r.source === "amfi") name.append(el("span", { class: "nav-tag", text: " · NAV" }));
    tr.append(el("td", { class: "td cell-category", text: r.category }), name);
    for (const col of VALUE_COLS) {
      const td = el("td", { "data-col": col });
      setPct(td, r.returns ? r.returns[col] : null);
      tr.append(td);
    }
    if (onRowClick) {
      tr.classList.add("row-clickable");
      tr.tabIndex = 0;
      tr.addEventListener("click", () => onRowClick(r.id, tr));
      tr.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onRowClick(r.id, tr); }
      });
    }
    return tr;
  }

  function render() {
    const rows = visibleRows();
    tbody.replaceChildren(...rows.map(buildRow));
    rowCount.textContent = `${rows.length} rows`;
    footNote.textContent = state.tab === "Debt" ? DEBT_NOTE : EQUITY_NOTE;
    for (const b of tabButtons) {
      const on = b.dataset.tab === state.tab;
      b.classList.toggle("active", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
    }
    sortIcons.forEach((icon, col) => {
      icon.textContent = col === state.sortCol ? (state.sortAsc ? "▲" : "▼") : "";
    });
  }

  function applyRow(row) {
    const old = state.byId.get(row.id);
    if (!old) return;
    state.rows[state.rows.indexOf(old)] = row;
    state.byId.set(row.id, row);
    const tr = tbody.querySelector(`tr[data-id="${CSS.escape(row.id)}"]`);
    if (tr) {
      for (const td of tr.querySelectorAll("td[data-col]")) {
        const col = td.dataset.col;
        const nv = row.returns ? row.returns[col] : null;
        const ov = old.returns ? old.returns[col] : null;
        setPct(td, nv);
        if (col === "day" && nv !== null && ov !== null && Math.abs(nv - ov) > 0.00005) {
          void td.offsetWidth; // restart the animation
          td.classList.add(nv > ov ? "flash-up" : "flash-down");
        }
      }
    }
    for (const fn of listeners) fn(row);
  }

  let loaded = false;
  let retryTimer = null;
  async function load() {
    const [rowsRes, statusRes] = await Promise.all([
      fetch("/api/rows"),
      fetch("/api/status").catch(() => null),
    ]);
    if (!rowsRes.ok) throw new Error("load failed");
    const rows = await rowsRes.json();
    if (!Array.isArray(rows)) throw new Error("load failed");
    let s = null;
    if (statusRes && statusRes.ok) {
      try { s = await statusRes.json(); } catch { s = null; }
    }
    state.rows = rows;
    state.byId = new Map(rows.map((r) => [r.id, r]));
    if (s) setStatus(s.state, s.message, s.updated_at);
    render();
    loaded = true;
    if (retryTimer) { clearTimeout(retryTimer); retryTimer = null; }
    for (const r of state.rows) for (const fn of listeners) fn(r);
  }

  // Run load(); on failure keep retrying every 5 s (one pending timer at most) until it succeeds.
  function tryLoad() {
    return load().catch(() => {
      if (!loaded) setStatus("error", "Could not load data - retrying");
      if (!retryTimer) retryTimer = setTimeout(() => { retryTimer = null; tryLoad(); }, 5000);
    });
  }

  let attempt = 0;
  function connect() {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${location.host}/ws`);
    let stableTimer = null;
    ws.onopen = () => {
      if (!loaded || attempt > 0) tryLoad();
      // Only treat the connection as healthy once it has stayed open for a while.
      stableTimer = setTimeout(() => { attempt = 0; }, 10000);
    };
    ws.onmessage = (ev) => {
      attempt = 0;
      let msg;
      try { msg = JSON.parse(ev.data); } catch { return; }
      if (msg.type === "quotes") {
        for (const r of msg.rows || []) applyRow(r);
        if (msg.updated_at) {
          const u = document.getElementById("lastUpdated");
          if (u) u.textContent = msg.updated_at;
        }
      } else if (msg.type === "status") {
        setStatus(msg.state, msg.message, msg.updated_at);
      }
    };
    ws.onclose = () => {
      if (stableTimer) { clearTimeout(stableTimer); stableTimer = null; }
      attempt += 1;
      const base = Math.min(30000, 1000 * 2 ** Math.min(attempt - 1, 5));
      setStatus("reconnecting", "Reconnecting…");
      setTimeout(connect, base * (0.7 + Math.random() * 0.6));
    };
  }

  render();
  tryLoad().finally(connect);
  return {
    getRow: (id) => state.byId.get(id),
    onUpdate: (fn) => { listeners.push(fn); },
  };
}
