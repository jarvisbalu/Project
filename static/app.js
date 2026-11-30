/* Dashboard UI. Plain JavaScript, no build step, no external libraries (works offline).
   All data is inserted with textContent, never innerHTML, so CSV contents cannot inject markup. */
"use strict";

const SVG_NS = "http://www.w3.org/2000/svg";
const view = document.getElementById("view");

/* ---------- tiny DOM helpers ---------- */
function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  build(el, attrs, kids);
  return el;
}
function s(tag, attrs, ...kids) {
  const el = document.createElementNS(SVG_NS, tag);
  build(el, attrs, kids);
  return el;
}
function build(el, attrs, kids) {
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.setAttribute("class", v);
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
}

/* ---------- formatting ---------- */
const inr = (n) => "₹" + Math.round(n).toLocaleString("en-IN");
const inrL = (n) => (n >= 1e5 ? "₹" + (n / 1e5).toFixed(2) + "L" : inr(n));
const pct = (n, d = 1) => Number(n).toFixed(d) + "%";
const dt = (iso) => iso ? new Date(iso).toLocaleString("en-IN", { day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", hour12: true }) : "–";
const dOnly = (iso) => iso ? new Date(iso).toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "numeric" }) : "–";
const tOnly = (iso) => iso ? new Date(iso).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", hour12: true }) : "";
const COLORS = ["#2563eb", "#f59e0b", "#a855f7", "#10b981", "#94a3b8", "#14b8a6", "#ef4444", "#64748b"];

async function api(path, opts) {
  const r = await fetch(path, opts);
  let body = null;
  try { body = await r.json(); } catch (_) { /* no body */ }
  if (r.status === 401 && !path.startsWith("/api/auth/login") && !path.startsWith("/api/auth/register")) { showAuth(); throw new Error("Please sign in."); }
  if (!r.ok) throw new Error((body && typeof body.detail === "string" && body.detail) || `Request failed (${r.status})`);
  return body;
}

/* ---------- charts (inline SVG) ---------- */
function donut(assets, total) {
  const size = 170, r = 62, sw = 24, C = 2 * Math.PI * r;
  const svg = s("svg", { viewBox: `0 0 ${size} ${size}`, width: size, height: size, role: "img", "aria-label": "Asset allocation donut chart" });
  svg.append(s("circle", { cx: size / 2, cy: size / 2, r, fill: "none", stroke: "#eef2f8", "stroke-width": sw }));
  let offset = 0;
  assets.forEach((a, i) => {
    const len = (a.pct / 100) * C;
    svg.append(s("circle", {
      cx: size / 2, cy: size / 2, r, fill: "none", stroke: COLORS[i % COLORS.length], "stroke-width": sw,
      "stroke-dasharray": `${len} ${C - len}`, "stroke-dashoffset": -offset,
      transform: `rotate(-90 ${size / 2} ${size / 2})`,
    }));
    offset += len;
  });
  svg.append(
    s("text", { x: size / 2, y: size / 2 - 2, "text-anchor": "middle", "font-size": 17, "font-weight": 700, fill: "#17233b" }, inrL(total)),
    s("text", { x: size / 2, y: size / 2 + 15, "text-anchor": "middle", "font-size": 11, fill: "#5d6b82" }, "Total Value"),
  );
  return svg;
}

