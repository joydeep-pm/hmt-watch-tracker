/* HMT Watch Tracker — Interactive SPA Client */

(() => {
  "use strict";

  const state = {
    view: "watchlist",
    watches: [],
    proxies: [],
    channels: [],
    events: [],
    settings: {},
    engine: {},
    summary: {},
    presets: [],
    sources: [],
    filterStatus: "all",
    searchQuery: "",
    layout: "cards",
    lastSeenEventId: null,
    refreshTimer: null,
  };

  const VIEW_META = {
    watchlist: ["Watchlist", "Track official hmtwatches.in stock drops locally with proxy rotation"],
    catalog: ["Catalog & Presets", "Add popular HMT models or scan live hmtwatches.in listings"],
    proxies: ["Proxies & IP", "Switch between your local IP and HTTP/HTTPS/SOCKS5 proxy pools"],
    alerts: ["Alerts & Channels", "Configure Telegram, Discord, ntfy.sh, webhooks, and desktop chimes"],
    logs: ["Logs & Settings", "Tune polling cadence, jitter, backups, and inspect event history"],
  };

  const STATUS_LABEL = {
    in_stock: "In Stock",
    out_of_stock: "Out of Stock",
    coming_soon: "Coming Soon",
    unknown: "Unchecked",
  };

  const MODE_LABEL = {
    direct: "Direct (Local IP)",
    round_robin: "Round-Robin Proxy",
    random: "Random Proxy",
    failover: "Smart Failover",
  };

  // ---- Utilities ----

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  function esc(val) {
    return String(val ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatPrice(val) {
    if (val === null || val === undefined || isNaN(Number(val))) return "MRP —";
    return "₹" + Number(val).toLocaleString("en-IN", { maximumFractionDigits: 0 });
  }

  function relTime(iso) {
    if (!iso) return "Never";
    const diff = Math.max(0, Math.floor((Date.now() - new Date(iso).getTime()) / 1000));
    if (diff < 10) return "Just now";
    if (diff < 60) return `${diff}s ago`;
    if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
    if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
    return `${Math.floor(diff / 86400)}d ago`;
  }

  function formatIST(iso) {
    if (!iso) return "—";
    try {
      return new Date(iso).toLocaleString("en-IN", {
        timeZone: "Asia/Kolkata",
        day: "2-digit",
        month: "short",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      });
    } catch {
      return iso;
    }
  }

  function countdownTo(iso) {
    if (!iso) return "—";
    const diff = Math.floor((new Date(iso).getTime() - Date.now()) / 1000);
    if (diff <= 0) return "Due now";
    if (diff < 60) return `${diff}s`;
    const m = Math.floor(diff / 60);
    const s = diff % 60;
    return `${m}m ${String(s).padStart(2, "0")}s`;
  }

  function toast(message, kind = "info") {
    const stack = $("#toast-stack");
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = message;
    stack.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transform = "translateY(8px)";
      setTimeout(() => el.remove(), 220);
    }, 3800);
  }

  function playChime() {
    try {
      const ctx = new (window.AudioContext || window.webkitAudioContext)();
      const playTone = (freq, start, dur) => {
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = "sine";
        osc.frequency.value = freq;
        gain.gain.setValueAtTime(0.001, ctx.currentTime + start);
        gain.gain.exponentialRampToValueAtTime(0.14, ctx.currentTime + start + 0.02);
        gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + start + dur);
        osc.connect(gain).connect(ctx.destination);
        osc.start(ctx.currentTime + start);
        osc.stop(ctx.currentTime + start + dur);
      };
      playTone(659.25, 0, 0.22);
      playTone(987.77, 0.16, 0.34);
    } catch {
      // Audio blocked by browser policy
    }
  }

  function sendBrowserNotification(title, body, url) {
    if (state.settings.sound_alert === "true") playChime();
    if (
      state.settings.desktop_notify === "true" &&
      "Notification" in window &&
      Notification.permission === "granted"
    ) {
      const n = new Notification(title, { body });
      if (url) {
        n.onclick = () => window.open(url, "_blank", "noopener");
      }
    }
  }

  async function api(path, options = {}) {
    const opts = {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    };
    const res = await fetch(path, opts);
    let data = {};
    const ct = res.headers.get("content-type") || "";
    if (ct.includes("application/json")) {
      data = await res.json();
    } else {
      data = { detail: await res.text() };
    }
    if (!res.ok) {
      throw new Error(data.detail || `Request failed (${res.status})`);
    }
    return data;
  }

  // ---- Navigation ----

  function switchView(view) {
    if (!VIEW_META[view]) return;
    state.view = view;
    $$(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
    Object.keys(VIEW_META).forEach((k) => {
      const sec = $(`#view-${k}`);
      if (sec) sec.classList.toggle("hidden", k !== view);
    });
    $("#page-title").textContent = VIEW_META[view][0];
    $("#page-subtitle").textContent = VIEW_META[view][1];
    $("#sidebar").classList.remove("open");

    if (view === "catalog") loadPresets();
    if (view === "proxies") loadProxies();
    if (view === "alerts") loadChannels();
    if (view === "logs") loadEvents();
  }

  // ---- Data Loaders ----

  async function loadAll(checkNewAlerts = false) {
    try {
      const [ov, ws, ev] = await Promise.all([
        api("/api/overview"),
        api("/api/watches"),
        api(`/api/events?limit=80&event_type=${encodeURIComponent($("#events-filter").value || "all")}`),
      ]);
      state.summary = ov.summary || {};
      state.engine = ov.engine || {};
      state.settings = ov.settings || {};
      state.watches = ws.watches || [];

      if (checkNewAlerts && ev.events && ev.events.length) {
        const newest = ev.events[0];
        if (state.lastSeenEventId !== null && newest.id > state.lastSeenEventId) {
          const fresh = ev.events.filter((e) => e.id > state.lastSeenEventId);
          fresh.reverse().forEach((e) => {
            if (e.event_type === "restock") {
              toast(e.title, "success");
              sendBrowserNotification(e.title, e.message, e.watch_url);
            } else if (e.event_type === "price_drop") {
              toast(e.title, "warning");
            }
          });
        }
        state.lastSeenEventId = newest.id;
      } else if (state.lastSeenEventId === null && ev.events && ev.events.length) {
        state.lastSeenEventId = ev.events[0].id;
      }

      state.events = ev.events || [];
      renderOverview();
      renderWatchlist();
      renderSettingsForm();
      if (state.view === "logs") renderEvents();
    } catch (err) {
      console.error("Refresh failed:", err);
    }
  }

  async function loadPresets() {
    try {
      const data = await api("/api/catalog/presets");
      state.presets = data.presets || [];
      state.sources = data.sources || [];
      renderPresets();
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function loadProxies() {
    try {
      const data = await api("/api/proxies");
      state.proxies = data.proxies || [];
      state.settings.proxy_mode = data.mode || "direct";
      renderProxies(data.direct_ip);
      renderProxySelectOptions();
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function loadChannels() {
    try {
      const data = await api("/api/channels");
      state.channels = data.channels || [];
      renderChannels();
      renderSettingsForm();
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function loadEvents() {
    try {
      const ft = $("#events-filter").value || "all";
      const data = await api(`/api/events?limit=100&event_type=${encodeURIComponent(ft)}`);
      state.events = data.events || [];
      renderEvents();
    } catch (err) {
      toast(err.message, "error");
    }
  }

  // ---- Rendering ----

  function renderOverview() {
    const w = state.summary.watches || {};
    const p = state.summary.proxies || {};
    const c = state.summary.channels || {};

    $("#stat-total").textContent = w.total ?? 0;
    $("#stat-active-note").textContent = `${w.active ?? 0} active`;
    $("#stat-instock").textContent = w.in_stock ?? 0;
    $("#stat-oos").textContent = w.out_of_stock ?? 0;
    $("#stat-coming-note").textContent = `${w.coming_soon ?? 0} coming soon`;
    $("#stat-restocks").textContent = w.total_restocks ?? 0;
    $("#stat-error-note").textContent = `${w.errors ?? 0} with errors`;

    $("#badge-watches").textContent = w.total ?? 0;
    $("#badge-proxies").textContent = p.enabled ?? 0;
    $("#badge-channels").textContent = c.enabled ?? 0;

    const eng = state.engine || {};
    const isOn = !!eng.poll_enabled;
    const inCooldown = !!eng.in_cooldown;
    const outsideHours = !!eng.outside_active_hours;
    $("#toggle-polling").checked = isOn;
    const dot = $("#engine-dot");
    dot.className = "status-dot" + (eng.is_checking || inCooldown ? " busy" : isOn && !outsideHours ? " on" : "");
    $("#engine-label").textContent = eng.is_checking
      ? "Checking…"
      : inCooldown
      ? "Cooling Down"
      : !isOn
      ? "Polling Paused"
      : outsideHours
      ? "Resting (Off-Hours)"
      : "Polling Active";

    const modeName = MODE_LABEL[eng.proxy_mode] || "Direct (Local IP)";
    const savedNote = eng.last_requests_saved > 0 ? `<br/>Saved: <span class="mono">${eng.last_requests_saved}</span> reqs` : "";
    const nextLabel = inCooldown
      ? `Resumes in ${countdownTo(eng.cooldown_until)}`
      : !isOn
      ? "Paused"
      : outsideHours
      ? "Active hours (IST)"
      : countdownTo(eng.next_check_at);
    $("#sidebar-meta").innerHTML = `Next check: <span class="mono">${esc(nextLabel)}</span><br/>Mode: ${esc(modeName)}${savedNote}`;

    $("#chip-ip").textContent = eng.last_exit_ip || (eng.proxy_mode === "direct" ? "Local IP" : modeName);

    const banner = $("#activity-banner");
    if (eng.is_checking) {
      banner.classList.remove("hidden");
      $("#activity-text").textContent = `Checking live stock: ${eng.current_watch_name || "watchlist"}…`;
    } else {
      banner.classList.add("hidden");
    }

    const cb = $("#cooldown-banner");
    if (inCooldown) {
      cb.classList.remove("hidden");
      $("#cooldown-text").textContent = `Cooldown active (${countdownTo(eng.cooldown_until)} remaining): ${eng.cooldown_reason || "Rate-limit protection triggered."}`;
    } else {
      cb.classList.add("hidden");
    }
  }

  function filteredWatches() {
    const q = state.searchQuery.trim().toLowerCase();
    return state.watches.filter((w) => {
      if (state.filterStatus !== "all" && w.status !== state.filterStatus) return false;
      if (!q) return true;
      const hay = [w.name, w.collection, w.movement, w.dial_color, w.model_no, w.product_id, w.url]
        .filter(Boolean)
        .join(" ")
        .toLowerCase();
      return hay.includes(q);
    });
  }

  function historyStripHTML(hist) {
    const slots = 14;
    const list = (hist || []).slice(-slots);
    const pad = Math.max(0, slots - list.length);
    let out = "";
    for (let i = 0; i < pad; i++) out += `<span class="history-tick" title="No check yet"></span>`;
    for (const h of list) {
      const tip = `${STATUS_LABEL[h.status] || h.status} • ${formatIST(h.checked_at)}${h.latency_ms ? ` (${h.latency_ms}ms)` : ""}`;
      out += `<span class="history-tick ${esc(h.status)}" title="${esc(tip)}"></span>`;
    }
    return out;
  }

  function renderWatchlist() {
    const container = $("#watchlist-container");
    const items = filteredWatches();

    if (!items.length) {
      container.innerHTML = `
        <div class="panel">
          <div class="empty-state">
            <h3>No watches match this view</h3>
            <p>${state.watches.length ? "Try clearing your search or status filter." : "Add an hmtwatches.in link or pick from popular presets to start tracking."}</p>
            <button class="btn btn-primary" onclick="document.getElementById('btn-open-add-watch').click()">+ Add Watch</button>
          </div>
        </div>`;
      return;
    }

    if (state.layout === "table") {
      container.innerHTML = `
        <div class="panel">
          <div class="table-wrap">
            <table class="data-table">
              <thead>
                <tr>
                  <th>Watch</th>
                  <th>Status</th>
                  <th>Price</th>
                  <th>Specs</th>
                  <th>History</th>
                  <th>Last Check</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                ${items
                  .map(
                    (w) => `
                  <tr class="${w.enabled ? "" : "paused"}">
                    <td>
                      <div style="font-weight:700;">${esc(w.name)}</div>
                      <div class="mono" style="font-size:11.5px; color:var(--ink-muted);">${w.product_id ? `ID #${esc(w.product_id)}` : "Custom URL"}${w.priority === "high" ? " • HIGH" : ""}</div>
                    </td>
                    <td><span class="badge badge-${esc(w.status)}">${esc(STATUS_LABEL[w.status] || w.status)}</span></td>
                    <td class="mono" style="font-weight:700;">${formatPrice(w.price)}</td>
                    <td style="font-size:12px; color:var(--ink-secondary);">${esc([w.movement, w.dial_color, w.collection].filter(Boolean).join(" · ") || "—")}</td>
                    <td><div class="history-strip" style="width:110px;">${historyStripHTML(w.recent_history)}</div></td>
                    <td class="mono" style="font-size:12px; color:var(--ink-secondary);">${esc(relTime(w.last_checked_at))}${w.last_latency_ms ? `<br/><span style="color:var(--ink-muted);">${w.last_latency_ms}ms</span>` : ""}</td>
                    <td>
                      <div style="display:flex; gap:5px;">
                        <button class="btn btn-sm" data-act="check" data-id="${w.id}" title="Check now">Check</button>
                        <button class="btn btn-sm" data-act="history" data-id="${w.id}" title="View history">Log</button>
                        <button class="btn btn-sm" data-act="edit" data-id="${w.id}" title="Edit">Edit</button>
                        <a class="btn btn-sm" href="${esc(w.url)}" target="_blank" rel="noopener" title="Open on hmtwatches.in">↗</a>
                      </div>
                    </td>
                  </tr>`
                  )
                  .join("")}
              </tbody>
            </table>
          </div>
        </div>`;
      return;
    }

    container.innerHTML = `<div class="watch-grid">
      ${items
        .map((w) => {
          const specs = [
            w.movement,
            w.dial_color,
            w.collection,
            w.product_id ? `#${w.product_id}` : null,
          ]
            .filter(Boolean)
            .map((s) => `<span>${esc(s)}</span>`)
            .join('<span class="spec-sep">·</span>');
          const priceDrop =
            w.previous_price && w.price && Number(w.price) < Number(w.previous_price);
          return `
            <article class="watch-card ${w.enabled ? "" : "paused"}">
              <div class="watch-card-top">
                <div class="watch-title-group">
                  <h3 class="watch-name">${esc(w.name)}</h3>
                  <div class="watch-specs">${specs || "<span>hmtwatches.in</span>"}</div>
                </div>
                <span class="badge badge-${esc(w.status)}">${esc(STATUS_LABEL[w.status] || w.status)}</span>
              </div>

              <div class="watch-price-row">
                <div>
                  <span class="price-main">${formatPrice(w.price)}</span>
                  ${priceDrop ? `<span class="price-prev">${formatPrice(w.previous_price)}</span>` : ""}
                </div>
                <span class="priority-tag ${w.priority === "high" ? "high" : ""}">${w.enabled ? esc(w.priority) + " priority" : "Paused"}</span>
              </div>

              <div>
                <div class="history-strip" title="Last 14 stock checks">${historyStripHTML(w.recent_history)}</div>
              </div>

              <div class="watch-meta">
                <span class="mono">Checked: ${esc(relTime(w.last_checked_at))}${w.last_latency_ms ? ` (${w.last_latency_ms}ms)` : ""}</span>
                <span class="mono">${esc(w.proxy_label || (w.last_exit_ip ? `IP ${w.last_exit_ip}` : "Global route"))}</span>
              </div>

              ${w.last_error ? `<div class="watch-error">${esc(w.last_error)}</div>` : ""}

              <div class="watch-actions">
                <button class="btn btn-sm btn-primary" data-act="check" data-id="${w.id}">Check Now</button>
                <button class="btn btn-sm" data-act="history" data-id="${w.id}">History</button>
                <a class="btn btn-sm" href="${esc(w.url)}" target="_blank" rel="noopener">Store ↗</a>
                <span class="spacer"></span>
                <button class="btn btn-sm btn-ghost" data-act="toggle" data-id="${w.id}" title="${w.enabled ? "Pause" : "Resume"}">${w.enabled ? "Pause" : "Resume"}</button>
                <button class="btn btn-sm btn-ghost" data-act="edit" data-id="${w.id}">Edit</button>
                <button class="btn btn-sm btn-ghost" data-act="delete" data-id="${w.id}" style="color:var(--red);">Delete</button>
              </div>
            </article>`;
        })
        .join("")}
    </div>`;
  }

  function renderPresets() {
    $("#presets-grid").innerHTML = state.presets
      .map(
        (p) => `
        <div class="preset-card">
          <div>
            <h4>${esc(p.name)}</h4>
            <p>${esc(p.collection)} · ${esc(p.movement)} · ${esc(p.dial_color)} · <span class="mono">₹${Number(p.price).toLocaleString("en-IN")}</span></p>
          </div>
          <div style="display:flex; gap:8px; justify-content:space-between; align-items:center;">
            <a href="${esc(p.url)}" target="_blank" rel="noopener" style="font-size:12px;">View on HMT ↗</a>
            ${
              p.already_tracked
                ? `<span class="badge badge-healthy">Tracked</span>`
                : `<button class="btn btn-sm btn-primary" data-add-preset="${esc(p.url)}" data-preset-name="${esc(p.name)}" data-preset-priority="${esc(p.priority)}">+ Track</button>`
            }
          </div>
        </div>`
      )
      .join("");

    const sel = $("#catalog-source-select");
    if (sel && sel.options.length === 0) {
      sel.innerHTML = state.sources
        .map((s) => `<option value="${esc(s.url)}">${esc(s.label)}</option>`)
        .join("");
      if (state.sources.length) {
        $("#catalog-url-input").value = state.sources[0].url;
      }
    }
  }

  function renderProxies(directIp) {
    const mode = state.settings.proxy_mode || "direct";
    $$("#proxy-mode-grid .mode-card").forEach((c) => {
      c.classList.toggle("active", c.dataset.mode === mode);
    });
    if (directIp) {
      $("#direct-ip-value").textContent = directIp;
    }

    const tbody = $("#proxies-tbody");
    if (!state.proxies.length) {
      tbody.innerHTML = `<tr><td colspan="8" style="text-align:center; padding:28px; color:var(--ink-secondary);">No proxies added yet. Using your local IP directly, or paste proxies above to rotate IPs.</td></tr>`;
      return;
    }

    tbody.innerHTML = state.proxies
      .map(
        (p) => `
        <tr>
          <td style="font-weight:600;">${esc(p.label)}</td>
          <td class="mono" style="font-size:12px;">${esc(p.masked_url || "")}</td>
          <td><span class="badge badge-${esc(p.status)}">${esc(p.status)}</span></td>
          <td class="mono" style="font-size:12px;">${esc(p.last_ip || "—")}</td>
          <td class="mono" style="font-size:12px;">${p.last_latency_ms ? `${p.last_latency_ms}ms` : "—"}</td>
          <td class="mono" style="font-size:12px;">${p.success_count} / ${p.fail_count}</td>
          <td>
            <label class="switch">
              <input type="checkbox" data-proxy-toggle="${p.id}" ${p.enabled ? "checked" : ""} />
              <span class="slider"></span>
            </label>
          </td>
          <td>
            <div style="display:flex; gap:6px;">
              <button class="btn btn-sm" data-proxy-test="${p.id}">Test</button>
              <button class="btn btn-sm btn-danger" data-proxy-del="${p.id}">Delete</button>
            </div>
          </td>
        </tr>`
      )
      .join("");
  }

  function renderProxySelectOptions() {
    const sel = $("#wf-proxy");
    const cur = sel.value;
    sel.innerHTML =
      `<option value="">Use global routing mode</option>` +
      state.proxies
        .map((p) => `<option value="${p.id}">${esc(p.label)} (${p.enabled ? "enabled" : "disabled"})</option>`)
        .join("");
    if (cur) sel.value = cur;
  }

  function renderChannelDynamicFields() {
    const type = $("#ch-type").value;
    const box = $("#ch-dynamic-fields");
    const help = $("#ch-help-text");

    if (type === "telegram") {
      box.innerHTML = `
        <div class="form-grid" style="width:100%;">
          <div class="field full">
            <label for="ch-tg-token">Bot Token (from @BotFather)</label>
            <input class="input mono" id="ch-tg-token" placeholder="123456789:AAH..." required />
          </div>
          <div class="field full">
            <label for="ch-tg-chat">Numeric Chat ID</label>
            <div style="display:flex; gap:8px;">
              <input class="input mono" id="ch-tg-chat" placeholder="e.g. 987654321" required />
              <button type="button" class="btn btn-sm" id="btn-detect-chat-id">Detect Chat ID</button>
            </div>
          </div>
        </div>`;
      help.textContent = "Send /start to your bot in Telegram, then click Detect Chat ID.";
      $("#btn-detect-chat-id").onclick = detectTelegramChatId;
    } else if (type === "discord") {
      box.innerHTML = `
        <div class="field full">
          <label for="ch-discord-url">Discord Webhook URL</label>
          <input class="input mono" type="url" id="ch-discord-url" placeholder="https://discord.com/api/webhooks/..." required />
        </div>`;
      help.textContent = "Channel Settings → Integrations → Webhooks → Copy Webhook URL.";
    } else if (type === "ntfy") {
      box.innerHTML = `
        <div class="form-grid" style="width:100%;">
          <div class="field">
            <label for="ch-ntfy-server">Server URL</label>
            <input class="input mono" id="ch-ntfy-server" value="https://ntfy.sh" required />
          </div>
          <div class="field">
            <label for="ch-ntfy-topic">Topic Name</label>
            <input class="input mono" id="ch-ntfy-topic" placeholder="my-secret-hmt-alerts" required />
          </div>
        </div>`;
      help.textContent = "Subscribe to the same topic in the free ntfy mobile app (iOS/Android).";
    } else {
      box.innerHTML = `
        <div class="form-grid" style="width:100%;">
          <div class="field full">
            <label for="ch-wh-url">Webhook Endpoint URL</label>
            <input class="input mono" type="url" id="ch-wh-url" placeholder="https://example.com/hook" required />
          </div>
          <div class="field full">
            <label for="ch-wh-auth">Authorization Header (optional)</label>
            <input class="input mono" id="ch-wh-auth" placeholder="Bearer ..." />
          </div>
        </div>`;
      help.textContent = "Sends JSON payload (title, message, url, event_type) for WhatsApp gateways, Slack, or Home Assistant.";
    }
  }

  function renderChannels() {
    const list = $("#channels-list");
    if (!state.channels.length) {
      list.innerHTML = `<div style="grid-column:1/-1; text-align:center; padding:24px; color:var(--ink-secondary);">No notification channels configured yet. Add Telegram, Discord, ntfy, or a webhook above.</div>`;
      return;
    }
    list.innerHTML = state.channels
      .map(
        (c) => `
        <div class="channel-card">
          <div class="channel-head">
            <div>
              <div class="channel-type">${esc(c.type)}</div>
              <strong style="font-size:14.5px;">${esc(c.name)}</strong>
            </div>
            <label class="switch">
              <input type="checkbox" data-ch-toggle="${c.id}" ${c.enabled ? "checked" : ""} />
              <span class="slider"></span>
            </label>
          </div>
          <div style="font-size:12px; color:var(--ink-secondary);" class="mono">
            ${
              c.type === "telegram"
                ? `Chat ID: ${esc(c.config.chat_id || "—")} · Token: ${esc(c.config.bot_token || "—")}`
                : c.type === "ntfy"
                ? `${esc(c.config.server || "https://ntfy.sh")}/${esc(c.config.topic || "")}`
                : esc(c.config.webhook_url_preview || c.config.webhook_url || "Configured")
            }
          </div>
          ${c.last_error ? `<div class="watch-error">${esc(c.last_error)}</div>` : ""}
          <div style="display:flex; align-items:center; justify-content:space-between; gap:8px; margin-top:4px; padding-top:8px; border-top:1px solid var(--border);">
            <span style="font-size:11.5px; color:var(--ink-muted);">${c.last_sent_at ? `Last sent ${relTime(c.last_sent_at)}` : "Never sent"}</span>
            <div style="display:flex; gap:6px;">
              <button class="btn btn-sm" data-ch-test="${c.id}">Send Test</button>
              <button class="btn btn-sm btn-danger" data-ch-del="${c.id}">Delete</button>
            </div>
          </div>
        </div>`
      )
      .join("");
  }

  function renderSettingsForm() {
    $$("[data-setting]").forEach((el) => {
      const key = el.dataset.setting;
      const val = state.settings[key];
      if (val === undefined) return;
      if (el.type === "checkbox") {
        el.checked = val === "true";
      } else if (document.activeElement !== el) {
        el.value = val;
      }
    });
  }

  function renderEvents() {
    const el = $("#events-list");
    if (!state.events.length) {
      el.innerHTML = `<div class="empty-state"><h3>No activity yet</h3><p>Restocks, status changes, and system events will show up here.</p></div>`;
      return;
    }
    el.innerHTML = state.events
      .map(
        (e) => `
        <div class="event-row">
          <div class="event-main">
            <div class="event-title">
              <span class="badge badge-${esc(e.severity)} badge-plain">${esc(e.event_type.replace("_", " "))}</span>
              <span>${esc(e.title)}</span>
            </div>
            <div class="event-msg">${esc(e.message)}</div>
          </div>
          <div class="event-time">${esc(formatIST(e.created_at))}</div>
        </div>`
      )
      .join("");
  }

  // ---- Actions ----

  function openWatchModal(watch = null) {
    renderProxySelectOptions();
    $("#wf-id").value = watch ? watch.id : "";
    $("#wf-url").value = watch ? watch.url : "";
    $("#wf-name").value = watch ? watch.name : "";
    $("#wf-priority").value = watch ? watch.priority : "normal";
    $("#wf-target-price").value = watch && watch.target_price != null ? watch.target_price : "";
    $("#wf-interval").value = watch && watch.check_interval_sec != null ? watch.check_interval_sec : "";
    $("#wf-proxy").value = watch && watch.proxy_id != null ? String(watch.proxy_id) : "";
    $("#wf-notes").value = watch && watch.notes ? watch.notes : "";
    $("#wf-check-now-wrap").classList.toggle("hidden", !!watch);
    $("#watch-modal-title").textContent = watch ? "Edit Watch" : "Add Watch";
    $("#watch-modal-backdrop").classList.remove("hidden");
    setTimeout(() => $("#wf-url").focus(), 40);
  }

  function closeWatchModal() {
    $("#watch-modal-backdrop").classList.add("hidden");
  }

  async function submitWatchForm(e) {
    e.preventDefault();
    const id = $("#wf-id").value;
    const btn = $("#btn-save-watch");
    btn.disabled = true;
    try {
      const payload = {
        url: $("#wf-url").value.trim(),
        name: $("#wf-name").value.trim() || null,
        priority: $("#wf-priority").value,
        target_price: $("#wf-target-price").value ? Number($("#wf-target-price").value) : null,
        check_interval_sec: $("#wf-interval").value ? Number($("#wf-interval").value) : null,
        proxy_id: $("#wf-proxy").value ? Number($("#wf-proxy").value) : null,
        notes: $("#wf-notes").value.trim() || null,
      };
      if (id) {
        if (!$("#wf-target-price").value) payload.clear_target_price = true;
        if (!$("#wf-interval").value) payload.clear_interval = true;
        if (!$("#wf-proxy").value) payload.clear_proxy_id = true;
        await api(`/api/watches/${id}`, { method: "PATCH", body: JSON.stringify(payload) });
        toast("Watch updated", "success");
      } else {
        payload.check_immediately = $("#wf-check-now").checked;
        await api("/api/watches", { method: "POST", body: JSON.stringify(payload) });
        toast(payload.check_immediately ? "Watch added and checked" : "Watch added", "success");
      }
      closeWatchModal();
      await loadAll();
    } catch (err) {
      toast(err.message, "error");
    } finally {
      btn.disabled = false;
    }
  }

  async function openHistoryDrawer(watchId) {
    try {
      const data = await api(`/api/watches/${watchId}/history?limit=80`);
      const w = data.watch;
      const hist = data.history || [];
      $("#history-drawer-title").textContent = w.name;
      $("#history-drawer-subtitle").textContent = `${w.url}`;
      const body = $("#history-drawer-body");
      if (!hist.length) {
        body.innerHTML = `<div class="empty-state"><h3>No checks recorded yet</h3><p>Click "Check Now" to fetch live stock status for this watch.</p></div>`;
      } else {
        body.innerHTML = `
          <div class="table-wrap">
            <table class="data-table">
              <thead><tr><th>Time (IST)</th><th>Status</th><th>Price</th><th>Route / Latency</th></tr></thead>
              <tbody>
                ${hist
                  .map(
                    (h) => `
                  <tr>
                    <td class="mono" style="font-size:11.5px;">${esc(formatIST(h.checked_at))}</td>
                    <td><span class="badge badge-${esc(h.status)}">${esc(STATUS_LABEL[h.status] || h.status)}</span></td>
                    <td class="mono" style="font-size:12px;">${formatPrice(h.price)}</td>
                    <td style="font-size:11.5px; color:var(--ink-secondary);">
                      ${esc(h.proxy_label || "Direct")}${h.latency_ms ? ` · ${h.latency_ms}ms` : ""}
                      ${h.error ? `<div style="color:var(--red); margin-top:2px;">${esc(h.error)}</div>` : ""}
                    </td>
                  </tr>`
                  )
                  .join("")}
              </tbody>
            </table>
          </div>`;
      }
      $("#history-drawer-backdrop").classList.remove("hidden");
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function detectTelegramChatId() {
    const token = $("#ch-tg-token").value.trim();
    if (!token) {
      toast("Enter your Bot Token first", "warning");
      return;
    }
    try {
      const data = await api("/api/channels/telegram/chat-ids", {
        method: "POST",
        body: JSON.stringify({ bot_token: token }),
      });
      if (!data.ok) throw new Error(data.error || "Could not fetch updates");
      if (!data.chats.length) {
        toast("No messages found. Open your bot in Telegram and send /start first.", "warning");
        return;
      }
      $("#ch-tg-chat").value = data.chats[0].chat_id;
      toast(`Detected chat ID: ${data.chats[0].chat_id} (${data.chats[0].label})`, "success");
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function updateSetting(key, value) {
    try {
      const res = await api("/api/settings", {
        method: "PATCH",
        body: JSON.stringify({ settings: { [key]: String(value) } }),
      });
      state.settings = res.settings || state.settings;
      state.engine = res.engine || state.engine;
      renderOverview();
      if (state.view === "proxies") renderProxies();
    } catch (err) {
      toast(err.message, "error");
    }
  }

  // ---- Event Wiring ----

  function bindEvents() {
    $$(".nav-item").forEach((btn) =>
      btn.addEventListener("click", () => switchView(btn.dataset.view))
    );

    $("#btn-mobile-menu").addEventListener("click", () => {
      $("#sidebar").classList.toggle("open");
    });

    $("#toggle-polling").addEventListener("change", async (e) => {
      await updateSetting("poll_enabled", e.target.checked ? "true" : "false");
      toast(e.target.checked ? "Background polling resumed" : "Background polling paused", "info");
    });

    $("#btn-check-all").addEventListener("click", async () => {
      const btn = $("#btn-check-all");
      btn.disabled = true;
      toast("Checking all active watches…", "info");
      try {
        const res = await api("/api/watches/check-all", { method: "POST" });
        toast(`Check complete: ${res.ok}/${res.total} succeeded`, res.failed ? "warning" : "success");
        await loadAll(true);
      } catch (err) {
        toast(err.message, "error");
      } finally {
        btn.disabled = false;
      }
    });

    $("#btn-open-add-watch").addEventListener("click", () => openWatchModal(null));
    $("#btn-close-watch-modal").addEventListener("click", closeWatchModal);
    $("#btn-cancel-watch-modal").addEventListener("click", closeWatchModal);
    $("#watch-form").addEventListener("submit", submitWatchForm);
    $("#btn-close-history-drawer").addEventListener("click", () =>
      $("#history-drawer-backdrop").classList.add("hidden")
    );
    $("#watch-modal-backdrop").addEventListener("click", (e) => {
      if (e.target.id === "watch-modal-backdrop") closeWatchModal();
    });
    $("#history-drawer-backdrop").addEventListener("click", (e) => {
      if (e.target.id === "history-drawer-backdrop") e.target.classList.add("hidden");
    });

    // Filters & layout
    $$("[data-filter]").forEach((btn) =>
      btn.addEventListener("click", () => {
        state.filterStatus = btn.dataset.filter;
        $$("[data-filter]").forEach((b) => b.classList.toggle("active", b === btn));
        renderWatchlist();
      })
    );
    $$("[data-layout]").forEach((btn) =>
      btn.addEventListener("click", () => {
        state.layout = btn.dataset.layout;
        $$("[data-layout]").forEach((b) => b.classList.toggle("active", b === btn));
        renderWatchlist();
      })
    );
    $("#watch-search").addEventListener("input", (e) => {
      state.searchQuery = e.target.value;
      renderWatchlist();
    });

    // Watchlist actions delegation
    $("#watchlist-container").addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-act]");
      if (!btn) return;
      const act = btn.dataset.act;
      const id = Number(btn.dataset.id);
      const watch = state.watches.find((w) => w.id === id);
      if (!watch) return;

      if (act === "edit") return openWatchModal(watch);
      if (act === "history") return openHistoryDrawer(id);
      if (act === "check") {
        btn.disabled = true;
        try {
          const res = await api(`/api/watches/${id}/check`, { method: "POST" });
          if (res.ok) {
            toast(`${watch.name}: ${STATUS_LABEL[res.parsed_status] || res.parsed_status}`, "success");
          } else {
            toast(`${watch.name}: ${res.error}`, "error");
          }
          await loadAll(true);
        } catch (err) {
          toast(err.message, "error");
        } finally {
          btn.disabled = false;
        }
      } else if (act === "toggle") {
        await api(`/api/watches/${id}`, {
          method: "PATCH",
          body: JSON.stringify({ enabled: !watch.enabled }),
        });
        toast(watch.enabled ? "Watch paused" : "Watch resumed", "info");
        await loadAll();
      } else if (act === "delete") {
        if (!confirm(`Remove "${watch.name}" from your watchlist?`)) return;
        await api(`/api/watches/${id}`, { method: "DELETE" });
        toast("Watch removed", "info");
        await loadAll();
      }
    });

    // Catalog & Presets
    $("#presets-grid").addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-add-preset]");
      if (!btn) return;
      btn.disabled = true;
      try {
        await api("/api/watches", {
          method: "POST",
          body: JSON.stringify({
            url: btn.dataset.addPreset,
            name: btn.dataset.presetName,
            priority: btn.dataset.presetPriority || "high",
            check_immediately: false,
          }),
        });
        toast(`Added ${btn.dataset.presetName}`, "success");
        await loadPresets();
        await loadAll();
      } catch (err) {
        toast(err.message, "error");
      }
    });

    $("#catalog-source-select").addEventListener("change", (e) => {
      $("#catalog-url-input").value = e.target.value;
    });

    $("#catalog-scan-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = $("#btn-scan-catalog");
      const out = $("#catalog-results");
      btn.disabled = true;
      out.innerHTML = `<div class="activity-banner"><span class="spinner"></span>Scanning hmtwatches.in listing…</div>`;
      try {
        const res = await api("/api/catalog/scan", {
          method: "POST",
          body: JSON.stringify({ url: $("#catalog-url-input").value.trim(), limit: 40 }),
        });
        if (res.error) {
          out.innerHTML = `<div class="watch-error">Scan failed: ${esc(res.error)}</div>`;
          return;
        }
        if (!res.items.length) {
          out.innerHTML = `<div class="empty-state"><h3>No watches detected on that page</h3><p>Try another listing URL or add a direct product link.</p></div>`;
          return;
        }
        out.innerHTML = `
          <div style="font-size:12px; color:var(--ink-secondary); margin-bottom:10px;">
            Found <strong>${res.items.length}</strong> watches via ${esc(res.route)} (${res.latency_ms}ms)
          </div>
          <div class="preset-grid">
            ${res.items
              .map(
                (item) => `
              <div class="preset-card">
                <div>
                  <h4>${esc(item.name)}</h4>
                  <p>${formatPrice(item.price)} · <span class="badge badge-${esc(item.status)}">${esc(STATUS_LABEL[item.status] || item.status)}</span></p>
                </div>
                <div style="display:flex; justify-content:space-between; align-items:center;">
                  <a href="${esc(item.url)}" target="_blank" rel="noopener" style="font-size:12px;">Open ↗</a>
                  ${
                    item.already_tracked
                      ? `<span class="badge badge-healthy">Tracked</span>`
                      : `<button class="btn btn-sm btn-primary" data-add-catalog="${esc(item.url)}" data-cat-name="${esc(item.name)}">+ Track</button>`
                  }
                </div>
              </div>`
              )
              .join("")}
          </div>`;
      } catch (err) {
        out.innerHTML = `<div class="watch-error">${esc(err.message)}</div>`;
      } finally {
        btn.disabled = false;
      }
    });

    $("#catalog-results").addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-add-catalog]");
      if (!btn) return;
      btn.disabled = true;
      try {
        await api("/api/watches", {
          method: "POST",
          body: JSON.stringify({ url: btn.dataset.addCatalog, name: btn.dataset.catName, priority: "normal" }),
        });
        btn.outerHTML = `<span class="badge badge-healthy">Tracked</span>`;
        toast(`Added ${btn.dataset.catName}`, "success");
        await loadAll();
      } catch (err) {
        toast(err.message, "error");
        btn.disabled = false;
      }
    });

    // Proxies
    $$("#proxy-mode-grid .mode-card").forEach((card) =>
      card.addEventListener("click", async () => {
        await updateSetting("proxy_mode", card.dataset.mode);
        await loadProxies();
        toast(`Routing mode: ${MODE_LABEL[card.dataset.mode]}`, "info");
      })
    );

    $("#btn-test-direct").addEventListener("click", async () => {
      const btn = $("#btn-test-direct");
      btn.disabled = true;
      try {
        const res = await api("/api/proxies/test-direct", { method: "POST" });
        if (res.ok) {
          $("#direct-ip-value").textContent = res.ip;
          $("#direct-ip-latency").textContent = `${res.latency_ms}ms`;
          toast(`Direct IP: ${res.ip} (${res.latency_ms}ms)`, "success");
          await loadAll();
        } else {
          toast(res.error || "IP check failed", "error");
        }
      } catch (err) {
        toast(err.message, "error");
      } finally {
        btn.disabled = false;
      }
    });

    $("#proxy-bulk-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const raw = $("#proxy-bulk-input").value.trim();
      if (!raw) return;
      try {
        const res = await api("/api/proxies/bulk", { method: "POST", body: JSON.stringify({ raw_text: raw }) });
        toast(`Imported ${res.added} proxy(ies)${res.skipped ? `, ${res.skipped} duplicate` : ""}`, res.errors.length ? "warning" : "success");
        if (res.errors.length) toast(res.errors[0], "error");
        $("#proxy-bulk-input").value = "";
        await loadProxies();
        await loadAll();
      } catch (err) {
        toast(err.message, "error");
      }
    });

    $("#btn-test-all-proxies").addEventListener("click", async () => {
      const btn = $("#btn-test-all-proxies");
      btn.disabled = true;
      try {
        const res = await api("/api/proxies/test-all", { method: "POST" });
        toast(`Tested ${res.total} proxies: ${res.healthy} healthy`, res.healthy === res.total ? "success" : "warning");
        await loadProxies();
      } catch (err) {
        toast(err.message, "error");
      } finally {
        btn.disabled = false;
      }
    });

    $("#proxies-tbody").addEventListener("click", async (e) => {
      const testBtn = e.target.closest("[data-proxy-test]");
      const delBtn = e.target.closest("[data-proxy-del]");
      if (testBtn) {
        testBtn.disabled = true;
        try {
          const res = await api(`/api/proxies/${testBtn.dataset.proxyTest}/test`, { method: "POST" });
          toast(res.ok ? `Healthy • IP ${res.ip} (${res.latency_ms}ms)` : `Proxy error: ${res.error}`, res.ok ? "success" : "error");
          await loadProxies();
        } catch (err) {
          toast(err.message, "error");
        } finally {
          testBtn.disabled = false;
        }
      } else if (delBtn) {
        await api(`/api/proxies/${delBtn.dataset.proxyDel}`, { method: "DELETE" });
        toast("Proxy removed", "info");
        await loadProxies();
        await loadAll();
      }
    });

    $("#proxies-tbody").addEventListener("change", async (e) => {
      const t = e.target.closest("[data-proxy-toggle]");
      if (!t) return;
      await api(`/api/proxies/${t.dataset.proxyToggle}`, {
        method: "PATCH",
        body: JSON.stringify({ enabled: t.checked }),
      });
      await loadProxies();
      await loadAll();
    });

    // Alerts & Channels
    $("#ch-type").addEventListener("change", renderChannelDynamicFields);

    $("#channel-create-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const type = $("#ch-type").value;
      const name = $("#ch-name").value.trim();
      let config = {};
      if (type === "telegram") {
        config = { bot_token: $("#ch-tg-token").value.trim(), chat_id: $("#ch-tg-chat").value.trim() };
      } else if (type === "discord") {
        config = { webhook_url: $("#ch-discord-url").value.trim() };
      } else if (type === "ntfy") {
        config = { server: $("#ch-ntfy-server").value.trim(), topic: $("#ch-ntfy-topic").value.trim() };
      } else {
        config = { webhook_url: $("#ch-wh-url").value.trim(), auth_header: $("#ch-wh-auth").value.trim() };
      }
      try {
        await api("/api/channels", { method: "POST", body: JSON.stringify({ name, type, config, enabled: true }) });
        toast(`Channel "${name}" added`, "success");
        $("#ch-name").value = "";
        renderChannelDynamicFields();
        await loadChannels();
        await loadAll();
      } catch (err) {
        toast(err.message, "error");
      }
    });

    $("#channels-list").addEventListener("click", async (e) => {
      const testBtn = e.target.closest("[data-ch-test]");
      const delBtn = e.target.closest("[data-ch-del]");
      if (testBtn) {
        testBtn.disabled = true;
        try {
          const res = await api(`/api/channels/${testBtn.dataset.chTest}/test`, { method: "POST" });
          toast(res.ok ? "Test notification sent!" : `Failed: ${res.error}`, res.ok ? "success" : "error");
          await loadChannels();
        } catch (err) {
          toast(err.message, "error");
        } finally {
          testBtn.disabled = false;
        }
      } else if (delBtn) {
        await api(`/api/channels/${delBtn.dataset.chDel}`, { method: "DELETE" });
        toast("Channel deleted", "info");
        await loadChannels();
        await loadAll();
      }
    });

    $("#channels-list").addEventListener("change", async (e) => {
      const t = e.target.closest("[data-ch-toggle]");
      if (!t) return;
      await api(`/api/channels/${t.dataset.chToggle}`, { method: "PATCH", body: JSON.stringify({ enabled: t.checked }) });
      await loadChannels();
      await loadAll();
    });

    $("#btn-simulate-alert").addEventListener("click", async () => {
      try {
        const res = await api("/api/alerts/simulate?send_channels=false", { method: "POST" });
        toast(res.event.title, "success");
        sendBrowserNotification(res.event.title, res.event.message);
        await loadAll();
      } catch (err) {
        toast(err.message, "error");
      }
    });

    $("#btn-simulate-all-channels").addEventListener("click", async () => {
      try {
        const res = await api("/api/alerts/simulate?send_channels=true", { method: "POST" });
        const d = res.delivery || {};
        toast(`Simulated restock sent (${d.sent || 0} ok, ${d.failed || 0} failed)`, d.failed ? "warning" : "success");
        sendBrowserNotification(res.event.title, res.event.message);
        await loadChannels();
        await loadAll();
      } catch (err) {
        toast(err.message, "error");
      }
    });

    // Alert rules live toggles
    $("#alert-rules-body").addEventListener("change", async (e) => {
      const el = e.target.closest("[data-setting]");
      if (!el) return;
      if (el.id === "toggle-desktop-notify" && el.checked && "Notification" in window && Notification.permission === "default") {
        await Notification.requestPermission();
      }
      const val = el.type === "checkbox" ? (el.checked ? "true" : "false") : el.value;
      await updateSetting(el.dataset.setting, val);
      toast("Alert rule updated", "info");
    });

    // Settings form
    $("#settings-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const payload = {};
      $$("#settings-form [data-setting]").forEach((el) => {
        payload[el.dataset.setting] = el.type === "checkbox" ? (el.checked ? "true" : "false") : el.value;
      });
      await api("/api/settings", { method: "PATCH", body: JSON.stringify({ settings: payload }) });
      toast("Settings saved", "success");
      await loadAll();
    });

    // Import JSON
    $("#import-json-input").addEventListener("change", async (e) => {
      const file = e.target.files?.[0];
      if (!file) return;
      try {
        const text = await file.text();
        const parsed = JSON.parse(text);
        const watches = Array.isArray(parsed) ? parsed : parsed.watches || [];
        const res = await api("/api/watches/import", { method: "POST", body: JSON.stringify({ watches }) });
        toast(`Imported ${res.added} watches (${res.skipped} skipped)`, "success");
        await loadAll();
      } catch (err) {
        toast(`Import failed: ${err.message}`, "error");
      } finally {
        e.target.value = "";
      }
    });

    // Cooldown reset
    $("#btn-clear-cooldown").addEventListener("click", async () => {
      try {
        await api("/api/engine/clear-cooldown", { method: "POST" });
        toast("Cooldown cleared — polling resumed", "success");
        await loadAll();
      } catch (err) {
        toast(err.message, "error");
      }
    });

    // Events
    $("#events-filter").addEventListener("change", loadEvents);
    $("#btn-clear-events").addEventListener("click", async () => {
      if (!confirm("Clear the entire activity log?")) return;
      await api("/api/events", { method: "DELETE" });
      toast("Activity log cleared", "info");
      await loadEvents();
    });
  }

  // ---- Init ----

  function init() {
    renderChannelDynamicFields();
    bindEvents();
    loadAll(false);
    // Live polling UI refresh every 5 seconds
    state.refreshTimer = setInterval(() => loadAll(true), 5000);
  }

  document.addEventListener("DOMContentLoaded", init);
})();
