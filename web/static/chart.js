// Interactive Canvas 2D historical chart for the index side panel (CSP-safe, no inline styles).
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

function parseIsoDate(iso) {
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d));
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
  if (mode === "year") return String(yr);
  return `${d} ${mon} ${yr}`;
}

function fmtPrice(val, isNav) {
  if (val === null || val === undefined || Number.isNaN(val)) return "—";
  const dec = isNav || Math.abs(val) < 200 ? 2 : 0;
  const s = val.toLocaleString("en-IN", { minimumFractionDigits: dec, maximumFractionDigits: dec });
  return isNav ? `₹${s}` : s;
}

function rollingMean(values, window) {
  const out = new Array(values.length).fill(null);
  let sum = 0;
  for (let i = 0; i < values.length; i++) {
    sum += values[i];
    if (i >= window) sum -= values[i - window];
    if (i >= window - 1) out[i] = sum / window;
  }
  return out;
}

function cssVar(style, name, fallback) {
  return style.getPropertyValue(name).trim() || fallback;
}

export function createChartPanel(mount) {
  const state = {
    indexId: null,
    source: "kite",
    bars: [],       // [{ d, o, c, dma10, dma21 }]
    tf: "1Y",
    showDma10: true,
    showDma21: true,
    hoverIdx: null,
    loading: false,
    error: null,
    reqSeq: 0,
  };

  const priceEl = el("span", { class: "chart-price mono", text: "—" });
  const chgBadge = el("span", { class: "chart-chg muted", text: "—" });
  const rangeNote = el("span", { class: "chart-range muted small" });

  const tfButtons = TIMEFRAMES.map(([label]) => el("button", {
    class: "tf-btn", type: "button", "data-tf": label, text: label,
    onclick: () => { state.tf = label; state.hoverIdx = null; draw(); },
  }));

  const dma10Btn = el("button", {
    class: "dma-btn active", type: "button",
    onclick: () => { state.showDma10 = !state.showDma10; dma10Btn.classList.toggle("active", state.showDma10); draw(); },
  }, el("span", { class: "dma-dot dma-dot-10" }), "10 DMA");

  const dma21Btn = el("button", {
    class: "dma-btn active", type: "button",
    onclick: () => { state.showDma21 = !state.showDma21; dma21Btn.classList.toggle("active", state.showDma21); draw(); },
  }, el("span", { class: "dma-dot dma-dot-21" }), "21 DMA");

  const canvas = el("canvas", { class: "chart-canvas" });
  const overlayMsg = el("div", { class: "chart-overlay-msg", hidden: true });
  const canvasWrap = el("div", { class: "chart-canvas-wrap" }, canvas, overlayMsg);

  mount.replaceChildren(
    el("div", { class: "chart-card" },
      el("div", { class: "chart-head" },
        el("div", { class: "chart-price-row" }, priceEl, chgBadge),
        el("div", { class: "chart-dma-row" }, dma10Btn, dma21Btn)),
      el("div", { class: "chart-tf-row" },
        el("div", { class: "chart-tfs" }, ...tfButtons),
        rangeNote),
      canvasWrap),
  );

  let visibleBars = [];
  let plotBox = null;

  function recomputeDmas() {
    const closes = state.bars.map((b) => b.c);
    const d10 = rollingMean(closes, 10);
    const d21 = rollingMean(closes, 21);
    for (let i = 0; i < state.bars.length; i++) {
      state.bars[i].dma10 = d10[i];
      state.bars[i].dma21 = d21[i];
    }
  }

  function sliceBars() {
    if (!state.bars.length) return [];
    const entry = TIMEFRAMES.find(([lbl]) => lbl === state.tf);
    const months = entry ? entry[1] : 12;
    if (months === null) return state.bars;
    const cutoff = shiftMonthsIso(state.bars[state.bars.length - 1].d, months);
    let idx = 0;
    while (idx < state.bars.length && state.bars[idx].d < cutoff) idx++;
    // Include one anchor bar on or before the cutoff when available
    if (idx > 0) idx -= 1;
    const sliced = state.bars.slice(idx);
    return sliced.length >= 2 ? sliced : state.bars;
  }

  function updateSummary(slice) {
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
    chgBadge.textContent = `${f.text} (${state.tf})`;
    chgBadge.className = `chart-chg ${f.cls}`;
    rangeNote.textContent = `${fmtDate(first.d, "full")} – ${fmtDate(last.d, "full")}`;
  }

  function setOverlay(msg) {
    if (msg) {
      overlayMsg.textContent = msg;
      overlayMsg.hidden = false;
    } else {
      overlayMsg.textContent = "";
      overlayMsg.hidden = true;
    }
  }

  function draw() {
    for (const b of tfButtons) {
      b.classList.toggle("active", b.dataset.tf === state.tf);
    }

    if (state.loading) {
      setOverlay("Loading historical chart…");
      visibleBars = [];
      clearCanvas();
      return;
    }
    if (state.error) {
      updateSummary([]);
      setOverlay(state.error);
      visibleBars = [];
      clearCanvas();
      return;
    }

    visibleBars = sliceBars();
    updateSummary(visibleBars);

    if (visibleBars.length < 2) {
      setOverlay("Not enough historical bars to plot a chart yet.");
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
    const isLight = document.body.classList.contains("light-mode");
    const posColor = cssVar(cs, "--color-pos", "#22c55e");
    const negColor = cssVar(cs, "--color-neg", "#ef4444");
    const mutedColor = cssVar(cs, "--text-muted", "#8b949e");
    const titleColor = cssVar(cs, "--text-title", "#f8fafc");
    const gridColor = cssVar(cs, "--border-cell", "#252a36");
    const surfaceBg = cssVar(cs, "--bg-panel", "#161820");
    const borderCol = cssVar(cs, "--border-panel", "#2a2f3d");

    const isNav = state.source === "amfi";
    const n = visibleBars.length;
    let minVal = Infinity;
    let maxVal = -Infinity;
    for (const b of visibleBars) {
      if (b.c < minVal) minVal = b.c;
      if (b.c > maxVal) maxVal = b.c;
      if (state.showDma10 && b.dma10 !== null) {
        if (b.dma10 < minVal) minVal = b.dma10;
        if (b.dma10 > maxVal) maxVal = b.dma10;
      }
      if (state.showDma21 && b.dma21 !== null) {
        if (b.dma21 < minVal) minVal = b.dma21;
        if (b.dma21 > maxVal) maxVal = b.dma21;
      }
    }
    const span = Math.max(maxVal - minVal, Math.abs(maxVal) * 0.01, 1e-6);
    const yMin = Math.max(0, minVal - span * 0.08);
    const yMax = maxVal + span * 0.08;

    const padLeft = isNav ? 54 : 58;
    const padRight = 10;
    const padTop = 12;
    const padBottom = 24;
    const pw = Math.max(10, w - padLeft - padRight);
    const ph = Math.max(10, h - padTop - padBottom);
    plotBox = { left: padLeft, top: padTop, width: pw, height: ph, right: padLeft + pw, bottom: padTop + ph };

    const xOf = (i) => padLeft + (i / (n - 1)) * pw;
    const yOf = (v) => padTop + (1 - (v - yMin) / (yMax - yMin)) * ph;

    // Horizontal grid & Y labels
    ctx.font = "600 10px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace";
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    const gridRows = 4;
    for (let g = 0; g <= gridRows; g++) {
      const frac = g / gridRows;
      const val = yMax - frac * (yMax - yMin);
      const yy = padTop + frac * ph;
      ctx.save();
      ctx.strokeStyle = gridColor;
      ctx.lineWidth = 1;
      ctx.setLineDash([2, 3]);
      ctx.beginPath();
      ctx.moveTo(padLeft, yy);
      ctx.lineTo(padLeft + pw, yy);
      ctx.stroke();
      ctx.restore();
      ctx.fillStyle = mutedColor;
      ctx.fillText(fmtPrice(val, isNav), padLeft - 6, yy);
    }

    // X-axis date ticks
    const dateMode = (state.tf === "1M" || state.tf === "3M") ? "short"
      : (state.tf === "6M" || state.tf === "1Y") ? "month" : "year";
    ctx.textAlign = "center";
    ctx.textBaseline = "top";
    ctx.fillStyle = mutedColor;
    const tickCount = Math.min(5, n);
    let lastLabelX = -100;
    for (let t = 0; t < tickCount; t++) {
      const idx = Math.round((t * (n - 1)) / Math.max(1, tickCount - 1));
      const xx = xOf(idx);
      if (xx - lastLabelX < 44 && t !== tickCount - 1) continue;
      if (t === 0) ctx.textAlign = "left";
      else if (t === tickCount - 1) ctx.textAlign = "right";
      else ctx.textAlign = "center";
      ctx.fillText(fmtDate(visibleBars[idx].d, dateMode), xx, padTop + ph + 7);
      lastLabelX = xx;
    }

    const isUp = visibleBars[n - 1].c >= visibleBars[0].c;
    const lineColor = isUp ? posColor : negColor;

    // Gradient area fill
    const grad = ctx.createLinearGradient(0, padTop, 0, padTop + ph);
    if (isUp) {
      grad.addColorStop(0, isLight ? "rgba(22, 163, 74, 0.28)" : "rgba(34, 197, 94, 0.32)");
      grad.addColorStop(1, isLight ? "rgba(22, 163, 74, 0.0)" : "rgba(34, 197, 94, 0.0)");
    } else {
      grad.addColorStop(0, isLight ? "rgba(220, 38, 38, 0.28)" : "rgba(239, 68, 68, 0.32)");
      grad.addColorStop(1, isLight ? "rgba(220, 38, 38, 0.0)" : "rgba(239, 68, 68, 0.0)");
    }

    ctx.beginPath();
    ctx.moveTo(xOf(0), padTop + ph);
    for (let i = 0; i < n; i++) ctx.lineTo(xOf(i), yOf(visibleBars[i].c));
    ctx.lineTo(xOf(n - 1), padTop + ph);
    ctx.closePath();
    ctx.fillStyle = grad;
    ctx.fill();

    // Main price curve
    ctx.beginPath();
    for (let i = 0; i < n; i++) {
      const xx = xOf(i);
      const yy = yOf(visibleBars[i].c);
      if (i === 0) ctx.moveTo(xx, yy);
      else ctx.lineTo(xx, yy);
    }
    ctx.strokeStyle = lineColor;
    ctx.lineWidth = 2;
    ctx.lineJoin = "round";
    ctx.stroke();

    // Optional DMA overlays
    const drawOverlay = (key, color, dash) => {
      ctx.save();
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.25;
      ctx.setLineDash(dash);
      ctx.beginPath();
      let started = false;
      for (let i = 0; i < n; i++) {
        const val = visibleBars[i][key];
        if (val === null || val === undefined) { started = false; continue; }
        const xx = xOf(i);
        const yy = yOf(val);
        if (!started) { ctx.moveTo(xx, yy); started = true; }
        else ctx.lineTo(xx, yy);
      }
      ctx.stroke();
      ctx.restore();
    };
    if (state.showDma10) drawOverlay("dma10", "#f59e0b", [2, 3]);
    if (state.showDma21) drawOverlay("dma21", "#a855f7", [5, 3]);

    // End dot
    ctx.beginPath();
    ctx.arc(xOf(n - 1), yOf(visibleBars[n - 1].c), 3.5, 0, Math.PI * 2);
    ctx.fillStyle = lineColor;
    ctx.fill();

    // Hover crosshair & tooltip
    if (state.hoverIdx !== null && state.hoverIdx >= 0 && state.hoverIdx < n) {
      const i = state.hoverIdx;
      const b = visibleBars[i];
      const hx = xOf(i);
      const hy = yOf(b.c);

      ctx.save();
      ctx.strokeStyle = mutedColor;
      ctx.lineWidth = 1;
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(hx, padTop);
      ctx.lineTo(hx, padTop + ph);
      ctx.stroke();
      ctx.restore();

      ctx.beginPath();
      ctx.arc(hx, hy, 4.5, 0, Math.PI * 2);
      ctx.fillStyle = titleColor;
      ctx.fill();
      ctx.strokeStyle = lineColor;
      ctx.lineWidth = 2;
      ctx.stroke();

      const tfRet = visibleBars[0].c > 0 ? fmtPct((b.c / visibleBars[0].c) - 1).text : "—";
      const lines = [
        fmtDate(b.d, "full"),
        `Close: ${fmtPrice(b.c, isNav)} (${tfRet})`,
      ];
      if (b.o !== null && b.o !== undefined) lines.push(`Open:  ${fmtPrice(b.o, isNav)}`);
      if (state.showDma10 && b.dma10 !== null) lines.push(`10 DMA: ${fmtPrice(b.dma10, isNav)}`);
      if (state.showDma21 && b.dma21 !== null) lines.push(`21 DMA: ${fmtPrice(b.dma21, isNav)}`);

      ctx.font = "600 11px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace";
      const boxW = Math.max(...lines.map((ln) => ctx.measureText(ln).width)) + 16;
      const lineH = 15;
      const boxH = lines.length * lineH + 10;
      let bx = hx + 12;
      if (bx + boxW > padLeft + pw) bx = hx - boxW - 12;
      if (bx < padLeft) bx = padLeft + 2;
      let by = hy - boxH / 2;
      if (by < padTop + 2) by = padTop + 2;
      if (by + boxH > padTop + ph - 2) by = padTop + ph - boxH - 2;

      ctx.save();
      ctx.fillStyle = surfaceBg;
      ctx.strokeStyle = borderCol;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.roundRect(bx, by, boxW, boxH, 6);
      ctx.fill();
      ctx.stroke();

      ctx.textAlign = "left";
      ctx.textBaseline = "top";
      lines.forEach((ln, idx) => {
        ctx.fillStyle = idx === 0 ? mutedColor : titleColor;
        ctx.fillText(ln, bx + 8, by + 6 + idx * lineH);
      });
      ctx.restore();
    }
  }

  function clearCanvas() {
    const ctx = canvas.getContext("2d");
    if (ctx) ctx.clearRect(0, 0, canvas.width, canvas.height);
  }

  function handlePointer(clientX) {
    if (!plotBox || visibleBars.length < 2) return;
    const rect = canvas.getBoundingClientRect();
    const x = clientX - rect.left;
    const frac = Math.max(0, Math.min(1, (x - plotBox.left) / plotBox.width));
    const idx = Math.round(frac * (visibleBars.length - 1));
    if (idx !== state.hoverIdx) {
      state.hoverIdx = idx;
      draw();
    }
  }

  canvas.addEventListener("mousemove", (e) => handlePointer(e.clientX));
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
    state.hoverIdx = null;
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
      state.bars = (data.bars || []).map(([d, o, c]) => ({ d, o, c, dma10: null, dma21: null }));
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
      state.bars.push({ d: isoDate, o: latestPrice, c: latestPrice, dma10: null, dma21: null });
    }
    recomputeDmas();
    draw();
  }

  return { load, updateLive, redraw: draw };
}