function trendChart(trend) {
  const W = 380, H = 160, padL = 50, padR = 12, padT = 14, padB = 30;
  const svg = s("svg", { class: "chart", viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Portfolio value trend" });
  if (!trend.length) return svg;
  const vals = trend.map((t) => t.total_value);
  let lo = Math.min(...vals), hi = Math.max(...vals);
  if (lo === hi) { lo *= 0.98; hi *= 1.02; }
  const pad = (hi - lo) * 0.15; lo -= pad; hi += pad;
  const x = (i) => padL + (trend.length === 1 ? (W - padL - padR) / 2 : (i * (W - padL - padR)) / (trend.length - 1));
  const y = (v) => padT + (1 - (v - lo) / (hi - lo)) * (H - padT - padB);
  for (let k = 0; k < 3; k++) {
    const v = lo + ((hi - lo) * k) / 2, yy = y(v);
    svg.append(s("line", { x1: padL, x2: W - padR, y1: yy, y2: yy, stroke: "#e8edf5" }),
      s("text", { x: padL - 6, y: yy + 4, "text-anchor": "end", "font-size": 11, fill: "#5d6b82" }, inrL(v)));
  }
  if (trend.length > 1) {
    const pts = trend.map((t, i) => `${x(i)},${y(t.total_value)}`).join(" ");
    svg.append(s("polygon", { points: `${x(0)},${H - padB} ${pts} ${x(trend.length - 1)},${H - padB}`, fill: "#2563eb", opacity: 0.08 }),
      s("polyline", { points: pts, fill: "none", stroke: "#2563eb", "stroke-width": 2 }));
  }
  trend.forEach((t, i) => {
    svg.append(s("circle", { cx: x(i), cy: y(t.total_value), r: 4, fill: "#2563eb" }));
    if (trend.length <= 8 || i % 2 === 0 || i === trend.length - 1) {
      svg.append(s("text", { x: x(i), y: H - 8, "text-anchor": i === trend.length - 1 && trend.length > 1 ? "end" : "middle", "font-size": 11, fill: "#5d6b82" },
        new Date(t.executed_at).toLocaleDateString("en-IN", { day: "2-digit", month: "short" })));
    }
  });
  return svg;
}

function pairBars(latest, previous) {
  const names = latest.slice(0, 5).map((a) => a.asset_class);
  const prev = Object.fromEntries((previous || []).map((a) => [a.asset_class, a.pct]));
  const cur = Object.fromEntries(latest.map((a) => [a.asset_class, a.pct]));
  const W = 380, H = 170, padB = 28, padT = 20, bw = 20, gap = 6;
  const max = Math.max(...names.map((n) => Math.max(cur[n] || 0, prev[n] || 0)), 1);
  const svg = s("svg", { class: "chart", viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Latest versus previous allocation" });
  const slot = W / names.length;
  names.forEach((n, i) => {
    const cx = slot * i + slot / 2;
    [[cur[n] || 0, "#2563eb", -bw - gap / 2 + 0], [prev[n], "#bcd0f7", gap / 2]].forEach(([v, col, dx]) => {
      if (v === undefined) return;
      const bh = (v / max) * (H - padB - padT);
      svg.append(s("rect", { x: cx + dx, y: H - padB - bh, width: bw, height: bh, rx: 3, fill: col }),
        s("text", { x: cx + dx + bw / 2, y: H - padB - bh - 4, "text-anchor": "middle", "font-size": 10, fill: "#17233b" }, Math.round(v) + "%"));
    });
    svg.append(s("text", { x: cx, y: H - 8, "text-anchor": "middle", "font-size": 11, fill: "#5d6b82" }, n.length > 12 ? n.slice(0, 11) + "…" : n));
  });
  return svg;
}

/* ---------- reusable pieces ---------- */
const pill = (a) => h("span", { class: "pill " + a }, a);

function statCard(icon, label, value, sub, subClass) {
  return h("div", { class: "card stat" },
    h("div", { class: "ico" }, icon),
    h("div", null, h("div", { class: "lab" }, label), h("div", { class: "val" }, value), sub ? h("div", { class: "sub " + (subClass || "") }, sub) : null));
}

function barList(sectors, cap) {
  const max = Math.max(cap * 1.3, ...sectors.map((x) => x.pct));
  return h("div", { class: "bars" }, sectors.map((x) =>
    h("div", { class: "row" },
      h("span", null, x.sector),
      h("div", { class: "track", title: `Cap ${cap}%` },
        h("div", { class: "fill" + (x.pct > cap ? " over" : ""), style: `width:${(x.pct / max) * 100}%` }),
        h("div", { class: "cap", style: `left:${(cap / max) * 100}%` })),
      h("span", { class: "pc" }, pct(x.pct, 0)))));
}

function insightsList(items) {
  const mark = { good: "✓", warn: "!", info: "i" };
  return h("ul", { class: "insights" }, items.map((i) =>
    h("li", null, h("span", { class: "b " + i.level }, mark[i.level] || "i"), h("span", null, i.text))));
}

/* ---------- editable asset-class targets (saved per user; apply to the NEXT analysis only) ---------- */
function targetEditor(t, onDone) {
  const lo = h("input", { type: "number", step: "0.5", min: "0", max: "100", class: "tin", value: t.min == null ? "" : t.min, "aria-label": `${t.asset_class} minimum percent` });
  const hi = h("input", { type: "number", step: "0.5", min: "0", max: "100", class: "tin", value: t.max == null ? "" : t.max, "aria-label": `${t.asset_class} maximum percent` });
  const err = h("div", { class: "err", hidden: true });
  const save = h("button", { class: "btn sm", type: "submit" }, "Save");
  const cancel = h("button", { class: "btn sm ghost", type: "button" }, "Cancel");
  const reset = t.custom ? h("button", { class: "btn sm ghost", type: "button", title: `Back to ${t.default_min}–${t.default_max}%` }, "Reset to default") : null;
  const run = async (fn) => {
    err.hidden = true; save.disabled = true;
    try { await fn(); onDone(true); } catch (e) { err.textContent = e.message; err.hidden = false; save.disabled = false; }
  };
  const form = h("form", { class: "tedit" },
    h("div", { class: "trow" }, "Min", lo, "% – Max", hi, "%", save, cancel, reset), err,
    h("div", { class: "hint" }, "Applies to your next analysis. Saved reports keep the target they were made with."));
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    if (lo.value === "" || hi.value === "") { err.textContent = "Enter both a minimum and a maximum."; err.hidden = false; return; }
    run(() => api("/api/targets", { method: "PUT", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ asset_class: t.asset_class, min: Number(lo.value), max: Number(hi.value) }) }));
  });
  cancel.addEventListener("click", () => onDone(false));
  if (reset) reset.addEventListener("click", () => run(() => post("/api/targets/reset", { asset_class: t.asset_class })));
  setTimeout(() => lo.focus(), 0);
  return form;
}

