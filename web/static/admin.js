// Admin page: sign-in, 3-tab navigation (Screener / Triggers / Data & Setup), and fund side panel.
import { createScreener, el, initTheme } from "/static/app.js";
import { initIndexPanel } from "/static/chart.js";
import { initTriggersView } from "/static/triggers_ui.js";

const KITE_MESSAGES = {
  signed_out: "Your admin session ended. Sign in and click Connect Zerodha again.",
  cancelled: "Zerodha login was cancelled.",
  bad_state: "That login link expired. Click Connect Zerodha again.",
  bad_token: "Zerodha did not send a valid login token. Please try again.",
  exchange_failed: "Zerodha rejected the login (it may have expired). Click Connect Zerodha again.",
  user_not_allowed: "This Zerodha account isn't allowed for this app.",
  invalid_token: "Zerodha didn't accept the session. Please try again.",
  not_configured: "The server has no Kite API key/secret configured.",
};

const $ = (id) => document.getElementById(id);
let csrf = null;
let funds = { as_of: null, indices: {} };
let screener = null;
let statusTimer = null;
let pendingUpload = null;
let noticeTimer = null;
let triggersView = null;
let lastTriggerRefreshMs = 0;

function fundSection(title, list, emptyText) {
  const body = list.length
    ? el("ol", { class: "fund-list" }, ...list.map((f, i) => el("li", {},
      el("span", { class: "fund-rank", text: String(i + 1) }),
      el("span", { class: "fund-name", text: f.name }),
      el("span", { class: "fund-aum mono", text: `₹${f.aum_cr.toLocaleString("en-IN", { maximumFractionDigits: 0 })} cr` }))))
    : el("p", { class: "muted", text: emptyText });
  return el("section", { class: "fund-section" }, el("h3", { text: title }), body);
}

const panel = initIndexPanel({
  getScreener: () => screener,
  getTri: (id) => ({ tri: (funds.indices[id] || {}).tri_returns || {}, asOf: funds.as_of }),
  renderBody: (id) => {
    const f = funds.indices[id] || { etfs: [], index_funds: [], proxy_note: null };
    const footerChildren = [el("p", { text: `AUM in ₹ crore · AUM data as of ${funds.as_of || "—"}` })];
    if (f.proxy_note) footerChildren.push(el("p", { class: "panel-note", text: f.proxy_note }));
    return [
      fundSection("Largest ETFs", f.etfs, "No ETF with AUM ≥ ₹10 cr tracks this index."),
      fundSection("Largest Index Funds", f.index_funds, "No index fund with AUM ≥ ₹10 cr tracks this index."),
      el("div", { class: "panel-footer" }, ...footerChildren),
    ];
  },
});

class ApiError extends Error {
  constructor(status, message, data) { super(message); this.status = status; this.data = data; }
}

async function api(path, { method = "GET", json, form } = {}) {
  const headers = {};
  let body;
  if (method !== "GET" && csrf) headers["X-CSRF-Token"] = csrf;
  if (json !== undefined) { headers["Content-Type"] = "application/json"; body = JSON.stringify(json); }
  if (form) body = form;
  const res = await fetch(path, { method, headers, body, credentials: "same-origin" });
  let data = null;
  try { data = await res.json(); } catch { /* empty body */ }
  if (!res.ok) throw new ApiError(res.status, (data && data.detail) || `Request failed (${res.status})`, data);
  return data;
}

function notice(message, kind = "ok") {
  const box = $("notice");
  box.textContent = message;
  box.className = `notice ${kind === "ok" ? "notice-ok" : "notice-error"}`;
  box.hidden = false;
  clearTimeout(noticeTimer);
  if (kind === "ok") noticeTimer = setTimeout(() => { box.hidden = true; }, 8000);
}

function handleError(e) {
  if (e instanceof ApiError && e.status === 401) { showLogin("Your session ended. Please sign in again."); return; }
  notice(e.message || "Something went wrong.", "error");
}

