// Interactive Canvas 2D historical chart for the index side panel (CSP-safe, no inline styles).
// Scroll to zoom, drag to pan, double-click to reset; rounded axis ticks; calendar-aligned dates.
import { el, fmtPct } from "/static/app.js";

const TIMEFRAMES = [
  ["1M", 1],
  ["3M", 3],
  ["6M", 6],
  ["1Y", 12],
  ["3Y", 36],
  ["5Y", 60],
  ["7Y", 84],
  ["10Y", 120],
  ["15Y", 180],
  ["All", null],
];
const MONTHS_SHORT = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const TF_GRACE_DAYS = 10;   // a period counts as covered if history starts within this of its start
const MIN_VIEW_BARS = 10;   // most zoomed-in view
const EMA50_COLOR = "#f59e0b";
const EMA200_COLOR = "#a855f7";
const MONO = "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace";
// Date-axis spacings, smallest first: [unit, size, approx days]
const X_STEPS = [["d", 7, 7], ["d", 14, 14], ["m", 1, 30.44], ["m", 2, 60.9], ["m", 3, 91.3],
  ["m", 6, 182.6], ["y", 1, 365.25], ["y", 2, 730.5], ["y", 5, 1826]];

function parseIsoDate(iso) {
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d));
}

function dayNumber(iso) {
  return Math.floor(parseIsoDate(iso).getTime() / 86400000);
}

function addDaysIso(iso, days) {
  return new Date((dayNumber(iso) + days) * 86400000).toISOString().slice(0, 10);
}

function shiftMonthsIso(iso, months) {
  const dt = parseIsoDate(iso);
  const total = dt.getUTCFullYear() * 12 + dt.getUTCMonth() - months;
  const y = Math.floor(total / 12);
  const m = ((total % 12) + 12) % 12;
  const maxDay = new Date(Date.UTC(y, m + 1, 0)).getUTCDate();
  const d = Math.min(dt.getUTCDate(), maxDay);
  return `${y}-${String(m + 1).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
}

function fmtDate(iso, mode) {
  const dt = parseIsoDate(iso);
  const d = dt.getUTCDate();
  const mon = MONTHS_SHORT[dt.getUTCMonth()];
  const yr = dt.getUTCFullYear();
  if (mode === "short") return `${d} ${mon}`;
  if (mode === "month") return `${mon} '${String(yr).slice(2)}`;
  if (mode === "monthyear") return `${mon} ${yr}`;
  if (mode === "year") return String(yr);
  return `${d} ${mon} ${yr}`;
}

function fmtPrice(val, isNav) {
  if (val === null || val === undefined || Number.isNaN(val)) return "—";
  const dec = isNav || Math.abs(val) < 200 ? 2 : 0;
  const s = val.toLocaleString("en-IN", { minimumFractionDigits: dec, maximumFractionDigits: dec });
  return isNav ? `₹${s}` : s;
}

function fmtNum(val, dec, isNav) {
  const s = val.toLocaleString("en-IN", { minimumFractionDigits: dec, maximumFractionDigits: dec });
  return isNav ? `₹${s}` : s;
}