/* ed = { targets: {class -> target row}, onSaved: fn } makes the Target cell of asset-class rows editable. */
function recTable(recs, ed) {
  const rows = recs.map((r) => {
    const t = ed && r.scope === "asset_class" ? ed.targets[r.name] : null;
    const next = t && t.min != null ? `${t.min}–${t.max}%` : null;
    const edit = t ? h("button", { class: "btn sm ghost", title: `Edit the target range for ${r.name}`, "aria-label": `Edit target for ${r.name}` }, "✎ Edit") : null;
    // h() skips null/false children, so build the cell with it (replaceChildren(null) would print the word "null").
    const tcell = h("td", { class: "num" }, r.target_text,
      next && next !== r.target_text ? h("div", { class: "hint" }, `next analysis: ${next}`) : null,
      edit ? h("div", null, edit) : null);
    const tr = h("tr", null,
      h("td", null, r.name),
      h("td", { class: "num" }, pct(r.current_pct)),
      tcell,
      h("td", null, pill(r.action)),
      h("td", { class: "num" }, r.amount === null || r.amount === undefined ? "–" : (r.amount < 0 ? "−" : "+") + inr(Math.abs(r.amount))),
      h("td", null, r.rationale));
    if (edit) {
      edit.addEventListener("click", () => {
        edit.disabled = true;
        // the editor opens as its own full-width row under the class, so the table columns keep their widths
        const er = h("tr", { class: "editrow" }, h("td", { colspan: "6" },
          targetEditor(t, (saved) => { if (saved) ed.onSaved(); else { er.remove(); edit.disabled = false; } })));
        tr.after(er);
      });
    }
    return tr;
  });
  return h("div", { class: "tbl-wrap" }, h("table", null,
    h("thead", null, h("tr", null, h("th", null, "Asset / Sector"), h("th", { class: "num" }, "Current"), h("th", { class: "num" }, "Target"),
      h("th", null, "Action"), h("th", { class: "num" }, "Indicative amount"), h("th", null, "Rationale"))),
    h("tbody", null, rows)));
}

