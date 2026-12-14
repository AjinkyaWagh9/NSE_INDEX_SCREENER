import { initEmaAlerts } from "/static/alerts_ui.js";
import { createScreener, el, initTheme } from "/static/app.js";
import { initIndexPanel } from "/static/chart.js";

initTheme();
let screener = null;
const panel = initIndexPanel({
  getScreener: () => screener,
  getTri: (id, s) => {
    const triRow = s && s.getTriRow(id);
    return { tri: triRow ? triRow.returns : null, asOf: s && s.getTriAsOf() };
  },
  renderBody: (id, row) => {
    const notes = [el("p", { text: row.note || "PRI returns from Kite (excluding dividends)." })];
    return [el("div", { class: "panel-footer" }, ...notes)];
  },
});
const emaAlerts = initEmaAlerts({ getScreener: () => screener, onSelectIndex: panel.open });
screener = createScreener({ mount: document.getElementById("screener"), onRowClick: panel.open });
screener.onUpdate(panel.onRowUpdate);
emaAlerts.bindScreener(screener);