// "Nice" 1-2-2.5-5 axis step so labels read 2,000 / 4,000 / 6,000 rather than 1,766 / 3,344.
function niceTicks(lo, hi, target) {
  const raw = (hi - lo) / Math.max(1, target);
  const pow = Math.pow(10, Math.floor(Math.log10(raw)));
  const f = raw / pow;
  const step = (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * pow;
  const ticks = [];
  for (let v = Math.ceil(lo / step - 1e-9) * step; v <= hi + step * 1e-9; v += step) ticks.push(v);
  let dec = 0;
  while (dec < 4 && Math.abs(step * 10 ** dec - Math.round(step * 10 ** dec)) > 1e-6) dec++;
  return { ticks, dec };
}

function xBucket(iso, unit, size) {
  const [y, m] = iso.split("-").map(Number);
  if (unit === "y") return Math.floor(y / size);
  if (unit === "m") return Math.floor((y * 12 + m - 1) / size);
  return Math.floor((dayNumber(iso) + 3) / size); // weeks start on Monday
}

function xLabel(iso, unit) {
  if (unit === "y") return fmtDate(iso, "year");
  if (unit === "m") return fmtDate(iso, "month");
  return fmtDate(iso, "short");
}

// Monday (UTC) of the ISO week containing an ISO date string; identifies the week.
function weekStart(isoDate) {
  const t = Date.parse(`${isoDate}T00:00:00Z`);
  const dow = (new Date(t).getUTCDay() + 6) % 7; // Mon=0 .. Sun=6
  return t - dow * 86400000;
}

// Weekly EMA (SMA-seeded, k = 2/(period+1)) evaluated on every daily bar: each day's value is the
// EMA as of that day, treating that day's close as the in-progress week's close. Matches the
// server-side alert logic in screener/core/ema.py, so the line equals the alert's EMA value.
function weeklyEmaByDay(dates, closes, period) {
  const out = new Array(closes.length).fill(null);
  const k = 2 / (period + 1);
  let completed = 0;      // completed weeks so far
  let seedSum = 0;        // sum of the first (period - 1) completed weekly closes
  let ema = null;         // EMA at the end of the last completed week
  let curWeek = null;
  for (let i = 0; i < closes.length; i++) {
    const wk = weekStart(dates[i]);
    if (curWeek !== null && wk !== curWeek) {
      const wc = closes[i - 1]; // the previous week's final close
      completed += 1;
      if (completed < period) seedSum += wc;
      else if (completed === period) ema = (seedSum + wc) / period;
      else ema = wc * k + ema * (1 - k);
    }
    curWeek = wk;
    const c = closes[i];
    const n = completed + 1;
    if (n === period) out[i] = (seedSum + c) / period;
    else if (n > period) out[i] = c * k + ema * (1 - k);
  }
  return out;
}

function cssVar(style, name, fallback) {
  return style.getPropertyValue(name).trim() || fallback;
}

function hexToRgba(color, alpha) {
  const m = /^#([0-9a-f]{6})$/i.exec(color.trim());
  if (!m) return color;
  const n = parseInt(m[1], 16);
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`;
}

function pill(ctx, text, x, y, w, h, bg, fg) {
  ctx.save();
  ctx.fillStyle = bg;
  ctx.beginPath();
  ctx.roundRect(x, y - h / 2, w, h, 4);
  ctx.fill();
  ctx.fillStyle = fg;
  ctx.textAlign = "right";
  ctx.textBaseline = "middle";
  ctx.fillText(text, x + w - 5, y + 0.5);
  ctx.restore();
}

export function createChartPanel(mount) {
  const state = {
    indexId: null,
    source: "kite",
    bars: [],       // [{ d, o, c, ema50, ema200 }] (weekly EMAs)
    tf: "1Y",       // timeframe the user picked; may fall back if history is shorter
    showEma50: true,
    showEma200: true,
    hoverIdx: null, // index into visibleBars
    view: null,     // zoom window { v0, v1 } as float indices into tfBars, or null = whole timeframe
    drag: null,
    loading: false,
    error: null,
    reqSeq: 0,
  };

  const priceEl = el("span", { class: "chart-price mono", text: "—" });
  const chgBadge = el("span", { class: "chart-chg muted", text: "—" });
  const rangeNote = el("span", { class: "chart-range muted small" });

  const tfButtons = TIMEFRAMES.map(([label]) => el("button", {
    class: "tf-btn", type: "button", "data-tf": label, text: label,
    onclick: () => { state.tf = label; resetView(); draw(); },
  }));

  const ema50Btn = el("button", {
    class: "dma-btn active", type: "button", "aria-pressed": "true",
    title: "50-week exponential moving average",
    onclick: () => toggleDma("showEma50", ema50Btn),
  }, el("span", { class: "dma-dot dma-dot-50" }), "50W EMA");

  const ema200Btn = el("button", {
    class: "dma-btn active", type: "button", "aria-pressed": "true",
    title: "200-week exponential moving average",
    onclick: () => toggleDma("showEma200", ema200Btn),
  }, el("span", { class: "dma-dot dma-dot-200" }), "200W EMA");

  const canvas = el("canvas", { class: "chart-canvas", role: "img", "aria-label": "Index price chart" });
  const overlayMsg = el("div", { class: "chart-overlay-msg", hidden: true });
  const resetBtn = el("button", {
    class: "chart-reset-btn", type: "button", hidden: true, text: "Reset zoom",
    onclick: () => { resetView(); draw(); },
  });
  const canvasWrap = el("div", { class: "chart-canvas-wrap" }, canvas, overlayMsg, resetBtn);
  const hint = el("p", { class: "chart-hint muted", text: "Scroll to zoom · drag to pan · double-click to reset" });

  mount.replaceChildren(
    el("div", { class: "chart-card" },
      el("div", { class: "chart-head" },
        el("div", { class: "chart-price-row" }, priceEl, chgBadge),
        el("div", { class: "chart-dma-row" }, ema50Btn, ema200Btn)),
      el("div", { class: "chart-tf-row" },
        el("div", { class: "chart-tfs" }, ...tfButtons),
        rangeNote),
      canvasWrap,
      hint),
  );

  let tfBars = [];      // bars in the selected timeframe
  let tfStart = 0;      // index of tfBars[0] within state.bars
  let visStart = 0;     // index of visibleBars[0] within tfBars
  let visibleBars = []; // bars currently drawn (timeframe, narrowed by zoom)
  let plotBox = null;

  function toggleDma(key, btn) {
    state[key] = !state[key];
    btn.classList.toggle("active", state[key]);
    btn.setAttribute("aria-pressed", state[key] ? "true" : "false");
    draw();
  }

  function resetView() {
    state.view = null;
    state.drag = null;
    state.hoverIdx = null;
  }

  function recomputeDmas() {
    const closes = state.bars.map((b) => b.c);
    const dates = state.bars.map((b) => b.d);
    const e50 = weeklyEmaByDay(dates, closes, 50);
    const e200 = weeklyEmaByDay(dates, closes, 200);
    for (let i = 0; i < state.bars.length; i++) {
      state.bars[i].ema50 = e50[i];
      state.bars[i].ema200 = e200[i];
    }
  }

  function covers(months) {
    if (months === null || !state.bars.length) return true;
    const last = state.bars[state.bars.length - 1].d;
    return state.bars[0].d <= addDaysIso(shiftMonthsIso(last, months), TF_GRACE_DAYS);
  }

  // The picked timeframe, or the longest shorter one the history covers, or "All".
  function effectiveTf() {
    const picked = TIMEFRAMES.findIndex(([lbl]) => lbl === state.tf);
    for (let i = picked; i >= 0; i--) {
      if (covers(TIMEFRAMES[i][1])) return TIMEFRAMES[i];
    }
    return TIMEFRAMES[TIMEFRAMES.length - 1];
  }

  function sliceBars() {
    tfStart = 0;
    if (!state.bars.length) return [];
    const months = effectiveTf()[1];
    if (months === null) return state.bars;
    const cutoff = shiftMonthsIso(state.bars[state.bars.length - 1].d, months);
    let idx = 0;
    while (idx < state.bars.length && state.bars[idx].d < cutoff) idx++;
    if (idx > 0) idx -= 1; // one anchor bar on or before the cutoff
    if (state.bars.length - idx < 2) return state.bars;
    tfStart = idx;
    return state.bars.slice(idx);
  }

  function updateTfButtons(activeLabel) {
    const first = state.bars.length ? fmtDate(state.bars[0].d, "full") : null;
    for (const b of tfButtons) {
      const months = TIMEFRAMES.find(([lbl]) => lbl === b.dataset.tf)[1];
      const ok = covers(months);
      b.disabled = !ok;
      b.title = ok ? "" : `History for this index starts ${first}`;
      b.classList.toggle("active", b.dataset.tf === activeLabel);
      b.setAttribute("aria-pressed", b.dataset.tf === activeLabel ? "true" : "false");
    }
  }

  function updateSummary(slice, tfLabel) {
    const isNav = state.source === "amfi";
    if (!slice.length) {
      priceEl.textContent = "—";
      chgBadge.textContent = "—";
      chgBadge.className = "chart-chg muted";
      rangeNote.textContent = "";
      return;
    }
    const first = slice[0];
    const last = slice[slice.length - 1];
    priceEl.textContent = fmtPrice(last.c, isNav);
    const pct = first.c > 0 ? (last.c / first.c) - 1 : null;
    const f = fmtPct(pct);
    let label = tfLabel;
    if (state.view) label = "selection";
    else if (tfLabel === "All") label = `since ${fmtDate(first.d, "monthyear")}`;
    chgBadge.textContent = `${f.text} (${label})`;
    chgBadge.className = `chart-chg ${f.cls}`;
    rangeNote.textContent = `${fmtDate(first.d, "full")} – ${fmtDate(last.d, "full")}`;
  }

  function setOverlay(msg) {
    overlayMsg.textContent = msg || "";
    overlayMsg.hidden = !msg;
  }

  function clearCanvas() {
    const ctx = canvas.getContext("2d");
    if (ctx) ctx.clearRect(0, 0, canvas.width, canvas.height);
  }

  function draw() {
    const tf = effectiveTf();
    updateTfButtons(state.bars.length ? tf[0] : state.tf);
    resetBtn.hidden = !state.view;
    canvas.classList.toggle("is-zoomed", !!state.view);
    canvas.classList.toggle("is-dragging", !!state.drag);

    if (state.loading || state.error) {
      if (state.error) updateSummary([], tf[0]);
      setOverlay(state.loading ? "Loading historical chart…" : state.error);
      visibleBars = [];
      clearCanvas();
      return;
    }

    tfBars = sliceBars();
    if (state.view) {
      visStart = Math.max(0, Math.floor(state.view.v0));
      const end = Math.min(tfBars.length - 1, Math.ceil(state.view.v1));
      visibleBars = tfBars.slice(visStart, end + 1);
    } else {
      visStart = 0;
      visibleBars = tfBars;
    }
    updateSummary(visibleBars, tf[0]);

    if (visibleBars.length < 2) {
      setOverlay(state.source === "amfi"
        ? "No NAV history yet. It downloads at start-up and every morning; check back in a few minutes."
        : "No price history yet. It loads a couple of minutes after Zerodha is connected on /admin.");
      clearCanvas();
      return;
    }
    setOverlay("");

    const rect = canvasWrap.getBoundingClientRect();
    if (rect.width < 20 || rect.height < 20) return;
    const dpr = window.devicePixelRatio || 1;
    const w = Math.round(rect.width);
    const h = Math.round(rect.height);
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
    }
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    const cs = getComputedStyle(document.body);
    const posColor = cssVar(cs, "--color-pos", "#22c55e");
    const negColor = cssVar(cs, "--color-neg", "#ef4444");
    const mutedColor = cssVar(cs, "--text-muted", "#8b949e");
    const titleColor = cssVar(cs, "--text-title", "#f8fafc");
    const gridColor = cssVar(cs, "--border-cell", "#252a36");
    const surfaceBg = cssVar(cs, "--bg-panel", "#161820");
    const borderCol = cssVar(cs, "--border-panel", "#2a2f3d");

    const isNav = state.source === "amfi";
    const n = visibleBars.length;
    const first = visibleBars[0];
    const last = visibleBars[n - 1];

    // ---- y range from what is drawn ----
    let minVal = Infinity;
    let maxVal = -Infinity;
    for (const b of visibleBars) {
      const vals = [b.c];
      if (state.showEma50 && b.ema50 !== null) vals.push(b.ema50);
      if (state.showEma200 && b.ema200 !== null) vals.push(b.ema200);
      for (const v of vals) {
        if (v < minVal) minVal = v;
        if (v > maxVal) maxVal = v;
      }
    }
    const span = Math.max(maxVal - minVal, Math.abs(maxVal) * 0.01, 1e-6);
    let yMin = Math.max(0, minVal - span * 0.06);
    let yMax = maxVal + span * 0.06;

    const padTop = 10;
    const padBottom = 26;
    const padRight = 12;
    const ph = Math.max(10, h - padTop - padBottom);
    const yTicks = niceTicks(yMin, yMax, Math.max(3, Math.min(6, Math.floor(ph / 52))));
    // Stretch the range to the next round tick when it is close, so the top/bottom get a label.
    const tStep = yTicks.ticks.length > 1 ? yTicks.ticks[1] - yTicks.ticks[0] : 0;
    if (tStep > 0) {
      const topTick = yTicks.ticks[yTicks.ticks.length - 1] + tStep;
      const botTick = yTicks.ticks[0] - tStep;
      if (topTick - yMax < tStep * 0.6) { yMax = topTick; yTicks.ticks.push(topTick); }
      if (yMin - botTick < tStep * 0.6 && botTick >= 0) { yMin = botTick; yTicks.ticks.unshift(botTick); }
    }
    const labelDec = Math.max(yTicks.dec, isNav ? 2 : 0);
    const yLabels = yTicks.ticks.map((v) => fmtNum(v, labelDec, isNav));
    ctx.font = `600 10.5px ${MONO}`;
    const lastText = fmtPrice(last.c, isNav);
    const labelW = Math.max(...yLabels.map((s) => ctx.measureText(s).width), ctx.measureText(lastText).width + 10);
    const padLeft = Math.ceil(labelW) + 14;
    const pw = Math.max(10, w - padLeft - padRight);
    plotBox = { left: padLeft, top: padTop, width: pw, height: ph };

    const xOf = (i) => padLeft + (i / (n - 1)) * pw;
    const yOf = (v) => padTop + (1 - (v - yMin) / (yMax - yMin)) * ph;

    // ---- horizontal grid + y labels (labels a price pill would cover are skipped) ----
    const pillYs = [yOf(last.c)];
    if (state.hoverIdx !== null && state.hoverIdx >= 0 && state.hoverIdx < n && !state.drag) {
      pillYs.push(yOf(visibleBars[state.hoverIdx].c));
    }
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    yTicks.ticks.forEach((v, k) => {
      const yy = Math.round(yOf(v)) + 0.5;
      ctx.save();
      ctx.strokeStyle = gridColor;
      ctx.lineWidth = 1;
      ctx.setLineDash([2, 4]);
      ctx.beginPath();
      ctx.moveTo(padLeft, yy);
      ctx.lineTo(padLeft + pw, yy);
      ctx.stroke();
      ctx.restore();
      if (pillYs.some((py) => Math.abs(py - yy) < 14)) return;
      ctx.fillStyle = mutedColor;
      ctx.fillText(yLabels[k], padLeft - 8, yy);
    });

    // ---- x ticks on calendar boundaries ----
    const spanDays = Math.max(1, dayNumber(last.d) - dayNumber(first.d));
    const target = Math.max(2, Math.floor(pw / 88));
    const [unit, size] = (X_STEPS.find(([, , days]) => spanDays / days <= target) || X_STEPS[X_STEPS.length - 1]);
    ctx.textAlign = "center";
    ctx.textBaseline = "top";
    let lastRight = -Infinity;
    for (let i = 1; i < n; i++) {
      if (xBucket(visibleBars[i].d, unit, size) === xBucket(visibleBars[i - 1].d, unit, size)) continue;
      const xx = Math.round(xOf(i)) + 0.5;
      const text = xLabel(visibleBars[i].d, unit);
      const tw = ctx.measureText(text).width;
      if (xx - tw / 2 < lastRight + 10 || xx + tw / 2 > w - 2) continue;
      ctx.save();
      ctx.strokeStyle = gridColor;
      ctx.globalAlpha = 0.55;
      ctx.beginPath();
      ctx.moveTo(xx, padTop);
      ctx.lineTo(xx, padTop + ph);
      ctx.stroke();
      ctx.restore();
      ctx.fillStyle = mutedColor;
      ctx.fillText(text, xx, padTop + ph + 8);
      lastRight = xx + tw / 2;
    }

    const isUp = last.c >= first.c;
    const lineColor = isUp ? posColor : negColor;

    // ---- gradient area, clipped to the plot ----
    ctx.save();
    ctx.beginPath();
    ctx.rect(padLeft, padTop, pw, ph);
    ctx.clip();
    const grad = ctx.createLinearGradient(0, yOf(maxVal), 0, padTop + ph);
    grad.addColorStop(0, hexToRgba(lineColor, 0.30));
    grad.addColorStop(0.7, hexToRgba(lineColor, 0.06));
    grad.addColorStop(1, hexToRgba(lineColor, 0));
    ctx.beginPath();
    ctx.moveTo(xOf(0), padTop + ph);
    for (let i = 0; i < n; i++) ctx.lineTo(xOf(i), yOf(visibleBars[i].c));
    ctx.lineTo(xOf(n - 1), padTop + ph);
    ctx.closePath();
    ctx.fillStyle = grad;
    ctx.fill();

    // ---- weekly EMAs under the price line ----
    const thin = n > 600;
    const drawOverlay = (key, color, dash) => {
      ctx.save();
      ctx.strokeStyle = color;
      ctx.globalAlpha = thin ? 0.7 : 0.9;
      ctx.lineWidth = thin ? 1 : 1.3;
      ctx.setLineDash(dash);
      ctx.beginPath();
      let started = false;
      for (let i = 0; i < n; i++) {
        const val = visibleBars[i][key];
        if (val === null || val === undefined) { started = false; continue; }
        if (!started) { ctx.moveTo(xOf(i), yOf(val)); started = true; } else ctx.lineTo(xOf(i), yOf(val));
      }
      ctx.stroke();
      ctx.restore();
    };
    if (state.showEma200) drawOverlay("ema200", EMA200_COLOR, [5, 3]);
    if (state.showEma50) drawOverlay("ema50", EMA50_COLOR, [1.5, 2.5]);

    // ---- price line ----
    ctx.beginPath();
    for (let i = 0; i < n; i++) {
      if (i === 0) ctx.moveTo(xOf(i), yOf(visibleBars[i].c));
      else ctx.lineTo(xOf(i), yOf(visibleBars[i].c));
    }
    ctx.strokeStyle = lineColor;
    ctx.lineWidth = n > 600 ? 1.5 : 2;
    ctx.lineJoin = "round";
    ctx.lineCap = "round";
    ctx.stroke();
    ctx.restore(); // end clip

    // ---- start / end markers + last-price line and axis pill ----
    ctx.beginPath();
    ctx.arc(xOf(0), yOf(first.c), 2.5, 0, Math.PI * 2);
    ctx.fillStyle = hexToRgba(lineColor, 0.6);
    ctx.fill();

    const ly = yOf(last.c);
    ctx.save();
    ctx.strokeStyle = hexToRgba(lineColor, 0.45);
    ctx.setLineDash([3, 3]);
    ctx.beginPath();
    ctx.moveTo(padLeft, Math.round(ly) + 0.5);
    ctx.lineTo(xOf(n - 1), Math.round(ly) + 0.5);
    ctx.stroke();
    ctx.restore();
    ctx.beginPath();
    ctx.arc(xOf(n - 1), ly, 7, 0, Math.PI * 2);
    ctx.fillStyle = hexToRgba(lineColor, 0.18);
    ctx.fill();
    ctx.beginPath();
    ctx.arc(xOf(n - 1), ly, 3.5, 0, Math.PI * 2);
    ctx.fillStyle = lineColor;
    ctx.fill();
    ctx.font = `700 10.5px ${MONO}`;
    pill(ctx, lastText, 2, ly, padLeft - 6, 17, lineColor, "#fff");

    // ---- hover crosshair, axis pill and tooltip ----
    if (state.hoverIdx !== null && state.hoverIdx >= 0 && state.hoverIdx < n && !state.drag) {
      const i = state.hoverIdx;
      const b = visibleBars[i];
      const hx = xOf(i);
      const hy = yOf(b.c);

      ctx.save();
      ctx.strokeStyle = mutedColor;
      ctx.globalAlpha = 0.8;
      ctx.lineWidth = 1;
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(Math.round(hx) + 0.5, padTop);
      ctx.lineTo(Math.round(hx) + 0.5, padTop + ph);
      ctx.moveTo(padLeft, Math.round(hy) + 0.5);
      ctx.lineTo(padLeft + pw, Math.round(hy) + 0.5);
      ctx.stroke();
      ctx.restore();

      ctx.beginPath();
      ctx.arc(hx, hy, 4.5, 0, Math.PI * 2);
      ctx.fillStyle = titleColor;
      ctx.fill();
      ctx.strokeStyle = lineColor;
      ctx.lineWidth = 2;
      ctx.stroke();

      ctx.font = `700 10.5px ${MONO}`;
      pill(ctx, fmtPrice(b.c, isNav), 2, hy, padLeft - 6, 17, titleColor, surfaceBg);

      const g = tfStart + visStart + i; // index in state.bars
      const prev = g > 0 ? state.bars[g - 1] : null;
      const rows = [[fmtDate(b.d, "full"), null, mutedColor]];
      rows.push(["Close", fmtPrice(b.c, isNav), titleColor]);
      if (prev && prev.c > 0) {
        const p = fmtPct(b.c / prev.c - 1);
        rows.push(["Day", p.text, p.cls === "pos" ? posColor : p.cls === "neg" ? negColor : mutedColor]);
      }
      if (first.c > 0 && i > 0) {
        const p = fmtPct(b.c / first.c - 1);
        rows.push([`Since ${fmtDate(first.d, "short")}`, p.text,
          p.cls === "pos" ? posColor : p.cls === "neg" ? negColor : mutedColor]);
      }
      if (state.showEma50 && b.ema50 !== null) rows.push(["50W EMA", fmtPrice(b.ema50, isNav), EMA50_COLOR]);
      if (state.showEma200 && b.ema200 !== null) rows.push(["200W EMA", fmtPrice(b.ema200, isNav), EMA200_COLOR]);

      ctx.font = `600 11px ${MONO}`;
      const lineH = 16;
      const labW = Math.max(...rows.slice(1).map(([l]) => ctx.measureText(l).width), 0);
      const valW = Math.max(...rows.slice(1).map(([, v]) => ctx.measureText(v || "").width), 0);
      const boxW = Math.max(ctx.measureText(rows[0][0]).width, labW + 14 + valW) + 20;
      const boxH = rows.length * lineH + 12;
      let bx = hx + 14;
      if (bx + boxW > padLeft + pw) bx = hx - boxW - 14;
      if (bx < padLeft + 2) bx = padLeft + 2;
      let by = padTop + 6;
      if (hy < padTop + boxH + 16 && hx - boxW - 14 < padLeft) by = padTop + ph - boxH - 6;

      ctx.save();
      ctx.shadowColor = "rgba(0, 0, 0, 0.25)";
      ctx.shadowBlur = 12;
      ctx.fillStyle = surfaceBg;
      ctx.beginPath();
      ctx.roundRect(bx, by, boxW, boxH, 8);
      ctx.fill();
      ctx.shadowBlur = 0;
      ctx.strokeStyle = borderCol;
      ctx.lineWidth = 1;
      ctx.stroke();
      ctx.textBaseline = "top";
      rows.forEach(([label, value, color], k) => {
        const ty = by + 7 + k * lineH;
        ctx.textAlign = "left";
        ctx.fillStyle = k === 0 ? titleColor : mutedColor;
        ctx.fillText(label, bx + 10, ty);
        if (value !== null) {
          ctx.textAlign = "right";
          ctx.fillStyle = color;
          ctx.fillText(value, bx + boxW - 10, ty);
        }
      });
      ctx.restore();
    }
  }

  // ---------- interaction ----------
  function plotFrac(clientX) {
    const rect = canvas.getBoundingClientRect();
    return Math.max(0, Math.min(1, (clientX - rect.left - plotBox.left) / plotBox.width));
  }

  function handlePointer(clientX) {
    if (!plotBox || visibleBars.length < 2) return;
    const idx = Math.round(plotFrac(clientX) * (visibleBars.length - 1));
    if (idx !== state.hoverIdx) {
      state.hoverIdx = idx;
      draw();
    }
  }

  function setView(v0, v1) {
    const last = tfBars.length - 1;
    const span = v1 - v0;
    if (span >= last - 0.5) { state.view = null; return; }
    if (v0 < 0) { v1 -= v0; v0 = 0; }
    if (v1 > last) { v0 -= v1 - last; v1 = last; }
    state.view = { v0: Math.max(0, v0), v1: Math.min(last, v1) };
  }

  canvas.addEventListener("wheel", (e) => {
    if (!plotBox || tfBars.length <= MIN_VIEW_BARS + 1) return;
    const last = tfBars.length - 1;
    const cur = state.view || { v0: 0, v1: last };
    const span = cur.v1 - cur.v0;
    const factor = Math.exp(Math.max(-0.4, Math.min(0.4, e.deltaY * 0.002)));
    if (factor > 1 && !state.view) return; // fully zoomed out: let the panel scroll
    e.preventDefault();
    const newSpan = Math.max(MIN_VIEW_BARS, Math.min(last, span * factor));
    const frac = plotFrac(e.clientX);
    const anchor = cur.v0 + frac * span;
    setView(anchor - frac * newSpan, anchor - frac * newSpan + newSpan);
    state.hoverIdx = null;
    draw();
  }, { passive: false });

  canvas.addEventListener("mousedown", (e) => {
    if (e.button !== 0 || !state.view) return;
    state.drag = { x: e.clientX, v0: state.view.v0, v1: state.view.v1 };
    e.preventDefault();
    draw();
  });

  window.addEventListener("mousemove", (e) => {
    if (!state.drag || !plotBox) return;
    const span = state.drag.v1 - state.drag.v0;
    const shift = -((e.clientX - state.drag.x) / plotBox.width) * span;
    setView(state.drag.v0 + shift, state.drag.v1 + shift);
    draw();
  });

  window.addEventListener("mouseup", () => {
    if (!state.drag) return;
    state.drag = null;
    draw();
  });

  canvas.addEventListener("dblclick", () => {
    if (!state.view) return;
    resetView();
    draw();
  });

  canvas.addEventListener("mousemove", (e) => { if (!state.drag) handlePointer(e.clientX); });
  canvas.addEventListener("mouseleave", () => {
    if (state.hoverIdx !== null) { state.hoverIdx = null; draw(); }
  });
  canvas.addEventListener("touchmove", (e) => {
    if (e.touches && e.touches[0]) handlePointer(e.touches[0].clientX);
  }, { passive: true });
  canvas.addEventListener("touchend", () => {
    if (state.hoverIdx !== null) { state.hoverIdx = null; draw(); }
  });

  if (typeof ResizeObserver !== "undefined") {
    new ResizeObserver(() => draw()).observe(canvasWrap);
  }
  if (typeof MutationObserver !== "undefined") {
    new MutationObserver(() => draw()).observe(document.body, { attributes: true, attributeFilter: ["class"] });
  }

  async function load(indexId) {
    state.indexId = indexId;
    resetView();
    state.error = null;
    state.loading = true;
    state.bars = [];
    const seq = ++state.reqSeq;
    draw();
    try {
      const res = await fetch(`/api/history?id=${encodeURIComponent(indexId)}`);
      if (!res.ok) throw new Error(`Could not load chart (${res.status})`);
      const data = await res.json();
      if (seq !== state.reqSeq) return;
      state.source = data.source || "kite";
      state.bars = (data.bars || []).map(([d, o, c]) => ({ d, o, c, ema50: null, ema200: null }));
      recomputeDmas();
      state.loading = false;
      draw();
    } catch (e) {
      if (seq !== state.reqSeq) return;
      state.loading = false;
      state.error = e.message || "Could not load chart data.";
      draw();
    }
  }

  function updateLive(indexId, latestPrice, isoDate) {
    if (state.indexId !== indexId || state.loading || !state.bars.length) return;
    if (latestPrice === null || latestPrice === undefined || Number.isNaN(latestPrice)) return;
    const last = state.bars[state.bars.length - 1];
    if (!isoDate || last.d === isoDate) {
      last.c = latestPrice;
    } else if (isoDate > last.d) {
      state.bars.push({ d: isoDate, o: latestPrice, c: latestPrice, ema50: null, ema200: null });
    }
    recomputeDmas();
    if (!state.drag) draw();
  }

  return { load, updateLive, redraw: draw };
}

export function initIndexPanel({ getScreener, getTri, renderBody = null }) {
  const $ = (id) => document.getElementById(id);
  const chart = createChartPanel($("panelChart"));
  let panelId = null;
  let panelTrigger = null;

  function fillTri(tri, asOf) {
    const wrap = $("panelTriWrap");
    const keys = ["1M", "3M", "6M", "1Y", "2Y", "3Y", "5Y", "7Y", "10Y", "15Y"].filter(
      (k) => tri && Object.prototype.hasOwnProperty.call(tri, k),
    );
    if (!keys.length) {
      wrap.hidden = true;
      return;
    }
    wrap.hidden = false;
    $("panelTriAsOf").textContent = asOf ? `As of ${asOf}` : "";
    $("panelTriReturns").replaceChildren(...keys.map((k) => {
      const v = fmtPct(tri[k]);
      return el("div", { class: "stat" }, el("span", { class: "stat-label", text: k }),
        el("span", { class: `stat-value ${v.cls}`, text: v.text }));
    }));
  }

  function fmtRatio(v, suffix = "") {
    return v === null || v === undefined ? "—" : `${Number(v).toFixed(2)}${suffix}`;
  }

  // P/E, P/B, dividend yield from NSE's daily closing file (equity indices only).
  async function fillValuation(id) {
    const wrap = $("panelValWrap");
    wrap.hidden = true;
    let v = null;
    try {
      const res = await fetch(`/api/valuation?id=${encodeURIComponent(id)}`);
      if (res.ok) v = await res.json();
    } catch { /* offline: leave the section hidden */ }
    if (panelId !== id || !v || [v.pe, v.pb, v.dy].every((x) => x === null || x === undefined)) return;
    $("panelValAsOf").textContent = v.as_of ? `NSE · as of ${v.as_of}` : "";
    $("panelVal").replaceChildren(...[["P/E", fmtRatio(v.pe)], ["P/B", fmtRatio(v.pb)],
      ["Div Yield", fmtRatio(v.dy, "%")]].map(([label, text]) => el("div", { class: "stat" },
      el("span", { class: "stat-label", text: label }),
      el("span", { class: "stat-value mono", text })))); // neutral colour: not a gain or loss
    wrap.hidden = false;
  }

  function open(id, trigger) {
    const s = getScreener();
    const row = s && s.getRow(id);
    if (!row) return;
    panelId = id;
    panelTrigger = trigger;
    $("panelTitle").textContent = row.name;
    $("panelCategory").textContent = row.category;
    const triInfo = getTri(id, s);
    fillTri(triInfo.tri, triInfo.asOf);
    if (renderBody) {
      $("panelBody").replaceChildren(...renderBody(id, row));
    } else {
      $("panelBody").replaceChildren();
    }
    $("panel").hidden = false;
    $("backdrop").hidden = false;
    chart.load(id);
    fillValuation(id);
    $("panelClose").focus();
  }

  function close() {
    if (panelId === null) return;
    $("panel").hidden = true;
    $("backdrop").hidden = true;
    const id = panelId;
    panelId = null;
    let target = panelTrigger;
    if (!target || !document.contains(target)) target = document.querySelector('tr[data-id="' + CSS.escape(id) + '"]');
    panelTrigger = null;
    if (target) target.focus();
  }

  function onRowUpdate(row) {
    if (row.id !== panelId) return;
    chart.updateLive(row.id, row.latest, row.as_of);
  }

  $("panelClose").addEventListener("click", close);
  $("backdrop").addEventListener("click", close);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") close(); });

  return { open, close, onRowUpdate };
}
