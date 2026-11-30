/* Login screen + Broker / MCP connection management. Loaded before app.js and uses its helpers
   (h, api, dt) at call time. All text goes in through textContent, never innerHTML. */
"use strict";

/* ---------- auth ---------- */
let ME = null;
const post = (path, body) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });

function showAuth(mode) {
  document.getElementById("app").hidden = true;
  const box = document.getElementById("auth");
  box.hidden = false;
  mode = mode || "login";
  const email = h("input", { type: "email", autocomplete: "email", required: true });
  const pw = h("input", { type: "password", autocomplete: mode === "login" ? "current-password" : "new-password", required: true });
  const name = h("input", { type: "text", autocomplete: "name" });
  const err = h("div", { class: "err", hidden: true });
  const go = h("button", { class: "btn", type: "submit" }, mode === "login" ? "Sign in" : "Create account");
  const form = h("form", { class: "auth-card" },
    h("h2", null, "Systematic Portfolio Migration"),
    h("p", null, mode === "login" ? "Sign in to your local dashboard." : "Create a local account (stored only on this PC)."),
    err,
    mode === "register" ? [h("label", null, "Name (optional)"), name] : null,
    h("label", null, "Email"), email,
    h("label", null, "Password" + (mode === "register" ? " (min 8 characters)" : "")), pw, go,
    h("div", { class: "alt" }, mode === "login" ? "No account? " : "Have an account? ",
      h("a", { href: "#", onclick: (e) => { e.preventDefault(); showAuth(mode === "login" ? "register" : "login"); } }, mode === "login" ? "Register" : "Sign in")),
    mode === "login" ? h("div", { class: "hint" }, "Demo account: demo@spm.local / demo1234") : null);
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    go.disabled = true; err.hidden = true;
    try {
      await post(mode === "login" ? "/api/auth/login" : "/api/auth/register", { email: email.value, password: pw.value, name: name.value || null });
      await boot();
    } catch (ex) { err.textContent = ex.message; err.hidden = false; go.disabled = false; }
  });
  box.replaceChildren(h("div", { class: "auth-wrap" }, form));
  email.focus();
}

async function boot() {
  try { ME = await api("/api/auth/me"); } catch (_) { return; }   // api() already showed the login screen on 401
  document.getElementById("auth").hidden = true;
  document.getElementById("app").hidden = false;
  document.getElementById("u-name").textContent = ME.name;
  document.getElementById("u-mail").textContent = ME.email || "";
  document.getElementById("u-av").textContent = (ME.name || "?").slice(0, 2).toUpperCase();
  _settings = null;
  await route();
}

document.getElementById("logout").addEventListener("click", async () => {
  try { await post("/api/auth/logout"); } catch (_) { /* ignore */ }
  ME = null;
  showAuth();
});