function fmtTime(iso) {
  if (!iso) return "—";
  return new Date(iso).toLocaleString("en-IN", {
    timeZone: "Asia/Kolkata", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit",
  }) + " IST";
}

// ---------- sign in / out ----------
function showLogin(message = "") {
  csrf = null;
  clearInterval(statusTimer);
  statusTimer = null;
  panel.close();
  if (triggersView) triggersView.clear();
  pendingUpload = null;
  $("commitBtn").hidden = true;
  $("uploadPreview").hidden = true;
  $("fileInput").value = "";
  $("notice").hidden = true;
  $("adminView").hidden = true;
  $("adminNav").hidden = true;
  $("logoutBtn").hidden = true;
  $("loginView").hidden = false;
  $("loginError").textContent = message;
  $("loginUser").focus();
}

const ADMIN_VIEW_KEY = "admin_active_view";
const VIEW_PANES = { screener: "viewScreener", triggers: "viewTriggers", setup: "viewSetup" };

function switchView(view) {
  const target = VIEW_PANES[view] ? view : "screener";
  for (const [key, paneId] of Object.entries(VIEW_PANES)) {
    const pane = $(paneId);
    if (pane) pane.hidden = key !== target;
  }
  document.querySelectorAll("#adminNav .admin-nav-btn").forEach((btn) => {
    const active = btn.dataset.view === target;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
  });
  try { localStorage.setItem(ADMIN_VIEW_KEY, target); } catch { /* storage blocked */ }
  if (target === "triggers" && triggersView) {
    lastTriggerRefreshMs = Date.now();
    triggersView.reload();
  }
}

async function showAdmin(username) {
  $("loginView").hidden = true;
  $("adminView").hidden = false;
  $("adminNav").hidden = false;
  $("logoutBtn").hidden = false;
  $("adminUser").textContent = username;
  if (!triggersView) {
    triggersView = initTriggersView({
      mount: $("triggersMount"),
      badge: $("triggersBadge"),
      onSelectIndex: (id, trigger) => panel.open(id, trigger),
    });
  }
  if (!screener) {
    screener = createScreener({ mount: $("screener"), onRowClick: panel.open });
    screener.onUpdate((rows) => {
      panel.onRowUpdate(rows);
      if (triggersView && Date.now() - lastTriggerRefreshMs > 30000) {
        lastTriggerRefreshMs = Date.now();
        triggersView.reload();
      }
    });
  }
  let initialView = "screener";
  try { initialView = localStorage.getItem(ADMIN_VIEW_KEY) || "screener"; } catch { /* storage blocked */ }
  switchView(initialView);
  if (!statusTimer) {
    statusTimer = setInterval(() => refreshStatus().catch((e) => {
      if (e instanceof ApiError && e.status === 401) showLogin("Your session ended. Please sign in again.");
    }), 15000);
  }
  try {
    await Promise.all([refreshStatus(), loadFunds(), loadAudit(), triggersView.reload()]);
  } catch (e) {
    handleError(e);
  }
}

$("loginForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = $("loginBtn");
  btn.disabled = true;
  $("loginError").textContent = "";
  try {
    const data = await api("/api/admin/login", {
      method: "POST", json: { username: $("loginUser").value, password: $("loginPass").value },
    });
    csrf = data.csrf;
    $("loginPass").value = "";
    btn.disabled = false;
    await showAdmin(data.username);
  } catch (err) {
    $("loginError").textContent = err.message;
  } finally {
    btn.disabled = false;
  }
});

$("logoutBtn").addEventListener("click", async () => {
  try { await api("/api/admin/logout", { method: "POST" }); } catch { /* already signed out */ }
  showLogin("");
});

