// Weekly 50/200 EMA alert pop-up toasts and alert log drawer (CSP-safe DOM construction).
import { el, fmtPct } from "/static/app.js";

const SEEN_KEY = "screener_seen_ema_alerts";
const TOASTED_KEY = "screener_toasted_ema_alerts";
const MAX_STORED_IDS = 300;
const MAX_VISIBLE_TOASTS = 4;
const TOAST_TTL_MS = 15000;

const FILTERS = [
  ["all", "All"],
  ["50", "50W EMA"],
  ["200", "200W EMA"],
  ["from_below", "↑ From below"],
  ["from_above", "↓ Above & fell"],
];

function loadIdSet(storage, key) {
  try {
    const raw = storage.getItem(key);
    if (!raw) return new Set();
    const arr = JSON.parse(raw);
    return Array.isArray(arr) ? new Set(arr.map(Number).filter(Number.isFinite)) : new Set();
  } catch {
    return new Set();
  }
}

function saveIdSet(storage, key, set) {
  try {
    const arr = Array.from(set).slice(-MAX_STORED_IDS);
    storage.setItem(key, JSON.stringify(arr));
  } catch { /* storage blocked */ }
}

function fmtLevel(val, source) {
  if (val === null || val === undefined || Number.isNaN(val)) return "—";
  const isNav = source === "amfi";
  const s = Number(val).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return isNav ? `₹${s}` : s;
}

function fmtTriggeredTime(iso) {
  if (!iso) return "";
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return "";
  return dt.toLocaleString("en-IN", {
    timeZone: "Asia/Kolkata",
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  }) + " IST";
}

function directionMeta(alert) {
  if (alert.direction === "from_below") {
    return {
      cls: "ema-dir-up",
      arrow: "↑",
      label: alert.direction_label || (alert.crossed ? "Crossed above" : "Testing from below"),
      prevNote: "Prev wk below EMA",
    };
  }
  if (!alert.crossed && typeof alert.dist_pct === "number" && alert.dist_pct >= 0) {
    return {
      cls: "ema-dir-up",
      arrow: "↑",
      label: alert.direction_label || "Testing from above",
      prevNote: "Above EMA",
    };
  }
  return {
    cls: "ema-dir-down",
    arrow: "↓",
    label: alert.direction_label || (alert.crossed ? "Crossed below" : "Testing from above"),
    prevNote: "Prev wk above EMA",
  };
}