function recCard(recs, confidence) {
  const asset = recs.filter((r) => r.scope === "asset_class");
  const sector = recs.filter((r) => r.scope === "sector");
  const body = h("div");
  let mode = "asset", targets = null, saved = false;
  const loadTargets = () => api("/api/targets").then((t) => { targets = Object.fromEntries(t.targets.map((x) => [x.asset_class, x])); draw(); }).catch(() => {});
  const draw = () => {
    const ed = targets ? { targets, onSaved: () => { saved = true; loadTargets(); } } : null;
    body.replaceChildren(...[
      saved && mode === "asset" ? h("div", { class: "banner mt" }, h("div", { class: "tick" }, "✓"),
        h("div", null, h("b", null, "Target saved"), "It applies to your next analysis; saved reports keep their old targets. ", runButton())) : null,
      recTable(mode === "asset" ? asset : sector, mode === "asset" ? ed : null)].filter(Boolean));
    tabA.className = "tab" + (mode === "asset" ? " on" : "");
    tabS.className = "tab" + (mode === "sector" ? " on" : "");
  };
  const tabA = h("button", { class: "tab", onclick: () => { mode = "asset"; draw(); } }, "Asset classes");
  const tabS = h("button", { class: "tab", onclick: () => { mode = "sector"; draw(); } }, "Sectors");
  const card = h("div", { class: "card reco-card" },
    h("div", { class: "rhead" }, h("h3", null, "★ Portfolio Migration Recommendations"),
      h("span", { class: "conf", title: "Data completeness, not prediction accuracy: 50% valuation coverage + 30% classified holdings + 20% sector coverage of equity value." }, `Data confidence: ${Math.round(confidence)}%`)),
    h("div", { class: "tabs" }, tabA, tabS), body);
  draw();
  loadTargets();
  return card;
}

function historyList(items, activeId) {
  return h("ul", { class: "hist" }, items.map((r, i) =>
    h("li", { class: i === 0 ? "latest" : "" },
      h("div", { class: "w" }, h("b", null, `${dOnly(r.executed_at)}, ${tOnly(r.executed_at)}`),
        h("small", null, `${inr(r.total_value)}${i === 0 ? " • Latest Analysis" : ""}${r.status === "Partial" ? " • Partial" : ""}`)),
      h("a", { class: "btn ghost", href: `#history/${r.analysis_id}` }, "View Report"))));
}

function timestamps(run) {
  return h("div", { class: "ts" },
    h("span", null, "Analysis executed: ", h("b", null, dt(run.executed_at))),
    h("span", null, "Market data as of: ", h("b", null, dt(run.market_data_as_of))),
    h("span", null, "Report completed: ", h("b", null, dt(run.completed_at))),
    h("span", null, "Holdings source: ", h("b", null, run.holdings_source)));
}

/* ---------- run analysis ---------- */
async function runAnalysis(btn) {
  btn.disabled = true;
  const old = btn.textContent;
  btn.textContent = "Running…";
  try {
    const r = await api("/api/analysis/run", { method: "POST" });
    if (location.hash === "#dashboard" || location.hash === "" ) await route(); else location.hash = "#dashboard";
    return r;
  } catch (e) {
    view.prepend(h("div", { class: "err" }, "Analysis failed: " + e.message));
  } finally {
    btn.disabled = false;
    btn.textContent = old;
  }
}
const runButton = () => { const b = h("button", { class: "btn" }, "⟳ Run New Analysis"); b.addEventListener("click", () => runAnalysis(b)); return b; };