/* ---------- broker connections (read-only) ---------- */
const safeHref = (u) => (/^https?:\/\//i.test(u || "") ? u : null);
const CS_LABEL = { connected: "Connected", disconnected: "Not connected", connecting: "Connecting…", awaiting_authorization: "Waiting for your approval", error: "Error" };
let pollTimer = null;

/* Rows skipped (or kept) by the duplicate rule: a small table, all text via textContent. */
function overlapTable(title, items, cols) {
  if (!items.length) return null;
  return h("details", { class: "mt" }, h("summary", null, `${title} (${items.length})`),
    h("div", { class: "tbl-wrap" }, h("table", null,
      h("thead", null, h("tr", null, cols.map(([, l]) => h("th", null, l)))),
      h("tbody", null, items.map((i) => h("tr", null, cols.map(([k]) => h("td", null, String(i[k] == null ? "" : i[k])))))))));
}

function overlapPanel(c, o, post_, msg, reload) {
  if (!o) return null;
  const on = o.enabled;
  const b = h("button", { class: "btn sm ghost" }, on ? "Turn duplicate rule off" : "Turn duplicate rule on");
  b.addEventListener("click", async () => {
    b.disabled = true;
    try { await post_(`/api/brokers/${c.id}/dedupe`, { enabled: !on }); reload(); } catch (e) { msg.textContent = e.message; msg.hidden = false; b.disabled = false; }
  });
  const n = o.counts;
  return h("div", { class: "banner " + (on && !n.unmatched ? "" : "partial") + " mt" }, h("div", { class: "tick" }, on ? "✓" : "!"),
    h("div", null, h("b", null, "Duplicates with other included brokers"),
      on ? `Rule ON: ${n.excluded} holding(s) skipped because the broker that holds them is also included and its own data is used. ${n.unmatched} could not be matched, so they were kept and may be counted twice. ${n.quantity_differs} had a different quantity (the broker's own number is used).`
         : `Rule OFF: the ${n.excluded + n.unmatched} holding(s) listed below are counted in both sources.`,
      h("div", { class: "actions" }, b),
      overlapTable(on ? "Skipped rows" : "Rows the rule would skip", o.excluded, [["symbol", "Symbol"], ["name", "Name"], ["held_at", "Held at"], ["reason", "Why"]]),
      overlapTable("Kept, could not be matched", o.unmatched, [["symbol", "Symbol"], ["name", "Name"], ["held_at", "Held at"], ["reason", "Why"]]),
      overlapTable("Quantity differs between the two sources", o.quantity_differs, [["symbol", "Symbol"], ["reason", "Detail"]])));
}

const PROBE_TOOLS = ["get_indian_stocks_details", "get_mf_funds_details"];

function connCard(c, reload, overlap) {
  const msg = h("div", { class: "err", hidden: true });
  const busy = async (btn, fn) => {
    const old = btn.textContent;
    btn.disabled = true; btn.textContent = "Working…";
    try { await fn(); } catch (e) { msg.textContent = e.message; msg.hidden = false; btn.disabled = false; btn.textContent = old; return; }
    reload();
  };
  const act = (label, fn, cls) => { const b = h("button", { class: "btn sm " + (cls === undefined ? "ghost" : (cls || "")) }, label); b.addEventListener("click", () => busy(b, fn)); return b; };
  const connected = c.status === "connected";
  const tools = c.tools || [];
  const hasLogin = tools.some((t) => t.name === "login" && t.allowed);
  const authHref = safeHref(c.auth_url);
  const toolRows = tools.map((t) => h("tr", null,
    h("td", null, t.name),
    h("td", null, h("span", { class: t.allowed ? "tool-ok" : "tool-no" }, t.allowed ? "Enabled" : "Blocked")),
    h("td", null, t.reason)));
  const nOn = tools.filter((t) => t.allowed).length;
  const canProbe = connected && tools.some((t) => t.allowed && PROBE_TOOLS.includes(t.name));
  const probeOut = h("pre", { class: "probe", hidden: true });
  const probeBtn = h("button", { class: "btn sm ghost" }, "Probe lookup tools (names only)");
  probeBtn.addEventListener("click", async () => {
    probeBtn.disabled = true; probeBtn.textContent = "Probing…";
    try { const r = await post(`/api/brokers/${c.id}/probe`); probeOut.textContent = r.report; probeOut.hidden = false; }
    catch (e) { msg.textContent = e.message; msg.hidden = false; }
    probeBtn.disabled = false; probeBtn.textContent = "Probe lookup tools (names only)";
  });
  return h("div", { class: "conn" },
    h("div", { class: "top" },
      h("div", null, h("b", null, c.label),
        h("span", { class: "tag " + (c.verified ? "ok" : "warn") }, c.verified ? "tested" : "not verified with a real account"),
        c.is_mock ? h("span", { class: "tag warn" }, "demo only: fake data") : null,
        c.is_active ? h("span", { class: "tag ok" }, "used for analysis") : null),
      h("span", { class: "cs " + c.status }, CS_LABEL[c.status] || c.status)),
    h("div", { class: "meta" }, `${c.transport === "builtin" ? "Built-in (no network)" : c.url} • auth: ${c.auth_type}${c.has_token ? " (token stored encrypted)" : ""}`),
    h("div", { class: "meta" }, `Last connected: ${c.last_connected_at ? dt(c.last_connected_at) : "never"} • Last sync: ${c.last_sync_at ? dt(c.last_sync_at) : "never"} • Cached holdings: ${c.holdings_count}`),
    c.note ? h("div", { class: "sub" }, c.note) : null,
    (c.fields_seen || []).length ? h("div", { class: "sub" }, "Fields returned by the holdings tool (names only): " + c.fields_seen.join(", ")) : null,
    c.detail && c.status !== "connected" ? h("div", { class: "sub" }, c.detail) : null,
    c.status === "awaiting_authorization" && authHref ? h("div", { class: "banner partial mt" }, h("div", { class: "tick" }, "!"),
      h("div", null, h("b", null, "Approve read-only access"), "Open the provider's page, sign in and approve, then return here. ",
        h("a", { href: authHref, target: "_blank", rel: "noopener noreferrer" }, "Open authorization page ↗"))) : null,
    msg,
    overlapPanel(c, overlap, post, msg, reload),
    h("div", { class: "actions" },
      canProbe ? probeBtn : null,
      connected ? null : act(c.status === "error" ? "Retry connect" : "Connect", () => post(`/api/brokers/${c.id}/connect`), null),
      connected ? act("Sync holdings", async () => { const r = await post(`/api/brokers/${c.id}/sync`); if (r.warnings && r.warnings.length) alert(r.warnings.join("\n")); }, null) : null,
      c.last_sync_at ? act(c.is_active ? "Exclude from analysis" : "Include in analysis",
        () => post(`/api/brokers/${c.id}/include`, { include: !c.is_active })) : null,
      connected && hasLogin ? act("Get login link", async () => { const r = await post(`/api/brokers/${c.id}/login-link`); alert(r.message); }) : null,
      connected || c.status === "awaiting_authorization" ? act("Disconnect", () => post(`/api/brokers/${c.id}/disconnect`)) : null,
      act("Remove", async () => { if (confirm("Remove this connection and its cached holdings? Saved reports are not affected.")) await api(`/api/brokers/${c.id}`, { method: "DELETE" }); }, "danger")),
    probeOut,
    toolRows.length ? h("details", { class: "mt" },
      h("summary", null, `Tools offered by this server (${nOn} enabled, ${tools.length - nOn} blocked)`),
      h("div", { class: "tbl-wrap" }, h("table", null, h("thead", null, h("tr", null, h("th", null, "Tool"), h("th", null, "Status"), h("th", null, "Why"))), h("tbody", null, toolRows)))) : null);
}

function addConnectionForm(providers, reload) {
  const field = (lab, el) => h("div", null, h("label", null, lab), el);
  const sel = h("select", null, providers.map((p) => h("option", { value: p.id }, p.label)));
  const url = h("input", { type: "url", placeholder: "https://…/mcp" });
  const auth = h("select", null, [["none", "No auth / login link"], ["oauth", "OAuth (browser approval)"], ["bearer", "Bearer token"]].map(([v, l]) => h("option", { value: v }, l)));
  const tok = h("input", { type: "password", placeholder: "Stored encrypted, never shown again", autocomplete: "off" });
  const tokWrap = field("Token", tok);
  const label = h("input", { type: "text", placeholder: "Label (optional)" });
  const err = h("div", { class: "err", hidden: true });
  const note = h("div", { class: "sub" });
  const sync = () => {
    const p = providers.find((x) => x.id === sel.value);
    url.value = p.url || "";
    auth.value = p.auth_type;
    note.textContent = p.note;
    url.disabled = p.transport === "builtin" || (p.id !== "custom" && p.id !== "mock_mcp");
    auth.disabled = p.transport === "builtin";
    tokWrap.hidden = auth.value !== "bearer";
  };
  const go = h("button", { class: "btn" }, "Add connection");
  go.addEventListener("click", async () => {
    err.hidden = true; go.disabled = true;
    try { await post("/api/brokers", { provider: sel.value, label: label.value || null, url: url.value || null, auth_type: auth.value, token: tok.value || null }); reload(); }
    catch (e) { err.textContent = e.message; err.hidden = false; go.disabled = false; }
  });
  auth.addEventListener("change", () => { tokWrap.hidden = auth.value !== "bearer"; });
  sel.addEventListener("change", sync);
  const card = h("div", { class: "card mt" }, h("h3", null, "Add a connection"), err,
    h("div", { class: "f" }, field("Provider", sel), field("Server URL", url), field("Authentication", auth), tokWrap, field("Label", label), h("div", null, go)), note);
  sync();
  return card;
}

async function brokersView() {
  const root = h("div");
  const load = async () => {
    clearInterval(pollTimer);
    const d = await api("/api/brokers");
    const inc = d.connections.filter((c) => c.is_active);
    const total = inc.reduce((n, c) => n + c.holdings_count, 0);
    const summary = inc.length
      ? h("div", { class: "banner mt" }, h("div", { class: "tick" }, "✓"),
          h("div", null, h("b", null, `Next analysis combines ${inc.length} source${inc.length > 1 ? "s" : ""}`),
            `${inc.map((c) => c.label).join(" + ")} • ${total} holdings synced in total. Same symbol at two brokers is merged into one line.`))
      : h("div", { class: "banner partial mt" }, h("div", { class: "tick" }, "!"),
          h("div", null, h("b", null, "No broker included"), "Run New Analysis will use the sample CSV. Sync a broker to include it."));
    root.replaceChildren(
      summary,
      h("div", { class: "card" }, h("h3", null, "Broker Connections"),
        h("p", { class: "sub" }, "Connect a brokerage through its MCP server (or the built-in mock). The app is read-only: it enables only tools that read data and blocks any tool that could place, change or cancel an order. Your brokerage password is never requested or stored."),
        d.connections.length ? d.connections.map((c) => connCard(c, load, (d.overlap || {})[c.id])) : h("p", null, "No connections yet. Add the built-in mock brokerage below to try the full flow.")),
      addConnectionForm(d.providers, load),
      h("p", { class: "sub mt" }, "Zerodha and INDmoney entries use the servers those companies publish; they have not been verified from this app with a real account. Live MCP sessions last until you disconnect or restart the app."));
    if (d.connections.some((c) => c.status === "awaiting_authorization" || c.status === "connecting")) {
      pollTimer = setInterval(() => { if (location.hash === "#brokers") load().catch(() => {}); else clearInterval(pollTimer); }, 3000);
    }
  };
  await load();
  return root;
}
