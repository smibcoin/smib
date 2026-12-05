// SMIB pool site. Talks only to this pool's own /api/*. All data is inserted as text (never as HTML).
"use strict";
(function () {
  const $ = (id) => document.getElementById(id);
  const ADDRESS = /^(smib|smibtest|smibreg):[02-9ac-hj-np-z]{20,120}$/;
  const RIG = /[^A-Za-z0-9_-]/g;
  const SVGNS = "http://www.w3.org/2000/svg";
  const state = { pool: null, hashrate: null, range: 6, miner: null, address: null };

  // ---------------------------------------------------------------- formatting
  function rate(h) {
    h = Number(h) || 0;
    const u = ["H/s", "kH/s", "MH/s", "GH/s", "TH/s", "PH/s"];
    let i = 0;
    while (h >= 1000 && i < u.length - 1) { h /= 1000; i++; }
    return (h >= 100 ? h.toFixed(0) : h.toFixed(h >= 10 ? 1 : 2)) + " " + u[i];
  }
  function num(x, d) { return (Number(x) || 0).toLocaleString(undefined, { minimumFractionDigits: d || 0, maximumFractionDigits: d || 0 }); }
  function smib(x) { return num(x, 2); }
  function dur(s) {
    s = Math.max(0, Math.round(s));
    if (s < 90) return s + " s";
    if (s < 5400) return Math.round(s / 60) + " min";
    if (s < 172800) return (s / 3600).toFixed(1) + " h";
    return Math.round(s / 86400) + " days";
  }
  function ago(t) { return t ? dur(Date.now() / 1000 - t) + " ago" : "never"; }
  function pct(x) { return x == null ? "–" : num(Math.round(x * 100)) + "%"; }
  function diff(d) { d = Number(d) || 0; return d >= 1000 ? num(d) : d >= 1 ? d.toFixed(2) : d.toPrecision(3); }
  function text(id, v) { $(id).textContent = v; }
  function cell(row, v, cls) { const td = document.createElement("td"); td.textContent = v; if (cls) td.className = cls; row.appendChild(td); return td; }
  function pill(td, label, cls) { const s = document.createElement("span"); s.className = "pill " + (cls || ""); s.textContent = label; td.appendChild(s); }
  function safeUrl(u) { return /^https:\/\/[A-Za-z0-9.-]+(\/[^\s"<>]*)?$/.test(u || "") ? u : null; }
  function storeGet(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
  function storeSet(k, v) { try { v == null ? localStorage.removeItem(k) : localStorage.setItem(k, v); } catch (e) { /* private mode */ } }

  async function api(path) {
    const ctl = new AbortController();
    const t = setTimeout(() => ctl.abort(), 10000);
    try {
      const r = await fetch(path, { signal: ctl.signal, cache: "no-store" });
      if (!r.ok) throw new Error("HTTP " + r.status);
      return await r.json();
    } finally { clearTimeout(t); }
  }
  function live(ok) {
    $("live").className = "live " + (ok ? "ok" : "bad");
    text("live-text", ok ? "live" : "can't reach the pool");
  }

  // ---------------------------------------------------------------- chart
  function el(name, attrs, parent) {
    const e = document.createElementNS(SVGNS, name);
    for (const k in attrs) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  }
  function hhmm(t) { return new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }); }
  // A round top value for the scale: 1, 2, 2.5 or 5 times a power of ten.
  function niceMax(m) {
    if (!(m > 0)) return 1;
    const step = Math.pow(10, Math.floor(Math.log10(m)));
    for (const f of [1, 2, 2.5, 5, 10]) if (f * step >= m) return f * step;
    return 10 * step;
  }
  // Smooth line through the points without overshooting (monotone cubic, Fritsch-Carlson).
  function smoothPath(xy) {
    const n = xy.length;
    if (n < 3) return "M" + xy.map((p) => p[0].toFixed(1) + "," + p[1].toFixed(1)).join(" L");
    const d = [], m = new Array(n);
    for (let i = 0; i < n - 1; i++) d.push((xy[i + 1][1] - xy[i][1]) / ((xy[i + 1][0] - xy[i][0]) || 1e-9));
    m[0] = d[0]; m[n - 1] = d[n - 2];
    for (let i = 1; i < n - 1; i++) m[i] = d[i - 1] * d[i] <= 0 ? 0 : (d[i - 1] + d[i]) / 2;
    for (let i = 0; i < n - 1; i++) {
      if (d[i] === 0) { m[i] = 0; m[i + 1] = 0; continue; }
      const a = m[i] / d[i], b = m[i + 1] / d[i], s = a * a + b * b;
      if (s > 9) { const t = 3 / Math.sqrt(s); m[i] = t * a * d[i]; m[i + 1] = t * b * d[i]; }
    }
    let p = "M" + xy[0][0].toFixed(1) + "," + xy[0][1].toFixed(1);
    for (let i = 0; i < n - 1; i++) {
      const h = (xy[i + 1][0] - xy[i][0]) / 3;
      p += " C" + (xy[i][0] + h).toFixed(1) + "," + (xy[i][1] + m[i] * h).toFixed(1) + " " +
        (xy[i + 1][0] - h).toFixed(1) + "," + (xy[i + 1][1] - m[i + 1] * h).toFixed(1) + " " +
        xy[i + 1][0].toFixed(1) + "," + xy[i + 1][1].toFixed(1);
    }
    return p;
  }
  // opts (all optional): t0/t1 (time range), network [[t, H/s]], blocks [t], tip, ylab, xlab, now, nowV, vline, dot
  function chart(svg, points, opts) {
    opts = opts || {};
    while (svg.firstChild) svg.removeChild(svg.firstChild);
    for (const k of ["ylab", "xlab", "bdots"]) if (opts[k]) opts[k].textContent = "";
    for (const k of ["now", "vline", "dot", "tip"]) if (opts[k]) opts[k].hidden = true;
    const W = 700, H = Number(svg.getAttribute("viewBox").split(" ")[3]), padT = 10, padB = 4;
    if (!points.length) {
      const t = el("text", { x: W / 2, y: H / 2, "text-anchor": "middle", fill: "#A9B6CE", "font-size": 14 }, svg);
      t.textContent = "No data yet"; return;
    }
    const t0 = opts.t0 || points[0][0], t1 = Math.max(opts.t1 || points[points.length - 1][0], t0 + 1);
    const net = (opts.network || []).filter((p) => p[0] <= t1);
    // the network value in force at time t (it changes only when a block is found)
    const netAt = (t) => { let v = null; for (const p of net) { if (p[0] <= t) v = p[1]; else break; } return v; };
    const netIn = net.filter((p) => p[0] >= t0);
    const startNet = netAt(t0);
    const top = niceMax(Math.max(1, ...points.map((p) => p[1]), ...netIn.map((p) => p[1]), startNet || 0) * 1.08);
    const x = (t) => (t - t0) / (t1 - t0) * W;
    const y = (v) => H - padB - v / top * (H - padT - padB);
    const pctY = (v) => (y(v) / H * 100) + "%";

    // gridlines + scale labels
    for (let i = 0; i <= 4; i++) {
      const v = top * i / 4;
      if (i > 0) el("line", { x1: 0, x2: W, y1: y(v), y2: y(v), stroke: "rgba(255,255,255,0.07)", "vector-effect": "non-scaling-stroke" }, svg);
      if (opts.ylab) { const s = document.createElement("span"); s.style.top = pctY(v); s.textContent = i ? rate(v) : "0"; opts.ylab.appendChild(s); }
    }
    // gold gradient under the curve
    const gid = svg.id + "-grad", defs = el("defs", {}, svg);
    const g = el("linearGradient", { id: gid, x1: 0, y1: 0, x2: 0, y2: 1 }, defs);
    el("stop", { offset: "0%", "stop-color": "#C9A227", "stop-opacity": 0.42 }, g);
    el("stop", { offset: "100%", "stop-color": "#C9A227", "stop-opacity": 0.02 }, g);
    const xy = points.map((p) => [x(p[0]), y(p[1])]);
    const curve = smoothPath(xy);
    el("path", { d: curve + " L" + xy[xy.length - 1][0].toFixed(1) + "," + (H - padB) + " L" + xy[0][0].toFixed(1) + "," + (H - padB) + " Z",
      fill: "url(#" + gid + ")" }, svg);
    // network hashrate (from difficulty): a dashed step line
    if (net.length) {
      const pts = [];
      if (startNet != null) pts.push([0, y(startNet)]);
      for (const p of netIn) { if (pts.length) pts.push([x(p[0]), pts[pts.length - 1][1]]); pts.push([x(p[0]), y(p[1])]); }
      if (pts.length) {
        pts.push([W, pts[pts.length - 1][1]]);
        el("polyline", { points: pts.map((p) => p[0].toFixed(1) + "," + p[1].toFixed(1)).join(" "), fill: "none", stroke: "#8fb4ff",
          "stroke-width": 1.6, "stroke-dasharray": "6 5", opacity: 0.9, "vector-effect": "non-scaling-stroke" }, svg);
      }
    }
    // glow + pool line
    el("path", { d: curve, fill: "none", stroke: "rgba(227,200,102,0.22)", "stroke-width": 7, "stroke-linecap": "round",
      "vector-effect": "non-scaling-stroke" }, svg);
    el("path", { d: curve, fill: "none", stroke: "#E3C866", "stroke-width": 2.2, "stroke-linecap": "round", "stroke-linejoin": "round",
      "vector-effect": "non-scaling-stroke" }, svg);
    // blocks found: round gold dots along the bottom (HTML, so they stay round however the chart is stretched;
    // dots closer than ~4 px are merged so busy periods don't create hundreds of elements)
    if (opts.bdots) {
      opts.bdots.textContent = "";
      const wpx = svg.getBoundingClientRect().width || 600;
      let lastPx = -99;
      for (const bt of (opts.blocks || []).slice().sort((a, b) => a - b)) {
        if (bt < t0 || bt > t1) continue;
        const px = (bt - t0) / (t1 - t0) * wpx;
        if (px - lastPx < 4) continue;
        lastPx = px;
        const d = document.createElement("span"); d.style.left = (px / wpx * 100) + "%"; opts.bdots.appendChild(d);
      }
    }
    // "now" badge at the end of the line
    const last = points[points.length - 1];
    if (opts.now) {
      opts.now.hidden = false; opts.now.style.top = pctY(last[1]); text(opts.nowV, rate(last[1]));
      opts.now.style.transform = y(last[1]) / H < 0.2 ? "translateY(40%)" : "";  // near the top: show it below the line
    }
    // time labels
    if (opts.xlab) {
      // as many hourly labels as fit: at least ~70 px apart (fewer on a phone)
      const span = t1 - t0, wpx = svg.getBoundingClientRect().width || 600;
      const stepH = [1, 2, 3, 4, 6, 12].find((h) => h * 3600 / span * wpx >= 70) || 12, step = stepH * 3600;
      const d0 = new Date(t0 * 1000); d0.setMinutes(0, 0, 0);
      for (let t = d0.getTime() / 1000 + step; (t1 - t) / span * wpx > 50; t += step) {  // keep clear of "now"
        if ((t - t0) / span * wpx < 22) continue;
        const s = document.createElement("span"); s.style.left = (x(t) / W * 100) + "%";
        s.textContent = new Date(t * 1000).getMinutes() ? hhmm(t) : new Date(t * 1000).toLocaleTimeString([], { hour: "numeric" });
        opts.xlab.appendChild(s);
      }
      const n = document.createElement("span"); n.className = "last"; n.style.left = "100%"; n.textContent = "now"; opts.xlab.appendChild(n);
    }
    // hover: guide line, dot on the curve and a tooltip
    if (opts.tip) {
      const show = (ev) => {
        const r = svg.getBoundingClientRect(), fx = Math.max(0, Math.min(1, (ev.clientX - r.left) / r.width));
        const t = t0 + fx * (t1 - t0);
        let p = points[0];
        for (const q of points) if (Math.abs(q[0] - t) < Math.abs(p[0] - t)) p = q;
        const px = x(p[0]) / W * 100, tip = opts.tip;
        if (opts.vline) { opts.vline.hidden = false; opts.vline.style.left = px + "%"; }
        if (opts.dot) { opts.dot.hidden = false; opts.dot.style.left = px + "%"; opts.dot.style.top = pctY(p[1]); }
        tip.textContent = "";
        const h = document.createElement("div"); h.textContent = hhmm(p[0]); tip.appendChild(h);
        const a = document.createElement("div"); a.textContent = "Pool "; const b = document.createElement("b"); b.textContent = rate(p[1]); a.appendChild(b); tip.appendChild(a);
        const nv = netAt(p[0]);
        if (nv != null) { const c = document.createElement("div"); c.className = "tn"; c.textContent = "Network " + rate(nv); tip.appendChild(c); }
        tip.hidden = false;
        tip.style.left = Math.min(r.width - 150, Math.max(0, px / 100 * r.width + 12)) + "px";
      };
      svg.onpointermove = show; svg.onpointerdown = show;
      svg.onpointerleave = () => { for (const k of ["vline", "dot", "tip"]) if (opts[k]) opts[k].hidden = true; };
    }
  }
  function drawPoolChart() {
    if (!state.hashrate) return;
    const now = Date.now() / 1000, cut = now - state.range * 3600;
    const pts = state.hashrate.pool.filter((p) => p[0] >= cut);
    chart($("chart"), pts, { t0: cut, t1: now, network: state.hashrate.network || [], blocks: state.hashrate.blocks || [],
      tip: $("tip"), ylab: $("chart-y"), xlab: $("chart-x"), now: $("chart-now"), nowV: "chart-now-v", bdots: $("chart-blocks"),
      vline: $("chart-vline"), dot: $("chart-dot") });
  }

  // ---------------------------------------------------------------- pool data
  async function refreshPool() {
    let d;
    try { d = await api("/api/pool"); live(true); } catch (e) { live(false); return; }
    state.pool = d;
    const p = d.pool, r = d.round, n = d.network;
    text("t-hash", rate(p.hashrate)); text("t-hash-sub", "last 10 minutes");
    text("t-miners", num(p.miners)); text("t-miners-sub", "active rigs, " + num(p.addresses_online) + (p.addresses_online === 1 ? " address" : " addresses"));
    text("t-blocks", num(p.blocks_24h)); text("t-blocks-sub", num(p.blocks_total) + " found in total");
    text("t-share", p.share_of_network == null ? "–" : (p.share_of_network * 100).toFixed(p.share_of_network < 0.1 ? 1 : 0) + "%");
    text("effort", pct(r.effort));
    $("effort-bar").style.width = Math.min(100, (r.effort || 0) * 100) + "%";
    $("effort-bar-wrap").className = "bar" + ((r.effort || 0) > 1 ? " over" : "");
    text("round-since", "round started " + ago(r.since));
    text("eta", r.expected_seconds ? "At the current hashrate the pool finds a block about every " + dur(r.expected_seconds) + "." : "Waiting for hashrate.");
    text("net-name", n.network ? "SMIB " + n.network : "");
    text("n-height", n.height == null ? "–" : num(n.height)); text("n-diff", diff(n.difficulty));
    text("n-hash", rate(n.hashrate)); text("n-time", dur(n.block_time));
    const lb = d.last_block;
    if (lb && Date.now() / 1000 - lb.t < 1800) {
      $("banner").hidden = false;
      text("banner-text", "Block " + num(lb.height) + " found " + ago(lb.t) + " by " + lb.finder +
        (lb.effort != null ? ", effort " + pct(lb.effort) + (lb.effort < 1 ? " (lucky)" : "") : "") + ".");
    } else { $("banner").hidden = true; }
    text("foot-terms", "Pool fee " + p.fee_percent + "% · PPLNS · minimum payout " + num(p.min_payout) + " SMIB.");
    const site = safeUrl(p.website_url); if (site) { $("foot-site").href = site; $("foot-site").textContent = site.replace(/^https:\/\//, ""); }
    const ex = safeUrl(p.explorer_url), fe = $("foot-explorer");
    while (fe.firstChild) fe.removeChild(fe.firstChild);
    if (ex) { fe.appendChild(document.createTextNode(" · ")); const a = document.createElement("a"); a.href = ex; a.textContent = "Block explorer"; fe.appendChild(a); }
    renderSetup();
  }
  async function refreshHashrate() {
    try { state.hashrate = await api("/api/hashrate"); drawPoolChart(); } catch (e) { /* keep the last chart */ }
  }
  async function refreshLists() {
    try {
      const f = state.blockFilter || "all";
      const b = await api(f === "mature" ? "/api/blocks/mature" : "/api/blocks"), tb = $("blocks-t").tBodies[0];
      const rows = f === "immature" ? b.blocks.filter(x => x.status === "immature") : b.blocks;
      tb.textContent = "";
      if (!rows.length) {
        const msg = f === "mature" ? "No matured blocks yet. New blocks mature after the maturity period."
          : f === "immature" ? "No immature blocks right now." : "No blocks yet. The first one could be yours.";
        const tr = tb.insertRow(); const td = cell(tr, msg, "empty"); td.colSpan = 5;
      }
      for (const x of rows.slice(0, 15)) {
        const tr = tb.insertRow();
        cell(tr, num(x.height)); cell(tr, ago(x.t)); cell(tr, x.finder || "–", "mono");
        const e = cell(tr, "", "num");
        if (x.effort != null) pill(e, pct(x.effort), x.effort < 1 ? "lucky" : "unlucky"); else e.textContent = "–";
        pill(cell(tr, ""), x.status, x.status);
      }
    } catch (e) { /* ignore */ }
    try {
      const t = await api("/api/top"), tb = $("top").tBodies[0];
      tb.textContent = "";
      if (!t.miners.length) { const tr = tb.insertRow(); const td = cell(tr, "Nobody yet.", "empty"); td.colSpan = 4; }
      t.miners.forEach((m, i) => {
        const tr = tb.insertRow();
        cell(tr, String(i + 1)); cell(tr, m.address, "mono"); cell(tr, rate(m.hashrate), "num"); cell(tr, num(m.rigs_online), "num");
      });
    } catch (e) { /* ignore */ }
  }

  // ---------------------------------------------------------------- my miner
  async function lookup(address, quiet) {
    if (!ADDRESS.test(address)) { if (!quiet) text("addr-error", "Enter a SMIB address: it starts with smib: (no spaces)."); return; }
    let m;
    try { m = await api("/api/miner/" + encodeURIComponent(address)); } catch (e) {
      if (!quiet) text("addr-error", "Couldn't reach the pool. Try again in a moment."); return;
    }
    state.address = address; state.miner = m;
    storeSet("smib-pool-address", address);
    try { history.replaceState(null, "", "#miner=" + address); } catch (e) { /* ignore */ }
    $("forget").hidden = false; $("miner").hidden = false; $("lookup-hint").hidden = true;
    if (!$("s-addr").value) $("s-addr").value = address;
    renderMiner(); renderSetup();
  }
  function renderMiner() {
    const m = state.miner; if (!m) return;
    text("m-hash", rate(m.hashrate));
    const online = m.rigs.filter((r) => r.state === "online").length;
    text("m-hash-sub", online + " of " + m.rigs.length + " rigs online");
    text("m-pay", smib(m.balance.payable)); text("m-imm", smib(m.balance.immature)); text("m-paid", smib(m.balance.paid));
    const prog = m.min_payout ? Math.min(1, m.balance.payable / m.min_payout) : 0;
    $("m-next-bar").style.width = prog * 100 + "%";
    text("m-next", m.balance.payable >= m.min_payout ? "Payable now: you'll be paid in the next payout run."
      : smib(Math.max(0, m.min_payout - m.balance.payable)) + " SMIB more until your next payout (minimum " + num(m.min_payout) + " SMIB).");
    const warn = $("miner-warn");
    const off = m.rigs.filter((r) => r.state !== "online");
    if (!m.known) { warn.hidden = false; warn.textContent = "The pool hasn't seen this address yet. If your miner is running, check the worker name: it must be this address, a dot, and a rig name."; }
    else if (off.length) { warn.hidden = false; warn.textContent = off.map((r) => r.rig + (r.state === "offline" ? ": no shares for " + dur(Date.now() / 1000 - r.last_share) : ": connected but no shares yet")).join(" · ") + ". Check that the rig is powered and mining."; }
    else warn.hidden = true;
    const tb = $("rigs").tBodies[0]; tb.textContent = "";
    if (!m.rigs.length) { const tr = tb.insertRow(); const td = cell(tr, "No rigs seen in the last 24 hours.", "empty"); td.colSpan = 4; }
    for (const r of m.rigs) {
      const tr = tb.insertRow();
      cell(tr, r.rig, "mono"); cell(tr, rate(r.hashrate), "num"); cell(tr, ago(r.last_share));
      const s = document.createElement("span");
      s.className = "state " + (r.state === "online" ? "online" : r.state === "offline" ? "offline" : "waiting");
      s.textContent = r.state; cell(tr, "").appendChild(s);
    }
    chart($("mchart"), m.history, {});
    const pb = $("payouts").tBodies[0]; pb.textContent = "";
    if (!m.payouts.length) { const tr = pb.insertRow(); const td = cell(pb.rows.length ? tr : tr, "No payouts yet.", "empty"); td.colSpan = 3; }
    for (const p of m.payouts) {
      const tr = pb.insertRow();
      cell(tr, new Date(p.t * 1000).toLocaleString()); cell(tr, smib(p.amount) + " SMIB", "num");
      const td = cell(tr, "", "mono");
      const ex = safeUrl(state.pool && state.pool.pool.explorer_url);
      if (p.pending) td.textContent = "sending";
      else if (ex && /^[0-9a-f]{64}$/.test(p.txid || "")) { const a = document.createElement("a"); a.href = ex.replace(/\/$/, "") + "/tx/" + p.txid; a.textContent = p.txid.slice(0, 16) + "…"; td.appendChild(a); }
      else td.textContent = (p.txid || "").slice(0, 16) + "…";
    }
  }

  // ---------------------------------------------------------------- setup helper
  function renderSetup() {
    const p = (state.pool && state.pool.pool) || {};
    const kind = $("kind").value;
    const mainUrl = p.stratum_url || "stratum+tcp://POOL-ADDRESS:7350";
    const gpuUrl = kind === "gpu" ? p.gpu_stratum_url : "";
    const url = gpuUrl || mainUrl;
    const addr = ($("s-addr").value || "").trim() || "smib:YOUR_ADDRESS";
    const rig = ($("s-rig").value || "").replace(RIG, "").slice(0, 40) || "rig1";
    const worker = addr + "." + rig;
    $("s-out").textContent = kind === "asic"
      ? "Pool URL:   " + url + "\nWorker:     " + worker + "\nPassword:   x"
      : "Algorithm:  NexaPow (often listed as \"nexa\" or \"nexapow\")\nPool:       " + url + "\nWallet/user: " + worker + "\nPassword:   x";
    text("s-note", kind === "asic"
      ? "In the miner's web page, put these in Pool 1 and save. The miner restarts and starts hashing after a minute or two."
      : "Every GPU miner names these options a little differently: use its NexaPow (Nexa) example and swap in the pool and worker above." +
        (gpuUrl ? " This is the GPU port: it starts at an easy share difficulty and is for GPUs only (" +
          (p.gpu_max_mhs ? "up to " + Number(p.gpu_max_mhs).toLocaleString() + " MH/s per rig; bigger rigs and " : "") +
          "ASICs use " + mainUrl + ")." : ""));
    const bad = $("s-addr").value && !ADDRESS.test($("s-addr").value.trim());
    text("copied", bad ? "That address doesn't look right: it should start with smib:" : "");
  }

  // ---------------------------------------------------------------- wiring
  function init() {
    $("lookup").addEventListener("submit", (ev) => { ev.preventDefault(); text("addr-error", ""); lookup($("addr").value.trim()); });
    $("addr").addEventListener("input", () => text("addr-error", ""));
    $("forget").addEventListener("click", () => {
      storeSet("smib-pool-address", null); state.address = null; state.miner = null;
      $("miner").hidden = true; $("forget").hidden = true; $("lookup-hint").hidden = false; $("addr").value = "";
      try { history.replaceState(null, "", location.pathname); } catch (e) { /* ignore */ }
    });
    for (const id of ["kind", "s-addr", "s-rig"]) $(id).addEventListener("input", renderSetup);
    $("copy").addEventListener("click", async () => {
      try { await navigator.clipboard.writeText($("s-out").textContent); text("copied", "Copied"); }
      catch (e) { const r = document.createRange(); r.selectNodeContents($("s-out")); const s = getSelection(); s.removeAllRanges(); s.addRange(r); text("copied", "Selected: press Ctrl+C to copy"); }
    });
    document.querySelectorAll(".seg button[data-range]").forEach((b) => b.addEventListener("click", () => {
      document.querySelectorAll(".seg button[data-range]").forEach((x) => x.classList.toggle("on", x === b));
      state.range = Number(b.dataset.range); drawPoolChart();
    }));
    document.querySelectorAll("#bf button").forEach((b) => b.addEventListener("click", () => {
      document.querySelectorAll("#bf button").forEach((x) => {
        x.classList.toggle("on", x === b); x.setAttribute("aria-pressed", x === b ? "true" : "false");
      });
      state.blockFilter = b.dataset.bf; refreshLists();
    }));
    const fromHash = decodeURIComponent((location.hash.match(/^#miner=(.+)$/) || [])[1] || "");
    const start = ADDRESS.test(fromHash) ? fromHash : storeGet("smib-pool-address");
    if (start && ADDRESS.test(start)) { $("addr").value = start; lookup(start, true); }
    renderSetup();
    refreshPool(); refreshHashrate(); refreshLists();
    setInterval(refreshPool, 15000);
    setInterval(refreshHashrate, 60000);
    let rz = null;
    window.addEventListener("resize", () => { clearTimeout(rz); rz = setTimeout(drawPoolChart, 150); });
    setInterval(refreshLists, 30000);
    setInterval(() => { if (state.address) lookup(state.address, true); }, 30000);
  }
  document.readyState === "loading" ? document.addEventListener("DOMContentLoaded", init) : init();
})();