/* ---------- views ---------- */
async function dashboardView() {
  const d = await api("/api/dashboard");
  if (d.empty) {
    return h("div", { class: "card empty" },
      h("h2", null, "No analysis yet"),
      h("p", null, "Run your first analysis to see allocation, sector exposure and migration suggestions."),
      runButton());
  }
  const L = d.latest, P = L.portfolio, run = L.run;
  const change = d.value_change_pct;
  const cap = (await settingsCache()).config.sector_max_pct;
  const assetNote = L.recommendations.filter((r) => r.scope === "asset_class" && (r.action === "Reduce" || r.action === "Accumulate")).length === 0;
  const sectorNote = L.recommendations.find((r) => r.scope === "sector" && r.action === "Reduce");

  return h("div", null,
    h("div", { class: "card head-card" },
      h("div", { class: "t" }, h("div", { class: "ico" }, "📈"), h("div", null, h("h2", null, "Portfolio Intelligence"), h("p", null, "Your comprehensive portfolio analysis at a glance"))),
      runButton()),
    h("div", { class: "grid g4 mt" },
      statCard("🗓", "Last Analysis", dOnly(run.executed_at), tOnly(run.executed_at)),
      statCard("🕘", "Previous Analysis", d.previous ? dOnly(d.previous.run.executed_at) : "–", d.previous ? tOnly(d.previous.run.executed_at) : "first run"),
      statCard("📊", "Total Analyses", String(d.total_analyses), ""),
      statCard("₹", "Portfolio Value", inr(P.total_value),
        d.source_changed ? "holdings source changed" : change === null ? "" : `${change >= 0 ? "+" : ""}${change.toFixed(1)}% vs last`, change === null ? "" : (change >= 0 ? "up" : "down"))),
    h("div", { class: "banner mt " + (run.status === "Completed" ? "ok" : "partial") },
      h("div", { class: "tick" }, run.status === "Completed" ? "✓" : "!"),
      h("div", null,
        h("b", null, run.status === "Completed" ? "Analysis Completed Successfully" : "Analysis Completed With Data Gaps"),
        run.status === "Completed" ? "Latest insights and rule-based recommendations are below." : run.warnings.join(" • "))),
    h("div", { class: "card mt" }, timestamps(run)),
    h("div", { class: "grid g3 mt" },
      h("div", { class: "card" }, h("h3", null, "Asset Allocation"),
        h("div", { class: "donut-wrap" }, donut(L.assets, P.total_value),
          h("ul", { class: "legend" }, L.assets.map((a, i) => h("li", null, h("span", { class: "sw", style: `background:${COLORS[i % COLORS.length]}` }), a.asset_class, h("span", { class: "pc" }, pct(a.pct, 0)))))),
        h("div", { class: "note " + (assetNote ? "good" : "warn") }, assetNote ? "✓ All asset classes are within target ranges" : "! Some asset classes are outside target ranges")),
      h("div", { class: "card" }, h("h3", null, "Sector Allocation ", h("small", null, "(Equity portion)")),
        barList(L.sectors, cap),
        h("div", { class: "note " + (sectorNote ? "warn" : "good") }, sectorNote ? `! ${sectorNote.name} exposure is above the ${cap}% cap` : "✓ No sector is above the cap")),
      h("div", { class: "card" }, h("h3", null, "💡 Key Insights"), insightsList(L.insights))),
    h("div", { class: "grid g2 mt" },
      recCard(L.recommendations, P.data_confidence),
      h("div", { class: "card" }, h("h3", null, "Analysis History ", h("a", { href: "#history", style: "float:right;font-size:13px" }, "View All →")), historyList(d.history))),
    h("div", { class: "grid g3b mt" },
      h("div", { class: "card" }, h("h3", null, "Portfolio Value Trend"), trendChart(d.trend),
        h("small", { class: "sub" }, "Includes price moves and any cash added or withdrawn; not a return figure.")),
      h("div", { class: "card" }, h("h3", null, "Latest vs Previous Analysis ",
        h("span", { class: "legend-inline", style: "float:right" }, h("span", null, h("i", { style: "background:#2563eb" }), "Latest"), h("span", null, h("i", { style: "background:#bcd0f7" }), "Previous"))),
        d.previous ? pairBars(L.assets, d.previous.assets) : h("p", { class: "sub" }, "Run a second analysis to compare.")),
      h("div", { class: "card principles" }, h("h3", null, "How decisions are made"),
        h("ul", null,
          h("li", null, "Never sell just because a holding went up."),
          h("li", null, "Cheap is judged against the sector's own history, then checked for quality."),
          h("li", null, "Over-concentration is flagged against your cap."),
          h("li", null, "Every suggestion shows the numbers behind it."),
          h("li", null, "Inspired by value-investing ideas; not a Buffett allocation rule.")))));
}

async function historyView(id) {
  if (id) return reportView(id);
  const runs = await api("/api/analysis");
  return h("div", { class: "card" }, h("h3", null, "Analysis History"),
    runs.length ? h("div", { class: "tbl-wrap" }, h("table", null,
      h("thead", null, h("tr", null, h("th", null, "#"), h("th", null, "Executed"), h("th", null, "Market data as of"), h("th", null, "Status"),
        h("th", { class: "num" }, "Portfolio value"), h("th", { class: "num" }, "Data confidence"), h("th", null, ""))),
      h("tbody", null, runs.map((r) => h("tr", null,
        h("td", null, r.analysis_id), h("td", null, dt(r.executed_at)), h("td", null, dt(r.market_data_as_of)),
        h("td", null, h("span", { class: "pill status-" + r.status }, r.status)),
        h("td", { class: "num" }, inr(r.total_value)), h("td", { class: "num" }, Math.round(r.data_confidence) + "%"),
        h("td", null, h("a", { class: "btn ghost", href: `#history/${r.analysis_id}` }, "View Report"))))))) : h("p", null, "No analyses yet."));
}

