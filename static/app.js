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
const plural = (n, one, many) => `${n} ${n === 1 ? one : (many || one + "s")}`;
const when = iso => { if (!iso) return ""; const d = new Date(iso); return isNaN(d) ? "" : d.toLocaleString("en-GB", { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", timeZone: "UTC" }) + " UTC"; };

async function j(url, signal) {
  const r = await fetch(url, { signal });
  let body = null;
  try { body = await r.json(); } catch (_) {}
  if (!r.ok) {
    const det = body && body.detail;
    const msg = Array.isArray(det) ? det.map(x => x.msg || String(x)).join("; ") : det;
    throw new Error(msg || `Request failed (${r.status}).`);
  }
  return body;
}

function readURL() {
  const p = new URLSearchParams(location.search);
  const b = p.get("block");
  return { netuid: p.get("netuid"), uid: p.get("uid"), block: b && /^\d+$/.test(b) ? b : null };
}

async function boot() {
  const [subs, num] = await Promise.all([j("/api/subnets"), j("/api/numbers")]);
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
      <p class="sub">Epoch at block ${s.block.toLocaleString("en")}: ${s.earning} of ${s.n} UIDs earned miner incentive, ${plural(s.validators, "validator")} with active stake. Or type a UID or hotkey above.</p>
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
    if (location.search !== url) (push ? history.pushState : history.replaceState).call(history, {}, "", url);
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
    if (location.search !== url) (push ? history.pushState : history.replaceState).call(history, {}, "", url);
  } catch (e) {
    if (e.name === "AbortError") return;
    current = null;
    $("#result").innerHTML = `<div class="panel empty err" style="grid-column:1/-1">${esc(e.message)}</div>`;
    $("#standings").hidden = true;
    // the link must show what is on screen: this query and its error, not the previous result
    const url = `?netuid=${netuid}&uid=${encodeURIComponent(uid)}${block ? "&block=" + block : ""}`;
    if (location.search !== url) (push ? history.pushState : history.replaceState).call(history, {}, "", url);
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
      <h1 class="verdict">${verdict(d)}</h1>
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
  const why = c ? `<p class="hnote">${c.epochs_apart > 1 ? `The epochs in between paid within 5% of this one. The last that paid noticeably differently was ${c.epochs_apart} epochs back (block ${c.from_block.toLocaleString("en")}): ${pct(c.from, 1)} then, ${pct(c.to, 1)} now.` : `It went from ${pct(c.from, 1)} at block ${c.from_block.toLocaleString("en")} to ${pct(c.to, 1)} now.`} The biggest move since: validator ${c.validator} (${pct(c.stake_to)} of stake) ${c.weight_to > c.weight_from ? "raised" : "cut"} its weight to this UID from ${fw(c.weight_from)} to ${fw(c.weight_to)} of its weights.</p>` : "";
  return `<div class="hist"><h3>Last ${eps.length} epochs</h3><ol>${cols}</ol>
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
  $("#stand-note").textContent = `${s.earning} of ${s.n} UIDs earned incentive this epoch, from ${plural(s.validators, "validator")} with active stake.` + (s.owner_share > 0.05 ? ` The owner's UID ${s.owner_uid} took ${pct(s.owner_share)}.` : "");
  $("#standings").hidden = false;
}

$("#q").addEventListener("submit", e => { e.preventDefault(); run(true); });
document.addEventListener("click", e => {
  const a = e.target.closest && e.target.closest("a.uidlink");
  if (!a || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;   // new tab, copy link: the browser's own
  e.preventDefault();
  $("#uid").value = a.dataset.uid; run(true);
  if (a.closest("#standings")) window.scrollTo({ top: 0, behavior: "smooth" });
});
$("#uid").addEventListener("input", () => setErr(""));
$("#netuid").addEventListener("change", () => {
  $("#uid").value = "";
  history.pushState({}, "", `?netuid=${encodeURIComponent($("#netuid").value)}`);
  pick();
});
window.addEventListener("popstate", () => { const u = readURL(); if (u.netuid) { $("#netuid").value = u.netuid; $("#uid").value = u.uid || ""; if (u.uid) run(false, false, u.block); else pick(); } });
boot().catch(e => { $("#result").innerHTML = `<div class="panel empty err" style="grid-column:1/-1">Could not load: ${esc(e.message)}</div>`; });