// ---------- status ----------
async function refreshStatus() {
  const s = await api("/api/admin/status");
  const k = s.kite;
  $("kiteState").textContent = k.connected ? `Connected as ${k.kite_user_id}` : "Not connected today";
  $("kiteState").className = `conn-state ${k.connected ? "conn-on" : "conn-off"}`;
  $("kiteDetail").textContent = k.connected
    ? `Valid until ${fmtTime(k.valid_until)} · feed: ${k.feed_message || k.feed_state}`
    : "Click Connect Zerodha, then log in with your Zerodha ID, password and TOTP.";
  const btn = $("connectBtn");
  btn.textContent = k.connected ? "Reconnect Zerodha" : "Connect Zerodha";
  btn.classList.toggle("btn-primary", !k.connected);
  $("lastTick").textContent = fmtTime(k.last_tick);
  $("viewers").textContent = String(s.viewers);
  $("fundsAsOf").textContent = s.funds_as_of || "No data uploaded";
  $("rollbackBtn").hidden = !s.has_previous_funds;
  const v = s.valuation || {};
  $("valAsOf").textContent = v.as_of || "No data yet";
  $("valSource").textContent = v.as_of
    ? `${v.count} indices · ${v.source === "nse" ? "auto-fetched" : `uploaded by ${v.source}`} · refreshes after 6:30 pm IST`
    : "Fetched automatically every evening after 6:30 pm IST.";
}

async function loadFunds() {
  funds = await api("/api/admin/funds");
}

async function loadAudit() {
  const rows = await api("/api/admin/audit");
  $("auditList").replaceChildren(...rows.map((r) => el("li", {},
    el("span", { class: "mono muted", text: fmtTime(new Date(r.ts * 1000).toISOString()) }), " ",
    el("strong", { text: r.event }), ` ${r.actor || ""}${r.detail ? ` · ${r.detail}` : ""}`)));
}

// ---------- Zerodha ----------
$("connectBtn").addEventListener("click", async () => {
  const btn = $("connectBtn");
  btn.disabled = true;
  try {
    const { url } = await api("/api/admin/kite/start", { method: "POST" });
    window.location.assign(url);
  } catch (e) {
    handleError(e);
    btn.disabled = false;
  }
});

$("pasteForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const r = await api("/api/admin/kite/token", { method: "POST", json: { token: $("pasteInput").value } });
    $("pasteInput").value = "";
    notice(`Zerodha connected as ${r.kite_user_id}.`);
    await Promise.all([refreshStatus(), loadAudit()]);
  } catch (err) {
    handleError(err);
  }
});

function handleKiteRedirect() {
  const params = new URLSearchParams(location.search);
  const result = params.get("kite");
  if (!result) return;
  history.replaceState(null, "", "/admin");
  if (result === "connected") notice("Zerodha connected. Live prices are streaming to all viewers.");
  else notice(KITE_MESSAGES[params.get("reason")] || "Zerodha connection failed. Please try again.", "error");
}

// ---------- AUM upload ----------
function renderPreview(title, items, isError) {
  const box = $("uploadPreview");
  box.replaceChildren(el("strong", { class: isError ? "neg" : "", text: title }),
    el("ul", {}, ...items.map((t) => el("li", { text: t }))));
  box.hidden = false;
}

$("fileInput").addEventListener("change", () => {
  pendingUpload = null;
  $("commitBtn").hidden = true;
  $("uploadPreview").hidden = true;
});

$("uploadForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const file = $("fileInput").files[0];
  if (!file) return;
  pendingUpload = null;
  $("commitBtn").hidden = true;
  const form = new FormData();
  form.append("file", file);
  $("checkBtn").disabled = true;
  try {
    const r = await api("/api/admin/funds/preview", { method: "POST", form });
    pendingUpload = r.upload_id;
    renderPreview(`Looks good: ${r.index_count} indices, ${r.fund_count} funds, AUM & TRI as of ${r.as_of}`,
      [...r.changes, ...r.warnings], false);
    $("commitBtn").hidden = false;
  } catch (err) {
    if (err.data && Array.isArray(err.data.errors)) renderPreview("This file can't be used:", err.data.errors, true);
    else handleError(err);
  } finally {
    $("checkBtn").disabled = false;
  }
});