async function reportView(id) {
  const R = await api("/api/analysis/" + id);
  const run = R.run, P = R.portfolio;
  const cap = (await settingsCache()).config.sector_max_pct;
  return h("div", null,
    h("p", null, h("a", { href: "#history" }, "← All analyses")),
    h("div", { class: "card" }, h("h3", null, `Report #${run.analysis_id} `, h("span", { class: "pill status-" + run.status }, run.status)),
      timestamps(run),
      run.warnings.length ? h("p", { class: "sub" }, "Warnings: " + run.warnings.join(" • ")) : null,
      h("p", null, `Portfolio value ${inr(P.total_value)} • invested ${inr(P.invested_value)} • unrealized P&L ${inr(P.unrealized_pnl)} • data confidence ${Math.round(P.data_confidence)}%`)),
    h("div", { class: "grid g2 mt", style: "grid-template-columns:1fr 1fr" },
      h("div", { class: "card" }, h("h3", null, "Asset allocation"), h("div", { class: "donut-wrap" }, donut(R.assets, P.total_value),
        h("ul", { class: "legend" }, R.assets.map((a, i) => h("li", null, h("span", { class: "sw", style: `background:${COLORS[i % COLORS.length]}` }), a.asset_class, h("span", { class: "pc" }, pct(a.pct)))))),),
      h("div", { class: "card" }, h("h3", null, "Sector exposure"), barList(R.sectors, cap))),
    h("div", { class: "card mt" }, h("h3", null, "Valuation inputs"),
      h("div", { class: "tbl-wrap" }, h("table", null,
        h("thead", null, h("tr", null, h("th", null, "Sector"), h("th", { class: "num" }, "P/E"), h("th", null, "Observed"), h("th", { class: "num" }, "Percentile"), h("th", null, "Status"), h("th", null, "Quality"), h("th", { class: "num" }, "Observations"))),
        h("tbody", null, R.valuations.map((v) => h("tr", null, h("td", null, v.sector), h("td", { class: "num" }, v.current_value === null ? "–" : v.current_value.toFixed(1)),
          h("td", null, v.observed_on || "–"), h("td", { class: "num" }, v.percentile === null ? "–" : Math.round(v.percentile)), h("td", null, v.status), h("td", null, v.quality || "–"), h("td", { class: "num" }, v.n_obs))))))),
    h("div", { class: "card mt" }, h("h3", null, "Recommendations"), recTable(R.recommendations)),
    h("div", { class: "card mt" }, h("h3", null, "Insights"), insightsList(R.insights)),
    h("div", { class: "card mt" }, h("h3", null, "Holdings in this snapshot"),
      h("div", { class: "tbl-wrap" }, h("table", null,
        h("thead", null, h("tr", null, h("th", null, "Symbol"), h("th", null, "Name"), h("th", null, "Asset class"), h("th", null, "Sector"), h("th", { class: "num" }, "Qty"), h("th", { class: "num" }, "Avg price"), h("th", { class: "num" }, "Last price"), h("th", { class: "num" }, "Value"))),
        h("tbody", null, R.holdings.map((x) => h("tr", null, h("td", null, x.symbol), h("td", null, x.name), h("td", null, x.asset_class), h("td", null, x.sector || "–"),
          h("td", { class: "num" }, x.quantity), h("td", { class: "num" }, x.avg_price.toFixed(2)), h("td", { class: "num" }, x.last_price.toFixed(2)), h("td", { class: "num" }, inr(x.market_value)))))))));
}

