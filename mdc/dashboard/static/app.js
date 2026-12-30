// TESAR-Live dashboard logic (spec P11.4). Vanilla JavaScript, no libraries.
//
// Rules this file follows (checked by test_ui_static.py and check_forbidden.py):
// * the DOM is built only with createElement / textContent / setAttribute /
//   classList / replaceChildren: no HTML string is ever parsed (S.9 item 6);
// * per-element colours go through element.style.setProperty (CSSOM is
//   allowed by the CSP, inline style attributes are not);
// * WebSocket "state" messages only mark data dirty; drawing happens once
//   per animation frame;
// * every fetch sends the session's CSRF token and same-origin credentials,
//   and a 401 anywhere sends the browser to /login.
(function () {
  "use strict";

  // ------------------------------------------------------------ constants

  var SVG_NS = "http://www.w3.org/2000/svg"; // forbidden-ok: SVG namespace identifier, never fetched
  var PALETTE = [
    "#0072B2", "#E69F00", "#009E73", "#CC79A7", "#D55E00",
    "#56B4E9", "#8C6D31", "#7B61FF", "#3BA99C", "#B8860B",
  ];
  var SLATE = "#64748B";
  var THEME_KEY = "tesar.theme";
  var MAX_EVENT_ROWS = 500;
  var MAX_EVENTS_KEPT = 2000;
  var MAX_TOASTS = 4;
  var TOAST_MS = 5000;
  var RECONNECT_STEPS = [1, 2, 4, 8, 15];
  var OFFLINE_AFTER = 3;
  var TILE_GAP = 1;
  var STATE_BADGES = {
    ACTIVE: ["badge-ok", "icon-check", "Active"],
    PROBING: ["badge-info", "icon-info", "Probing"],
    CONNECTING: ["badge-info", "icon-info", "Connecting"],
    SUSPECT: ["badge-warn", "icon-warn", "Suspect"],
    DEAD: ["badge-muted", "icon-x", "Dead"],
    QUARANTINED: ["badge-bad", "icon-error", "Quarantined"],
    LEFT: ["badge-muted", "icon-x", "Left"],
  };
  var STATE_ORDER = { ACTIVE: 0, PROBING: 1, CONNECTING: 1, SUSPECT: 2, QUARANTINED: 3, DEAD: 4, LEFT: 5 };
  var TILE_NAMES = {
    p: "pending", r: "running", d: "done", y: "verifying",
    v: "verified", w: "wrong (caught)", i: "invalidated",
  };
  var POLICY_TEXT = {
    tesar: "Balances speed and reliability (the paper's method).",
    fastest: "Sends work to the device expected to finish first.",
    most_reliable: "Prefers the devices least likely to fail.",
    round_robin: "Takes turns between devices, ignoring speed and reliability.",
    local: "Runs everything on this laptop (the baseline).",
  };
  var reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  var number0 = new Intl.NumberFormat(undefined, { maximumFractionDigits: 0 });
  var number1 = new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 });
  var number2 = new Intl.NumberFormat(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });

  // ------------------------------------------------------------ state

  var S = {
    coordinator: null,
    job: null,
    grid: null,
    tiles: [],
    workers: [],
    trust: [],
    metrics: null,
    csrf: "",
    events: [],
    eventCounts: { all: 0, info: 0, warn: 0, error: 0 },
    filter: "all",
    search: "",
    paused: false,
    newWhilePaused: 0,
    view: "cards",
    sortKey: "name",
    sortDir: 1,
    openMenu: null,
    cursor: 0,
    hover: -1,
    lastDecile: -1,
    lastJobStatus: null,
    lastJobId: null,
    images: null,
    dirty: { kpis: true, tiles: true, workers: true, trust: true, events: true, result: true },
  };

  // ------------------------------------------------------------ helpers

  function $(id) {
    return document.getElementById(id);
  }

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) {
      node.className = cls;
    }
    if (text !== undefined && text !== null) {
      node.textContent = String(text);
    }
    return node;
  }

  function icon(name, cls) {
    var svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("class", cls || "icon");
    svg.setAttribute("aria-hidden", "true");
    var use = document.createElementNS(SVG_NS, "use");
    use.setAttribute("href", "#" + name);
    svg.appendChild(use);
    return svg;
  }

  function pad(n, width) {
    var s = String(n);
    while (s.length < width) {
      s = "0" + s;
    }
    return s;
  }

  function clock(date) {
    return pad(date.getHours(), 2) + ":" + pad(date.getMinutes(), 2) + ":" +
      pad(date.getSeconds(), 2) + "." + pad(date.getMilliseconds(), 3);
  }

  function mmss(seconds) {
    var s = Math.max(0, Math.floor(seconds || 0));
    return pad(Math.floor(s / 60), 2) + ":" + pad(s % 60, 2);
  }

  function fmt(value, formatter, fallback) {
    if (value === null || value === undefined || !isFinite(value)) {
      return fallback === undefined ? "—" : fallback;
    }
    return formatter.format(value);
  }

  function bandwidth(kib) {
    if (kib === null || kib === undefined) {
      return "—";
    }
    return kib >= 1024 ? number1.format(kib / 1024) + " MB/s" : number0.format(kib) + " KB/s";
  }

  function workerById(id) {
    for (var i = 0; i < S.workers.length; i++) {
      if (S.workers[i].id === id) {
        return S.workers[i];
      }
    }
    return null;
  }

  function workerName(id) {
    var w = workerById(id);
    return w ? w.name : (id ? String(id).slice(0, 10) : "a worker");
  }

  function colorFor(index) {
    if (index === null || index === undefined || index < 0) {
      return null;
    }
    for (var i = 0; i < S.workers.length; i++) {
      if (S.workers[i].color === index && S.workers[i].trusted) {
        return SLATE;
      }
    }
    return PALETTE[index % PALETTE.length];
  }

  function workerColor(w) {
    return w.trusted ? SLATE : PALETTE[w.color % PALETTE.length];
  }

  function token(name) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  }

  function markDirty() {
    for (var i = 0; i < arguments.length; i++) {
      S.dirty[arguments[i]] = true;
    }
    scheduleRender();
  }

  // ------------------------------------------------------------ API

  function api(method, path, body) {
    var options = {
      method: method,
      credentials: "same-origin",
      headers: { "X-MDC-CSRF": S.csrf },
    };
    if (body !== undefined) {
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(body);
    }
    return fetch(path, options).then(function (resp) {
      if (resp.status === 401) {
        window.location.assign("/login");
        throw new Error("unauthorized");
      }
      return resp;
    });
  }

  // ------------------------------------------------------------ theme

  function applyTheme(choice) {
    var dark = window.matchMedia("(prefers-color-scheme: dark)").matches;
    var theme = choice === "system" ? (dark ? "dark" : "light") : choice;
    document.documentElement.dataset.theme = theme;
    document.documentElement.dataset.themeChoice = choice;
    var buttons = $("theme-control").querySelectorAll("button");
    for (var i = 0; i < buttons.length; i++) {
      var pressed = buttons[i].getAttribute("data-theme-choice") === choice;
      buttons[i].setAttribute("aria-pressed", pressed ? "true" : "false");
    }
    markDirty("tiles");
  }

  function initTheme() {
    var current = document.documentElement.dataset.themeChoice || "system";
    applyTheme(current);
    $("theme-control").addEventListener("click", function (ev) {
      var button = ev.target.closest("button[data-theme-choice]");
      if (!button) {
        return;
      }
      var choice = button.getAttribute("data-theme-choice");
      try {
        window.localStorage.setItem(THEME_KEY, choice);
      } catch (e) {
        // storage disabled: the choice lasts until reload
      }
      applyTheme(choice);
    });
    window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", function () {
      if ((document.documentElement.dataset.themeChoice || "system") === "system") {
        applyTheme("system");
      }
    });
  }

  // ------------------------------------------------------------ data in

  function applySnapshot(data) {
    S.coordinator = data.coordinator;
    S.job = data.job;
    S.grid = data.grid;
    S.tiles = data.tiles || [];
    S.workers = data.workers || [];
    S.trust = data.trust || [];
    S.metrics = data.metrics;
    if (data.csrf) {
      S.csrf = data.csrf;
    }
    S.events = [];
    S.eventCounts = { all: 0, info: 0, warn: 0, error: 0 };
    (data.events || []).forEach(function (ev) {
      addEvent(ev, true);
    });
    noteJob(true);
    markDirty("kpis", "tiles", "workers", "trust", "events", "result");
  }

  function applyState(data) {
    S.job = data.job;
    S.workers = data.workers || S.workers;
    S.metrics = data.metrics;
    if (data.tiles) {
      S.grid = data.grid;
      S.tiles = data.tiles;
    }
    (data.tiles_changed || []).forEach(function (change) {
      var index = change[0];
      if (index >= 0 && index < S.tiles.length) {
        S.tiles[index] = change.slice(1);
      }
    });
    if (data.trust) {
      S.trust = data.trust;
      markDirty("trust");
    }
    noteJob(false);
    markDirty("kpis", "tiles", "workers", "result");
  }

  function noteJob(initial) {
    var job = S.job;
    if (!job) {
      return;
    }
    if (job.job_id !== S.lastJobId) {
      S.lastDecile = -1;
      S.lastJobId = job.job_id;
    }
    if (!initial && S.lastJobStatus === "running" && job.status === "failed") {
      toast("The job failed. See the events below.", "error");
    }
    S.lastJobStatus = job.status;
  }

  // ------------------------------------------------------------ events

  function describe(ev) {
    var name = workerName(ev.worker_id);
    switch (ev.type) {
      case "worker_connected":
        return ["info", name + " joined (" + (ev.device_class || "device") + ", " + (ev.platform || "?") + ")"];
      case "worker_state":
        if (ev["new"] === "QUARANTINED") {
          return ["error", (ev.name || name) + " is now quarantined"];
        }
        if (ev["new"] === "DEAD" || ev["new"] === "SUSPECT") {
          return ["warn", (ev.name || name) + " is " + String(ev["new"]).toLowerCase() +
            (ev.reason ? " (" + ev.reason + ")" : "")];
        }
        return ["info", (ev.name || name) + ": " + ev.old + " → " + ev["new"]];
      case "worker_auth_failed":
        return ["error", "A device failed to authenticate (" + (ev.reason || "unknown") + ")"];
      case "attempt_sent":
        return ["info", "Sent " + (ev.n_tiles || (ev.task_ids || []).length) + " tile(s) to " + name +
          (ev.purpose && ev.purpose !== "primary" ? " as a " + ev.purpose : "")];
      case "attempt_result":
        if (ev.status !== "ok") {
          return ["warn", name + " returned " + ev.status];
        }
        return ["info", name + " returned a result in " + fmt(ev.compute_ms, number0) + " ms"];
      case "attempt_timeout":
        return ["warn", name + " timed out after " + fmt(ev.waited_s, number1) + " s — reassigned"];
      case "attempt_lost":
        return ["warn", name + " lost its work (" + (ev.reason || "disconnected") + ") — reassigned"];
      case "attempt_late":
        return ["warn", name + " answered late" + (ev.accepted ? " (result used)" : "")];
      case "attempt_cancelled":
        return ["info", "Cancelled a copy on " + name + " (" + (ev.reason || "") + ")"];
      case "task_done":
        return ["info", ev.task_id + " done by " + name + (ev.verified ? " (verified)" : "")];
      case "task_fallback_local":
        return ["warn", ev.task_id + " fell back to this laptop"];
      case "task_invalidated":
        return ["warn", ev.task_id + " invalidated (" + ev.cause + ")"];
      case "verify_started":
        return ["info", "Checking " + (ev.task_ids || []).length + " tile(s) from " +
          workerName(ev.producer) + " on " + workerName(ev.verifier) + " (" + ev.reason + ")"];
      case "verify_result":
        return ev.match
          ? ["info", "Check passed for " + workerName(ev.producer)]
          : ["warn", "Check failed: " + workerName(ev.producer) + " returned a wrong result"];
      case "verification_skipped":
        return ["warn", "No device could check " + (ev.task_ids || []).length + " tile(s) (" + ev.reason + ")"];
      case "worker_strike":
        return ["warn", name + " got strike " + ev.strikes];
      case "worker_quarantined":
        return ["error", name + " quarantined after " + ev.strikes + " strikes; " +
          ev.retro_invalidated + " tile(s) recomputed"];
      case "worker_ineligible_battery":
        return ["warn", name + " paused: battery at " + fmt(ev.pct, number0) + " %"];
      case "energy_budget_exhausted":
        return ["warn", name + " used its energy budget"];
      case "worker_cooldown":
        return ["warn", name + " backs off for " + fmt(ev.seconds, number1) + " s (" + ev.error + ")"];
      case "probe_done":
        return ["info", name + " link measured: " + bandwidth(ev.bw_bytes_per_s / 1024)];
      case "local_worker_restarted":
        return ["warn", "The local worker was restarted"];
      case "job_started":
        return ["info", "Job started: " + ev.n_tasks + " tasks, policy " + ev.policy];
      case "job_finished":
        return ev.output_correct === false
          ? ["error", "Job finished in " + fmt(ev.makespan_s, number2) + " s — output INCORRECT"]
          : ["info", "Job finished in " + fmt(ev.makespan_s, number2) + " s"];
      default:
        return ["info", String(ev.type || "event").replace(/_/g, " ")];
    }
  }

  function addEvent(ev, quiet) {
    var d = describe(ev);
    var item = { ev: ev, sev: d[0], text: d[1], time: ev.wall ? new Date(ev.wall) : new Date() };
    S.events.push(item);
    if (S.events.length > MAX_EVENTS_KEPT) {
      S.events.shift();
    }
    S.eventCounts.all += 1;
    S.eventCounts[item.sev] += 1;
    if (S.paused) {
      S.newWhilePaused += 1;
    }
    if (!quiet) {
      eventToast(ev);
    }
    markDirty("events");
  }

  function eventToast(ev) {
    switch (ev.type) {
      case "worker_connected":
        toast(workerName(ev.worker_id) + " joined", "ok");
        break;
      case "worker_state":
        if (ev["new"] === "LEFT" || ev["new"] === "DEAD") {
          toast((ev.name || workerName(ev.worker_id)) + (ev["new"] === "LEFT" ? " left" : " stopped responding"), "warn");
        }
        break;
      case "worker_quarantined":
        toast(workerName(ev.worker_id) + " was quarantined for wrong results", "error");
        break;
      case "job_started":
        toast("Job started", "ok");
        break;
      case "job_finished":
        toast(ev.output_correct === false ? "Job finished: output incorrect" : "Job finished: output correct",
          ev.output_correct === false ? "error" : "ok");
        break;
      default:
        break;
    }
  }

  var SEV_ICON = { info: "icon-info", warn: "icon-warn", error: "icon-error" };

  function eventRow(item) {
    var li = el("li", "event");
    li.appendChild(el("span", "event-time", clock(item.time)));
    var sev = el("span", "event-" + item.sev);
    sev.appendChild(icon(SEV_ICON[item.sev]));
    sev.appendChild(el("span", "visually-hidden", item.sev));
    li.appendChild(sev);
    var body = el("div", "event-text");
    body.appendChild(el("span", null, item.text));
    var details = el("details");
    details.appendChild(el("summary", null, "raw event"));
    details.appendChild(el("pre", null, JSON.stringify(item.ev, null, 2)));
    body.appendChild(details);
    li.appendChild(body);
    return li;
  }

  function renderEvents() {
    var counts = S.eventCounts;
    $("count-all").textContent = counts.all;
    $("count-info").textContent = counts.info;
    $("count-warn").textContent = counts.warn;
    $("count-error").textContent = counts.error;
    var pill = $("new-events-pill");
    if (S.paused) {
      pill.hidden = S.newWhilePaused === 0;
      pill.textContent = S.newWhilePaused + " new event" + (S.newWhilePaused === 1 ? "" : "s");
      return;
    }
    pill.hidden = true;
    var needle = S.search.toLowerCase();
    var rows = [];
    for (var i = S.events.length - 1; i >= 0 && rows.length < MAX_EVENT_ROWS; i--) {
      var item = S.events[i];
      if (S.filter !== "all" && item.sev !== S.filter) {
        continue;
      }
      if (needle && item.text.toLowerCase().indexOf(needle) < 0 &&
          String(item.ev.type).indexOf(needle) < 0) {
        continue;
      }
      rows.push(eventRow(item));
    }
    if (!rows.length) {
      rows.push(el("li", "event muted", S.events.length ? "No events match." : "No events yet."));
    }
    $("event-list").replaceChildren.apply($("event-list"), rows);
  }

  function initEvents() {
    document.querySelector(".chips").addEventListener("click", function (ev) {
      var button = ev.target.closest("button[data-filter]");
      if (!button) {
        return;
      }
      S.filter = button.getAttribute("data-filter");
      var all = document.querySelectorAll(".chips button");
      for (var i = 0; i < all.length; i++) {
        all[i].setAttribute("aria-pressed", all[i] === button ? "true" : "false");
      }
      markDirty("events");
    });
    $("event-search").addEventListener("input", function () {
      S.search = $("event-search").value;
      markDirty("events");
    });
    $("event-pause").addEventListener("click", function () {
      setPaused(!S.paused);
    });
    $("new-events-pill").addEventListener("click", function () {
      setPaused(false);
      $("event-list").scrollTop = 0;
    });
  }

  function setPaused(paused) {
    S.paused = paused;
    S.newWhilePaused = 0;
    $("event-pause").setAttribute("aria-pressed", paused ? "true" : "false");
    $("event-pause").textContent = paused ? "Resume" : "Pause";
    markDirty("events");
  }

  // ------------------------------------------------------------ toasts

  function toast(text, kind) {
    var box = $("toasts");
    while (box.children.length >= MAX_TOASTS) {
      box.removeChild(box.firstElementChild);
    }
    var node = el("div", "toast toast-" + (kind || "info"));
    node.setAttribute("role", kind === "error" ? "alert" : "status");
    node.appendChild(el("span", "toast-text", text));
    var close = el("button", "btn btn-ghost btn-sm");
    close.type = "button";
    close.setAttribute("aria-label", "Dismiss");
    close.appendChild(icon("icon-x"));
    node.appendChild(close);
    var timer = null;
    function arm() {
      timer = window.setTimeout(remove, TOAST_MS);
    }
    function remove() {
      if (node.parentNode) {
        node.parentNode.removeChild(node);
      }
    }
    close.addEventListener("click", remove);
    node.addEventListener("mouseenter", function () {
      window.clearTimeout(timer);
    });
    node.addEventListener("mouseleave", arm);
    box.appendChild(node);
    arm();
  }

  // ------------------------------------------------------------ KPIs

  function renderKpis() {
    var job = S.job || {};
    var m = S.metrics || {};
    var c = S.coordinator;
    if (c) {
      $("coord-address").textContent = c.address;
      $("cmd-worker").textContent =
        "python -m mdc.worker --join-file phone-a.join --coordinator " + c.address;
    }
    var total = job.tiles_total || 0;
    var done = job.tiles_done || 0;
    var pct = total ? Math.round((done / total) * 100) : 0;
    $("progress-fill").style.setProperty("width", pct + "%");
    $("progress").setAttribute("aria-valuenow", String(pct));
    $("progress").setAttribute("aria-valuetext", done + " of " + total + " tiles done");
    $("kpi-progress").textContent = total ? done + " / " + total : "—";
    $("kpi-progress-sub").textContent = total ? pct + " % of tiles" : "no job yet";
    $("kpi-elapsed").textContent = mmss(job.elapsed_s);
    $("kpi-elapsed-sub").textContent = job.status === "running" ? "running" : (job.status || "idle");
    $("kpi-speedup").textContent = m.speedup_est ? "×" + number1.format(m.speedup_est) : "—";
    var active = 0;
    var connected = 0;
    S.workers.forEach(function (w) {
      if (w.state === "ACTIVE") {
        active += 1;
      }
      if (w.state !== "LEFT") {
        connected += 1;
      }
    });
    $("kpi-workers").textContent = active + " / " + connected;
    $("kpi-workers-sub").textContent = "active / known";
    var a = m.attempts || {};
    var failures = (a.timeout || 0) + (a.lost || 0) + (a.error || 0);
    $("kpi-reliability").textContent = fmt(job.tiles_verified, number0, "0");
    $("kpi-reliability-sub").textContent = "verified · " + failures + " failures · " +
      (m.quarantined || 0) + " quarantined";
    $("kpi-energy").textContent = m.energy_pred_j ? number1.format(m.energy_pred_j) + " J" : "—";
    $("kpi-energy-sub").textContent = m.energy_meas_j
      ? "measured " + number1.format(m.energy_meas_j) + " J"
      : "predicted";
    var running = job.status === "running";
    $("job-submit").disabled = running || $("job-submit").dataset.busy === "1";
    $("job-submit-text").textContent = running ? "A job is running" : "Start job";
  }

  // ------------------------------------------------------------ tile map

  var canvas = null;
  var ctx = null;
  var geometry = { cell: 0, cols: 0, rows: 0 };
  var hatchPhase = 0;
  var animating = false;

  function resizeCanvas() {
    if (!S.grid) {
      return;
    }
    var width = canvas.clientWidth || 600;
    var cols = S.grid.cols;
    var rows = S.grid.rows;
    var cell = Math.max(2, Math.floor((width - TILE_GAP * (cols - 1)) / cols));
    var cssW = cell * cols + TILE_GAP * (cols - 1);
    var cssH = cell * rows + TILE_GAP * (rows - 1);
    var dpr = window.devicePixelRatio || 1;
    canvas.style.setProperty("height", cssH + "px");
    canvas.style.setProperty("aspect-ratio", "auto");
    canvas.width = Math.round(cssW * dpr);
    canvas.height = Math.round(cssH * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    geometry = { cell: cell, cols: cols, rows: rows, cssW: cssW };
  }

  function roundRect(x, y, size, r) {
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + size, y, x + size, y + size, r);
    ctx.arcTo(x + size, y + size, x, y + size, r);
    ctx.arcTo(x, y + size, x, y, r);
    ctx.arcTo(x, y, x + size, y, r);
    ctx.closePath();
  }

  function isMatrix() {
    return !!S.job && S.job.type === "matrix";
  }

  function drawTiles() {
    var hasGrid = !!(S.grid && S.tiles.length);
    $("tilemap-empty").hidden = hasGrid;
    $("tilemap-wrap").hidden = !hasGrid;
    if (!hasGrid) {
      $("tilemap-title").textContent = "Tile map";
      $("tilemap-sub").textContent = "Each square is one piece of the work";
      return;
    }
    if (geometry.cols !== S.grid.cols || geometry.rows !== S.grid.rows ||
        Math.abs((geometry.cssW || 0) - canvas.clientWidth) > geometry.cell) {
      resizeCanvas();
    }
    var matrix = isMatrix();
    $("tilemap-title").textContent = matrix
      ? "Matrix product" : "Tile map · " + ((S.job && S.job.image) || "image");
    $("tilemap-sub").textContent = S.grid.cols + " × " + S.grid.rows +
      (matrix ? " blocks of " + S.grid.base_tile + " × " + S.grid.base_tile + " numbers ("
        : " tiles of " + S.grid.base_tile + " px (") + S.grid.width + " × " + S.grid.height + ")";
    var cell = geometry.cell;
    var pending = token("--surface-2");
    var warn = token("--warn");
    var bad = token("--bad");
    var surface = token("--surface");
    var focus = token("--focus");
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    var anyRunning = false;
    for (var i = 0; i < S.tiles.length; i++) {
      var t = S.tiles[i];
      var code = t[0];
      var color = colorFor(t[1]);
      var x = (i % geometry.cols) * (cell + TILE_GAP);
      var y = Math.floor(i / geometry.cols) * (cell + TILE_GAP);
      var r = cell >= 6 ? 2 : 0;
      roundRect(x, y, cell, r);
      if (code === "r" && color) {
        anyRunning = true;
        ctx.fillStyle = pending;
        ctx.fill();
        ctx.save();
        ctx.clip();
        ctx.globalAlpha = 0.45;
        ctx.fillStyle = color;
        ctx.fillRect(x, y, cell, cell);
        ctx.globalAlpha = 0.9;
        ctx.strokeStyle = color;
        ctx.lineWidth = Math.max(1, cell / 8);
        var step = Math.max(4, cell / 2.5);
        var offset = reducedMotion.matches ? 0 : hatchPhase % step;
        for (var k = -cell; k < cell * 2; k += step) {
          ctx.beginPath();
          ctx.moveTo(x + k + offset, y + cell);
          ctx.lineTo(x + k + offset + cell, y);
          ctx.stroke();
        }
        ctx.restore();
      } else if ((code === "d" || code === "y" || code === "v") && color) {
        ctx.fillStyle = color;
        ctx.fill();
        if (code === "y") {
          ctx.lineWidth = 2;
          ctx.strokeStyle = warn;
          roundRect(x + 1, y + 1, cell - 2, r);
          ctx.stroke();
        } else if (code === "v" && cell >= 8) {
          ctx.strokeStyle = surface;
          ctx.lineWidth = Math.max(1.2, cell / 9);
          ctx.beginPath();
          ctx.moveTo(x + cell * 0.25, y + cell * 0.55);
          ctx.lineTo(x + cell * 0.43, y + cell * 0.72);
          ctx.lineTo(x + cell * 0.76, y + cell * 0.32);
          ctx.stroke();
        }
      } else if (code === "w") {
        ctx.fillStyle = bad;
        ctx.fill();
      } else if (code === "i") {
        ctx.fillStyle = pending;
        ctx.fill();
        ctx.save();
        ctx.setLineDash([3, 2]);
        ctx.lineWidth = 1.5;
        ctx.strokeStyle = bad;
        roundRect(x + 1, y + 1, cell - 2, r);
        ctx.stroke();
        ctx.restore();
      } else {
        ctx.fillStyle = pending;
        ctx.fill();
      }
    }
    if (document.activeElement === canvas && S.cursor < S.tiles.length) {
      var cx = (S.cursor % geometry.cols) * (cell + TILE_GAP);
      var cy = Math.floor(S.cursor / geometry.cols) * (cell + TILE_GAP);
      ctx.lineWidth = 2;
      ctx.strokeStyle = focus;
      ctx.strokeRect(cx - 1, cy - 1, cell + 2, cell + 2);
    }
    if (anyRunning && !reducedMotion.matches && !animating) {
      animating = true;
      window.setTimeout(function () {
        animating = false;
        hatchPhase += 1;
        markDirty("tiles");
      }, 80);
    }
    announceProgress();
  }

  function announceProgress() {
    var job = S.job;
    if (!job || !job.tiles_total) {
      return;
    }
    var decile = Math.floor((job.tiles_done / job.tiles_total) * 10);
    if (decile !== S.lastDecile) {
      S.lastDecile = decile;
      $("live-region").textContent = job.tiles_done + " of " + job.tiles_total + " tiles done, " +
        (job.tiles_verified || 0) + " verified";
    }
  }

  function renderLegend() {
    var items = [];
    S.workers.forEach(function (w) {
      var item = el("span", "legend-item");
      var sw = el("span", "swatch");
      sw.style.setProperty("--c", workerColor(w));
      item.appendChild(sw);
      item.appendChild(el("span", null, w.name + (w.trusted ? " (trusted)" : "")));
      items.push(item);
    });
    [["", "pending"], ["swatch-verifying", "verifying"], ["swatch-wrong", "wrong (caught)"],
      ["swatch-invalidated", "invalidated"]].forEach(function (pair) {
      var item = el("span", "legend-item");
      item.appendChild(el("span", "swatch " + pair[0]));
      item.appendChild(el("span", null, pair[1]));
      items.push(item);
    });
    var verified = el("span", "legend-item");
    verified.appendChild(icon("icon-check"));
    verified.appendChild(el("span", null, "verified"));
    items.push(verified);
    $("tile-legend").replaceChildren.apply($("tile-legend"), items);
  }

  function tileAt(evt) {
    var rect = canvas.getBoundingClientRect();
    var step = geometry.cell + TILE_GAP;
    var col = Math.floor((evt.clientX - rect.left) / step);
    var row = Math.floor((evt.clientY - rect.top) / step);
    if (col < 0 || row < 0 || col >= geometry.cols || row >= geometry.rows) {
      return -1;
    }
    return row * geometry.cols + col;
  }

  function showTooltip(index) {
    var tip = $("tile-tooltip");
    if (index < 0 || index >= S.tiles.length) {
      tip.hidden = true;
      return;
    }
    var t = S.tiles[index];
    var row = Math.floor(index / geometry.cols);
    var col = index % geometry.cols;
    var owner = null;
    S.workers.forEach(function (w) {
      if (w.color === t[1]) {
        owner = w.name;
      }
    });
    var dl = el("dl");
    [["Tile", "s1_r" + pad(row, 2) + "_c" + pad(col, 2)], ["Row / column", row + " / " + col],
      ["State", TILE_NAMES[t[0]] || t[0]], ["Worker", owner || "—"],
      ["Verified", t[2] ? "yes" : "no"], ["Attempts", t[3] === undefined ? "—" : t[3]]]
      .forEach(function (pair) {
        dl.appendChild(el("dt", null, pair[0]));
        dl.appendChild(el("dd", null, pair[1]));
      });
    tip.replaceChildren(dl);
    tip.hidden = false;
    var step = geometry.cell + TILE_GAP;
    var left = col * step + geometry.cell + 8;
    if (left + 200 > canvas.clientWidth) {
      left = Math.max(0, col * step - 200);
    }
    tip.style.setProperty("left", left + "px");
    tip.style.setProperty("top", row * step + "px");
  }

  function initTileMap() {
    canvas = $("tilemap");
    ctx = canvas.getContext("2d");
    canvas.addEventListener("mousemove", function (evt) {
      var index = tileAt(evt);
      if (index !== S.hover) {
        S.hover = index;
        showTooltip(index);
      }
    });
    canvas.addEventListener("mouseleave", function () {
      S.hover = -1;
      showTooltip(-1);
    });
    canvas.addEventListener("focus", function () {
      showTooltip(S.cursor);
      markDirty("tiles");
    });
    canvas.addEventListener("blur", function () {
      showTooltip(-1);
      markDirty("tiles");
    });
    canvas.addEventListener("keydown", function (evt) {
      if (!S.tiles.length) {
        return;
      }
      var cols = geometry.cols;
      var moves = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -cols, ArrowDown: cols };
      if (!(evt.key in moves)) {
        if (evt.key === "Escape") {
          showTooltip(-1);
        }
        return;
      }
      evt.preventDefault();
      var next = S.cursor + moves[evt.key];
      if (next >= 0 && next < S.tiles.length) {
        S.cursor = next;
      }
      showTooltip(S.cursor);
      markDirty("tiles");
    });
    window.addEventListener("resize", function () {
      geometry.cols = 0;
      markDirty("tiles");
    });
    $("empty-new-job").addEventListener("click", function (evt) {
      openDrawer(evt.currentTarget);
    });
  }

  // ------------------------------------------------------------ result panel

  function renderResult() {
    var job = S.job;
    var panel = $("result-panel");
    if (!job || job.status !== "finished" || job.output_correct === null || job.output_correct === undefined) {
      panel.hidden = true;
      return;
    }
    panel.hidden = false;
    var ok = job.output_correct === true;
    var banner = $("result-banner");
    banner.classList.toggle("banner-ok", ok);
    banner.classList.toggle("banner-bad", !ok);
    $("result-icon").setAttribute("href", ok ? "#icon-check" : "#icon-x");
    $("result-text").textContent = ok
      ? "Output correct"
      : "Output incorrect — " + fmt(job.differing_pixels, number0) + (isMatrix() ? " numbers differ" : " pixels differ");
    var stats = [
      ["Makespan", fmt(job.makespan_s, number2) + " s"],
      ["Speed-up", job.speedup ? "×" + number2.format(job.speedup) : "—"],
      ["Verifications", fmt((S.metrics || {}).verifications, number0, "0")],
      ["Repaired tiles", fmt(job.repaired_tasks, number0, "0")],
      ["Unchecked results", fmt(job.unverified_results, number0, "—")],
    ];
    var nodes = stats.map(function (pair) {
      var div = el("div");
      div.appendChild(el("dt", null, pair[0]));
      div.appendChild(el("dd", null, pair[1]));
      return div;
    });
    $("result-stats").replaceChildren.apply($("result-stats"), nodes);
    $("thumbs").hidden = isMatrix();
    $("download-output").hidden = isMatrix();
    var bust = "?job=" + encodeURIComponent(job.job_id || "");
    if (!isMatrix() && $("thumb-output").dataset.job !== job.job_id) {
      $("thumb-output").dataset.job = job.job_id;
      $("thumb-input").setAttribute("src", "/api/input.png" + bust);
      $("thumb-output").setAttribute("src", "/api/output.png" + bust);
    }
  }

  function initResult() {
    var box = $("lightbox");
    function open(src, alt) {
      $("lightbox-img").setAttribute("src", src);
      $("lightbox-img").setAttribute("alt", alt);
      box.showModal();
    }
    $("thumb-input-btn").addEventListener("click", function () {
      open($("thumb-input").getAttribute("src"), "Input image");
    });
    $("thumb-output-btn").addEventListener("click", function () {
      open($("thumb-output").getAttribute("src"), "Output image");
    });
    $("lightbox-close").addEventListener("click", function () {
      box.close();
    });
  }

  // ------------------------------------------------------------ workers

  function battery(w) {
    var b = w.battery || {};
    if (b.pct === null || b.pct === undefined) {
      return "—";
    }
    return number0.format(b.pct) + " %" + (b.charging ? " ⚡" : "");
  }

  function stateBadge(state) {
    var spec = STATE_BADGES[state] || ["badge-muted", "icon-info", state];
    var badge = el("span", "badge " + spec[0]);
    badge.appendChild(icon(spec[1]));
    badge.appendChild(el("span", null, spec[2]));
    return badge;
  }

  function sortedWorkers() {
    return S.workers.slice().sort(function (a, b) {
      var sa = STATE_ORDER[a.state] === undefined ? 9 : STATE_ORDER[a.state];
      var sb = STATE_ORDER[b.state] === undefined ? 9 : STATE_ORDER[b.state];
      return sa - sb || String(a.name).localeCompare(String(b.name));
    });
  }

  function stat(dl, label, value) {
    var wrap = el("div");
    wrap.appendChild(el("dt", null, label));
    wrap.appendChild(el("dd", null, value));
    dl.appendChild(wrap);
  }

  function workerCard(w) {
    var card = el("article", "worker");
    card.style.setProperty("--c", workerColor(w));
    if (w.state === "QUARANTINED") {
      card.classList.add("is-quarantined");
    } else if (w.state === "DEAD" || w.state === "LEFT") {
      card.classList.add("is-gone");
    }
    var head = el("div", "worker-head");
    var dot = el("span", "worker-dot");
    dot.setAttribute("aria-hidden", "true");
    head.appendChild(dot);
    head.appendChild(icon(w.device_class === "phone" ? "icon-phone" : "icon-laptop"));
    head.appendChild(el("span", "worker-name", w.name));
    if (w.trusted) {
      var shield = el("span", "trusted-badge");
      shield.appendChild(icon("icon-shield"));
      shield.appendChild(el("span", null, "trusted"));
      head.appendChild(shield);
    }
    head.appendChild(el("span", "spacer"));
    head.appendChild(stateBadge(w.state));
    if (S.coordinator && S.coordinator.demo_controls && !w.trusted &&
        (w.state === "ACTIVE" || w.state === "SUSPECT" || w.state === "PROBING")) {
      head.appendChild(demoMenu(w));
    }
    card.appendChild(head);

    var repRow = el("div");
    var label = el("div", "muted");
    label.textContent = "Reputation " + number2.format(w.rep || 0);
    repRow.appendChild(label);
    var bar = el("div", "rep-bar");
    bar.setAttribute("role", "meter");
    bar.setAttribute("aria-label", "Reputation of " + w.name);
    bar.setAttribute("aria-valuemin", "0");
    bar.setAttribute("aria-valuemax", "1");
    bar.setAttribute("aria-valuenow", String(w.rep || 0));
    var fill = el("div", "rep-fill");
    fill.style.setProperty("--w", Math.round((w.rep || 0) * 100) + "%");
    bar.appendChild(fill);
    repRow.appendChild(bar);
    card.appendChild(repRow);

    var dl = el("dl", "worker-stats");
    stat(dl, "λ (failures/s)", fmt(w.lambda, number2));
    stat(dl, "RTT", w.rtt_ms === null || w.rtt_ms === undefined ? "—" : number1.format(w.rtt_ms) + " ms");
    stat(dl, "Bandwidth", bandwidth(w.bw_kbps));
    stat(dl, "Battery", battery(w));
    stat(dl, "Done / failed / wrong", w.tasks_ok + " / " + w.failed + " / " + w.wrong);
    stat(dl, "In flight / slots", w.inflight + " / " + w.slots);
    stat(dl, "Energy pred. / meas.", fmt(w.energy_pred_j, number1) + " / " + fmt(w.energy_meas_j, number1) + " J");
    stat(dl, "Avg. chunk", fmt(w.avg_chunk, number1) + " tiles");
    stat(dl, "Strikes", String(w.strikes || 0));
    card.appendChild(dl);
    if (w.state === "QUARANTINED") {
      card.appendChild(el("p", "worker-reason",
        "Quarantined: " + (w.strikes || 0) + " wrong results confirmed by the trusted laptop."));
    }
    return card;
  }

  function demoMenu(w) {
    var wrap = el("div", "menu-wrap");
    var button = el("button", "btn btn-ghost btn-icon");
    button.type = "button";
    button.setAttribute("aria-label", "Demo controls for " + w.name);
    button.setAttribute("aria-haspopup", "true");
    var open = S.openMenu === w.id;
    button.setAttribute("aria-expanded", open ? "true" : "false");
    button.appendChild(icon("icon-more"));
    wrap.appendChild(button);
    var menu = el("div", "menu");
    menu.hidden = !open;
    wrap.appendChild(menu);
    function closeMenu() {
      S.openMenu = null;
      markDirty("workers");
    }
    function confirmStep(question, actionLabel, run) {
      var box = el("div", "menu-confirm");
      box.appendChild(el("p", null, question));
      var yes = el("button", "btn btn-danger btn-sm", actionLabel);
      yes.type = "button";
      var no = el("button", "btn btn-secondary btn-sm", "Cancel");
      no.type = "button";
      yes.addEventListener("click", function () {
        run();
        closeMenu();
      });
      no.addEventListener("click", fillMenu);
      box.appendChild(yes);
      box.appendChild(no);
      menu.replaceChildren(box);
      yes.focus();
    }
    function item(text, cls, handler) {
      var b = el("button", "menu-item " + (cls || ""), text);
      b.type = "button";
      b.addEventListener("click", handler);
      return b;
    }
    function fillMenu() {
      menu.replaceChildren(
        item("Crash", "danger", function () {
          confirmStep("Crash " + w.name + "?", "Crash", function () {
            control(w, [["crash", null]]);
          });
        }),
        item("Make malicious", "danger", function () {
          confirmStep("Make " + w.name + " return wrong results?", "Make malicious", function () {
            control(w, [["set_malicious", 1.0]]);
          });
        }),
        item("Slow ×3", "", function () {
          control(w, [["set_slowdown", 3.0]]);
          closeMenu();
        }),
        item("Back to normal", "", function () {
          control(w, [["set_malicious", 0.0], ["set_slowdown", 1.0], ["set_drop", 0.0]]);
          closeMenu();
        })
      );
    }
    fillMenu();
    button.addEventListener("click", function () {
      S.openMenu = S.openMenu === w.id ? null : w.id;
      markDirty("workers");
    });
    menu.addEventListener("keydown", function (evt) {
      if (evt.key === "Escape") {
        closeMenu();
        button.focus();
      }
    });
    return wrap;
  }

  function control(w, actions) {
    var chain = Promise.resolve();
    actions.forEach(function (pair) {
      chain = chain.then(function () {
        var body = { action: pair[0] };
        if (pair[1] !== null) {
          body.value = pair[1];
        }
        return api("POST", "/api/workers/" + encodeURIComponent(w.id) + "/control", body)
          .then(function (resp) {
            if (!resp.ok) {
              return resp.json().catch(function () { return {}; }).then(function (data) {
                throw new Error(data.error || ("HTTP " + resp.status));
              });
            }
            return null;
          });
      });
    });
    chain.then(function () {
      toast("Sent to " + w.name, "info");
    }).catch(function (err) {
      if (String(err.message) !== "unauthorized") {
        toast("Control failed for " + w.name + ": " + err.message, "error");
      }
    });
  }

  function sortValue(w, key) {
    if (key === "battery") {
      return (w.battery && w.battery.pct) || -1;
    }
    if (key === "state") {
      return STATE_ORDER[w.state] === undefined ? 9 : STATE_ORDER[w.state];
    }
    var v = w[key];
    return v === null || v === undefined ? -1 : v;
  }

  function renderTable() {
    var key = S.sortKey;
    var dir = S.sortDir;
    var rows = S.workers.slice().sort(function (a, b) {
      var va = sortValue(a, key);
      var vb = sortValue(b, key);
      if (typeof va === "string") {
        return dir * va.localeCompare(String(vb));
      }
      return dir * (va - vb);
    }).map(function (w) {
      var tr = el("tr");
      var name = el("td");
      var dot = el("span", "worker-dot");
      dot.style.setProperty("--c", workerColor(w));
      dot.setAttribute("aria-hidden", "true");
      name.appendChild(dot);
      name.appendChild(document.createTextNode(" " + w.name + (w.trusted ? " (trusted)" : "")));
      tr.appendChild(name);
      var state = el("td");
      state.appendChild(stateBadge(w.state));
      tr.appendChild(state);
      [number2.format(w.rep || 0),
        w.rtt_ms === null || w.rtt_ms === undefined ? "—" : number1.format(w.rtt_ms) + " ms",
        String(w.tasks_ok), String(w.failed), String(w.wrong), battery(w)].forEach(function (text) {
        tr.appendChild(el("td", null, text));
      });
      return tr;
    });
    $("workers-tbody").replaceChildren.apply($("workers-tbody"), rows);
    var sorts = document.querySelectorAll("#workers-table .sort");
    for (var i = 0; i < sorts.length; i++) {
      var mine = sorts[i].getAttribute("data-sort") === key;
      if (mine) {
        sorts[i].setAttribute("aria-sort", dir > 0 ? "ascending" : "descending");
      } else {
        sorts[i].removeAttribute("aria-sort");
      }
    }
  }

  function renderWorkers() {
    if (S.openMenu !== null && document.querySelector(".menu-confirm")) {
      return; // keep a two-step confirmation on screen while it is answered
    }
    var remote = S.workers.filter(function (w) {
      return !w.trusted;
    });
    $("workers-empty").hidden = remote.length > 0;
    $("workers-sub").textContent = S.workers.length + " device" + (S.workers.length === 1 ? "" : "s") +
      " (" + remote.length + " remote)";
    var cardsView = S.view === "cards";
    $("workers-cards").hidden = !cardsView;
    $("workers-table-wrap").hidden = cardsView;
    if (cardsView) {
      // The rebuild replaces every card: remember the focused control to give focus back.
      var focused = document.activeElement;
      var label = $("workers-cards").contains(focused) ? focused.getAttribute("aria-label") : null;
      var cards = sortedWorkers().map(workerCard);
      $("workers-cards").replaceChildren.apply($("workers-cards"), cards);
      if (S.openMenu !== null) {
        var openMenu = document.querySelector(".worker .menu:not([hidden]) .menu-item");
        if (openMenu) {
          openMenu.focus();
        }
      } else if (label) {
        var again = $("workers-cards").querySelector('[aria-label="' + CSS.escape(label) + '"]');
        if (again) {
          again.focus();
        }
      }
    } else {
      renderTable();
    }
    renderLegend();
  }

  // ------------------------------------------------------------ trust history

  function verdict(t) {
    if (t.quarantined_at) {
      return ["badge-bad", "icon-x", "Quarantined since " + new Date(t.quarantined_at).toLocaleDateString()];
    }
    if (t.rep >= 0.9) {
      return ["badge-ok", "icon-check", "Reliable"];
    }
    return t.rep < 0.3 ? ["badge-warn", "icon-warn", "Unreliable"] : ["badge-muted", "icon-info", "Not sure yet"];
  }

  function sparkline(t) {
    var svg = document.createElementNS(SVG_NS, "svg");
    var reps = t.points.map(function (point) {
      return point[1];
    });
    svg.setAttribute("class", "spark" + (t.quarantined_at ? " spark-bad" : ""));
    svg.setAttribute("viewBox", "0 0 124 32");
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", "Reputation of " + t.name + " after its last " + reps.length +
      " job(s): " + reps.map(number2.format).join(", "));
    var step = reps.length > 1 ? 116 / (reps.length - 1) : 0;
    var xy = reps.map(function (rep, i) {
      return [4 + i * step, 28 - 24 * rep];
    });
    var line = document.createElementNS(SVG_NS, "polyline");
    line.setAttribute("points", xy.join(" "));
    svg.appendChild(line);
    var last = xy[xy.length - 1];
    var dot = document.createElementNS(SVG_NS, "circle");
    dot.setAttribute("cx", last[0]);
    dot.setAttribute("cy", last[1]);
    dot.setAttribute("r", 3);
    svg.appendChild(dot);
    return svg;
  }

  function renderTrust() {
    var known = S.trust.filter(function (t) {
      return t.points.length || t.strikes;
    }).sort(function (a, b) {
      return a.name.localeCompare(b.name);
    });
    $("trust-empty").hidden = known.length > 0;
    $("trust-wrap").hidden = known.length === 0;
    var rows = known.map(function (t) {
      var tr = el("tr");
      var graph = el("td");
      if (t.points.length) {
        graph.appendChild(sparkline(t));
      }
      var spec = verdict(t);
      var badge = el("span", "badge " + spec[0]);
      badge.appendChild(icon(spec[1]));
      badge.appendChild(el("span", null, spec[2]));
      var last = el("td");
      last.appendChild(badge);
      [el("td", null, t.name), graph, el("td", null, number2.format(t.rep)),
        el("td", null, t.successes + " / " + t.failed + " / " + t.wrong),
        el("td", null, String(t.strikes)), last].forEach(function (cell) {
        tr.appendChild(cell);
      });
      return tr;
    });
    $("trust-tbody").replaceChildren.apply($("trust-tbody"), rows);
  }

  function initWorkers() {
    $("view-cards").addEventListener("click", function () {
      setView("cards");
    });
    $("view-table").addEventListener("click", function () {
      setView("table");
    });
    document.querySelector("#workers-table thead").addEventListener("click", function (evt) {
      var button = evt.target.closest("button[data-sort]");
      if (!button) {
        return;
      }
      var key = button.getAttribute("data-sort");
      S.sortDir = S.sortKey === key ? -S.sortDir : 1;
      S.sortKey = key;
      markDirty("workers");
    });
    var copies = document.querySelectorAll(".copy-cmd");
    for (var i = 0; i < copies.length; i++) {
      copies[i].addEventListener("click", function (evt) {
        var target = $(evt.currentTarget.getAttribute("data-copy-target"));
        copyText(target.textContent);
      });
    }
  }

  function setView(view) {
    S.view = view;
    $("view-cards").setAttribute("aria-pressed", view === "cards" ? "true" : "false");
    $("view-table").setAttribute("aria-pressed", view === "table" ? "true" : "false");
    markDirty("workers");
  }

  function copyText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(function () {
        toast("Copied to the clipboard", "info");
      }, function () {
        toast("Could not copy; select the text instead", "warn");
      });
    } else {
      toast("Could not copy; select the text instead", "warn");
    }
  }

  // ------------------------------------------------------------ job drawer

  var drawerOpener = null;

  function alphaSentence(alpha) {
    var a = number2.format(alpha);
    if (alpha <= 0) {
      return "α = " + a + ": only reliability counts.";
    }
    if (alpha >= 1) {
      return "α = " + a + ": only speed counts.";
    }
    if (alpha < 0.35) {
      return "α = " + a + ": prefers reliable devices, even when they are slower.";
    }
    if (alpha <= 0.65) {
      return "α = " + a + ": balances speed and reliability.";
    }
    return "α = " + a + ": prefers faster devices, still avoids unreliable ones.";
  }

  function syncForm() {
    var policy = $("f-policy").value;
    $("f-policy-desc").textContent = POLICY_TEXT[policy] || "";
    var alpha = parseFloat($("f-alpha").value);
    $("f-alpha-value").textContent = number2.format(alpha);
    $("f-alpha").disabled = policy !== "tesar";
    $("f-check-all").disabled = !$("f-verify").checked;
    $("f-alpha-sentence").textContent = policy === "tesar"
      ? alphaSentence(alpha)
      : "α only applies to the tesar policy.";
    var matrix = $("f-type").value === "matrix";
    $("field-matrix").hidden = !matrix;
    $("field-image").hidden = matrix;
    $("field-blur").hidden = matrix;
  }

  function loadImages() {
    if (S.images) {
      return Promise.resolve(S.images);
    }
    return api("GET", "/api/images").then(function (resp) {
      return resp.json();
    }).then(function (list) {
      S.images = list;
      var options = list.map(function (img) {
        var opt = el("option", null, img.name + " (" + img.width + " × " + img.height + ")");
        opt.value = img.name;
        return opt;
      });
      $("f-image").replaceChildren.apply($("f-image"), options);
      if (S.job && S.job.image) {
        $("f-image").value = S.job.image;
      }
      return list;
    });
  }

  function focusables() {
    return Array.prototype.filter.call(
      $("job-drawer").querySelectorAll("button, input, select, textarea, [tabindex]"),
      function (node) {
        return !node.disabled && !node.hidden && node.offsetParent !== null;
      }
    );
  }

  function openDrawer(opener) {
    drawerOpener = opener || $("new-job-btn");
    if (S.job) {
      if (S.job.policy) {
        $("f-policy").value = S.job.policy;
      }
      if (S.job.alpha !== null && S.job.alpha !== undefined) {
        $("f-alpha").value = S.job.alpha;
      }
      $("f-type").value = isMatrix() ? "matrix" : "image";
      $("f-check-all").checked = S.job.check_all === true;
    }
    syncForm();
    $("job-error").hidden = true;
    $("drawer-backdrop").hidden = false;
    $("job-drawer").hidden = false;
    loadImages().catch(function () {
      showFormError("Could not load the image list.");
    });
    $("f-policy").focus();
  }

  function closeDrawer() {
    $("drawer-backdrop").hidden = true;
    $("job-drawer").hidden = true;
    if (drawerOpener) {
      drawerOpener.focus();
    }
  }

  function showFormError(text) {
    $("job-error").textContent = text;
    $("job-error").hidden = false;
  }

  var ERROR_TEXT = {
    job_running: "A job is already running.",
    bad_image: "Choose one of the listed images.",
    bad_blur_iterations: "Blur iterations must be a whole number from 1 to 64.",
    bad_alpha: "α must be between 0 and 1.",
    bad_policy: "Choose one of the listed policies.",
    bad_csrf: "Your session changed; reload the page and try again.",
    bad_origin: "This page is not allowed to start jobs; open the dashboard directly.",
  };

  function submitJob(evt) {
    evt.preventDefault();
    var matrix = $("f-type").value === "matrix";
    var blur = parseInt($("f-blur").value, 10);
    if (!matrix && !(blur >= 1 && blur <= 64)) {
      showFormError(ERROR_TEXT.bad_blur_iterations);
      $("f-blur").focus();
      return;
    }
    var body = {
      policy: $("f-policy").value,
      alpha: parseFloat($("f-alpha").value),
      verification: $("f-verify").checked,
      check_all: $("f-verify").checked && $("f-check-all").checked,
      adaptive: $("f-adaptive").checked,
    };
    if (matrix) {
      body.matrix_size = parseInt($("f-matrix").value, 10);
    } else {
      body.image = $("f-image").value;
      body.blur_iterations = blur;
    }
    var submit = $("job-submit");
    submit.dataset.busy = "1";
    submit.disabled = true;
    $("job-spinner").hidden = false;
    $("job-error").hidden = true;
    api("POST", "/api/job/start", body).then(function (resp) {
      if (resp.ok) {
        closeDrawer();
        return null;
      }
      return resp.json().catch(function () { return {}; }).then(function (data) {
        showFormError(ERROR_TEXT[data.error] || ("The server refused this job (" + (data.error || resp.status) + ")."));
      });
    }).catch(function (err) {
      if (String(err.message) !== "unauthorized") {
        showFormError("Could not reach the coordinator.");
      }
    }).then(function () {
      submit.dataset.busy = "0";
      $("job-spinner").hidden = true;
      markDirty("kpis");
    });
  }

  function initDrawer() {
    $("new-job-btn").addEventListener("click", function (evt) {
      openDrawer(evt.currentTarget);
    });
    $("drawer-close").addEventListener("click", closeDrawer);
    $("drawer-backdrop").addEventListener("click", closeDrawer);
    $("f-policy").addEventListener("change", syncForm);
    $("f-verify").addEventListener("change", syncForm);
    $("f-type").addEventListener("change", syncForm);
    $("f-alpha").addEventListener("input", syncForm);
    $("job-form").addEventListener("submit", submitJob);
    // Esc closes the drawer wherever focus is (a click on its text moves focus to <body>).
    document.addEventListener("keydown", function (evt) {
      if (evt.key === "Escape" && !$("job-drawer").hidden) {
        evt.preventDefault();
        closeDrawer();
      }
    });
    $("job-drawer").addEventListener("keydown", function (evt) {
      if (evt.key !== "Tab") {
        return;
      }
      var items = focusables();
      if (!items.length) {
        return;
      }
      var first = items[0];
      var last = items[items.length - 1];
      if (evt.shiftKey && document.activeElement === first) {
        evt.preventDefault();
        last.focus();
      } else if (!evt.shiftKey && document.activeElement === last) {
        evt.preventDefault();
        first.focus();
      }
    });
  }

  // ------------------------------------------------------------ app bar

  function initAppBar() {
    $("copy-address").addEventListener("click", function () {
      copyText($("coord-address").textContent);
    });
    var accountBtn = $("account-btn");
    var menu = $("account-menu");
    accountBtn.addEventListener("click", function () {
      var open = menu.hidden;
      menu.hidden = !open;
      accountBtn.setAttribute("aria-expanded", open ? "true" : "false");
      if (open) {
        $("logout-btn").focus();
      }
    });
    menu.addEventListener("keydown", function (evt) {
      if (evt.key === "Escape") {
        menu.hidden = true;
        accountBtn.setAttribute("aria-expanded", "false");
        accountBtn.focus();
      }
    });
    document.addEventListener("click", function (evt) {
      // A target already removed by its own handler (Crash -> confirm step) was inside a menu.
      if (evt.target.isConnected && !evt.target.closest(".menu-wrap")) {
        if (!menu.hidden) {
          menu.hidden = true;
          accountBtn.setAttribute("aria-expanded", "false");
        }
        if (S.openMenu !== null) {
          S.openMenu = null;
          markDirty("workers");
        }
      }
    });
    $("logout-btn").addEventListener("click", function () {
      api("POST", "/logout", {}).then(function () {
        window.location.assign("/login");
      }, function () {
        window.location.assign("/login");
      });
    });
  }

  // ------------------------------------------------------------ connection

  var socket = null;
  var failures = 0;
  var countdownTimer = null;

  function setPill(kind, text) {
    var pill = $("conn-pill");
    pill.classList.remove("pill-ok", "pill-warn", "pill-bad");
    pill.classList.add(kind);
    $("conn-text").textContent = text;
  }

  function connect() {
    var scheme = window.location.protocol === "https:" ? "wss:" : "ws:";
    socket = new WebSocket(scheme + "//" + window.location.host + "/ws");
    socket.addEventListener("open", function () {
      failures = 0;
      setPill("pill-ok", "Live");
    });
    socket.addEventListener("message", function (msg) {
      var data;
      try {
        data = JSON.parse(msg.data);
      } catch (e) {
        return;
      }
      if (data.kind === "snapshot") {
        applySnapshot(data.data);
      } else if (data.kind === "state") {
        applyState(data.data);
      } else if (data.kind === "event") {
        addEvent(data.data, false);
      }
    });
    socket.addEventListener("close", function () {
      socket = null;
      scheduleReconnect();
    });
  }

  function scheduleReconnect() {
    failures += 1;
    var wait = RECONNECT_STEPS[Math.min(failures - 1, RECONNECT_STEPS.length - 1)];
    var remaining = wait;
    window.clearInterval(countdownTimer);
    function show() {
      if (failures > OFFLINE_AFTER) {
        setPill("pill-bad", "Offline — retrying in " + remaining + " s");
      } else {
        setPill("pill-warn", "Reconnecting… " + remaining + " s");
      }
    }
    show();
    countdownTimer = window.setInterval(function () {
      remaining -= 1;
      if (remaining <= 0) {
        window.clearInterval(countdownTimer);
        // A 401 means the session ended: go to the login page instead of looping.
        api("GET", "/api/state").then(function (resp) {
          if (resp.ok) {
            connect();
          } else {
            scheduleReconnect();
          }
        }, function (err) {
          if (String(err.message) !== "unauthorized") {
            scheduleReconnect();
          }
        });
        return;
      }
      show();
    }, 1000);
  }

  // ------------------------------------------------------------ render loop

  var renderQueued = false;

  function scheduleRender() {
    if (renderQueued) {
      return;
    }
    renderQueued = true;
    window.requestAnimationFrame(render);
  }

  function render() {
    renderQueued = false;
    var d = S.dirty;
    S.dirty = { kpis: false, tiles: false, workers: false, trust: false, events: false, result: false };
    if (d.kpis) {
      renderKpis();
    }
    if (d.tiles) {
      drawTiles();
    }
    if (d.workers) {
      renderWorkers();
    }
    if (d.trust) {
      renderTrust();
    }
    if (d.events) {
      renderEvents();
    }
    if (d.result) {
      renderResult();
    }
  }

  // ------------------------------------------------------------ start

  function init() {
    initTheme();
    initAppBar();
    initTileMap();
    initResult();
    initWorkers();
    initEvents();
    initDrawer();
    api("GET", "/api/state").then(function (resp) {
      return resp.json();
    }).then(function (data) {
      applySnapshot(data);
      connect();
    }).catch(function (err) {
      if (String(err.message) !== "unauthorized") {
        setPill("pill-bad", "Offline");
        scheduleReconnect();
      }
    });
  }

  init();
})();
