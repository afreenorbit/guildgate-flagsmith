/* Guildgate console - vanilla JS single-page app over the /api endpoints. */
(() => {
  "use strict";

  // ---------- tiny helpers ----------
  // Pages render off-screen first (see route()), so look there before the document.
  let renderRoot = null;
  const $ = (sel, root) =>
    root ? root.querySelector(sel) : (renderRoot && renderRoot.querySelector(sel)) || document.querySelector(sel);
  const esc = (v) =>
    String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
    del(k) { try { localStorage.removeItem(k); } catch { /* ignore */ } },
  };
  const ICON = {
    overview: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="3" width="7" height="9" rx="1.5"/><rect x="14" y="3" width="7" height="5" rx="1.5"/><rect x="14" y="12" width="7" height="9" rx="1.5"/><rect x="3" y="16" width="7" height="5" rx="1.5"/></svg>',
    ask: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z"/></svg>',
    plans: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M9 11l3 3 8-8"/><path d="M20 12v6a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h9"/></svg>',
    servers: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="4" width="18" height="7" rx="1.5"/><rect x="3" y="13" width="18" height="7" rx="1.5"/><path d="M7 7.5h.01M7 16.5h.01"/></svg>',
    changes: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 8v4l3 2"/><circle cx="12" cy="12" r="9"/></svg>',
    experiment: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M9 3h6M10 3v6l-5 9a2 2 0 0 0 1.8 3h10.4a2 2 0 0 0 1.8-3l-5-9V3"/></svg>',
    health: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 12h4l3-7 4 14 3-7h4"/></svg>',
    members: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="9" cy="8" r="3.5"/><path d="M2.5 20a6.5 6.5 0 0 1 13 0"/><path d="M16 4.5a3.5 3.5 0 0 1 0 7M21.5 20a6.5 6.5 0 0 0-4-6"/></svg>',
  };
  const PAGES = [
    ["overview", "Overview"], ["ask", "Ask Guildgate"], ["plans", "Plans"], ["servers", "Servers"],
    ["changes", "Changes"], ["experiment", "Experiments"], ["members", "Members & demo"], ["health", "Health"],
  ];
  const ROLES = [
    { name: "Beta Tester", colour: "#3ea6ff", trait: "beta_tester" },
    { name: "Supporter", colour: "#f47fff", trait: "supporter" },
    { name: "Staff", colour: "#2fbf71", trait: "staff" },
  ];

  let token = store.get("gg.token") || "";
  let guild = store.get("gg.guild") || "1";
  let lastControls = null;

  // ---------- theme ----------
  const applyTheme = (t) => { document.documentElement.dataset.theme = t; store.set("gg.theme", t); };
  applyTheme(store.get("gg.theme") || "dark");
  $("#theme-toggle").onclick = () =>
    applyTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark");

  // ---------- API ----------
  async function api(path, opts = {}) {
    const res = await fetch(path, {
      method: opts.method || "GET",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${token}`,
        // A Release Captain's own token. The API token alone can propose but never approve.
        ...(store.get("gg.approverToken") ? { "X-Guildgate-Approver": store.get("gg.approverToken") } : {}),
      },
      body: opts.body ? JSON.stringify(opts.body) : undefined,
    });
    if (res.status === 401) { askForToken("That token was rejected."); throw new Error("unauthorised"); }
    const text = await res.text();
    const data = text ? JSON.parse(text) : null;
    if (!res.ok) throw new Error((data && data.detail) || `${res.status} ${res.statusText}`);
    return data;
  }
  function toast(msg, kind = "") {
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.innerHTML = esc(msg);
    $("#toasts").appendChild(el);
    setTimeout(() => el.remove(), 4200);
  }

  // ---------- shared renderers ----------
  const time = (iso) => (iso ? new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hourCycle: "h23" }) : "");
  const ago = (iso) => {
    const s = Math.max(1, Math.round((Date.now() - new Date(iso)) / 1000));
    if (s < 60) return `${s}s ago`; if (s < 3600) return `${Math.round(s / 60)}m ago`;
    if (s < 86400) return `${Math.round(s / 3600)}h ago`; return `${Math.round(s / 86400)}d ago`;
  };
  const STATUS = { pending: "warn", applied: "ok", approved: "info", rejected: "", blocked: "", failed: "danger" };
  const statusChip = (s) => `<span class="chip ${STATUS[s] ?? ""}"><span class="dot"></span>${esc(s)}</span>`;
  const RISK = { low: "ok", medium: "warn", high: "danger" };
  const riskChip = (r) => `<span class="chip ${RISK[r] ?? ""}">${esc(r)} risk</span>`;

  function describe(a) {
    const env = a.environment ? `<code>${esc(a.environment)}</code>` : "";
    const f = `<code>${esc(a.feature)}</code>`;
    switch (a.type) {
      case "set_enabled": return `Turn ${f} <b>${a.enabled ? "ON" : "OFF"}</b> for everyone in ${env}`;
      case "set_value": return `Set ${f} to <code>${esc(a.value)}</code> in ${env}`;
      case "set_segment_override": {
        const share = a.percentage != null ? `${a.percentage}% of ` : "";
        return `Turn ${f} <b>${a.enabled === false ? "OFF" : "ON"}</b> for ${share}<b>${esc(a.segment)}</b> in ${env}`;
      }
      case "remove_segment_override": return `Remove ${f} override for <b>${esc(a.segment)}</b> in ${env}`;
      case "create_segment": return `Create segment <b>${esc(a.segment)}</b> (${(a.conditions || []).map((c) => esc(`${c.trait} ${c.operator} ${c.value}`)).join(", ")})`;
      case "restore_flag": return `Restore ${f} in ${env} to its state before the plan`;
      case "kill_switch": return `<b style="color:var(--danger)">KILL</b> ${f} in ${env}`;
      default: return esc(a.type);
    }
  }

  function embedHTML(p, { buttons = true } = {}) {
    const d = p.decision;
    const pending = p.status === "pending";
    const cls = p.status === "blocked" ? "blocked" : d.risk;
    const actions = (p.plan.actions || []).map((a) => `<li>${describe(a)}</li>`).join("");
    const reasons = (d.reasons || []).map((r) => `<li>${esc(r)}</li>`).join("");
    return `
      <div class="embed ${cls}">
        <div class="embed-title">Plan ${esc(p.id)}: ${esc(p.plan.summary)}</div>
        <div>${esc(p.plan.rationale)}</div>
        ${actions ? `<div><div class="embed-field"><div class="n">Changes</div></div><ol>${actions}</ol></div>` : ""}
        ${p.plan.clarification_needed ? `<div><div class="embed-field n">Question</div>${esc(p.plan.clarification_needed)}</div>` : ""}
        <div class="embed-fields">
          <div class="embed-field"><div class="n">Risk</div>${esc(d.risk.toUpperCase())}</div>
          <div class="embed-field"><div class="n">Status</div>${esc(p.status)}</div>
          <div class="embed-field"><div class="n">Approval</div>${d.requires_approval ? "human" : "policy"}</div>
        </div>
        ${reasons ? `<div><div class="embed-field n">Policy</div><ul style="margin:0;padding-left:18px">${reasons}</ul></div>` : ""}
        ${buttons ? `<div class="embed-buttons">
          <button class="dbtn green" data-act="approve" data-id="${esc(p.id)}" ${pending ? "" : "disabled"}>Approve</button>
          <button class="dbtn grey" data-act="dry" data-id="${esc(p.id)}" ${p.plan.actions?.length ? "" : "disabled"}>Dry run</button>
          <button class="dbtn red" data-act="reject" data-id="${esc(p.id)}" ${pending ? "" : "disabled"}>Reject</button>
        </div>` : ""}
      </div>`;
  }

  function receiptHTML(r, title) {
    const rows = r.results.map((x) => `<li>${describe(x.action)} — ${x.ok ? '<span style="color:var(--ok)">done</span>' : `<span style="color:var(--danger)">failed: ${esc(x.error)}</span>`}</li>`).join("");
    const cls = r.results.every((x) => x.ok) ? "" : "high";
    return `<div class="embed ${cls}"><div class="embed-title">${esc(title)}</div><ol>${rows}</ol></div>`;
  }

  // ---------- header state ----------
  async function refreshHeader() {
    try {
      const [health, controls] = await Promise.all([fetch("/healthz").then((r) => r.json()), api(`/api/controls/${guild}`)]);
      lastControls = controls;
      const chip = $("#agent-chip");
      chip.className = `chip ${controls.halted ? "danger" : "ok"}`;
      chip.innerHTML = `<span class="dot"></span>${controls.halted ? "Agent halted" : "Agent live"}`;
      $("#provider-chip").textContent = `model: ${health.provider || "not configured"}`;
      $("#discord-chip").textContent = `Discord: ${health.discord ? "connected" : "not connected"}`;
      $("#discord-chip").className = `chip ${health.discord ? "info" : ""}`;
      const btn = $("#kill-btn");
      btn.textContent = controls.halted ? "Resume agent" : "Kill switch";
      btn.className = `btn ${controls.halted ? "btn-ok" : "btn-danger"}`;
    } catch (e) { /* surfaced elsewhere */ }
  }
  $("#kill-btn").onclick = async () => {
    const halt = !(lastControls && lastControls.halted);
    if (halt && !confirm("Flip guildgate_kill_switch ON in Flagsmith? The agent stops for every server.")) return;
    try {
      await api("/api/controls/kill-switch", { method: "POST", body: { enabled: halt } });
      toast(halt ? "Kill switch ON: the agent is halted everywhere." : "Kill switch OFF: the agent is live.", halt ? "err" : "ok");
      await refreshHeader(); route();
    } catch (e) { toast(e.message, "err"); }
  };

  // ---------- pages ----------
  const views = {};

  views.overview = async (el) => {
    const [plans, changes, servers] = await Promise.all([
      api("/api/plans?limit=100"), api("/api/changes?hours=24"), api("/api/servers").catch(() => []),
    ]);
    const c = lastControls || (await api(`/api/controls/${guild}`));
    const today = new Date().toDateString();
    const pending = plans.filter((p) => p.status === "pending").length;
    const applied = plans.filter((p) => p.status === "applied" && new Date(p.created_at).toDateString() === today).length;
    el.innerHTML = `
      <div class="page-head"><div><h1>Overview</h1><p>Everything the agent may do comes from Flagsmith: its kill switch, its autonomy per server, its allowed actions and the planner strategy chosen by the experiment.</p></div></div>
      <section class="card hero ${c.halted ? "halted" : ""}">
        <div class="hero-main">
          <div class="state"><div class="state-light"></div><div class="state-title">${c.halted ? "Halted by kill switch" : "Live and on a leash"}</div></div>
          <p class="muted">${c.halted ? "<code>guildgate_kill_switch</code> is ON in Flagsmith. New requests and pending approvals are refused, and no model calls are made." : "Plans are drafted by the model, checked by deterministic policy and applied only after approval."}</p>
          <div class="row">
            <a class="btn btn-primary" href="#ask">Ask Guildgate</a>
            <a class="btn" href="#plans">Review plans${pending ? ` (${pending})` : ""}</a>
          </div>
        </div>
        <div class="hero-side">
          <div class="kv"><span class="k">Autonomy (server ${esc(guild)})</span><span class="v">${esc(c.autonomy)}</span></div>
          <div class="kv"><span class="k">Planner strategy</span><span class="v">${esc(c.planner_strategy)}</span></div>
          <div class="kv"><span class="k">Allowed actions</span><span class="v">${c.allowed_actions.length} of 6</span></div>
          <div class="kv"><span class="k">Server overrides</span><span class="v">${servers.length}</span></div>
        </div>
      </section>
      <section class="grid g-4">
        <div class="card stat"><span class="n">${pending}</span><span class="l">Plans waiting for approval</span></div>
        <div class="card stat"><span class="n">${applied}</span><span class="l">Plans applied today</span></div>
        <div class="card stat"><span class="n">${changes.length}</span><span class="l">Flag changes, last 24h</span></div>
        <div class="card stat"><span class="n">${plans.filter((p) => p.status === "blocked").length}</span><span class="l">Plans blocked by policy</span></div>
      </section>
      <section class="grid g-2">
        <div class="card"><div class="card-head"><h2>Recent plans</h2><a href="#plans" class="small">All plans →</a></div>
          ${plans.length ? `<ul class="feed">${plans.slice(0, 6).map((p) => `<li><span class="t">${time(p.created_at)}</span><span>${esc(p.plan.summary)}<div class="muted small">${esc(p.request)}</div></span>${statusChip(p.status)}</li>`).join("")}</ul>` : `<div class="empty"><b>No plans yet</b>Ask Guildgate for a change to see it here.</div>`}
        </div>
        <div class="card"><div class="card-head"><h2>Recent flag changes</h2><a href="#changes" class="small">Change log →</a></div>
          ${changes.length ? `<ul class="feed">${changes.slice(0, 6).map(changeRow).join("")}</ul>` : `<div class="empty"><b>No changes in the last 24 hours</b>Changes arrive through Flagsmith's signed webhooks, from Guildgate or the dashboard.</div>`}
        </div>
      </section>`;
  };

  function changeRow(c) {
    return `<li><span class="t">${time(c.at)}</span>
      <span><code>${esc(c.feature)}</code> <span class="chip">${esc(c.environment)}</span>${c.scope ? ` <span class="muted small">${esc(c.scope)}</span>` : ""}
        <div class="diff small"><span class="from">${esc(c.before)}</span><span class="arrow">→</span><b>${esc(c.after)}</b></div></span>
      <span class="muted small">${esc(c.changed_by)}</span></li>`;
  }

  views.ask = async (el) => {
    el.innerHTML = `
      <div class="page-head"><div><h1>Ask Guildgate</h1><p>The same flow as mentioning <code>@guildgate</code> in Discord: the model drafts a plan from live Flagsmith state, policy scores it, and a release captain approves it.</p></div></div>
      <div class="grid ask-layout">
        <div class="chat">
          <div class="chat-head"><span class="hash">#</span>releases<span class="muted small" style="margin-left:auto">server ${esc(guild)}</span></div>
          <div class="chat-body" id="chat"><div class="typing">Try: “roll out new_onboarding to 20% of beta testers in staging”, “kill checkout_v2 in production”, or “what changed in prod today?”</div></div>
          <form class="composer" id="composer">
            <input class="input" id="prompt" placeholder="Message #releases — @guildgate is mentioned for you" autocomplete="off">
            <button class="btn btn-primary btn-lg" type="submit">Send</button>
          </form>
        </div>
        <div class="stack">
          <div class="card card-pad stack">
            <h2>Who's who</h2>
            <label class="field">Server (guild) ID<input class="input" id="guild" value="${esc(guild)}"></label>
            <label class="field">You (requester) ID<input class="input" id="requester" value="${esc(store.get("gg.requester") || "1001")}"></label>
            <label class="field">Approver token (Release Captain)<input class="input" id="approver" type="password" autocomplete="off" placeholder="leave empty to approve in Discord" value="${esc(store.get("gg.approverToken") || "")}"></label>
            <p class="muted small">Approving needs a captain's own token (<code>GUILDGATE_APPROVER_TOKENS</code>); the approver is taken from it, not typed in. Without one, approve in Discord, where the role is checked. High-risk plans can't be approved by the person who asked.</p>
          </div>
          <div class="card card-pad stack">
            <h2>Quick prompts</h2>
            ${["roll out new_onboarding to 20% of beta testers in staging", "bump the new_onboarding beta in staging by another 10%", "turn on dark_mode for Staff in staging", "kill checkout_v2 in production", "what changed in prod today?"].map((q) => `<button class="btn btn-ghost" style="justify-content:flex-start;white-space:normal;height:auto;padding:8px 10px;text-align:left" data-q="${esc(q)}">${esc(q)}</button>`).join("")}
          </div>
        </div>
      </div>`;
    const chat = $("#chat");
    const remember = () => {
      const ids = [$("#guild"), $("#requester")];
      const invalid = ids.find((input) => !/^[1-9]\d*$/.test(input.value.trim()));
      if (invalid) { invalid.focus(); throw new Error("Enter a positive numeric ID for the server and requester."); }
      guild = $("#guild").value.trim(); store.set("gg.guild", guild);
      store.set("gg.requester", $("#requester").value.trim()); store.set("gg.approverToken", $("#approver").value.trim());
    };
    const push = (html) => { chat.insertAdjacentHTML("beforeend", html); chat.scrollTop = chat.scrollHeight; };
    const userMsg = (text) => `<div class="msg"><div class="avatar user">Y</div><div><span class="msg-name">you</span><span class="msg-time">${time(new Date().toISOString())}</span><div><span class="mention">@guildgate</span> ${esc(text)}</div></div></div>`;
    const botMsg = (inner) => `<div class="msg"><div class="avatar bot">G</div><div><span class="msg-name">Guildgate</span><span class="bot-tag">APP</span><span class="msg-time">${time(new Date().toISOString())}</span>${inner}</div></div>`;

    el.querySelectorAll("[data-q]").forEach((b) => (b.onclick = () => { $("#prompt").value = b.dataset.q; $("#composer").requestSubmit(); }));

    $("#composer").onsubmit = async (ev) => {
      ev.preventDefault();
      try { remember(); } catch (e) { toast(e.message, "err"); return; }
      const text = $("#prompt").value.trim();
      if (!text) return;
      $("#prompt").value = "";
      if (chat.querySelector(".typing")) chat.innerHTML = "";
      push(userMsg(text));
      const typing = document.createElement("div");
      typing.className = "typing"; typing.textContent = "Guildgate is reading Flagsmith and drafting a plan…";
      chat.appendChild(typing);
      try {
        if (/\b(what|which|anything)\b.*\b(chang|happen|toggl|flipp)|\baudit\b|\bhistory\b/i.test(text)) {
          const res = await api("/api/changes/ask", { method: "POST", body: { question: text } });
          const [head, ...lines] = res.answer.split("\n");
          push(botMsg(`<div class="embed ${res.count ? "" : "blocked"}"><div class="embed-title">${esc(head)}</div>${lines.length ? `<div class="mono small">${lines.map(esc).join("<br>")}</div>` : ""}</div>`));
        } else {
          const res = await api("/api/plans", { method: "POST", body: { guild_id: guild, requester_id: $("#requester").value.trim(), request: text } });
          if (res.auto_applied && res.receipt) push(botMsg(`<div class="muted small">Low risk on an <code>auto_staging</code> server — applied by policy.</div>${receiptHTML(res.receipt, `Applied: plan ${res.id}`)}`));
          else push(botMsg(embedHTML(res)));
        }
      } catch (e) { push(botMsg(`<div class="embed high"><div class="embed-title">I couldn't do that</div>${esc(e.message)}</div>`)); }
      typing.remove();
      refreshHeader();
    };

    chat.onclick = async (ev) => {
      const b = ev.target.closest("[data-act]"); if (!b) return;
      try { remember(); } catch (e) { toast(e.message, "err"); return; }
      const id = b.dataset.id; const decision = { guild_id: +guild };
      try {
        if (b.dataset.act === "dry") {
          const r = await api(`/api/plans/${id}/dry-run`, { method: "POST" });
          push(botMsg(`<div class="muted small">Dry run — nothing changed.</div>${receiptHTML(r, `Dry run: plan ${id}`)}`));
        } else if (b.dataset.act === "reject") {
          const p = await api(`/api/plans/${id}/reject`, { method: "POST", body: decision });
          b.closest(".embed").outerHTML = embedHTML(p);
        } else {
          const p = await api(`/api/plans/${id}/approve`, { method: "POST", body: decision });
          b.closest(".embed").outerHTML = embedHTML(p);
          if (p.receipt) push(botMsg(receiptHTML(p.receipt, `${p.status === "applied" ? "Applied" : "Failed"}: plan ${id} — approved by ${p.decided_by ?? "captain"}`)));
        }
      } catch (e) { toast(e.message, "err"); }
    };
  };

  views.plans = async (el) => {
    const plans = await api("/api/plans?limit=200");
    const filter = store.get("gg.planFilter") || "all";
    const shown = filter === "all" ? plans : plans.filter((p) => p.status === filter);
    el.innerHTML = `
      <div class="page-head"><div><h1>Plans</h1><p>Every plan the agent proposed, what policy decided, who approved it and what actually changed.</p></div>
        <div class="seg" id="seg">${["all", "pending", "applied", "rejected", "blocked", "failed"].map((s) => `<button data-s="${s}" class="${s === filter ? "on" : ""}">${s}</button>`).join("")}</div></div>
      <div class="card">${shown.length ? `<table class="table"><thead><tr><th>Plan</th><th>Request</th><th>Risk</th><th>Status</th><th>When</th></tr></thead><tbody>
        ${shown.map((p) => `<tr class="click" data-id="${esc(p.id)}"><td><code>${esc(p.id)}</code></td><td><div>${esc(p.plan.summary)}</div><div class="muted small">${esc(p.request)}</div></td><td>${riskChip(p.decision.risk)}</td><td>${statusChip(p.status)}</td><td class="muted">${ago(p.created_at)}</td></tr>`).join("")}
      </tbody></table>` : `<div class="empty"><b>Nothing here</b>No ${filter === "all" ? "" : filter + " "}plans yet.</div>`}</div>`;
    $("#seg").onclick = (ev) => { const b = ev.target.closest("button"); if (b) { store.set("gg.planFilter", b.dataset.s); route(); } };
    el.querySelectorAll("tr[data-id]").forEach((tr) => (tr.onclick = () => openPlan(plans.find((p) => p.id === tr.dataset.id))));
  };

  function openPlan(p) {
    const wrap = document.createElement("div");
    wrap.innerHTML = `<div class="drawer-backdrop"></div><aside class="drawer">
      <div class="card-head"><div class="row"><h2>Plan <code>${esc(p.id)}</code></h2>${statusChip(p.status)}${riskChip(p.decision.risk)}</div><div class="row">${p.promotable ? '<button class="btn btn-primary" data-promote>🚀 Promote to production</button>' : ""}${p.status === "applied" ? '<button class="btn" data-rollback>↩ Roll back</button>' : ""}${p.status === "pending" ? '<button class="btn btn-primary" data-approve>Approve</button>' : ""}<button class="btn btn-ghost" data-close>Close</button></div></div>
      <div class="card-pad stack">
        <div class="stack"><h3>Request</h3><p>${esc(p.request)}</p><p class="muted small">Server ${esc(p.guild_id)} · requested by ${esc(p.requester_id)} · ${new Date(p.created_at).toLocaleString()}</p></div>
        <div class="stack"><h3>Plan as posted</h3>${embedHTML(p, { buttons: false })}</div>
        ${p.receipt ? `<div class="stack"><h3>Receipt (before → after, read back from Flagsmith)</h3>${p.receipt.results.map((r, i) => `<div class="card card-pad stack"><div><b>${i + 1}.</b> ${describe(r.action)} ${r.ok ? '<span class="chip ok">done</span>' : `<span class="chip danger">failed</span>`}</div>${flagDiff(r.before, r.after)}<details><summary class="muted small" style="cursor:pointer">Raw Flagsmith payloads</summary><div class="grid g-2" style="margin-top:8px"><pre class="json">${esc(JSON.stringify(r.before, null, 2))}</pre><pre class="json">${esc(JSON.stringify(r.after, null, 2))}</pre></div></details></div>`).join("")}</div>` : ""}
      </div></aside>`;
    closeDrawer();
    wrap.id = "drawer";
    document.body.appendChild(wrap);
    wrap.querySelector(".drawer-backdrop").onclick = closeDrawer;
    wrap.querySelector("[data-close]").onclick = closeDrawer;
    const pr = wrap.querySelector("[data-promote]");
    if (pr) pr.onclick = async () => {
      try {
        const r = await api(`/api/plans/${p.id}/promote`, { method: "POST", body: { guild_id: +guild, requester_id: +(store.get("gg.requester") || 1001) } });
        toast(`Production plan ${r.id} ready: approve it to go live.`, "ok");
        openPlan(r);
      } catch (e) { toast(e.message, "err"); }
    };
    const rb = wrap.querySelector("[data-rollback]");
    if (rb) rb.onclick = async () => {
      try {
        const r = await api(`/api/plans/${p.id}/rollback`, { method: "POST", body: { guild_id: +guild, requester_id: +(store.get("gg.requester") || 1001) } });
        toast(`Rollback plan ${r.id} proposed: review and approve it.`, "ok");
        openPlan(r);
      } catch (e) { toast(e.message, "err"); }
    };
    const ap = wrap.querySelector("[data-approve]");
    if (ap) ap.onclick = async () => {
      try {
        const r = await api(`/api/plans/${p.id}/approve`, { method: "POST", body: { guild_id: +guild } });
        toast(`Plan ${r.id}: ${r.status}`, r.status === "applied" ? "ok" : "err");
        openPlan(r); route();
      } catch (e) { toast(e.message, "err"); }
    };
  }
  function closeDrawer() { document.getElementById("drawer")?.remove(); }
  document.addEventListener("keydown", (ev) => { if (ev.key === "Escape") closeDrawer(); });

  // Human-readable diff of a Flagsmith flag before/after (environment default + overrides).
  function flagState(body) {
    if (!body || !body.environment_default) return null;
    const d = body.environment_default;
    const val = (v) => (v && v.value != null ? ` = ${v.value}` : "");
    const lines = { "Everyone": `${d.enabled ? "ON" : "OFF"}${val(d.value)}` };
    (body.segment_overrides || []).forEach((o) => { lines[`Segment #${o.segment.id}`] = `${o.enabled ? "ON" : "OFF"}${val(o.value)}`; });
    return lines;
  }
  function flagDiff(before, after) {
    const a = flagState(before), b = flagState(after);
    if (!a && !b) return after && after.segment ? `<div class="muted small">Created segment <b>${esc(after.segment)}</b></div>` : "";
    const keys = [...new Set([...Object.keys(a || {}), ...Object.keys(b || {})])];
    return `<table class="table" style="border:1px solid var(--border);border-radius:8px"><thead><tr><th>Scope</th><th>Before</th><th>After</th></tr></thead><tbody>${keys.map((k) => {
      const x = (a || {})[k] ?? "—", y = (b || {})[k] ?? "removed", changed = x !== y;
      return `<tr><td>${esc(k)}</td><td class="${changed ? "muted" : ""}">${esc(x)}</td><td>${changed ? `<b>${esc(y)}</b>` : esc(y)}</td></tr>`;
    }).join("")}</tbody></table>`;
  }

  views.servers = async (el) => {
    const servers = await api("/api/servers");
    const levels = [["default", "Default"], ["suggest", "Suggest only"], ["approve", "Needs approval"], ["auto_staging", "Auto in staging"]];
    el.innerHTML = `
      <div class="page-head"><div><h1>Servers</h1><p>Each Discord server is a Flagsmith identity (<code>guild:&lt;id&gt;</code>) in the <code>guildgate-control</code> environment. Its autonomy is an identity override, so it's visible and auditable in Flagsmith, and can be changed in Discord with <code>@guildgate autonomy auto_staging</code>.</p></div></div>
      <div class="grid g-2">
        <div class="card card-pad stack">
          <h2>Set autonomy for a server</h2>
          <label class="field">Server (guild) ID<input class="input" id="sid" value="${esc(guild)}"></label>
          <div class="seg" id="levels">${levels.map(([v, l]) => `<button data-v="${v}">${l}</button>`).join("")}</div>
          <div id="effective" class="muted small">Loading effective controls…</div>
        </div>
        <div class="card card-pad stack">
          <h2>What each level means</h2>
          <div><span class="chip">suggest</span> plans are shown but can never run.</div>
          <div><span class="chip info">approve</span> every plan needs a Release Captain's click. The default.</div>
          <div><span class="chip ok">auto_staging</span> low-risk plans that don't touch production run straight away; everything else still needs approval.</div>
        </div>
      </div>
      <div class="card"><div class="card-head"><h2>Servers with overrides</h2><span class="muted small">from Flagsmith identity overrides</span></div>
        ${servers.length ? `<table class="table"><thead><tr><th>Server</th><th>Overrides</th></tr></thead><tbody>${servers.map((s) => `<tr><td><code>guild:${esc(s.guild_id)}</code></td><td class="row">${Object.entries(s.overrides).map(([k, v]) => `<span class="chip accent">${esc(k.replace("guildgate_", ""))} = ${esc(v.value ?? (v.enabled ? "on" : "off"))}</span>`).join("")}</td></tr>`).join("")}</tbody></table>` : `<div class="empty"><b>No per-server overrides</b>Every server uses the defaults from the control environment.</div>`}
      </div>`;
    const showEffective = async () => {
      const id = $("#sid").value.trim();
      if (!/^[1-9]\d*$/.test(id)) { $("#effective").textContent = "Enter a positive numeric server ID."; return; }
      const c = await api(`/api/controls/${id}`);
      const override = servers.find((s) => s.guild_id === id)?.overrides?.guildgate_autonomy;
      $("#levels").querySelectorAll("button").forEach((b) => b.classList.toggle("on", override ? b.dataset.v === override.value : b.dataset.v === "default"));
      $("#effective").innerHTML = `Effective for <code>guild:${esc(id)}</code>: autonomy <b>${esc(c.autonomy)}</b> · strategy <b>${esc(c.planner_strategy)}</b>${c.halted ? ' · <span style="color:var(--danger)">halted</span>' : ""}`;
    };
    $("#sid").onchange = () => showEffective().catch((e) => toast(e.message, "err"));
    $("#levels").onclick = async (ev) => {
      const b = ev.target.closest("button"); if (!b) return;
      const id = $("#sid").value.trim();
      if (!/^[1-9]\d*$/.test(id)) { toast("Enter a positive numeric server ID.", "err"); $("#sid").focus(); return; }
      try {
        await api(`/api/servers/${id}/autonomy`, { method: "POST", body: { autonomy: b.dataset.v === "default" ? null : b.dataset.v } });
        toast(`Server ${id}: autonomy ${b.dataset.v} (Flagsmith identity override)`, "ok");
        route();
      } catch (e) { toast(e.message, "err"); }
    };
    showEffective().catch((e) => toast(e.message, "err"));
  };

  views.changes = async (el) => {
    const env = store.get("gg.env") || "";
    const changes = await api(`/api/changes?hours=168${env ? `&environment=${env}` : ""}`);
    el.innerHTML = `
      <div class="page-head"><div><h1>Changes</h1><p>Every flag change in Flagsmith — from Guildgate, the dashboard, the API or the CLI — arrives as a signed webhook and is kept here. In Discord, ask <code>@guildgate what changed in prod today?</code></p></div>
        <div class="seg" id="envs">${[["", "All"], ["production", "Production"], ["staging", "Staging"]].map(([v, l]) => `<button data-v="${v}" class="${v === env ? "on" : ""}">${l}</button>`).join("")}</div></div>
      <form class="card card-pad row" id="askform">
        <input class="input" id="q" style="flex:1" value="what changed in prod today?">
        <button class="btn btn-primary">Ask</button>
      </form>
      <div id="answer"></div>
      <div class="card"><div class="card-head"><h2>Last 7 days</h2><span class="muted small">${changes.length} change(s)</span></div>
        ${changes.length ? `<ul class="feed">${changes.map(changeRow).join("")}</ul>` : `<div class="empty"><b>No changes recorded</b>Check the Flagsmith webhook points at <code>/webhooks/flagsmith</code>.</div>`}</div>`;
    $("#envs").onclick = (ev) => { const b = ev.target.closest("button"); if (b) { store.set("gg.env", b.dataset.v); route(); } };
    $("#askform").onsubmit = async (ev) => {
      ev.preventDefault();
      try {
        const res = await api("/api/changes/ask", { method: "POST", body: { question: $("#q").value } });
        const [head, ...lines] = res.answer.split("\n");
        $("#answer").innerHTML = `<div class="card card-pad stack"><h2>${esc(head)}</h2>${lines.length ? `<div class="mono small">${lines.map(esc).join("<br>")}</div>` : ""}</div>`;
      } catch (e) { toast(e.message, "err"); }
    };
  };

  const EXPERIMENTS = {
    member: { tab: "Member quest", flag: "quest_onboarding", goal: "first_quest_completed", guard: null,
              control: "checklist (control)", unit: "members", verb: "completed the quest" },
    agent: { tab: "Agent planner", flag: "guildgate_planner_strategy", goal: "plan_correct", guard: "plan_unsafe",
             control: "stale_catalogue (control)", unit: "runs", verb: "plans correct" },
  };
  views.experiment = async (el) => {
    const preset = store.get("gg.exp") || "member";
    const cfg = EXPERIMENTS[preset];
    const data = await api(`/api/experiment?preset=${preset}`);
    const exp = data.experiment;
    const tabs = `<div class="seg" id="exptabs">${Object.entries(EXPERIMENTS).map(([k, v]) => `<button data-k="${k}" class="${k === preset ? "on" : ""}">${v.tab}</button>`).join("")}</div>`;
    if (!exp) {
      el.innerHTML = `<div class="page-head"><div><h1>Experiments</h1></div>${tabs}</div><div class="card empty"><b>No experiment yet</b>Run <code>python -m guildgate.experiment_setup setup --preset ${preset}</code>.</div>`;
    } else {
      const payload = data.results?.results?.payload;
      const goal = payload?.metrics?.[0];
      const guard = payload?.metrics?.[1];
      const variants = goal ? Object.entries(goal.variants) : [];
      const rate = (v) => (v.n ? v.sum / v.n : 0);
      const label = (k) => (k === "control" ? cfg.control : k);
      const treatment = variants.find(([k]) => k !== "control")?.[0];
      const inf = treatment ? goal?.inference?.[treatment] : null;
      const minN = variants.length ? Math.min(...variants.map(([, v]) => v.n)) : 0;
      const verdict = !variants.length ? "Waiting for the first exposures."
        : minN < 50 ? `Continue collecting data: ${minN} ${cfg.unit} in the smallest arm; Flagsmith reports inference from 50.`
        : inf && inf.chance_to_win >= 0.95 ? `${treatment} is very likely better (≥95% chance). Ship it with the same flag.`
        : inf && inf.chance_to_win <= 0.05 ? "Control is very likely better. Keep control." : "Inconclusive so far: keep the experiment running.";
      const exposed = variants.reduce((a, [, v]) => a + v.n, 0);
      const local = data.local;
      el.innerHTML = `
        <div class="page-head"><div><h1>${esc(exp.name)}</h1><p>${esc(exp.hypothesis)}</p></div><div class="row">${tabs}<span class="chip ${{ running: "ok", created: "warn", paused: "warn", completed: "info" }[exp.status] || ""}"><span class="dot"></span>${esc(exp.status)}</span></div></div>
        <section class="grid g-3">
          <div class="card stat"><span class="n">${exposed}</span><span class="l">Exposed ${cfg.unit} (Flagsmith identities)</span></div>
          <div class="card stat"><span class="n">${inf ? `${Math.round((inf.chance_to_win ?? 0) * 100)}%` : "—"}</span><span class="l">Chance ${esc(treatment || "the variant")} beats control${inf && inf.lift != null ? ` · lift ${(inf.lift * 100).toFixed(1)}% (95% CI ${(inf.ci_low * 100).toFixed(1)}% to ${(inf.ci_high * 100).toFixed(1)}%)` : ""}</span></div>
          <div class="card stat"><span class="n">${payload?.srm_p_value != null ? payload.srm_p_value.toFixed(3) : "—"}</span><span class="l">Sample-ratio check (p-value)</span></div>
        </section>
        <div class="card card-pad row"><b>Decision:</b><span>${esc(verdict)}</span></div>
        <section class="grid g-2">
          ${variants.length ? variants.map(([k, v]) => {
            const g = guard?.variants?.[k];
            return `<div class="card variant"><div class="row"><h2>${esc(label(k))}</h2>${k === "control" ? '<span class="chip">control</span>' : '<span class="chip accent">treatment</span>'}</div>
              <div class="big">${Math.round(rate(v) * 100)}%</div><div class="muted">${cfg.verb} · ${v.sum} of ${v.n}</div>
              <div class="bar ${k === "control" ? "" : "ok"}"><span style="width:${Math.round(rate(v) * 100)}%"></span></div>
              ${cfg.guard ? `<div class="muted small">Unsafe (guardrail): ${g ? `${Math.round(rate(g) * 100)}% · ${g.sum} of ${g.n}` : "—"}</div>` : ""}</div>`;
          }).join("") : `<div class="card empty" style="grid-column:1/-1"><b>No results yet</b>${exp.status === "created" ? `Start it with <code>experiment_setup start --preset ${preset}</code>.` : "Results appear after a refresh (Flagsmith allows one every 5 minutes)."}</div>`}
        </section>
        ${local ? `<div class="card card-pad stack"><h2>Guildgate's own count</h2><p class="muted small">Unique members, team and bot accounts excluded. Should match Flagsmith after a refresh.</p><div class="row">${Object.entries(local).map(([k, v]) => `<span class="chip">${esc(k)}: ${v.completed} / ${v.exposed}</span>`).join("")}</div></div>` : ""}
        <div class="card card-pad row"><span class="muted">Flag:</span><code>${cfg.flag}</code><span class="muted">Metric:</span><span class="chip ok">${cfg.goal} ↑</span>${cfg.guard ? `<span class="chip danger">${cfg.guard} ↓</span>` : ""}<div style="flex:1"></div>
          <button class="btn" id="refresh">Refresh results</button>
          <a class="btn" target="_blank" rel="noopener" href="http://localhost:8000/">Open in Flagsmith ↗</a></div>`;
      const refresh = $("#refresh");
      if (refresh) refresh.onclick = async () => {
        try { await api(`/api/experiment/refresh?preset=${preset}`, { method: "POST" }); toast("Flagsmith is recomputing; reload in a few seconds.", "ok"); }
        catch (e) { toast(e.message, "err"); }
      };
    }
    $("#exptabs").onclick = (ev) => { const b = ev.target.closest("button"); if (b) { store.set("gg.exp", b.dataset.k); route(); } };
  };

  views.health = async (el) => {
    const checks = await api("/api/doctor");
    const fails = checks.filter((c) => !c.ok && !c.warn).length;
    el.innerHTML = `
      <div class="page-head"><div><h1>Health</h1><p>The same checks as <code>@guildgate doctor</code> and <code>python -m guildgate.doctor</code>: Flagsmith, keys, flags, webhooks, the model, and the Discord server.</p></div><span class="chip ${fails ? "danger" : "ok"}"><span class="dot"></span>${fails ? `${fails} to fix` : "all good"}</span></div>
      <div class="card"><table class="table"><thead><tr><th>Check</th><th>Result</th><th>How to fix</th></tr></thead><tbody>
        ${checks.map((c) => `<tr><td><span class="chip ${c.ok ? "ok" : c.warn ? "warn" : "danger"}">${c.ok ? "ok" : c.warn ? "warn" : "fail"}</span> ${esc(c.name)}</td><td class="muted">${esc(c.detail)}</td><td class="small">${c.ok ? "" : esc(c.fix)}</td></tr>`).join("")}
      </tbody></table></div>`;
  };

  views.members = async (el) => {
    const member = store.get("gg.member") || "123456789";
    el.innerHTML = `
      <div class="page-head"><div><h1>Members &amp; demo app</h1><p>Discord roles sync to Flagsmith traits on the member's identity, and segments built on them change what the product shows. Toggle roles here (the same code path as the bot's role sync) and watch Questboard update.</p></div></div>
      <div class="grid member-layout">
        <div class="stack">
          <div class="card card-pad stack">
            <label class="field">Discord member ID<input class="input" id="mid" value="${esc(member)}"></label>
            ${ROLES.map((r) => `<div class="role-toggle"><span><span class="role-dot" style="background:${r.colour}"></span>${r.name}<div class="muted small">trait <code>${r.trait}</code></div></span><label class="switch"><input type="checkbox" data-role="${r.name}"><span></span></label></div>`).join("")}
            <button class="btn btn-primary" id="sync">Sync roles to Flagsmith</button>
            <div class="muted small" id="synced"></div>
          </div>
          <div class="card"><div class="card-head"><h2>Flags for this member</h2></div><div id="mflags" class="card-pad muted small">Sync to load.</div></div>
        </div>
        <iframe class="preview" id="preview" title="Questboard demo app" src="/demo/${esc(member)}"></iframe>
      </div>`;
    const load = async (roles) => {
      const id = $("#mid").value.trim(); store.set("gg.member", id);
      const res = await api(`/api/members/${id}/roles`, { method: "POST", body: { roles } });
      $("#mflags").innerHTML = Object.entries(res.flags).filter(([k]) => !k.startsWith("guildgate_")).sort().map(([k, v]) => `<div class="row" style="justify-content:space-between;padding:4px 0"><code>${esc(k)}</code><span class="chip ${v.enabled ? "ok" : ""}">${v.enabled ? "on" : "off"}</span></div>`).join("");
      $("#synced").textContent = `Synced ${new Date().toLocaleTimeString()} · traits ${Object.entries(res.traits).map(([k, v]) => `${k}=${v}`).join(", ")}`;
      $("#preview").src = `/demo/${id}?t=${Date.now()}`;
    };
    $("#sync").onclick = () => load([...document.querySelectorAll("#view [data-role]:checked")].map((i) => i.dataset.role)).catch((e) => toast(e.message, "err"));
  };

  // ---------- router + auth ----------
  function renderNav(current) {
    $("#nav").innerHTML = PAGES.map(([id, label]) => `<a href="#${id}" class="${id === current ? "active" : ""}">${ICON[id]}${label}</a>`).join("");
  }
  let routeSeq = 0;
  async function route() {
    const page = (location.hash.slice(1) || "overview").split("?")[0];
    const id = views[page] ? page : "overview";
    const seq = ++routeSeq;
    renderNav(id);
    const view = $("#view");
    view.innerHTML = `<div class="card card-pad stack"><div class="skeleton" style="width:40%"></div><div class="skeleton"></div><div class="skeleton" style="width:70%"></div></div>`;
    // Render off-screen, then swap in only if the user hasn't moved to another page meanwhile.
    const el = document.createElement("div");
    el.className = "content-inner";
    renderRoot = el;
    try { await views[id](el); } catch (e) {
      if (e.message === "unauthorised") return;
      el.innerHTML = `<div class="card empty"><b>Couldn't load this page</b>${esc(e.message)}</div>`;
    }
    if (seq !== routeSeq) return;
    view.replaceChildren(...el.childNodes);
    renderRoot = null;
  }
  function askForToken(msg = "") {
    if ($(".modal-backdrop")) return;
    const wrap = document.createElement("div");
    wrap.className = "modal-backdrop";
    wrap.innerHTML = `<form class="card modal"><div class="brand"><div class="brand-mark">G</div><div><div class="brand-name">Guildgate console</div><div class="brand-sub">Enter the API token from GUILDGATE_API_TOKEN</div></div></div>
      ${msg ? `<div class="chip danger">${esc(msg)}</div>` : ""}
      <input class="input" type="password" id="tok" placeholder="API token" autofocus>
      <button class="btn btn-primary btn-lg">Open console</button>
      <p class="muted small">The token is kept in this browser only.</p></form>`;
    document.body.appendChild(wrap);
    wrap.querySelector("form").onsubmit = (ev) => {
      ev.preventDefault(); token = $("#tok").value.trim(); store.set("gg.token", token); wrap.remove();
      refreshHeader(); route();
    };
  }
  $("#signout").onclick = () => { store.del("gg.token"); token = ""; lastControls = null; ++routeSeq; $("#view").replaceChildren(); askForToken(); };
  window.addEventListener("hashchange", () => { closeDrawer(); route(); });
  if (!token) askForToken(); else { refreshHeader(); route(); }
  setInterval(() => { if (token) refreshHeader(); }, 15000);
})();
