"use strict";
const $ = (s, el = document) => el.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const pct = (x, d) => { x = +x || 0; if (x <= 0) return "0%"; if (x < 0.001) return "<0.1%"; return (x * 100).toFixed(d ?? (x < 0.1 ? 1 : 0)) + "%"; };
const fw = x => { x = +x || 0; if (x <= 0) return "0"; if (x < 0.0001) return "<0.01%"; return (x * 100).toFixed(x < 0.01 ? 2 : 1) + "%"; };
const short = h => h ? h.slice(0, 6) + "…" + h.slice(-4) : "";
let NUM = null, ctrl = null, current = null, wiTimer = null, wiSeq = 0;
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
  return { netuid: p.get("netuid"), uid: p.get("uid") };
}

async function boot() {
  const [subs, num] = await Promise.all([j("/api/subnets"), j("/api/numbers")]);
  NUM = num;
  const sel = $("#netuid");
  sel.innerHTML = subs.map(s => `<option value="${s.netuid}">SN${s.netuid}${s.name ? " · " + esc(s.name) : ""}</option>`).join("");
  const n = num.network;
  $("#proof").innerHTML = `Checked against the chain: the replay matches the incentive finney stored on <b>${n.matched} of ${n.checked}</b> Yuma subnets; a plain stake-weighted average matches ${n.naive_matched}. <a href="#checked">How we checked</a>`;
  $("#checked").innerHTML = `Match means L1 distance ≤ ${n.threshold} between our incentive vector and the one the chain stored at the same epoch (median ${n.median_l1}, largest ${n.max_l1}). At a stricter ≤ ${n.strict_threshold}, the replay matches ${n.strict_matched} and a plain stake-weighted average of weights ${n.strict_naive_matched} of ${n.checked}. ${n.null_consensus} subnets use the Null consensus and are not replayed. Finney blocks ${n.block_min.toLocaleString("en")}–${n.block_max.toLocaleString("en")}. <a href="https://github.com/ToukoUrsin/yuma-replay/blob/main/data/verify.jsonl">Per-subnet results</a>`;
  const u = readURL();
  let start = u.netuid ? u : num.example, missing = null;
  if (!subs.some(s => String(s.netuid) === String(start.netuid))) { missing = start.netuid; start = num.example; }
  sel.value = String(start.netuid);
  $("#uid").value = start.uid ?? "";
  await run(false);
  if (missing != null) setErr(`Subnet ${String(missing).slice(0, 8)} is not replayed here (not in the snapshot, or it runs the Null consensus). Showing the example instead.`);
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

async function run(push = true, live = false) {
  const netuid = $("#netuid").value, uid = $("#uid").value.trim();
  if (!uid) { setErr("Enter a UID (a number like 42) or a hotkey (starts with 5)."); clearResult(); $("#uid").focus(); return; }
  if (!/^\d+$/.test(uid) && !/^5[1-9A-HJ-NP-Za-km-z]{40,60}$/.test(uid)) { setErr("That is neither a UID (a whole number) nor an SS58 hotkey."); clearResult(); return; }
  setErr("");
  if (ctrl) ctrl.abort();
  ctrl = new AbortController();
  const go = $("#go"); go.disabled = true; go.textContent = live ? "Reading chain…" : "Replaying…";
  const lb = $("#live"); if (lb) { lb.disabled = true; if (live) lb.textContent = "Reading the chain…"; }
  $("#result").classList.add("busy");
  if (push) history.pushState({}, "", `?netuid=${netuid}&uid=${encodeURIComponent(uid)}`);
  try {
    const d = await j(`/api/explain?netuid=${netuid}&uid=${encodeURIComponent(uid)}${live ? "&live=1" : ""}`, ctrl.signal);
    current = d; render(d);
  } catch (e) {
    if (e.name === "AbortError") return;
    $("#result").innerHTML = `<div class="panel empty err" style="grid-column:1/-1">${esc(e.message)}</div>`;
    $("#standings").hidden = true;
  } finally {
    go.disabled = false; go.textContent = "Explain"; $("#result").classList.remove("busy");
  }
}

function verdict(d) {
  const u = `<span class="you">UID ${d.uid}</span>`;
  if (d.is_validator) return `${u} is a validator: it earns dividends, not miner incentive.`;
  if (d.incentive <= 1e-9) return `${u} earned nothing this epoch.`;
  return `${u} earned ${pct(d.incentive, d.incentive < 0.01 ? 2 : 1)} of SN${d.netuid}'s miner incentive.`;
}

function chart(d, width) {
  // validators sorted by weight to this UID; bar width = stake share, height = weight; line = consensus
  const vs = d.validators.filter(v => v.stake_share > 0).slice().sort((a, b) => b.weight - a.weight);
  const W = Math.round(Math.min(720, Math.max(280, width || 560))), H = 226, L = 44, B = 36, T = 12, R = 18, iw = W - L - R, ih = H - T - B;
  const maxW = Math.max(d.consensus, ...vs.map(v => v.weight), 1e-9) * 1.12;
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
      <text x="${L - 8}" y="${T + 8}" text-anchor="end">${fw(maxW)}</text><text x="${L - 8}" y="${T + ih}" text-anchor="end">0</text></g>
    <line x1="${L}" x2="${L + iw}" y1="${T + ih}" y2="${T + ih}" stroke="#16181d"/>
    ${bars}
    ${kx !== null ? `<line x1="${kx}" x2="${kx}" y1="${T}" y2="${T + ih}" stroke="#6b6e76" stroke-dasharray="3 3"/><text x="${kx > L + iw - 90 ? kx - 4 : kx + 4}" text-anchor="${kx > L + iw - 90 ? "end" : "start"}" y="${T + 10}" font-family="Barlow, sans-serif" font-size="12" fill="#6b6e76">kappa ${pct(d.kappa)}</text>` : ""}
    <line x1="${L}" x2="${L + iw}" y1="${yC}" y2="${yC}" stroke="var(--you)" stroke-width="2"/>
  </svg>`;
}

function render(d) {
  const s = d.summary;
  const zone = v => v.weight <= 0 ? "z-none" : v.clipped < v.weight - 1e-12 ? "z-cut" : "z-earn";
  const rows = d.validators.map(v => `<tr class="${v.uid === d.uid ? "me" : ""}">
      <td class="vid"><span class="zone ${zone(v)}"></span>${v.uid}</td>
      <td class="num">${pct(v.stake_share)}</td>
      <td><div class="bar" title="${pct(v.stake_share)} of active stake"><i style="width:${(v.stake_share * 100).toFixed(1)}%"></i></div></td>
      <td class="num">${fw(v.weight)}${v.outdated ? '<span class="tag-out">outdated</span>' : ""}</td>
      <td class="num">${fw(v.clipped)}</td></tr>`).join("");
  const opts = d.validators.filter(v => v.uid !== d.uid).map(v => `<option value="${v.uid}" ${v.uid === d.lever_validator ? "selected" : ""}>Validator ${v.uid} (${pct(v.stake_share)} stake)</option>`).join("");
  const any = d.validators.some(v => v.weight > 0);
  const chainLine = d.chain_incentive == null ? "" : ` The chain stored ${pct(d.chain_incentive, d.chain_incentive < 0.01 ? 2 : 1)}.`;
  const off = d.chain_incentive != null && Math.abs(d.incentive - d.chain_incentive) > 0.0005;
  const src = d.source || {};
  const srcLine = src.kind === "live" ? `read live from the chain ${when(src.read_at)}` : `recorded ${when(src.read_at) || "from the chain"}`;
  const warn = [src.note, off ? `For this UID the replay (${pct(d.incentive, 2)}) differs from what the chain stored (${pct(d.chain_incentive, 2)}). Trust the chain's number; the reasons below describe the replay.` : ""].filter(Boolean);
  $("#result").innerHTML = `
    <article class="panel">
      <h1 class="verdict">${verdict(d)}</h1>
      <p class="sub">SN${d.netuid}${s.name ? " · " + esc(s.name) : ""} · epoch at block ${d.block.toLocaleString("en")}, ${srcLine}.${chainLine} <button type="button" id="live" class="link">Replay the latest epoch</button></p>
      ${warn.map(w => `<p class="warn">${esc(w)}</p>`).join("")}
      <ul class="reasons">${d.reasons.map(r => `<li>${esc(r)}</li>`).join("")}</ul>
      <div class="figure">
        <h3>Where consensus cut</h3>
        <p>Each bar is one validator, highest weight first: width is its share of stake, height is the share of its weights it gave UID ${d.uid}. Consensus is the bar height at the dashed kappa line, where the validators to its left hold kappa of the stake. Anything above the blue consensus line is clipped.</p>
        ${any ? '<div id="chartbox"></div>' : '<p class="empty">No validator gave this UID any weight, so there is nothing to clip.</p>'}
        ${any ? `<div class="legend"><span><i style="background:var(--ink)"></i>kept</span><span><i style="background:var(--cut);opacity:.75"></i>clipped</span><span><i style="background:var(--you)"></i>consensus line (${fw(d.consensus)})</span></div>` : ""}
      </div>
    </article>
    <aside class="panel">
      <h3>Who scored UID ${d.uid}</h3>
      <p class="card-note" style="margin:0 0 10px">${plural(d.validators.length, "validator")} with active stake. <span class="key"><span class="zone z-earn"></span>kept all</span> <span class="key"><span class="zone z-cut"></span>clipped</span> <span class="key"><span class="zone z-none"></span>gave nothing</span></p>
      <table class="table"><thead><tr><th>Validator</th><th class="num">Stake</th><th class="hide-s"></th><th class="num">Gave</th><th class="num">Kept</th></tr></thead><tbody>${rows}</tbody></table>
      ${d.is_validator || !opts ? "" : `<div class="whatif">
        <h3>What if one validator changed its mind?</h3>
        <select id="wi-v" aria-label="Validator">${opts}</select>
        <div class="row"><label for="wi-w">gives it</label><input id="wi-w" type="range" min="0" max="1" step="0.01" value="0">
          <span id="wi-wv" class="wi-out"></span></div>
        <p class="card-note" id="wi-res">Move the slider to replay this epoch with that one change.</p></div>`}
    </aside>`;
  // the hidden-on-small bar column
  document.querySelectorAll("#result tbody tr").forEach(tr => tr.children[2].classList.add("hide-s"));
  const cb = $("#chartbox"); if (cb) cb.innerHTML = chart(d, cb.clientWidth);
  renderStandings(d);
  $("#live").addEventListener("click", () => run(false, true));
  const wv = $("#wi-v"), ww = $("#wi-w");
  if (wv && ww) {
    const show = () => { $("#wi-wv").innerHTML = (+ww.value * 100).toFixed(0) + "%<small>of its weight</small>"; };
    const reset = () => {
      const v = d.validators.find(x => x.uid === +wv.value);
      ww.value = v ? v.weight : 0; show();
      $("#wi-res").textContent = `Validator ${wv.value} gives it ${v && v.weight > 0 ? fw(v.weight) + " of its weights" : "nothing"} now. Move the slider to replay this epoch with that one change.`;
    };
    ww.addEventListener("input", () => { show(); $("#wi-res").textContent = "Replaying…"; clearTimeout(wiTimer); wiTimer = setTimeout(whatIf, 120); });
    wv.addEventListener("change", reset);
    reset();
  }
}

async function whatIf() {
  const d = current; if (!d) return;
  const v = $("#wi-v").value, w = $("#wi-w").value, seq = ++wiSeq;
  const p = x => pct(x, x < 0.01 ? 2 : 1);
  try {
    const r = await j(`/api/whatif?netuid=${d.netuid}&uid=${d.uid}&validator=${v}&weight=${w}`);
    if (seq !== wiSeq || current !== d) return;   // a newer move or a new query already replaced this one
    const same = Math.abs(r.after - r.before) < 5e-5;
    $("#wi-res").innerHTML = same
      ? `UID ${d.uid} would still get <b>${p(r.after)}</b> with validator ${v} at ${(+w * 100).toFixed(0)}%${r.after <= 1e-9 ? ": the stake backing it stays below kappa" : ""}.`
      : `UID ${d.uid} would get <b>${p(r.after)}</b> instead of ${p(r.before)}, with everything else in this epoch unchanged.`;
  } catch (e) { if (seq === wiSeq) $("#wi-res").textContent = e.message; }
}

function renderStandings(d) {
  const s = d.summary, tb = $("#stand tbody"), hk = d.validators;
  const top = s.top.slice();
  const inTop = top.some(t => t.uid === d.uid);
  const mx = Math.max(...top.map(t => t.incentive), 1e-9);
  const sbar = x => `<td class="hide-s"><div class="bar"><i style="width:${(x / mx * 100).toFixed(1)}%"></i></div></td>`;
  let html = top.map((t, i) => `<tr class="${t.uid === d.uid ? "me" : ""}"><td class="pos">${i + 1}</td><td class="num">${t.uid}${t.uid === s.owner_uid ? ' <span class="tag-own">owner</span>' : ""}</td><td class="hk">${esc(short(t.hotkey || ""))}</td>${sbar(t.incentive)}<td class="num">${pct(t.incentive, t.incentive < 0.01 ? 2 : 1)}</td></tr>`).join("");
  if (!inTop) html += `<tr class="me"><td class="pos">${d.incentive > 1e-9 ? d.rank : "–"}</td><td class="num">${d.uid}</td><td class="hk">${esc(short(d.hotkey))}</td>${sbar(d.incentive)}<td class="num">${pct(d.incentive, 2)}</td></tr>`;
  tb.innerHTML = html;
  $("#stand-note").textContent = `${s.earning} of ${s.n} UIDs earned incentive this epoch, from ${plural(s.validators, "validator")} with active stake.` + (s.owner_share > 0.05 ? ` The owner's UID ${s.owner_uid} took ${pct(s.owner_share)}.` : "");
  $("#standings").hidden = false;
}

$("#q").addEventListener("submit", e => { e.preventDefault(); run(true); });
$("#uid").addEventListener("input", () => setErr(""));
$("#netuid").addEventListener("change", () => { if ($("#uid").value.trim()) run(true); else clearResult(); });
window.addEventListener("popstate", () => { const u = readURL(); if (u.netuid) { $("#netuid").value = u.netuid; $("#uid").value = u.uid || ""; run(false); } });
boot().catch(e => { $("#result").innerHTML = `<div class="panel empty err" style="grid-column:1/-1">Could not load: ${esc(e.message)}</div>`; });