async function compareView() {
  const runs = await api("/api/analysis");
  if (runs.length < 2) return h("div", { class: "card empty" }, h("h2", null, "Need two analyses"), h("p", null, "Run the analysis at least twice to compare reports."), runButton());
  const opt = (r) => h("option", { value: r.analysis_id }, `#${r.analysis_id} – ${dt(r.executed_at)}`);
  const a = h("select", null, runs.map(opt)), b = h("select", null, runs.map(opt));
  a.value = runs[1].analysis_id; b.value = runs[0].analysis_id;
  const out = h("div");
  const go = async () => {
    try {
      const c = await api(`/api/compare?a=${a.value}&b=${b.value}`);
      const delta = (v) => Math.abs(v) < 0.05 ? h("span", { class: "sub" }, "0.0 pts") : h("span", { class: "delta " + (v > 0 ? "up" : "down") }, (v > 0 ? "+" : "−") + Math.abs(v).toFixed(1) + " pts");
      const tbl = (title, rows) => h("div", { class: "card mt" }, h("h3", null, title), h("table", null,
        h("thead", null, h("tr", null, h("th", null, "Name"), h("th", { class: "num" }, "Report A"), h("th", { class: "num" }, "Report B"), h("th", { class: "num" }, "Change"))),
        h("tbody", null, rows.map((r) => h("tr", null, h("td", null, r.name), h("td", { class: "num" }, pct(r.a)), h("td", { class: "num" }, pct(r.b)), h("td", { class: "num" }, delta(r.change)))))));
      out.replaceChildren(
        h("div", { class: "card mt" }, h("h3", null, "Portfolio value"),
          h("p", null, `${inr(c.a.total_value)} → ${inr(c.b.total_value)} (`, h("span", { class: "delta " + (c.value_change >= 0 ? "up" : "down") }, (c.value_change >= 0 ? "+" : "−") + inr(Math.abs(c.value_change))), ")"),
          h("p", { class: "sub" }, c.caveat)),
        tbl("Asset allocation", c.assets), tbl("Sector exposure", c.sectors),
        h("div", { class: "card mt" }, h("h3", null, "Recommendation changes"), h("table", null,
          h("thead", null, h("tr", null, h("th", null, "Item"), h("th", null, "Report A"), h("th", null, "Report B"))),
          h("tbody", null, c.actions.map((x) => h("tr", null, h("td", null, x.name), h("td", null, x.a ? pill(x.a) : "–"), h("td", null, x.b ? pill(x.b) : "–")))))));
    } catch (e) { out.replaceChildren(h("div", { class: "err" }, e.message)); }
  };
  a.addEventListener("change", go); b.addEventListener("change", go);
  go();
  return h("div", null, h("div", { class: "card" }, h("h3", null, "Compare Reports"),
    h("div", { style: "display:flex;gap:12px;align-items:center;flex-wrap:wrap" }, "Report A", a, "vs Report B", b)), out);
}

let _settings = null;
async function settingsCache() { return _settings || (_settings = await api("/api/settings")); }

async function settingsView() {
  _settings = null;
  const S = await settingsCache(), c = S.config;
  return h("div", null,
    h("div", { class: "card" }, h("h3", null, "Data sources"),
      h("dl", { class: "kv" },
        h("dt", null, "Holdings file"), h("dd", null, S.holdings_file),
        h("dt", null, "Reference data"), h("dd", null, S.reference_data_label + (S.is_demo ? " (demo, not real market data)" : "")),
        h("dt", null, "Broker connection"), h("dd", null, h("a", { href: "#brokers" }, "Manage broker / MCP connections →")))),
    h("div", { class: "card mt" }, h("h3", null, "Asset-class target ranges"),
      h("p", { class: "sub" }, "Your own ranges, saved for your account. They apply to your next analysis; saved reports keep the targets they were made with."),
      h("table", null,
        h("thead", null, h("tr", null, h("th", null, "Asset class"), h("th", { class: "num" }, "Min %"), h("th", { class: "num" }, "Max %"), h("th", null, "Range"), h("th", null, ""))),
        h("tbody", null, S.targets.map((t) => {
          const tr = h("tr", null, h("td", null, t.asset_class), h("td", { class: "num" }, t.min == null ? "–" : t.min), h("td", { class: "num" }, t.max == null ? "–" : t.max),
            h("td", null, t.custom ? h("span", { class: "tag ok" }, "custom") : (t.min == null ? h("span", { class: "tag warn" }, "no target set") : "default")),
            h("td", null));
          const b = h("button", { class: "btn sm ghost", "aria-label": `Edit target for ${t.asset_class}` }, "✎ Edit");
          b.addEventListener("click", () => {
            const cell = h("td", { colspan: "5" }, targetEditor(t, (saved) => { if (saved) route(); else editRow.replaceWith(tr); }));
            const editRow = h("tr", null, cell);
            tr.replaceWith(editRow);
          });
          tr.lastChild.append(b);
          return tr;
        })))),
    h("div", { class: "card mt" }, h("h3", null, "Rules"), h("dl", { class: "kv" },
      h("dt", null, "Sector cap"), h("dd", null, c.sector_max_pct + "% of classified equity"),
      h("dt", null, "Expensive at or above"), h("dd", null, c.valuation.expensive_percentile + "th percentile of own history"),
      h("dt", null, "Cheap at or below"), h("dd", null, c.valuation.cheap_percentile + "th percentile"),
      h("dt", null, "History window"), h("dd", null, c.valuation.lookback_months + " months, at least " + c.valuation.min_history_points + " points"))),
    h("p", { class: "sub" }, "Asset-class ranges are edited above. The other rules are edited in data/config.json (restart or re-run to apply)."));
}