export function initIndexPanel({ getScreener, getTri, renderBody = null }) {
  const $ = (id) => document.getElementById(id);
  const chart = createChartPanel($("panelChart"));
  let panelId = null;
  let panelTrigger = null;

  function fillPri(row) {
    const items = [["1D", "day"], ["1Y", "1Y"], ["5Y", "5Y"], ["7Y", "7Y"], ["10Y", "10Y"], ["15Y", "15Y"]];
    $("panelReturns").replaceChildren(...items.map(([label, key]) => {
      const v = fmtPct(row.returns ? row.returns[key] : null);
      return el("div", { class: "stat" }, el("span", { class: "stat-label", text: label }),
        el("span", { class: `stat-value ${v.cls}`, text: v.text }));
    }));
  }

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

  function open(id, trigger) {
    const s = getScreener();
    const row = s && s.getRow(id);
    if (!row) return;
    panelId = id;
    panelTrigger = trigger;
    $("panelTitle").textContent = row.name;
    $("panelCategory").textContent = row.category;
    fillPri(row);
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
    fillPri(row);
    chart.updateLive(row.id, row.latest, row.as_of);
  }

  $("panelClose").addEventListener("click", close);
  $("backdrop").addEventListener("click", close);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") close(); });

  return { open, close, onRowUpdate };
}
