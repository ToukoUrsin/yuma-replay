"use strict";
const $ = (s, el = document) => el.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const pct = (x, d) => { x = +x || 0; if (x <= 0) return "0%"; if (x < 0.001) return "<0.1%"; return (x * 100).toFixed(d ?? (x < 0.1 ? 1 : 0)) + "%"; };
const fw = x => { x = +x || 0; if (x <= 0) return "0"; if (x < 0.0001) return "<0.01%"; return (x * 100).toFixed(x < 0.01 ? 2 : 1) + "%"; };
const short = h => h ? h.slice(0, 6) + "…" + h.slice(-4) : "";
// UID links are real links (open in a new tab, copy); a plain click replays in place
const ulink = (d, u) => `<a class="uidlink" href="?netuid=${d.netuid}&uid=${u}&block=${d.block}" data-uid="${u}">${u}</a>`;
let NUM = null, ctrl = null, current = null, wiTimer = null, wiSeq = 0;
const ALPHA = x => { x = +x || 0; return x === 0 ? "0" : x >= 100 ? Math.round(x).toLocaleString("en") : x >= 1 ? x.toFixed(2) : x.toFixed(4); };
const lab = u => ((typeof PF !== "undefined" && PF.d && PF.d.validator_targets) || []).includes(+u) ? `UID ${u} (a validator)` : `Miner ${u}`;
const exactNote = (s) => s.uids_differ == null ? "" : s.uids_differ === 0 ? ` Replay vs chain at this epoch: all ${s.n} UIDs bit-exact.` : ` Replay vs chain at this epoch: ${s.uids_differ} of ${s.n} UIDs differ (open one to see by how much; the chain's number is shown).`;
const plural = (n, one, many) => `${n} ${n === 1 ? one : (many || one + "s")}`;
const when = iso => { if (!iso) return ""; const d = new Date(iso); return isNaN(d) ? "" : d.toLocaleString("en-GB", { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", timeZone: "UTC" }) + " UTC"; };

async function j(url, signal) {
  const r = await fetch(url, { signal });
  let body = null;
  try { body = await r.json(); } catch (_) {}
  if (!r.ok) {
    const det = body && body.detail;
    const msg = Array.isArray(det) ? det.map(x => x.msg || String(x)).join("; ") : det;
    const err = new Error(msg || `Request failed (${r.status}).`); err.status = r.status;
    throw err;
  }
  return body;
}

function readURL() {
  const p = new URLSearchParams(location.search);
  const b = p.get("block");
  return { netuid: p.get("netuid"), uid: p.get("uid"), block: b && /^\d+$/.test(b) ? b : null };
}

// both tools share one read of the subnet list and the published numbers
const BOOT = Promise.all([j("/api/subnets"), j("/api/numbers")]);

async function boot() {
  const [subs, num] = await BOOT;
  NUM = num;
  const sel = $("#netuid");
  sel.innerHTML = subs.map(s => `<option value="${s.netuid}">SN${s.netuid}${s.name ? " · " + esc(s.name) : ""}</option>`).join("");
  const n = num.network;
  const h = num.history || {}, fmt = x => Number(x).toLocaleString("en");
  const bd = num.bonds || {};
  $("#proof").innerHTML = `Checked against the chain: on <b>${n.exact} of ${n.checked}</b> Yuma subnets the replay equals, bit for bit, the incentive finney stored for every UID (${fmt(n.uids - n.uids_differ)} of ${fmt(n.uids)} UIDs)${bd.subnets ? `, and the validator dividends replayed from bonds equal it on <b>${bd.dividends_exact} of ${bd.subnets}</b>` : ""}. A plain stake-weighted average gets incentive right on ${n.exact_naive}. <a href="#checked">How we checked</a>`;
  const past = h.epochs ? ` The same check on ${fmt(h.epochs)} earlier epochs of ${plural(h.subnets, "subnet")}: ${fmt(h.exact)} bit-exact, ${fmt(h.differ)} of ${fmt(h.uids)} UID values differ.` : "";
  const notEx = (n.not_exact || []).map(r => `SN${r.netuid} (${plural(r.uids, "UID")}, at most ${r.max_units_off} of 65,535 off)`).join(", ");
  $("#checked").innerHTML = `The chain stores each UID's incentive as a 16-bit integer, a share of 65,535. We store the replay the same way (rounded down) and compare the integers: equal for every UID on ${n.exact} of ${n.checked} subnets; the others are ${notEx}.${past} ${bondsChecked(bd, fmt)} By the looser test of L1 distance ≤ ${n.threshold} between the two incentive vectors, all ${n.matched} match (largest ${n.max_l1}); a plain average passes ${n.naive_matched}. ${n.null_consensus} subnets use the Null consensus and are not replayed. Finney blocks ${n.block_min.toLocaleString("en")}–${n.block_max.toLocaleString("en")}${h.block_min ? `, past epochs from block ${fmt(h.block_min)}` : ""}. <a href="https://github.com/ToukoUrsin/yuma-replay/blob/main/data/verify.jsonl">Per-subnet results</a>`;
  const u = readURL();
  let start = u.netuid ? u : num.example, missing = null;
  if (!subs.some(s => String(s.netuid) === String(start.netuid))) { missing = start.netuid; start = num.example; }
  sel.value = String(start.netuid);
  $("#uid").value = start.uid ?? "";
  if (u.netuid && !u.uid && missing == null) await pick(); else await run(false, false, missing == null ? u.block : null);
  if (!u.netuid && location.search) history.replaceState(history.state, "", location.pathname + location.hash);   // the default example keeps a clean address
  if (u.netuid) $("#explain").scrollIntoView({ block: "start" });   // a shared explain link opens on its result, not on the pre-flight hero
  if (missing != null) {
    let why = `"${String(missing).slice(0, 12)}" is not a subnet number.`;
    if (/^\d+$/.test(String(missing))) {
      why = `Subnet ${missing} is not replayed here.`;
      try { await j(`/api/explain?netuid=${missing}&uid=0`); } catch (e) { why = e.message.split(". ")[0].replace(/\.?$/, "."); }
    }
    setErr(`${why} Showing the example instead.`);
  }
}

function bondsChecked(bd, fmt) {
  if (!bd.subnets) return "";
  const ne = (bd.dividends_not_exact || []).map(r => `SN${r.netuid} (${plural(r.uids, "UID")}, at most ${r.max_units_off} off)`).join(", ");
  const zc = bd.zero_causes || {}, lab = { no_weight: "no validator gave them weight", clipped: "scored, but clipped to zero by consensus", outdated: "registered after their validators last set weights", no_validators: "no active validator on the subnet", other_mechanism: "on a subnet with several mechanisms" };
  const zl = Object.entries(zc).map(([k, v]) => `${fmt(v)} ${lab[k] || k}`).join("; ");
  return ` Validator dividends come from bonds, a moving average of each validator's weights. We read the bonds the chain held one block before each epoch and run the bonds step (original Yuma on ${bd.original} subnets, Yuma3 on ${bd.yuma3}, ${bd.liquid_alpha} of them with liquid alpha; ${bd.multi_mechanism.length} subnets run several mechanisms, folded the way the chain folds them): dividends equal the chain's for every UID on ${bd.dividends_exact} of ${bd.subnets} subnets, stored consensus on ${bd.consensus_exact}${ne ? `; the rest: ${ne}` : ""}. Of the ${fmt(bd.zero_paid)} miner UIDs the chain paid nothing at these epochs: ${zl}; ${fmt(bd.zero_immune)} of them were still in immunity.`;
}

async function pick() {
  // a subnet with no UID yet: list who earns and who holds stake, each one click away
  const netuid = $("#netuid").value;
  clearResult(); setErr("");
  try {
    const s = await j(`/api/summary?netuid=${netuid}`);
    const btn = (u, label) => `<button type="button" class="chip" data-uid="${u}">${label}</button>`;
    const top = s.top.map(t => btn(t.uid, `UID ${t.uid} <small>${pct(t.incentive, t.incentive < 0.01 ? 2 : 1)}</small>`)).join("");
    const vals = (s.validators_top || []).map(v => btn(v.uid, `UID ${v.uid} <small>${pct(v.stake)} stake</small>`)).join("");
    const zero = (s.zero_sample || []).map(u => btn(u, `UID ${u}`)).join("");
    $("#result").innerHTML = `<div class="panel pick" style="grid-column:1/-1">
      <h2>SN${s.netuid}${s.name ? " · " + esc(s.name) : ""}: pick a UID</h2>
      <p class="sub">Epoch at block ${s.block.toLocaleString("en")}: ${s.earning} of ${s.n} UIDs earned miner incentive, ${plural(s.validators, "validator")} with active stake.${exactNote(s)} Or type a UID or hotkey above.</p>
      <h3>Top earners</h3><div class="chips">${top || "<span class='card-note'>Nobody earned this epoch.</span>"}</div>
      ${vals ? `<h3>Validators</h3><div class="chips">${vals}</div>` : ""}
      ${zero ? `<h3>Earned nothing</h3><div class="chips">${zero}</div>` : ""}</div>`;
    $("#result").querySelectorAll(".chip").forEach(b => b.addEventListener("click", () => { $("#uid").value = b.dataset.uid; run(true); }));
    const y = $("#result").getBoundingClientRect().top;
    if (y < 0 || y > innerHeight - 120) $("#q").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (e) {
    $("#result").innerHTML = `<div class="panel empty err" style="grid-column:1/-1">${esc(e.message)}</div>`;
  }
}

function setErr(msg) {
  const e = $("#qerr");
  e.hidden = !msg; e.textContent = msg || "";
  $("#uid").setAttribute("aria-invalid", msg ? "true" : "false");
}

function clearResult() {
  current = null;
  $("#result").innerHTML = "";
  $("#standings").hidden = true;
}

async function run(push = true, live = false, block = null) {
  const netuid = $("#netuid").value, uid = $("#uid").value.trim();
  const bad = !uid ? "Enter a UID (a number like 42) or a hotkey (starts with 5)."
    : !/^\d+$/.test(uid) && !/^5[1-9A-HJ-NP-Za-km-z]{40,60}$/.test(uid) ? "That is neither a UID (a whole number) nor an SS58 hotkey." : "";
  if (bad) {
    // the screen and the link must not keep showing the previous UID under an error about this input
    setErr(bad); $("#uid").focus(); clearResult(); if (ctrl) ctrl.abort();
    const url = `?netuid=${netuid}${uid ? "&uid=" + encodeURIComponent(uid) : ""}`;
    if (location.search !== url) (push ? history.pushState : history.replaceState).call(history, {}, "", url + location.hash);
    return;
  }
  setErr("");
  if (ctrl) ctrl.abort();
  ctrl = new AbortController();
  const go = $("#go"); go.disabled = true; go.textContent = live ? "Reading chain…" : "Replaying…";
  const lb = $("#live"); if (lb) { lb.disabled = true; if (live) lb.textContent = "Reading the chain…"; }
  $("#result").classList.add("busy");
  try {
    const d = await j(`/api/explain?netuid=${netuid}&uid=${encodeURIComponent(uid)}${live ? "&live=1" : block ? "&block=" + block : ""}`, ctrl.signal);
    current = d; render(d);
    // every result gets a link pinned to its epoch block, so a shared link shows the same numbers later
    const url = `?netuid=${netuid}&uid=${encodeURIComponent(uid)}&block=${d.block}`;
    if (location.search !== url) (push ? history.pushState : history.replaceState).call(history, {}, "", url + location.hash);
  } catch (e) {
    if (e.name === "AbortError") return;
    current = null;
    $("#result").innerHTML = `<div class="panel empty err" style="grid-column:1/-1">${esc(e.message)}</div>`;
    $("#standings").hidden = true;
    // the link must show what is on screen: this query and its error, not the previous result
    const url = `?netuid=${netuid}&uid=${encodeURIComponent(uid)}${block ? "&block=" + block : ""}`;
    if (location.search !== url) (push ? history.pushState : history.replaceState).call(history, {}, "", url + location.hash);
  } finally {
    go.disabled = false; go.textContent = "Explain"; $("#result").classList.remove("busy");
    const lb2 = $("#live"); if (lb2) lb2.disabled = false;
  }
}

function verdict(d) {
  const u = `<span class="you">UID ${d.uid}</span>`, inc = d.chain_incentive ?? d.incentive, e = d.earnings;
  if (d.is_validator && e) return `${u} is a validator: it earned ${pct(e.chain_dividends, e.chain_dividends < 0.01 ? 2 : 1)} of SN${d.netuid}'s dividends.`;
  if (d.is_validator) return `${u} is a validator: it earns dividends, not miner incentive.`;
  if (inc <= 0) return `${u} earned nothing this epoch.`;
  return `${u} earned ${pct(inc, inc < 0.01 ? 2 : 1)} of SN${d.netuid}'s miner incentive.`;
}

function chart(d, width) {
  // validators sorted by weight to this UID; bar width = stake share, height = weight; line = consensus
  const vs = d.validators.filter(v => v.stake_share > 0).slice().sort((a, b) => b.weight - a.weight);
  const W = Math.round(Math.min(720, Math.max(280, width || 560))), H = 226, L = 50, B = 36, T = 12, R = 18, iw = W - L - R, ih = H - T - B;
  const maxW = Math.min(1, Math.max(d.consensus, ...vs.map(v => v.weight), 1e-9) * 1.12);   // a share of a validator's weights tops out at 100%
  const y = w => T + ih - (w / maxW) * ih;
  let x = L, bars = "", kx = null, cum = 0;
  for (const v of vs) {
    const w = v.stake_share * iw;
    const yt = y(v.weight), yc = y(Math.min(v.weight, d.consensus)), gap = w > 8 ? 2.5 : 1;
    if (v.weight > 0) {
      bars += `<rect x="${x.toFixed(1)}" y="${yc.toFixed(1)}" width="${Math.max(w - gap, .6).toFixed(1)}" height="${(T + ih - yc).toFixed(1)}" fill="var(--ink)" opacity=".88"><title>Validator ${v.uid}: ${pct(v.stake_share)} of stake, gave ${fw(v.weight)} of its weights, kept ${fw(v.clipped)}</title></rect>`;
      if (v.weight > d.consensus + 1e-12) bars += `<rect x="${x.toFixed(1)}" y="${yt.toFixed(1)}" width="${Math.max(w - gap, .6).toFixed(1)}" height="${(yc - yt).toFixed(1)}" fill="var(--cut)" opacity=".75"><title>Validator ${v.uid}: ${fw(v.weight - v.clipped)} clipped</title></rect>`;
    }
    x += w;
  }
  // the x axis is cumulative stake, so the kappa line sits at kappa of the axis
  kx = L + Math.min(1, d.kappa) * iw;
  const yC = y(d.consensus);
  const ticks = [0, .25, .5, .75, 1].map(f => `<text x="${L + f * iw}" y="${T + ih + 16}" text-anchor="${f === 1 ? "end" : f === 0 ? "start" : "middle"}">${f * 100}%</text>`).join("") + `<text x="${L + iw / 2}" y="${H - 2}" text-anchor="middle">cumulative share of validator stake</text>`;
  return `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="Weight each validator gave UID ${d.uid}, width by stake, with the consensus line at ${fw(d.consensus)}">
    <g font-family="Barlow, sans-serif" font-size="12" fill="#4a4d55">${ticks}
      <text x="${L - 8}" y="${T + 8}" text-anchor="end">${maxW >= 0.01 ? Math.round(maxW * 100) + "%" : fw(maxW)}</text><text x="${L - 8}" y="${T + ih}" text-anchor="end">0</text></g>
    <line x1="${L}" x2="${L + iw}" y1="${T + ih}" y2="${T + ih}" stroke="#16181d"/>
    ${bars}
    ${kx !== null ? `<line x1="${kx}" x2="${kx}" y1="${T}" y2="${T + ih}" stroke="#6b6e76" stroke-dasharray="3 3"/><text x="${kx > L + iw - 90 ? kx - 4 : kx + 4}" text-anchor="${kx > L + iw - 90 ? "end" : "start"}" y="${T + 10}" font-family="Barlow, sans-serif" font-size="12" fill="#6b6e76">kappa ${pct(d.kappa)}</text>` : ""}
    <line x1="${L}" x2="${L + iw}" y1="${yC}" y2="${yC}" stroke="var(--you)" stroke-width="2"/>
  </svg>`;
}

function render(d) {
  const s = d.summary;
  const zone = v => v.weight <= 0 ? "z-none" : v.clipped < v.weight - 5e-4 ? "z-cut" : "z-earn";   // a clip below display precision reads as kept
  const rows = d.validators.map(v => `<tr class="${v.uid === d.uid ? "me" : ""}">
      <td class="vid"><span class="zone ${zone(v)}"></span>${v.uid}</td>
      <td class="num">${pct(v.stake_share)}</td>
      <td><div class="bar" title="${pct(v.stake_share)} of active stake"><i style="width:${(v.stake_share * 100).toFixed(1)}%"></i></div></td>
      <td class="num">${fw(v.weight)}${v.outdated ? '<span class="tag-out">outdated</span>' : ""}</td>
      <td class="num">${fw(v.clipped)}</td></tr>`).join("");
  const opts = d.validators.filter(v => v.uid !== d.uid).map(v => `<option value="${v.uid}" ${v.uid === d.lever_validator ? "selected" : ""}>Validator ${v.uid} (${pct(v.stake_share)} stake)</option>`).join("");
  const any = !d.is_validator && d.validators.some(v => v.weight > 0);
  const chainLine = d.chain_incentive == null || d.is_validator ? "" : ` The chain stored ${pct(d.chain_incentive, d.chain_incentive < 0.01 ? 2 : 1)}.`;
  const off = d.chain_u16 != null && !d.is_validator && d.chain_u16 !== d.incentive_u16;   // any difference in the stored u16, however small
  const src = d.source || {};
  const srcLine = src.kind === "live" ? `read live from the chain ${when(src.read_at)}` : src.kind === "pinned" ? `pinned by this link${src.latest_block && src.latest_block !== d.block ? ` (latest we hold: block ${src.latest_block.toLocaleString("en")})` : ""}` : `recorded ${when(src.read_at) || "from the chain"}`;
  const e = d.earnings;
  const money = e ? `<p class="money"><b>${ALPHA(e.emission_alpha)} α</b> emission at this epoch${e.emission_alpha > 0 ? `, about ${ALPHA(e.emission_alpha * e.epochs_per_day)} α a day at this rate` : ""}${d.is_validator ? ` · dividends ${e.dividends_exact ? "replayed bit-exact from bonds" : `replay ${Math.abs(Math.floor(e.dividends * 65535) - Math.round(e.chain_dividends * 65535))} of 65,535 off the chain's`}` : ""}</p>` : "";
  const warn = [src.note, off ? `For this UID the replay is not bit-exact: it gives ${d.incentive_u16.toLocaleString("en")} of 65,535 (${pct(d.incentive, 2)}), the chain stored ${d.chain_u16.toLocaleString("en")} (${pct(d.chain_incentive, 2)}), ${Math.abs(d.chain_u16 - d.incentive_u16).toLocaleString("en")} of 65,535 apart. Trust the chain's number; the reasons below describe the replay.` : ""].filter(Boolean);
  $("#result").innerHTML = `
    <article class="panel">
      <h2 class="verdict">${verdict(d)}</h2>
      <p class="sub">SN${d.netuid}${s.name ? " · " + esc(s.name) : ""} · epoch at block ${d.block.toLocaleString("en")}, ${srcLine}.${chainLine} <button type="button" id="live" class="link">Replay the latest epoch</button></p>
      ${d.hotkey ? `<p class="hkline">Hotkey <code title="Full SS58 hotkey">${esc(d.hotkey)}</code></p>` : ""}
      ${money}
      ${warn.map(w => `<p class="warn">${esc(w)}</p>`).join("")}
      <ul class="reasons">${d.reasons.map(r => `<li>${esc(r)}</li>`).join("")}</ul>
      <div class="figure"${d.is_validator ? " hidden" : ""}>
        <h3>Where consensus cut</h3>
        <p>Each bar is one validator, highest weight first: width is its share of stake, height is the share of its weights it gave UID ${d.uid}. Consensus is the bar height at the dashed kappa line, where the validators to its left hold kappa of the stake. Anything above the blue consensus line is clipped.</p>
        ${any ? '<div id="chartbox"></div>' : `<p class="empty">${d.is_validator ? "This UID is a validator; its own weights and what consensus kept of them are listed alongside." : "No validator gave this UID any weight, so there is nothing to clip."}</p>`}
        ${any ? `<div class="legend"><span><i style="background:var(--ink)"></i>kept</span><span><i style="background:var(--cut);opacity:.75"></i>clipped</span><span><i style="background:var(--you)"></i>consensus line (${fw(d.consensus)})</span></div>` : ""}
      </div>
      ${d.mechanism ? "" : histHTML(d)}
    </article>
    <aside class="panel">
      ${d.is_validator ? ownHTML(d) + srcHTML(d) : `
      <h3>Who scored UID ${d.uid}</h3>
      <p class="card-note" style="margin:0 0 10px">${plural(d.validators.length, "validator")} with active stake. <span class="key"><span class="zone z-earn"></span>kept all</span> <span class="key"><span class="zone z-cut"></span>clipped</span> <span class="key"><span class="zone z-none"></span>gave nothing</span></p>
      <table class="table"><thead><tr><th>Validator</th><th class="num">Stake</th><th class="hide-s"></th><th class="num">Gave</th><th class="num">Kept</th></tr></thead><tbody>${rows}</tbody></table>`}
      ${d.is_validator || !opts ? "" : `<div class="whatif">
        <h3>What if?</h3>
        <p class="card-note">Replay this epoch with your changes; both apply together.</p>
        <select id="wi-v" aria-label="Validator">${opts}</select>
        <div class="row"><label for="wi-w">gives it</label><input id="wi-w" type="range" min="0" max="1" step="0.01" value="0">
          <span id="wi-wv" class="wi-out"></span></div>
        <div class="row"><label for="wi-k">kappa</label><input id="wi-k" type="range" min="0.05" max="0.95" step="0.01" value="${d.kappa}">
          <span id="wi-kv" class="wi-out"></span></div>
        <p class="card-note wi-res" id="wi-res"></p>
        <button type="button" id="wi-reset" class="link">Reset to this epoch</button></div>`}
    </aside>`;
  // the hidden-on-small bar column
  document.querySelectorAll("#result table:not(.own) tbody tr").forEach(tr => tr.children[2].classList.add("hide-s"));
  const cb = $("#chartbox"); if (cb) cb.innerHTML = chart(d, cb.clientWidth);
  renderStandings(d);
  $("#live").addEventListener("click", () => run(true, true));
  const wv = $("#wi-v"), ww = $("#wi-w"), wk = $("#wi-k");
  if (wv && ww && wk) {
    const vNow = () => d.validators.find(x => x.uid === +wv.value);
    const show = () => {
      const v = vNow(), moved = Math.abs(+ww.value - (v ? v.weight : 0)) >= 0.005;
      $("#wi-wv").innerHTML = fw(moved ? +ww.value : (v ? v.weight : 0)) + "<small>of its weights</small>";
      $("#wi-kv").innerHTML = pct(+wk.value) + "<small>of stake</small>";
    };
    const reset = () => {
      const v = vNow();
      ww.value = v ? v.weight : 0; wk.value = d.kappa; show();   // the slider snaps to 1% steps; the label shows the true weight
      $("#wi-res").textContent = `Now: validator ${wv.value} gives it ${v && v.weight > 0 ? fw(v.weight) + " of its weights" : "nothing"}, kappa ${pct(d.kappa)}. Move a slider to replay.`;
    };
    const later = () => { show(); $("#wi-res").textContent = "Replaying…"; clearTimeout(wiTimer); wiTimer = setTimeout(whatIf, 120); };
    ww.addEventListener("input", later); wk.addEventListener("input", later);
    wv.addEventListener("change", reset); $("#wi-reset").addEventListener("click", reset);
    reset();
  }
}

function histHTML(d) {
  const h = d.history, eps = (h && h.epochs || []).filter(e => e.code !== "other_hotkey");
  if (eps.length < 2 || eps.every(e => e.code === "validator")) return "";
  const val = e => e.chain ?? e.incentive ?? 0;
  const mx = Math.max(...eps.map(val), 1e-9);
  const lab = { earned: "earned", clipped: "clipped", no_weight: "no weight", outdated: "outdated", validator: "validator", no_validators: "no validators" };
  const cols = eps.map((e, i) => {
    const v = val(e), last = i === eps.length - 1, gap = i > 0 && eps[i - 1].epochs_back - e.epochs_back > 1;
    return `<li class="${last ? "now" : ""}" title="Block ${e.block.toLocaleString("en")}: chain stored ${pct(e.chain ?? 0, 2)}, replay ${pct(e.incentive ?? 0, 2)}${e.exact ? " (bit-exact)" : ""}">
      <b>${v > 0 ? pct(v, v < 0.01 ? 2 : 1) : "0"}</b><span class="hb"><i style="height:${(v / mx * 100).toFixed(1)}%"></i></span>
      <small>${last ? "this epoch" : "−" + e.epochs_back}</small><em>${lab[e.code] || ""}</em></li>${""}`.replace("<li class=\"", gap ? "<li class=\"gap " : "<li class=\"");
  }).join("");
  const c = h.change, ex = eps.filter(e => e.exact).length;
  const why = c ? `<p class="hnote">${c.epochs_apart > 1 ? `Among the recorded epochs, the last one that paid noticeably differently was ${c.epochs_apart} epochs back (block ${c.from_block.toLocaleString("en")}): ${pct(c.from, 1)} then, ${pct(c.to, 1)} now.` : `It went from ${pct(c.from, 1)} at block ${c.from_block.toLocaleString("en")} to ${pct(c.to, 1)} now.`} ${c.unrecorded ? `The largest difference between those two epochs (${c.unrecorded} epoch${c.unrecorded > 1 ? "s" : ""} in between were not recorded, so when it moved is not known): validator` : "The biggest move since: validator"} ${c.validator} (${pct(c.stake_to)} of stake) ${c.weight_to > c.weight_from ? "raised" : "cut"} its weight to this UID from ${fw(c.weight_from)} to ${fw(c.weight_to)} of its weights.</p>` : "";
  return `<div class="hist"><h3>${eps.some((e, i) => i > 0 && eps[i - 1].epochs_back - e.epochs_back > 1) ? `${eps.length} recorded epochs` : `Last ${eps.length} epochs`}</h3><ol>${cols}</ol>
    <p class="hnote fine">Chain-stored incentive per epoch, oldest first, labelled by how many epochs back${eps.some((e, i) => i > 0 && eps[i - 1].epochs_back - e.epochs_back > 1) ? " (a gap mark means epochs in between were not recorded)" : ""}. The replay matches it bit for bit in ${ex} of ${eps.length}.</p>${why}</div>`;
}

function ownHTML(d) {
  if (!d.own_weights.length) return `<h3>Its weights</h3><p class="card-note">It set no weights that count this epoch.</p>`;
  const rows = d.own_weights.map(o => `<tr><td class="num">${o.uid}</td><td class="num">${fw(o.weight)}</td><td class="num">${fw(o.consensus)}</td><td class="num">${fw(o.kept)}</td></tr>`).join("");
  return `<h3>Its weights (validator trust ${d.vtrust.toFixed(3)})</h3>
    <p class="card-note" style="margin:0 0 10px">Top ${d.own_weights.length} UIDs it scored. Consensus keeps each weight only up to that UID's consensus line.</p>
    <table class="table own"><thead><tr><th class="num">UID</th><th class="num">Gave</th><th class="num">Consensus</th><th class="num">Kept</th></tr></thead><tbody>${rows}</tbody></table>`;
}

async function whatIf() {
  const d = current; if (!d) return;
  const v = $("#wi-v").value, w = +$("#wi-w").value, k = +$("#wi-k").value, seq = ++wiSeq;
  const cur = d.validators.find(x => x.uid === +v), wChanged = Math.abs(w - (cur ? cur.weight : 0)) >= 0.005, kChanged = Math.abs(k - d.kappa) >= 0.005;
  const p = x => pct(x, x < 0.01 ? 2 : 1);
  if (!wChanged && !kChanged) { $("#wi-res").textContent = "That is this epoch as it ran. Move a slider to replay."; return; }
  const q = (wChanged ? `&validator=${v}&weight=${w}` : "") + (kChanged ? `&kappa=${k}` : "") + `&dividends_of=${v}`;
  try {
    const r = await j(`/api/whatif?netuid=${d.netuid}&uid=${d.uid}&block=${d.block}${q}`);
    if (seq !== wiSeq || current !== d) return;   // a newer move or a new query already replaced this one
    const what = [wChanged ? `validator ${v} at ${fw(w)}` : "", kChanged ? `kappa ${pct(k)}` : ""].filter(Boolean).join(" and ");
    const same = Math.abs(r.after - r.before) < 1 / 65535;
    const a = r.alpha_after != null ? ` That is about <b>${ALPHA(r.alpha_after)} α</b> per epoch (${ALPHA(r.alpha_per_day_after)} α a day) instead of ${ALPHA(r.alpha_before)}.` : "";
    $("#wi-res").innerHTML = same
      ? `With ${what}, UID ${d.uid} would still get <b>${p(r.after)}</b>${r.after <= 1e-9 ? ": the stake backing it stays below kappa" : ""}.`
      : `With ${what}, UID ${d.uid} would get <b>${p(r.after)}</b> of miner incentive instead of ${p(r.before)}. The validator's other weights are scaled down to make room (the chain normalises each row to 100%); everything else in this epoch is unchanged.${a}`;
    const dv = r.dividends;
    if (dv && Math.abs(dv.after - dv.before) >= 1 / 65535)
      $("#wi-res").innerHTML += ` Validator ${dv.uid}'s dividends: <b>${p(dv.after)}</b> instead of ${p(dv.before)} (${ALPHA(dv.alpha_after)} α instead of ${ALPHA(dv.alpha_before)} this epoch; its bonds carry the change into later epochs).`;
    else if (dv) $("#wi-res").innerHTML += ` Validator ${dv.uid}'s dividends stay at ${p(dv.before)} this epoch.`;
  } catch (e) { if (seq === wiSeq) $("#wi-res").textContent = e.message; }
}

function srcHTML(d) {
  const e = d.earnings; if (!e || !e.dividend_sources.length) return "";
  const rows = e.dividend_sources.map(t => `<tr><td class="num">${ulink(d, t.uid)}</td><td class="num">${pct(t.bond_share)}</td><td class="num">${pct(t.incentive, t.incentive < 0.01 ? 2 : 1)}</td><td class="num">${pct(t.part)}</td></tr>`).join("");
  return `<div id="divsrc"><h3>Where its dividends come from</h3>
    <p class="card-note" style="margin:0 0 10px">Its share of each miner's bonds (${e.yuma3 ? "Yuma3" : "original Yuma"}, bonds move ${pct(1 - e.bonds_moving_avg)} toward the weights each epoch${e.liquid_alpha ? ", liquid alpha on" : ""}) times what that miner earned.</p>
    <table class="table own"><thead><tr><th class="num">Miner</th><th class="num">Bond share</th><th class="num">Earned</th><th class="num">Of its dividends</th></tr></thead><tbody>${rows}</tbody></table></div>`;
}

function renderStandings(d) {
  const s = d.summary, tb = $("#stand tbody"), hk = d.validators;
  const top = s.top.slice();
  const inTop = top.some(t => t.uid === d.uid);
  const mx = Math.max(...top.map(t => t.incentive), 1e-9);
  const sbar = x => `<td class="hide-s"><div class="bar"><i style="width:${(x / mx * 100).toFixed(1)}%"></i></div></td>`;
  let html = top.map((t, i) => `<tr class="${t.uid === d.uid ? "me" : ""}"><td class="pos">${i + 1}</td><td class="num">${ulink(d, t.uid)}${t.uid === s.owner_uid ? ' <span class="tag-own">owner</span>' : ""}</td><td class="hk" title="${esc(t.hotkey || "")}">${esc(short(t.hotkey || ""))}</td>${sbar(t.incentive)}<td class="num">${pct(t.incentive, t.incentive < 0.01 ? 2 : 1)}</td></tr>`).join("");
  if (!inTop) html += `<tr class="me"><td class="pos">${d.incentive > 1e-9 ? d.rank : "–"}</td><td class="num">${d.uid}</td><td class="hk" title="${esc(d.hotkey)}">${esc(short(d.hotkey))}</td>${sbar(d.incentive)}<td class="num">${pct(d.incentive, 2)}</td></tr>`;
  tb.innerHTML = html;
  $("#stand-note").textContent = `${s.earning} of ${s.n} UIDs earned incentive this epoch, from ${plural(s.validators, "validator")} with active stake.` + (s.owner_share > 0.05 ? ` The owner's UID ${s.owner_uid} took ${pct(s.owner_share)}.` : "") + exactNote(s);
  $("#standings").hidden = false;
}

$("#q").addEventListener("submit", e => { e.preventDefault(); run(true); });
document.addEventListener("click", e => {
  const a = e.target.closest && e.target.closest("a.uidlink");
  if (!a || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;   // new tab, copy link: the browser's own
  e.preventDefault();
  $("#uid").value = a.dataset.uid; run(true);
  if (a.closest("#standings")) $("#explain").scrollIntoView({ behavior: "smooth", block: "start" });
});
$("#uid").addEventListener("input", () => setErr(""));
$("#netuid").addEventListener("change", () => {
  $("#uid").value = "";
  history.pushState({}, "", `?netuid=${encodeURIComponent($("#netuid").value)}` + location.hash);
  pick();
});
window.addEventListener("popstate", () => { const u = readURL(); if (u.netuid) { $("#netuid").value = u.netuid; $("#uid").value = u.uid || ""; if (u.uid) run(false, false, u.block); else pick(); } });
boot().catch(e => { $("#result").innerHTML = `<div class="panel empty err" style="grid-column:1/-1">Could not load: ${esc(e.message)}</div>`; });

/* ---------- pre-flight: what a new row does at the next epoch ---------- */
const n4 = x => String(+(+x).toFixed(4));
const PF = { seq: 0, ctrl: null, timer: null, d: null, row: [], row0: [], all: false, deadline: null, clock: null, lastW: "current" };
const TOP_ROWS = 8, BLOCK_S = 12;
const calm = matchMedia("(prefers-reduced-motion: reduce)");
const num4 = x => String(+(+x).toFixed(6));
const isUID = s => /^\d+$/.test(s), isHK = s => /^5[1-9A-HJ-NP-Za-km-z]{40,60}$/.test(s);

function pfEdited() {
  if (PF.row.length !== PF.row0.length) return true;
  const m = new Map(PF.row0.map(r => [r.uid, r.w]));
  return PF.row.some(r => !m.has(r.uid) || Math.abs(m.get(r.uid) - r.w) > 1e-9);
}
function pfRowObj() {
  const o = {};
  for (const r of PF.row.slice().sort((a, b) => b.w - a.w)) if (r.w > 0) o[r.uid] = +(r.w / 100).toFixed(6);
  return o;
}
function pfThresholds() {
  const out = {}, bad = [];
  for (const [id, key, name] of [["#pf-drop", "max_drop", "Max trust drop"], ["#pf-min", "min_vtrust", "Min trust"]]) {
    const el = $(id), s = el.value.trim();
    if (!s) { el.removeAttribute("aria-invalid"); continue; }
    const x = +s;
    if (!isFinite(x) || x < 0 || x > 1) { bad.push(name + " must be a number from 0 to 1."); el.setAttribute("aria-invalid", "true"); }
    else { out[key] = x; el.removeAttribute("aria-invalid"); }
  }
  return { out, bad };
}

// the pre-flight on screen as a link: #pf=13:3&w=162:0.7,72:0.3&max_drop=0.05 (w only when the row was edited)
function pfHash(netuid, v, w, th) {
  const q = new URLSearchParams({ pf: netuid + ":" + v });
  if (w !== "current") q.set("w", Object.entries(JSON.parse(w)).map(([u, x]) => u + ":" + x).join(","));
  for (const [k, x] of Object.entries(th || {})) q.set(k, x);
  const h = "#" + q.toString().replace(/%3A/g, ":").replace(/%2C/g, ",");
  if (location.hash !== h) history.replaceState(history.state, "", location.pathname + location.search + h);
}
function pfFromHash() {
  const q = new URLSearchParams(location.hash.slice(1)), m = /^(\d+):(\S+)$/.exec(q.get("pf") || "");
  if (!m) return null;
  const w = {};
  for (const a of (q.get("w") || "").split(",")) { const [u, x] = a.split(":"); if (/^\d+$/.test(u) && isFinite(+x) && +x > 0) w[+u] = +x; }
  return { netuid: m[1], v: decodeURIComponent(m[2]), w, max_drop: q.get("max_drop"), min_vtrust: q.get("min_vtrust") };
}

function pfSchedule(reset = false, ms = 400) {
  clearTimeout(PF.timer);
  PF.timer = setTimeout(() => pfRun(reset), ms);
}

async function pfRun(reset = false) {
  clearTimeout(PF.timer);
  const netuid = $("#pf-netuid").value, v = $("#pf-val").value.trim();
  if (!v) return pfFail("Enter a validator UID (a number like 3) or its hotkey (starts with 5).", { clear: true, field: true });
  if (!isUID(v) && !isHK(v)) return pfFail("That is neither a UID (a whole number) nor an SS58 hotkey.", { clear: true, field: true });
  $("#pf-val").removeAttribute("aria-invalid");
  const th = pfThresholds();
  if (th.bad.length) return pfFail(th.bad.join(" "));
  let w = "current";
  if (!reset && PF.d && pfEdited()) {
    const o = pfRowObj();
    if (!Object.keys(o).length) return pfFail("Give at least one miner some weight: the chain rejects an all-zero row.");
    w = JSON.stringify(o);
  }
  const qs = new URLSearchParams({ netuid, validator: v, weights: w });
  for (const [k, x] of Object.entries(th.out)) qs.set(k, x);
  if (PF.ctrl) PF.ctrl.abort();
  const ctrl = PF.ctrl = new AbortController(), seq = ++PF.seq;
  $("#pf").classList.add("busy"); $("#pf-body").setAttribute("aria-busy", "true");
  try {
    const d = await j("/api/preflight?" + qs, ctrl.signal);
    if (seq !== PF.seq) return;
    const fresh = reset || !PF.d || PF.d.netuid !== d.netuid || PF.d.validator !== d.validator;
    if (fresh) {
      PF.row = Object.entries(d.row_now || {}).map(([u, x]) => ({ uid: +u, w: x * 100 })).sort((a, b) => b.w - a.w);
      PF.row0 = PF.row.map(r => ({ ...r }));
      PF.all = false;
    }
    PF.d = d; PF.lastW = w; PF.th = th.out;
    // on commit-reveal subnets a row sent now is first used an epoch or more after the next one
    $(".pf-label").textContent = d.commit_reveal ? "Your row against the rows revealed so far (validator trust)" : "Validator trust at the next epoch";
    if (PF.boot) PF.boot = false; else pfHash(netuid, v, w, th.out);   // the default demo keeps a clean address
    $("#pf").classList.remove("failed", "blank");
    pfRender(d, fresh);
  } catch (e) {
    if (e.name === "AbortError" || seq !== PF.seq) return;
    const msg = e.status === 429 ? "Too many chain reads right now: the server reads the chain head at most a few times a minute for all visitors. Wait a minute, then try again."
      : e.status >= 500 ? "The chain did not answer just now. " + e.message
      : e instanceof TypeError ? "Could not reach the server. Check your connection, then try again."
      : e.message;
    const retry = e.status === 429 || e.status >= 500 || e instanceof TypeError;
    pfFail(msg + (e.status === 400 && /validator stake/.test(msg) ? " Pick one of the validators listed above." : ""), { retry, clear: reset || !PF.d || (e.status >= 400 && e.status < 500 && e.status !== 429) });
  } finally {
    if (seq === PF.seq) { $("#pf").classList.remove("busy"); $("#pf-body").setAttribute("aria-busy", "false"); }
  }
}

function pfFail(msg, { retry = false, clear = false, field = false } = {}) {
  if (PF.ctrl) PF.ctrl.abort();
  PF.seq++;
  $("#pf").classList.remove("busy"); $("#pf-body").setAttribute("aria-busy", "false");
  $("#pf").classList.add("failed");
  if (field) $("#pf-val").setAttribute("aria-invalid", "true");
  if (clear) {
    $("#pf").classList.add("blank");   // no result to show: hide the empty gauge rather than leave placeholder dashes
    if (/^#pf=/.test(location.hash)) history.replaceState(history.state, "", location.pathname + location.search);   // the link must not bring back the previous check
    PF.d = null; PF.row = []; PF.row0 = [];
    for (const id of ["#vt-before", "#vt-after"]) { $(id).textContent = "–.–––"; delete $(id).dataset.v; }
    $("#vt-limit-l").textContent = ""; $("#pf").classList.remove("verdict-fail"); $("#vt-fill").classList.remove("fail");
    $("#vt-delta").textContent = ""; $("#vt-fill").style.width = "0"; $("#vt-mark").style.left = "0"; $("#vt-limit").hidden = true;
    $("#pf-verdict").innerHTML = ""; $("#pf-clipbox").innerHTML = ""; $("#pf-out").innerHTML = "";
    $("#pf-rows").innerHTML = ""; $("#pf-more").innerHTML = ""; $("#pf-edit-note").textContent = "The validator's current weights appear here once it is found.";
    $("#pf-reset").disabled = true; clearInterval(PF.clock); $("#pf-clock").textContent = ""; $("#pf-caveat").textContent = "";
    for (const id of ["#pf-cli", "#pf-py"]) { const el = $(id); if (el) el.textContent = "Run a pre-flight first: the commands for it appear here."; }
  }
  $("#pf-say").innerHTML = '<span class="err">' + esc(msg) + '</span>' + (retry ? ' <button type="button" class="link" id="pf-retry">Try again</button>' : "");
  const rb = $("#pf-retry"); if (rb) rb.addEventListener("click", () => pfRun(!PF.d));
}

function countTo(el, to) {
  const from = el.dataset.v != null ? +el.dataset.v : null;
  el.dataset.v = to;
  if (from == null || calm.matches || Math.abs(from - to) < 5e-4) { el.textContent = (+to).toFixed(3); return; }
  const t0 = performance.now(), T = 700;
  const step = now => {
    if (el.dataset.v != String(to)) return;   // a newer value took over
    const k = Math.min(1, (now - t0) / T), e = k === 1 ? 1 : 1 - Math.pow(2, -10 * k);
    el.textContent = (from + (to - from) * e).toFixed(3);
    if (k < 1) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}

function pfRender(d, fresh) {
  const b = d.vtrust_before, a = d.vtrust_after, diff = a - b, edited = PF.lastW !== "current";
  countTo($("#vt-before"), b); countTo($("#vt-after"), a);
  const dl = $("#vt-delta");
  dl.className = "vt-delta " + (Math.abs(diff) < 5e-4 ? "same" : diff > 0 ? "up" : "down");
  dl.textContent = Math.abs(diff) < 5e-4 ? (edited ? "no change" : "edit to compare") : (diff > 0 ? "+" : "−") + Math.abs(diff).toFixed(3);
  $("#vt-fill").style.width = (a * 100).toFixed(2) + "%";
  $("#vt-fill").classList.toggle("fail", !d.pass);
  $("#pf").classList.toggle("verdict-fail", !d.pass);
  $("#vt-mark").style.left = (b * 100).toFixed(2) + "%";
  const th = PF.th || {}, lim = Math.max(th.max_drop != null ? b - th.max_drop : -1, th.min_vtrust != null ? th.min_vtrust : -1);
  const lm = $("#vt-limit"); lm.hidden = !(lim > 0); if (lim > 0) lm.style.left = (lim * 100).toFixed(2) + "%";
  $("#vt-limit-l").textContent = lim > 0 ? "fails below " + lim.toFixed(3) : "";

  // one plain sentence on what consensus does to this row
  const top = d.clipped[0], cs = d.clipped_share, lead = edited ? "With the row below, consensus" : "As this validator's row stands, consensus";
  let say;
  if (cs < 5e-4) say = `${lead} keeps all of it: no weight is above its miner's consensus.`;
  else {
    say = `${lead} will clip away <b>${pct(cs, 1)}</b> of it. `;
    say += top.consensus < 1e-6
      ? `${lab(top.uid)} gets ${fw(top.weight)} of the row, but the validators holding most of the stake give it nothing, so all of that is lost.`
      : `${lab(top.uid)} gets ${fw(top.weight)} of the row, more than its consensus of ${fw(top.consensus)}; the ${fw(top.lost)} above that is lost.`;
  }
  $("#pf-say").innerHTML = say;

  const fails = d.fails || [], set = Object.keys(th).length;
  const thText = [th.max_drop != null ? `max drop ${th.max_drop}` : "", th.min_vtrust != null ? `min trust ${th.min_vtrust}` : ""].filter(Boolean).join(", ");
  $("#pf-verdict").innerHTML = !set ? `<span class="badge none">No limits</span><span>Set a max drop or a min trust to get a pass or fail.</span>`
    : d.pass && (a < 0.9 || cs > 0.1) ? `<span class="badge warn">Pass, with a warning</span><span>Within your limits (${esc(thText)}), but consensus clips ${pct(cs, 1)} of this row, so its validator trust is ${a.toFixed(3)} and it already loses dividends. Set a min trust to fail on that.</span>`
    : d.pass ? `<span class="badge pass">Pass</span><span>Safe to send under your limits (${esc(thText)}).</span>`
    : `<span class="badge fail">Fail</span><span>${fails.map(f => esc(f[0].toUpperCase() + f.slice(1))).join("; ")}. <code>set_weights_checked</code> would refuse to send it.</span>`;

  pfClip(d);
  pfOut(d);
  if (fresh) pfRows(); else { pfFlags(); pfTotal(); }
  pfCode(d);
  pfClock(d);
  let guide = "";
  const bt = PF.bt;
  if (bt && d.forecast_basis === "last_stored") {
    guide = ` On this commit-reveal subnet the numbers above are your row against the rows revealed so far, not a forecast: the other validators' new rows stay encrypted until revealed. As a guess of the trust the chain will store, last epoch's value (${n4(d.forecast)}) was closer in the backtest.`;
  } else if (bt && bt.over_60_blocks && bt.within_60_blocks) {
    guide = d.blocks_left > 60
      ? ` The epoch is ${d.blocks_left} blocks away: at that distance the backtest error was ${n4(bt.over_60_blocks.mae_pred)}; check again within 60 blocks of it (error ${n4(bt.within_60_blocks.mae_pred)}).`
      : ` Within 60 blocks of the epoch: the backtest error here was ${n4(bt.within_60_blocks.mae_pred)}.`;
  }
  if (bt && bt.all && bt.all.in_range != null && d.range) guide += ` The trust the chain stores usually lands between ${d.range[0].toFixed(3)} and ${d.range[1].toFixed(3)}: the replay and the last stored value, ±0.01 (that range held ${bt.all.in_range} of ${bt.all.n} real changes in the backtest).`;
  const stale = d.stale ? `Chain reads are busy, so this uses the head read from ${Math.round(d.read_age_s / 60)} min ago. ` : "";
  $("#pf-caveat").textContent = `${d.before_note ? d.before_note + " " : ""}${stale}${d.caveat}${guide} Stake, permits and bonds read at block ${d.read_at_block.toLocaleString("en")}; one read serves everyone for up to a minute.`;
  document.querySelectorAll("#pf-picks .chip").forEach(c => c.setAttribute("aria-pressed", String(+c.dataset.uid === d.validator)));
}

function pfClip(d) {
  const box = $("#pf-clipbox");
  if (!d.clipped.length) { box.innerHTML = `<p class="card-note">Nothing is clipped: every weight in the row is at or below its miner's consensus.</p>`; return; }
  const mx = Math.max(...d.clipped.map(c => c.weight), 1e-9), P = x => (Math.min(x, mx) / mx * 100).toFixed(2) + "%";
  const shown = d.clipped.reduce((s, c) => s + c.lost, 0);
  box.innerHTML = `<ul class="clips">${d.clipped.map(c => `<li>
      <span class="c-uid">${lab(c.uid)}</span>
      <span class="c-bar" role="img" aria-label="${lab(c.uid)}: weight ${fw(c.weight)}, consensus ${fw(c.consensus)}, ${fw(c.lost)} clipped">
        <i class="c-kept" style="width:${P(c.kept)}"></i><i class="c-lost" style="left:${P(c.kept)};width:${P(c.lost)}"></i><i class="c-cons" style="left:${P(c.consensus)}"></i>
      </span>
      <span class="c-val"><b>−${fw(c.lost)}</b><small>gave ${fw(c.weight)} · consensus ${fw(c.consensus)}</small></span></li>`).join("")}</ul>
    <div class="legend"><span><i style="background:var(--ink)"></i>kept</span><span><i style="background:var(--cut)"></i>clipped away</span><span><i class="lg-line"></i>miner's consensus</span></div>
    ${d.clipped_share - shown > 5e-4 ? `<p class="card-note">The ${d.clipped.length} largest cuts; the rest of the row loses ${fw(d.clipped_share - shown)} more.</p>` : ""}`;
}

function pfOut(d) {
  const dv = d.dividends_before != null && d.dividends_after != null;
  const p2 = x => pct(x, 2), same = (x, y, eps) => Math.abs(x - y) < eps;
  const div = !dv ? `<dd>Not computed for this subnet: its bonds were not read or it runs several mechanisms.</dd>`
    : `<dd><b>${p2(d.dividends_before)}</b>${same(d.dividends_before, d.dividends_after, 5e-6) ? " of the validator pool, unchanged" : ` → <b>${p2(d.dividends_after)}</b> of the validator pool`}${d.alpha_after != null ? `<small>${ALPHA(d.alpha_before)} α${same(d.alpha_before, d.alpha_after, 5e-5) ? "" : ` → ${ALPHA(d.alpha_after)} α`} per epoch, of a ${ALPHA(d.pool_alpha)} α pool</small>` : ""}</dd>`;
  const dp = m => { for (let k = 1; k < 5; k++) if (pct(m.before, k) !== pct(m.after, k)) return k; return 4; };
  const mv = d.movers.slice(0, 3).map(m => `<span class="mv">${lab(m.uid)}: ${pct(m.before, dp(m))} → ${pct(m.after, dp(m))}</span>`).join("");
  const moved = !d.miners_moved ? `<dd>No miner's incentive moves.</dd>`
    : `<dd><b>${plural(d.miners_moved, "miner")}</b> ${d.miners_moved === 1 ? "sees its" : "see their"} incentive move${d.earning_after !== d.earning_before ? `; ${d.earning_after} earn instead of ${d.earning_before}` : ""}.<small class="mvs">${d.miners_moved > 3 ? "Largest: " : ""}${mv}</small></dd>`;
  $("#pf-out").innerHTML = `<dl class="facts">
    <div><dt>Dividends</dt>${div}</div>
    <div><dt>Miners</dt>${moved}</div>
    <div><dt>Validator</dt><dd>UID ${d.validator} · ${pct(d.stake_share, 1)} of active stake${d.hotkey ? `<small><code title="${esc(d.hotkey)}">${esc(short(d.hotkey))}</code></small>` : ""}</dd></div>
  </dl>`;
}

function pfRows() {
  const ol = $("#pf-rows"), n = PF.row.length, list = PF.all ? PF.row : PF.row.slice(0, TOP_ROWS);
  ol.innerHTML = list.map(r => `<li data-uid="${r.uid}">
      <label class="r-uid" for="pfw-${r.uid}">${lab(r.uid)}<span class="r-flag"></span></label>
      <input type="range" id="pfw-${r.uid}" name="r-${r.uid}" min="0" max="100" step="0.1" value="${r.w}">
      <span class="r-num"><input type="number" name="w-${r.uid}" min="0" max="100" step="0.1" value="${num4(r.w.toFixed(2))}" aria-label="${lab(r.uid)} weight, percent"><span aria-hidden="true">%</span></span>
      <button type="button" class="r-x" aria-label="Remove miner ${r.uid}" title="Remove miner ${r.uid}"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4 4l8 8M12 4l-8 8" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg></button></li>`).join("");
  $("#pf-more").innerHTML = n > TOP_ROWS ? `<button type="button" class="link" id="pf-all">${PF.all ? `Show the top ${TOP_ROWS}` : `Show all ${n} miners`}</button>` : "";
  const ab = $("#pf-all"); if (ab) ab.addEventListener("click", () => { PF.all = !PF.all; pfRows(); });
  pfTotal();
  pfFlags();
}

function pfTotal() {
  const total = PF.row.reduce((s, r) => s + r.w, 0), n = PF.row.length, edited = PF.d && pfEdited();
  $("#pf-reset").disabled = !edited;
  const capped = PF.row0.length >= 256 ? " Shows its 256 largest weights; an edited row sends only these." : "";
  $("#pf-edit-note").innerHTML = !n ? "No weights in the row. Add a miner below."
    : `${plural(n, "miner")} · row total <b>${num4(total.toFixed(1))}%</b>${total > 105 ? `; <span class="err">check for a typo: the chain scales any total to 100%, so every weight below counts as ${num4((100 / total).toFixed(2))}× what it shows</span>` : Math.abs(total - 100) > 0.05 ? "; the chain scales it to 100%" : ""}.${capped}`;
}

function pfFlags() {
  const d = PF.d; if (!d) return;
  const m = new Map(d.clipped.map(c => [c.uid, c]));
  document.querySelectorAll("#pf-rows li").forEach(li => {
    const c = m.get(+li.dataset.uid), f = li.querySelector(".r-flag");
    const on = c && c.lost >= 5e-4;
    li.classList.toggle("clipped", !!on);
    f.textContent = on ? `−${fw(c.lost)} clipped` : "";
  });
}

function pfCode(d) {
  const th = PF.th || {};
  const o = PF.lastW === "current" ? null : pfRowObj();
  const js = o && "{" + Object.entries(o).sort((a, b) => b[1] - a[1]).map(([u, w]) => `"${u}": ${w}`).join(", ") + "}";
  const flags = (th.max_drop != null ? ` --max-drop ${th.max_drop}` : "") + (th.min_vtrust != null ? ` --min-vtrust ${th.min_vtrust}` : "");
  $("#pf-cli").textContent = `yuma replay preflight ${d.netuid} ${d.validator} --weights ${o ? `'${js}'` : "current"}${flags}`;
  const row = o || Object.fromEntries(Object.entries(d.row_now || {}).map(([u, w]) => [u, +(+w).toFixed(6)]));
  const py = "{" + Object.entries(row).sort((a, b) => b[1] - a[1]).map(([u, w]) => `${u}: ${w}`).join(", ") + "}";
  const kw = (th.max_drop != null ? `, max_drop=${th.max_drop}` : "") + (th.min_vtrust != null ? `, min_vtrust=${th.min_vtrust}` : "");
  $("#pf-py").textContent = `from yumareplay.preflight import set_weights_checked\nset_weights_checked(${d.netuid}, ${py}, wallet="my_coldkey", hotkey="my_hotkey"${kw})`;
}

function pfClock(d) {
  PF.deadline = Date.now() + Math.max(0, d.blocks_left) * BLOCK_S * 1000;
  PF.epoch = d.epoch_block;
  const tick = () => {
    const ms = PF.deadline - Date.now(), blk = `<small>block ${PF.epoch.toLocaleString("en")}</small>`;
    $("#pf-clock").innerHTML = ms <= 0 ? `Next epoch due now ${blk}` : ms < 60000 ? `Next epoch in under a minute ${blk}`
      : `Next epoch in ~${ms < 5400000 ? Math.round(ms / 60000) + " min" : Math.floor(ms / 3600000) + " h " + Math.round(ms % 3600000 / 60000) + " min"} ${blk}`;
  };
  tick(); clearInterval(PF.clock); PF.clock = setInterval(tick, 15000);
}

async function pfPicks(netuid, choose) {
  const box = $("#pf-picks");
  try {
    const s = await j(`/api/summary?netuid=${netuid}`);
    if ($("#pf-netuid").value !== String(netuid)) return;
    const vs = (s.validators_top || []).slice(0, 6);
    box.innerHTML = vs.length ? `<span class="picks-l">Validators by stake</span>` + vs.map(v => `<button type="button" class="chip sm" data-uid="${v.uid}" aria-pressed="false">UID ${v.uid}<small>${pct(v.stake)}</small></button>`).join("") : "";
    box.querySelectorAll(".chip").forEach(c => c.addEventListener("click", () => { $("#pf-val").value = c.dataset.uid; pfRun(true); }));
    if (choose) {
      if (!vs.length) return pfFail(`SN${s.netuid} has no validator with active stake to check.`, { clear: true });
      $("#pf-val").value = vs[0].uid; pfRun(true);
    } else if (PF.d) document.querySelectorAll("#pf-picks .chip").forEach(c => c.setAttribute("aria-pressed", String(+c.dataset.uid === PF.d.validator)));
  } catch (e) {
    box.innerHTML = "";
    if (choose) pfFail(e.message, { clear: true });
  }
}

async function clipWall(k) {
  // one square per active validator at the recorded epoch, subnet by subnet; red: more than half of its row clipped
  let rows;
  try { rows = await j("/api/clipping"); } catch (e) { return; }
  if (!rows || !rows.length) return;
  const cls = c => c > 0.5 ? "c3" : c > 0.25 ? "c2" : c > 0.1 ? "c1" : "c0";
  const box = $("#clip-wall");
  box.innerHTML = rows.map(r => `<button type="button" class="cw ${cls(r.clipped)}" data-n="${r.netuid}" data-u="${r.uid}" title="SN${r.netuid} validator UID ${r.uid}: ${pct(r.clipped)} of its row clipped at the recorded epoch. Pre-flight it now."></button>`).join("") +
    `<p class="cw-key"><span class="cw c3"></span> more than half clipped (${k.clipped_over_50pct}) <span class="cw c2"></span> 25-50% <span class="cw c1"></span> 10-25% <span class="cw c0"></span> under 10% · each square is one of ${k.validators} validators; pick one to pre-flight it</p>`;
  box.hidden = false;
  box.addEventListener("click", ev => {
    const b = ev.target.closest("button.cw");
    if (!b) return;
    const sel = $("#pf-netuid");
    if (![...sel.options].some(o => o.value === b.dataset.n)) sel.insertAdjacentHTML("beforeend", `<option value="${b.dataset.n}">SN${b.dataset.n}</option>`);
    sel.value = b.dataset.n; $("#pf-val").value = b.dataset.u;
    PF.boot = false;
    pfPicks(+b.dataset.n, false);
    pfRun(true);
    $("#pf").scrollIntoView({ behavior: "smooth", block: "start" });
  });
}

async function pfBoot() {
  // the default demo: SN13 validator 3, whose row gives 30% to a miner consensus ignores
  $("#pf-rows").innerHTML = '<li class="sk"></li><li class="sk"></li><li class="sk"></li>';
  const H = pfFromHash();
  PF.boot = !H;
  // an explain link (?netuid=N) without a #pf check opens pre-flight on that subnet's top validator, not on the SN13 demo
  let Q = null;
  if (!H) {
    const n = readURL().netuid;
    const qu = readURL().uid;
    if (n && /^\d+$/.test(n) && (n !== "13" || qu)) { const [subs] = await BOOT; if (subs.some(s => String(s.netuid) === n)) Q = n; }
  }
  const QU = Q && /^\d+$/.test(readURL().uid || "") ? readURL().uid : null;
  if (Q) { $("#pf-netuid").innerHTML = `<option value="${Q}">SN${Q}</option>`; $("#pf-netuid").value = Q; if (QU) $("#pf-val").value = QU; }
  if (H) {
    $("#pf-netuid").innerHTML = `<option value="${H.netuid}">SN${H.netuid}</option>`; $("#pf-netuid").value = H.netuid;
    $("#pf-val").value = H.v;
    if (H.max_drop != null) $("#pf-drop").value = H.max_drop;
    if (H.min_vtrust != null) $("#pf-min").value = H.min_vtrust;
  }
  // the link's UID when it is a validator, else the subnet's top validator by stake
  const first = Q ? (QU ? pfRun(true).then(() => { if (!PF.d || String(PF.d.validator) !== QU) return pfPicks(+Q, true); return pfPicks(+Q, false); }) : pfPicks(+Q, true)) : pfRun(true).then(() => {
    if (!H || !Object.keys(H.w).length || !PF.d) return;
    const tot = Object.values(H.w).reduce((s, x) => s + x, 0) || 1;
    PF.row = Object.entries(H.w).map(([u, x]) => ({ uid: +u, w: x / tot * 100 })).sort((a, b) => b.w - a.w);
    pfRows(); return pfRun(false);
  });
  if (!Q) pfPicks(H ? +H.netuid : 13, false);
  const [subs, num] = await BOOT;
  const sel = $("#pf-netuid");
  sel.innerHTML = subs.map(s => `<option value="${s.netuid}">SN${s.netuid}${s.name ? " · " + esc(s.name) : ""}</option>`).join("");
  sel.value = H ? H.netuid : Q || "13";
  const k = num.clipping;
  if (k && k.validators) {
    $("#clip-stat").innerHTML = `At the last recorded epoch of ${k.subnets} subnets, <b>${k.clipped_over_10pct} of ${k.validators} active validators</b> had more than 10% of their weights clipped away by consensus; ${k.clipped_over_50pct} lost more than half${k.clipped_over_50pct_with_1pct_stake != null ? ` (${k.clipped_over_50pct_with_1pct_stake} of them hold 1% or more of their subnet's stake)` : ""}.`;
    $("#clip-stat").hidden = false;
    clipWall(k);
  }
  const p = num.preflight;
  const w60 = p && p.within_60_blocks, far = p && p.over_60_blocks;
  if (p && p.cases && w60 && w60.n && far && far.n) {
    PF.bt = p;
    const crf = p.over_60_blocks_commit_reveal;
    const al = p.all || {};
    // the backtest says it plainly: as a forecast of the trust the chain stores, "nothing changes" (last epoch's value) wins
    $("#pf-proof").textContent = `Not a forecast. Backtest on ${Number(p.cases).toLocaleString("en")} real weight changes on ${p.subnets} subnets, scored against the validator trust the chain then stored: pre-flight was off by ${n4(al.mae_pred)} on average, "nothing changes" (last epoch's value) by ${n4(al.mae_persist)}, and "nothing changes" was closer in ${al.persist_closer} of ${al.n}. Even sent within 60 blocks of the epoch, "nothing changes" was closer in ${w60.persist_closer} of ${w60.n}. So pre-flight does not predict trust better than assuming it stays put: use it to see what consensus clips from the row you are about to send, and why.`;
    $("#pf-proof").hidden = false;
  }
  await first;
}

$("#pf-q").addEventListener("submit", e => { e.preventDefault(); pfRun(true); });
// Enter is handled by the form; leaving the field with a new value (Tab, click away) runs it too, so an edit never leaves an old result
$("#pf-val").addEventListener("change", () => { const v = $("#pf-val").value.trim(); if (!PF.d || v !== String(PF.d.validator) && v !== PF.d.hotkey) pfRun(true); });
$("#pf-netuid").addEventListener("change", e => { $("#pf-picks").innerHTML = ""; pfPicks(e.target.value, true); });
$("#pf-val").addEventListener("input", () => { $("#pf-val").removeAttribute("aria-invalid"); const v = $("#pf-val").value.trim(); if (isUID(v) || isHK(v)) pfSchedule(true, 600); });
for (const id of ["#pf-drop", "#pf-min"]) $(id).addEventListener("input", () => pfSchedule(false));
$("#pf-reset").addEventListener("click", () => { PF.row = PF.row0.map(r => ({ ...r })); pfRows(); pfSchedule(false, 0); });
$("#pf-rows").addEventListener("input", e => {
  const li = e.target.closest("li"); if (!li) return;
  const r = PF.row.find(x => x.uid === +li.dataset.uid); if (!r) return;
  let v = +e.target.value; if (e.target.value === "" || !isFinite(v)) return;
  v = Math.max(0, Math.min(100, v)); r.w = v;
  if (e.target.type === "range") li.querySelector("input[type=number]").value = num4(v.toFixed(2));
  else li.querySelector("input[type=range]").value = v;
  pfTotal(); pfSchedule(false);
});
$("#pf-rows").addEventListener("click", e => {
  const x = e.target.closest(".r-x"); if (!x) return;
  const li = x.closest("li"), uid = +li.dataset.uid, next = li.nextElementSibling || li.previousElementSibling;
  PF.row = PF.row.filter(r => r.uid !== uid); pfRows();
  const t = next && $(`#pf-rows li[data-uid="${next.dataset.uid}"] .r-x`); (t || $("#pf-add-uid")).focus();
  pfSchedule(false);
});
$("#pf-add").addEventListener("submit", e => {
  e.preventDefault();
  const el = $("#pf-add-uid"), s = el.value.trim(), err = $("#pf-add-err");
  if (!/^\d+$/.test(s)) { err.textContent = "Enter a miner UID, a whole number."; err.hidden = false; return; }
  err.hidden = true;
  const uid = +s, have = PF.row.find(r => r.uid === uid);
  if (!have) PF.row.unshift({ uid, w: 10 });
  else if (!PF.all && PF.row.indexOf(have) >= TOP_ROWS) PF.all = true;
  pfRows(); el.value = "";
  const inp = $(`#pfw-${uid}`); if (inp) inp.closest("li").querySelector("input[type=number]").focus();
  if (!have) pfSchedule(false);
});
document.addEventListener("click", async e => {
  const b = e.target.closest && e.target.closest("button.copy"); if (!b) return;
  const el = $("#" + b.dataset.copy);
  try { await navigator.clipboard.writeText(el.textContent); b.textContent = "Copied"; }
  catch (_) { const r = document.createRange(); r.selectNodeContents(el); const s = getSelection(); s.removeAllRanges(); s.addRange(r); b.textContent = "Selected"; }
  setTimeout(() => { b.textContent = "Copy"; }, 1600);
});
pfBoot().catch(() => {});
// a #pf= link pasted into this tab, or reached with Back/Forward, runs that check (the page's own writes use replaceState
// and fire no hashchange)
window.addEventListener("hashchange", () => { if (/^#pf=/.test(location.hash)) location.reload(); });
