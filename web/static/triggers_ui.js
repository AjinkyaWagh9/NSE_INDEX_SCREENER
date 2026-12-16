// Segregated Key Index Triggers view (50W/200W EMA, ATH, 12M H/L, 2Y Low, -10%/-20% ATH).
// CSP-safe DOM construction.
import { el, fmtPct } from "/static/app.js";

const FILTERS = [
  ["all", "All"],
  ["ema_50", "50W EMA"],
  ["ema_200", "200W EMA"],
  ["ath", "All-Time High"],
  ["high_12m", "12M High"],
  ["low_12m", "12M Low"],
  ["low_2y", "2Y Low"],
  ["dd_10", "10% below ATH"],
  ["dd_20", "20% below ATH"],
];

function fmtLevel(val, source) {
  if (val === null || val === undefined || Number.isNaN(val)) return "—";
  const dec = source === "amfi" || Math.abs(val) < 200 ? 2 : 0;
  const s = Number(val).toLocaleString("en-IN", { minimumFractionDigits: dec, maximumFractionDigits: dec });
  return source === "amfi" ? `₹${s}` : s;
}

export function initTriggersView({ mount, badge = null, onSelectIndex = null } = {}) {
  if (!mount) return { reload: async () => {}, clear: () => {} };

  const state = {
    triggers: [],
    counts: {},
    asOf: null,
    weekKey: null,
    filter: "all",
    query: "",
    loading: false,
    error: null,
  };

  const titleEl = el("h2", { class: "triggers-title", text: "Key Index Triggers" });
  const subtitleEl = el("p", {
    class: "muted small",
    text: "Indices hitting 50W/200W EMA, All-Time High, 12M High/Low, 2Y Low, or 10%/20% below ATH. Click any row for ETFs, index funds & valuations.",
  });
  const searchInput = el("input", {
    class: "input triggers-search",
    type: "search",
    placeholder: "Search triggered index…",
    "aria-label": "Search triggered index",
    oninput: (e) => {
      state.query = e.target.value.trim().toLowerCase();
      renderBody();
    },
  });
  const refreshBtn = el("button", {
    class: "btn",
    type: "button",
    text: "Refresh",
    onclick: () => reload(),
  });
  const headerBar = el(
    "div",
    { class: "triggers-head" },
    el("div", {}, titleEl, subtitleEl),
    el("div", { class: "triggers-controls" }, searchInput, refreshBtn),
  );

  const filterBar = el("div", {
    class: "triggers-filters",
    role: "group",
    "aria-label": "Filter by trigger type",
  });
  const bodyWrap = el("div", { class: "triggers-body" });
  const root = el("section", { class: "card triggers-card" }, headerBar, filterBar, bodyWrap);
  mount.replaceChildren(root);

  function updateBadge() {
    if (!badge) return;
    const total = Number((state.counts && state.counts.all) || state.triggers.length || 0);
    badge.textContent = total > 99 ? "99+" : String(total);
    badge.hidden = total <= 0;
  }

  function renderFilters() {
    const buttons = FILTERS.map(([key, label]) => {
      const count = key === "all"
        ? Number((state.counts && state.counts.all) ?? state.triggers.length)
        : Number((state.counts && state.counts[key]) || 0);
      const active = state.filter === key;
      const cls = [
        "trigger-pill",
        active ? "active" : "",
        count === 0 && key !== "all" ? "empty" : "",
      ].filter(Boolean).join(" ");
      return el(
        "button",
        {
          class: cls,
          type: "button",
          "aria-pressed": active ? "true" : "false",
          onclick: () => {
            state.filter = key;
            renderFilters();
            renderBody();
          },
        },
        el("span", { text: label }),
        el("span", { class: "trigger-pill-count mono", text: String(count) }),
      );
    });
    filterBar.replaceChildren(...buttons);
  }

  function matchingRows() {
    return state.triggers.filter((row) => {
      if (state.filter !== "all" && !row.events.some((e) => e.type === state.filter)) return false;
      if (state.query) {
        const hay = `${row.index_name} ${row.category}`.toLowerCase();
        if (!hay.includes(state.query)) return false;
      }
      return true;
    });
  }

  function primaryEvent(row) {
    if (state.filter !== "all") {
      return row.events.find((e) => e.type === state.filter) || row.events[0];
    }
    return row.events[0];
  }

  function renderBody() {
    if (state.loading && state.triggers.length === 0) {
      bodyWrap.replaceChildren(el("p", { class: "muted triggers-empty", text: "Loading triggers…" }));
      return;
    }
    if (state.error) {
      bodyWrap.replaceChildren(el("p", { class: "error-text triggers-empty", text: state.error }));
      return;
    }
    const rows = matchingRows();
    if (rows.length === 0) {
      const msg = state.triggers.length === 0
        ? "No indices are currently hitting any of the tracked triggers."
        : "No indices match this trigger filter or search.";
      bodyWrap.replaceChildren(el("p", { class: "muted triggers-empty", text: msg }));
      return;
    }

    const thead = el(
      "thead",
      {},
      el(
        "tr",
        {},
        el("th", { class: "th", text: "Category" }),
        el("th", { class: "th", text: "Index" }),
        el("th", { class: "th", text: "Triggers" }),
        el("th", { class: "th num", text: "Level" }),
        el("th", { class: "th num", text: "Ref Level" }),
        el("th", { class: "th num", text: "Dist %" }),
        el("th", { class: "th", text: "Details" }),
      ),
    );

    const tbody = el("tbody", {});
    rows.forEach((row, idx) => {
      const primary = primaryEvent(row);
      const dist = primary ? fmtPct(primary.dist_pct) : { text: "—", cls: "muted" };
      const badges = row.events.map((ev) => {
        const toneCls = ev.tone === "pos" ? "trigger-pos" : ev.tone === "neg" ? "trigger-neg" : "trigger-warn";
        const activeCls = state.filter === ev.type ? "trigger-badge-focus" : "";
        return el("span", { class: `trigger-badge ${toneCls} ${activeCls}`.trim(), text: ev.label });
      });

      const detailsText = state.filter !== "all" || row.events.length === 1
        ? (primary ? primary.detail : "—")
        : row.events.map((e) => `${e.label}: ${e.detail}`).join(" · ");

      const nameChildren = [el("span", { text: row.index_name })];
      if (row.source === "amfi") nameChildren.push(el("span", { class: "nav-tag", text: " · NAV" }));

      const tr = el(
        "tr",
        {
          class: `${idx % 2 === 0 ? "row-even" : "row-odd"} row-clickable`,
          tabIndex: 0,
        },
        el("td", { class: "td cell-category", text: row.category }),
        el("td", { class: "td cell-name" }, ...nameChildren),
        el("td", { class: "td" }, el("div", { class: "trigger-badges" }, ...badges)),
        el("td", { class: "td num", text: fmtLevel(row.price, row.source) }),
        el("td", { class: "td num muted", text: primary ? fmtLevel(primary.ref_level, row.source) : "—" }),
        el("td", { class: `td num ${dist.cls}`, text: dist.text }),
        el("td", { class: "td muted small", text: detailsText }),
      );

      if (onSelectIndex) {
        const openRow = () => onSelectIndex(row.index_id, tr);
        tr.addEventListener("click", openRow);
        tr.addEventListener("keydown", (e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            openRow();
          }
        });
      }
      tbody.append(tr);
    });

    bodyWrap.replaceChildren(
      el("div", { class: "table-wrap" }, el("table", { class: "screener-table" }, thead, tbody)),
    );
  }

  async function reload() {
    state.loading = true;
    state.error = null;
    refreshBtn.disabled = true;
    if (state.triggers.length === 0) renderBody();
    try {
      const res = await fetch("/api/triggers", { credentials: "same-origin" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      state.triggers = Array.isArray(data.triggers) ? data.triggers : [];
      state.counts = data.counts || {};
      state.asOf = data.as_of || null;
      state.weekKey = data.week_key || null;
      if (state.asOf) {
        const weekPart = state.weekKey ? ` · ${state.weekKey}` : "";
        subtitleEl.textContent = `As of ${state.asOf}${weekPart} · Click any row for ETFs, index funds & valuations.`;
      }
      updateBadge();
      renderFilters();
      renderBody();
    } catch {
      state.error = "Could not load triggers right now.";
      renderBody();
    } finally {
      state.loading = false;
      refreshBtn.disabled = false;
    }
  }

  function clear() {
    state.triggers = [];
    state.counts = {};
    updateBadge();
    renderFilters();
    renderBody();
  }

  renderFilters();
  renderBody();
  return { reload, clear };
}