export function initEmaAlerts({ getScreener, onSelectIndex = null } = {}) {
  const $ = (id) => document.getElementById(id);
  const btn = $("alertsBtn");
  const badge = $("alertsBadge");
  const drawer = $("alertsDrawer");
  const backdrop = $("alertsBackdrop");
  const closeBtn = $("alertsClose");
  const markReadBtn = $("alertsMarkRead");
  const subtitle = $("alertsSubtitle");
  const filterRow = $("alertsFilters");
  const listEl = $("alertsList");
  const toastRoot = $("alertToasts");

  if (!btn || !drawer || !listEl || !toastRoot) {
    return { bindScreener: () => {}, reload: () => {}, close: () => {} };
  }

  const state = {
    alerts: [],
    byId: new Map(),
    weekKey: null,
    tolerance: 0.005,
    filter: "all",
    open: false,
    seen: loadIdSet(window.localStorage, SEEN_KEY),
    toasted: loadIdSet(window.sessionStorage, TOASTED_KEY),
  };

  function sourceOf(indexId) {
    const s = getScreener ? getScreener() : null;
    const row = s && s.getRow(indexId);
    return row ? row.source : "kite";
  }

  function markSeen(ids) {
    let changed = false;
    for (const id of ids) {
      if (!state.seen.has(id)) {
        state.seen.add(id);
        changed = true;
      }
    }
    if (changed) {
      saveIdSet(window.localStorage, SEEN_KEY, state.seen);
      updateBadge();
      if (state.open) renderList();
    }
  }

  function updateBadge() {
    const unread = state.alerts.reduce((acc, a) => acc + (state.seen.has(a.id) ? 0 : 1), 0);
    if (badge) {
      badge.textContent = unread > 99 ? "99+" : String(unread);
      badge.hidden = unread === 0;
    }
    btn.classList.toggle("has-unread", unread > 0);
  }

  function openIndexChart(alert, triggerEl) {
    markSeen([alert.id]);
    closeDrawer();
    if (onSelectIndex) onSelectIndex(alert.index_id, triggerEl);
  }

  function dismissToast(node) {
    if (!node || !node.parentNode) return;
    if (node._timer) {
      clearTimeout(node._timer);
      node._timer = null;
    }
    node.remove();
  }

  function showToast(alert, { isLive = false } = {}) {
    if (state.toasted.has(alert.id) && !isLive) return;
    state.toasted.add(alert.id);
    saveIdSet(window.sessionStorage, TOASTED_KEY, state.toasted);

    while (toastRoot.children.length >= MAX_VISIBLE_TOASTS) {
      dismissToast(toastRoot.firstElementChild);
    }

    const dir = directionMeta(alert);
    const src = sourceOf(alert.index_id);
    const pct = fmtPct(alert.dist_pct);
    const closeBtnNode = el("button", {
      class: "toast-close",
      type: "button",
      "aria-label": "Dismiss alert",
      text: "✕",
      onclick: (e) => {
        e.stopPropagation();
        markSeen([alert.id]);
        dismissToast(card);
      },
    });
    const viewBtn = el("button", {
      class: "toast-action",
      type: "button",
      text: "View chart →",
      onclick: (e) => {
        e.stopPropagation();
        dismissToast(card);
        openIndexChart(alert, btn);
      },
    });
    const card = el(
      "div",
      { class: `alert-toast ${dir.cls}`, role: "status" },
      el(
        "div",
        { class: "toast-head" },
        el(
          "div",
          { class: "toast-title-wrap" },
          el("span", { class: "ema-chip", text: `${alert.ema_period}W EMA` }),
          el("strong", { class: "toast-title", text: alert.index_name }),
        ),
        closeBtnNode,
      ),
      el(
        "div",
        { class: "toast-dir-row" },
        el("span", { class: `ema-dir-pill ${dir.cls}`, text: `${dir.arrow} ${dir.label}` }),
        el("span", { class: "muted tiny", text: alert.week_key }),
      ),
      el(
        "div",
        { class: "toast-metrics mono" },
        el("span", { text: `Price ${fmtLevel(alert.price, src)}` }),
        el("span", { text: `EMA ${fmtLevel(alert.ema_value, src)}` }),
        el("span", { class: pct.cls, text: `(${pct.text})` }),
      ),
      el(
        "div",
        { class: "toast-foot" },
        el("span", {
          class: "muted tiny",
          text: `${dir.prevNote}: ${fmtLevel(alert.prev_week_close, src)} vs ${fmtLevel(alert.prev_week_ema, src)}`,
        }),
        viewBtn,
      ),
    );
    card._timer = setTimeout(() => dismissToast(card), TOAST_TTL_MS);
    toastRoot.append(card);
  }

  function showSummaryToast(count) {
    while (toastRoot.children.length >= MAX_VISIBLE_TOASTS) {
      dismissToast(toastRoot.firstElementChild);
    }
    const openBtn = el("button", {
      class: "toast-action",
      type: "button",
      text: "Open alerts →",
      onclick: () => {
        dismissToast(card);
        openDrawer();
      },
    });
    const closeBtnNode = el("button", {
      class: "toast-close",
      type: "button",
      "aria-label": "Dismiss summary",
      text: "✕",
      onclick: () => dismissToast(card),
    });
    const card = el(
      "div",
      { class: "alert-toast alert-toast-summary", role: "status" },
      el(
        "div",
        { class: "toast-head" },
        el("strong", { class: "toast-title", text: `${count} more Weekly EMA alerts this week` }),
        closeBtnNode,
      ),
      el(
        "div",
        { class: "toast-foot" },
        el("span", { class: "muted tiny", text: "50W / 200W EMA touches detected" }),
        openBtn,
      ),
    );
    card._timer = setTimeout(() => dismissToast(card), TOAST_TTL_MS);
    toastRoot.append(card);
  }

  function filteredAlerts() {
    return state.alerts.filter((a) => {
      if (state.filter === "50") return a.ema_period === 50;
      if (state.filter === "200") return a.ema_period === 200;
      if (state.filter === "from_below") return a.direction === "from_below";
      if (state.filter === "from_above") return a.direction === "from_above";
      return true;
    });
  }

  function renderFilters() {
    if (!filterRow) return;
    filterRow.replaceChildren(
      ...FILTERS.map(([key, label]) =>
        el("button", {
          class: state.filter === key ? "ema-filter-btn active" : "ema-filter-btn",
          type: "button",
          "aria-pressed": state.filter === key ? "true" : "false",
          text: label,
          onclick: () => {
            state.filter = key;
            renderFilters();
            renderList();
          },
        }),
      ),
    );
  }

  function renderList() {
    const items = filteredAlerts();
    if (!items.length) {
      listEl.replaceChildren(
        el("p", {
          class: "muted alerts-empty",
          text: state.alerts.length
            ? "No alerts match this filter."
            : "No Weekly 50/200 EMA touches recorded yet.",
        }),
      );
      return;
    }
    listEl.replaceChildren(
      ...items.map((a) => {
        const dir = directionMeta(a);
        const src = sourceOf(a.index_id);
        const pct = fmtPct(a.dist_pct);
        const unread = !state.seen.has(a.id);
        const item = el(
          "button",
          {
            class: unread ? "alert-item unread" : "alert-item",
            type: "button",
            onclick: () => openIndexChart(a, item),
          },
          el(
            "div",
            { class: "alert-item-top" },
            el(
              "div",
              { class: "alert-item-name-wrap" },
              unread ? el("span", { class: "alert-unread-dot", "aria-label": "Unread" }) : null,
              el("strong", { class: "alert-item-name", text: a.index_name }),
              el("span", { class: "alert-cat-pill", text: a.category }),
            ),
            el("span", { class: "ema-chip", text: `${a.ema_period}W EMA` }),
          ),
          el(
            "div",
            { class: "alert-item-mid" },
            el("span", { class: `ema-dir-pill ${dir.cls}`, text: `${dir.arrow} ${dir.label}` }),
            el("span", {
              class: "mono small",
              text: `${fmtLevel(a.price, src)} vs ${fmtLevel(a.ema_value, src)} `,
            }, el("span", { class: pct.cls, text: `(${pct.text})` })),
          ),
          el(
            "div",
            { class: "alert-item-bot muted tiny" },
            el("span", {
              text: `${dir.prevNote}: ${fmtLevel(a.prev_week_close, src)} vs ${fmtLevel(a.prev_week_ema, src)}`,
            }),
            el("span", { text: `${a.week_key} · ${fmtTriggeredTime(a.triggered_iso)}` }),
          ),
        );
        return item;
      }),
    );
  }

  function openDrawer() {
    state.open = true;
    drawer.hidden = false;
    if (backdrop) backdrop.hidden = false;
    btn.setAttribute("aria-expanded", "true");
    renderFilters();
    renderList();
    if (closeBtn) closeBtn.focus();
  }

  function closeDrawer() {
    if (!state.open) return;
    state.open = false;
    drawer.hidden = true;
    if (backdrop) backdrop.hidden = true;
    btn.setAttribute("aria-expanded", "false");
    btn.focus();
  }

  function mergeAlerts(incoming, { toastLive = false, toastInitial = false } = {}) {
    if (!Array.isArray(incoming) || !incoming.length) return;
    const added = [];
    for (const a of incoming) {
      if (!a || a.id === undefined) continue;
      if (!state.byId.has(a.id)) {
        state.byId.set(a.id, a);
        added.push(a);
      }
    }
    if (!added.length) return;
    state.alerts = Array.from(state.byId.values()).sort((a, b) => b.id - a.id);
    updateBadge();
    if (state.open) renderList();

    if (toastLive) {
      for (const a of added) showToast(a, { isLive: true });
    } else if (toastInitial) {
      const unseenThisWeek = added.filter(
        (a) => !state.seen.has(a.id) && !state.toasted.has(a.id)
          && (!state.weekKey || a.week_key === state.weekKey),
      );
      if (unseenThisWeek.length <= 3) {
        for (const a of unseenThisWeek) showToast(a, { isLive: false });
      } else {
        for (const a of unseenThisWeek.slice(0, 2)) showToast(a, { isLive: false });
        for (const a of unseenThisWeek.slice(2)) state.toasted.add(a.id);
        saveIdSet(window.sessionStorage, TOASTED_KEY, state.toasted);
        showSummaryToast(unseenThisWeek.length - 2);
      }
    }
  }

  async function loadAlerts({ toastInitial = false } = {}) {
    const res = await fetch("/api/alerts").catch(() => null);
    if (!res || !res.ok) return;
    try {
      const data = await res.json();
      if (data.week_key) state.weekKey = data.week_key;
      if (typeof data.tolerance === "number") state.tolerance = data.tolerance;
      if (subtitle) {
        const pct = (state.tolerance * 100).toFixed(1).replace(/\.0$/, "");
        subtitle.textContent = `50W & 200W EMA · ±${pct}% touch or cross`;
      }
      mergeAlerts(data.alerts || [], { toastInitial });
    } catch { /* ignore malformed alerts response */ }
  }

  btn.addEventListener("click", () => (state.open ? closeDrawer() : openDrawer()));
  if (closeBtn) closeBtn.addEventListener("click", closeDrawer);
  if (backdrop) backdrop.addEventListener("click", closeDrawer);
  if (markReadBtn) {
    markReadBtn.addEventListener("click", () => markSeen(state.alerts.map((a) => a.id)));
  }
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && state.open) closeDrawer();
  });

  function bindScreener(screener) {
    if (!screener || typeof screener.onEmaAlerts !== "function") return;
    screener.onEmaAlerts((alerts) => mergeAlerts(alerts, { toastLive: true }));
  }

  loadAlerts({ toastInitial: true });
  return {
    bindScreener,
    reload: () => loadAlerts({ toastInitial: false }),
    close: closeDrawer,
  };
}