async function helpView() {
  const steps = await api("/api/workflow");
  return h("div", null,
    h("div", { class: "card" }, h("h3", null, "Workflow and build status"),
      h("p", { class: "sub" }, "The pipeline each analysis follows, and how much of it exists today."),
      h("table", null, h("thead", null, h("tr", null, h("th", null, "#"), h("th", null, "Step"), h("th", null, "Status"), h("th", null, "Note"))),
        h("tbody", null, steps.map((x, i) => h("tr", null, h("td", null, i + 1), h("td", null, x.step), h("td", null, h("span", { class: "st " + x.status }, x.status)), h("td", null, x.note)))))),
    h("div", { class: "card mt" }, h("h3", null, "Using your own portfolio"),
      h("ol", null, h("li", null, "Export holdings to a CSV with columns: symbol, quantity, avg_price, last_price."),
        h("li", null, "Add every symbol to data/instrument_master.csv (asset class, sector, equity_like)."),
        h("li", null, "Replace the synthetic valuation_history.csv with real, sourced data."),
        h("li", null, "Set the SPM_HOLDINGS environment variable to your file and restart."))));
}

/* ---------- router ---------- */
const routes = { dashboard: dashboardView, history: historyView, compare: compareView, brokers: brokersView, settings: settingsView, help: helpView };

async function chrome() {
  const S = await settingsCache().catch(() => null);
  const banner = document.getElementById("demo-banner");
  if (S && S.is_demo) { banner.hidden = false; banner.textContent = "Demo mode: holdings, valuations and quality tags are SYNTHETIC. Results illustrate how the app works; they are not real market views."; }
  else banner.hidden = true;
  try {
    const d = await api("/api/dashboard");
    const el = document.getElementById("mdata-text");
    const dot = document.querySelector(".mdata .dot");
    if (d.empty) { el.textContent = "No analysis yet"; dot.classList.add("off"); }
    else { el.textContent = `Market data as of ${dt(d.latest.run.market_data_as_of)}`; dot.classList.remove("off"); }
  } catch (_) { /* header only */ }
  try {
    const b = await api("/api/brokers");
    const live = b.connections.filter((c) => c.status === "connected");
    const used = b.connections.filter((c) => c.is_active);
    const chip = document.getElementById("broker-chip");
    chip.textContent = live.length ? `Brokers: ${live.length} connected • ${used.length} in analysis` : (used.length ? `Brokers: ${used.length} in analysis (cached)` : "Broker: not connected");
    chip.className = "chip" + (live.length ? " connected" : "");
  } catch (_) { /* header only */ }
}

async function route() {
  const [name, arg] = (location.hash.replace("#", "") || "dashboard").split("/");
  const fn = routes[name] || dashboardView;
  document.querySelectorAll("#nav a").forEach((a) => a.classList.toggle("active", a.dataset.route === (routes[name] ? name : "dashboard")));
  view.replaceChildren(h("div", { class: "card" }, "Loading…"));
  try {
    const el = await fn(arg ? Number(arg) : undefined);
    view.replaceChildren(el);
  } catch (e) {
    view.replaceChildren(h("div", { class: "err" }, "Could not load this page: " + e.message));
  }
  chrome();
}
window.addEventListener("hashchange", () => { if (ME) route(); });
boot();