$("commitBtn").addEventListener("click", async () => {
  if (!pendingUpload) return;
  const uploadId = pendingUpload;
  pendingUpload = null;
  $("commitBtn").disabled = true;
  try {
    const r = await api("/api/admin/funds/commit", { method: "POST", json: { upload_id: uploadId } });
    $("commitBtn").hidden = true;
    $("uploadPreview").hidden = true;
    $("fileInput").value = "";
    notice(`Fund & TRI data updated (AUM as of ${r.as_of}).`);
    await Promise.all([loadFunds(), refreshStatus(), loadAudit(), screener ? screener.reloadTri() : null]);
  } catch (err) {
    if (!(err instanceof ApiError && err.status === 401) && !$("commitBtn").hidden) pendingUpload = uploadId;
    handleError(err);
  } finally {
    $("commitBtn").disabled = false;
  }
});

$("rollbackBtn").addEventListener("click", async () => {
  if (!window.confirm("Go back to the previous fund data?")) return;
  try {
    const r = await api("/api/admin/funds/rollback", { method: "POST" });
    notice(`Rolled back. Fund & TRI data is now as of ${r.as_of}.`);
    await Promise.all([loadFunds(), refreshStatus(), loadAudit(), screener ? screener.reloadTri() : null]);
  } catch (err) {
    handleError(err);
  }
});

// ---------- P/E & P/B ----------
function latestWeekdayLink() {
  const d = new Date(Date.now() + 5.5 * 3600 * 1000);  // IST date
  if (d.getUTCHours() < 19) d.setUTCDate(d.getUTCDate() - 1);
  while (d.getUTCDay() === 0 || d.getUTCDay() === 6) d.setUTCDate(d.getUTCDate() - 1);
  const p = (n) => String(n).padStart(2, "0");
  return `https://archives.nseindia.com/content/indices/ind_close_all_${p(d.getUTCDate())}${p(d.getUTCMonth() + 1)}${d.getUTCFullYear()}.csv`;
}
$("valLink").href = latestWeekdayLink();

$("valForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const file = $("valFile").files[0];
  if (!file) return;
  const form = new FormData();
  form.append("file", file);
  $("valUploadBtn").disabled = true;
  try {
    const r = await api("/api/admin/valuation/upload", { method: "POST", form });
    notice(`P/E & P/B updated for ${r.count} indices (as of ${r.as_of}).`);
    $("valFile").value = "";
    await Promise.all([refreshStatus(), loadAudit()]);
  } catch (err) {
    if (err instanceof ApiError && err.data && err.data.errors) notice(err.data.errors[0], "error");
    else handleError(err);
  } finally {
    $("valUploadBtn").disabled = false;
  }
});

$("valFetchBtn").addEventListener("click", async () => {
  const btn = $("valFetchBtn");
  btn.disabled = true;
  btn.textContent = "Fetching…";
  try {
    const r = await api("/api/admin/valuation/fetch", { method: "POST" });
    notice(r.updated ? `P/E & P/B updated from NSE (as of ${r.as_of}).`
      : `Already up to date (as of ${r.as_of}).`);
    await Promise.all([refreshStatus(), loadAudit()]);
  } catch (err) {
    handleError(err);
  } finally {
    btn.disabled = false;
    btn.textContent = "Fetch from NSE now";
  }
});

// ---------- navigation ----------
document.querySelectorAll("#adminNav .admin-nav-btn").forEach((btn) => {
  btn.addEventListener("click", () => switchView(btn.dataset.view));
});
$("statusBadgeBtn").addEventListener("click", () => {
  if (!$("adminView").hidden) switchView("setup");
});

// ---------- start ----------
async function init() {
  initTheme();
  try {
    const me = await api("/api/admin/me");
    csrf = me.csrf;
    handleKiteRedirect();
    await showAdmin(me.username);
  } catch (e) {
    showLogin(e instanceof ApiError && e.status === 401 ? "" : e.message);
    handleKiteRedirect();
  }
}

init();
