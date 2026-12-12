// Yuma Debugger pages: front door, verdict, recent drops. No framework; every value comes from the API.
const $ = (s, el = document) => el.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const fmt = n => n == null ? "?" : Number(n).toLocaleString("en-US");
const pct = x => x == null ? "?" : (100 * x).toFixed(1).replace(/\.0$/, "") + "%";
const short = hk => hk ? hk.slice(0, 6) + "…" + hk.slice(-4) : "";
const NOTHING = 0.0005;   // a share under this rounds to 0%: said in words, never "at most 0%"
// a reveal in the epoch's own block, placed by the block's event order (why.epoch_order); nothing when not read
const sameBlock = o => !o ? "" : o.before_epoch ? "in the epoch's own block, before the epoch ran" : "in the epoch's own block, after the epoch ran";
// a share that rounds to 100% while the undo's rao is not the chain's pay before the drop: the exact rao gap
function raoGap(res, s) {
  const c = (((res.pay || {}).E1) || {}).chain_rao;
  if (!s || s.rao == null || c == null || s.rao === c || pct(s.restored) !== "100%") return null;
  const d = s.rao - c;
  return {d, short: `${fmt(Math.abs(d))} rao ${d > 0 ? "over" : "under"}`};
}
// why the rao differs, from the facts the verdict holds (the miner budget of both epochs when the run kept it)
function raoGapWhy(res, s, g) {
  const E = res.epochs || {}, p = res.pay || {}, mb = p.miner_budget_rao || {};
  const base = `Restored shares are measured in u16, the unit the chain stores: undoing this gives ${fmt(s.u16)} u16, the same as epoch ${fmt(E.E1)}, and ${fmt(s.rao)} rao against the ${fmt(p.E1.chain_rao)} rao the chain paid then (${g.short}).`;
  if (mb.E1 != null && mb.E2 != null && mb.E1 === mb.E2)
    return base + ` The miner budget is the same at both epochs (${fmt(mb.E1)} rao), so the gap comes from the inputs left as they were at epoch ${fmt(E.E2)}: they move UID ${res.uid}'s exact share by less than one u16 unit (one u16 is about ${fmt(Math.round(mb.E1 / 65535))} rao here).`;
  if (mb.E1 != null && mb.E2 != null)
    return base + ` The miner budget differs between the epochs (${fmt(mb.E1)} → ${fmt(mb.E2)} rao), and the inputs left as they were at epoch ${fmt(E.E2)} can move the exact share by less than one u16 unit.`;
  return base + ` The inputs left as they were at epoch ${fmt(E.E2)} move the exact share by less than one u16 unit.`;
}
const TAO = "https://taostats.io";
const blk = b => `<a href="${TAO}/block/${b}" rel="noopener">${fmt(b)}</a>`;
const xt = id => { const [b, i] = String(id).split("-"); return `<a href="${TAO}/extrinsic/${b}-${String(i).padStart(4, "0")}" rel="noopener">${esc(id)}</a>`; };

async function api(path, opts) {
  const r = await fetch(path, opts);
  let body = null;
  try { body = await r.json(); } catch (_) {}
  if (!r.ok) throw new Error((body && body.detail) || `The server answered ${r.status}.`);
  return body;
}

function toast(msg) {
  let t = $(".toast");
  if (!t) { t = document.createElement("div"); t.className = "toast"; t.setAttribute("role", "status"); document.body.append(t); }
  t.textContent = msg; t.classList.add("show");
  clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove("show"), 2200);
}

// One clock for every "≈ N ago" on every page: the chain head block now (GET /api/clock, read by the server), 12 s a
// block, so an epoch's age is (head - block) x 12 s whichever page shows it. Falls back to the pay index's head and the
// server's time when the chain does not answer. Never the visitor's own clock.
const BLOCK_S = 12;
let CLOCK = null;
async function loadClock() {
  try { const c = await api("/api/clock"); c.t0 = performance.now() / 1000; CLOCK = c; } catch (_) {}
  return CLOCK;
}
function headNow() {
  if (!CLOCK) return null;
  const el = performance.now() / 1000 - CLOCK.t0;
  if (CLOCK.chain_head) return CLOCK.chain_head + ((CLOCK.chain_head_age_s || 0) + el) / BLOCK_S;
  if (CLOCK.index_head && CLOCK.index_generated_at) return CLOCK.index_head + (CLOCK.now - CLOCK.index_generated_at + el) / BLOCK_S;
  return null;
}
function agoText(block) {
  const h = headNow();
  if (h == null || block == null) return "";
  const s = Math.max(0, (h - block) * BLOCK_S);
  if (s < 5400) return "≈ " + Math.max(1, Math.round(s / 60)) + " min ago";
  if (s < 172800) return "≈ " + Math.round(s / 3600) + " h ago";
  return "≈ " + Math.round(s / 86400) + " days ago";
}
function ago(block) {
  const t = agoText(block);
  if (!t) return "";
  const at = new Date((CLOCK.now + performance.now() / 1000 - CLOCK.t0 - (headNow() - block) * BLOCK_S) * 1000);
  return `<span title="block ${fmt(block)}, about ${at.toISOString().slice(0, 16).replace("T", " ")} UTC">${t}</span>`;
}
// the same line on the front page and /drops: how far the pay index reaches, on the same clock
function indexLine(d) {
  if (!d || !d.last_point) return "";
  const x = d.index || {};
  const state = x.updating ? " Updating now: reading the blocks since then from the archive."
    : x.error ? " The last update failed (the archive refused); the next try is automatic."
    : x.auto ? " It is extended in the background while this site runs." : "";
  return `Pay index read up to block ${fmt(d.last_point)} (${agoText(d.last_point) || "time unknown"}).${state}`;
}

// ---------------------------------------------------------------- verdict wording
const SIDE = {
  not_registered: ["you", "Not registered: this UID or hotkey holds no slot on the subnet."],
  deregistered: ["you", "Deregistered: the UID was taken over by another hotkey."],
  just_registered: ["you", "Just registered: no epoch has run since, so nothing is paid yet."],
  nobody_weights_you: ["them", "No validator puts weight on this UID. Usually that means validators are not scoring the miner's answers."],
  weights_masked: ["them", "Validators' weights on this UID are masked by the epoch (set before it registered, or inactive validators)."],
  consensus_clipped: ["them", "Too little validator stake weights this UID to clear consensus, so its weight is clipped to zero."],
  validator_weights: ["them", "A validator changed its weights."],
  validator_weights_set: ["them", "Several validators changed their weights; together they explain it."],
  self_weight: ["you", "This UID's incentive came from its own weight row (self-weight): validator pay is dividends, not this."],
  validator_stake: ["them", "A validator's stake changed."],
  activity_cutoff: ["them", "A validator stopped setting weights and went past the activity cutoff."],
  ghost_commit: ["them", "A validator's commit-reveal reveal changed its weights."],
  commit_reveal_mask: ["them", "Validators weight you, but each still had a weight commit pending from before you registered, so the epoch drops those weights."],
  ghost_commit_validator: ["you", "Your own older weight commit was revealed after your newest one and overwrote it."],
  mixed: ["them", "Several validator inputs together explain it."],
  hyperparameter: ["subnet", "A subnet hyperparameter changed."],
  runtime: ["chain", "A runtime upgrade changed the epoch code."],
  no_drop: [null, "No pay drop in this window."],
  validator_steady: [null, "A validator is paid in dividends, not miner incentive; its dividends held steady in this window."],
  validator_no_dividends: ["you", "This validator earns no dividends: see why below."],
  validator_dividends_weights: ["them", "A weight row change moved this validator's dividends."],
  validator_dividends_stake: ["them", "A stake change moved this validator's dividends."],
  validator_dividends_bonds: ["you", "This validator's bonds changed."],
  validator_dividends_set: ["them", "Several inputs together moved this validator's dividends."],
  validator_dividends_unexplained: [null, "No tested input explains the dividend drop."],
  validator_dividends_unreplayed: [null, "Dividends fell; no native runner for this runtime, so causes were not replayed."],
  unexplained: [null, "No tested input explains the drop."],
};
const CHECK = {role: "Which pay", d: "Drop search", a: "Registration", b: "Immunity", c: "Who weights you", g: "Your reveals", "e-hyper": "Hyperparameters", "e-runtime": "Runtime",
  "e-activity": "Activity cutoff", "e-clipping": "Consensus clipping", honesty: "Weight history",
  axon: "Your axon", "v-active": "Permit and activity", "v-trust": "Validator trust", "v-stake": "Stake", "v-self": "Self-weight"};
const isVal = res => res.role === "validator";
// a validator verdict names its side itself (your own row vs another validator's)
const sideOf = res => { const v = res.verdict || {}; return v.side && v.side !== "mixed" ? v.side : (SIDE[v.class] || [])[0]; };
const STATUS = {pass: "Not the cause", fail: "Cause", info: "Note"};
const SIDE_LABEL = {you: "You", them: "Them", subnet: "Subnet", chain: "Chain"};
// "Who weights you" failing is how the verdict reached this UID, not a second cause: label it with the verdict's side.
function checkStatus(c, res) {
  if (c.status !== "fail") return [c.status, STATUS[c.status] || c.status];
  const side = SIDE_LABEL[sideOf(res)];
  if (c.code === "c" || c.code === "g") return ["mech", "How it hit you" + (side ? " · " + side : "")];
  return ["fail", "Cause" + (side ? " · " + side : "")];
}

function inputName(inp, me) {
  const [k, v] = inp;
  if (me != null && v === me && (k === "row" || k === "stake" || k === "bonds")) return {row: "Your own weights", stake: "Your own stake", bonds: "Your own bonds"}[k] + ` (UID ${v})`;
  return k === "row" ? `Weights of validator UID ${v}` : k === "stake" ? `Stake of validator UID ${v}` : k === "bonds" ? `Bonds of validator UID ${v}`
    : k === "hyper" ? `Hyperparameter ${v}` : `Runtime ${v}`;
}

function engineLine(res) {
  const e = res.engine || {}, m = (res.match || {}).E2;
  if (!m) return "";
  const ok = m.exact;
  let s = `<span>Engine: <b>${esc(e.label || m.engine)}</b></span>`;
  s += `<span class="${ok ? "ok" : "bad"}">${ok ? "Verified" : "Not exact"}: ${fmt(m.uids_equal)}/${fmt(m.uids)} UIDs vs chain</span>`;
  if (m.vectors_total) s += `<span>${m.vectors_equal}/${m.vectors_total} stored vectors byte-exact${m.payout_uids ? `, payouts ${fmt(m.payout_uids_equal)}/${fmt(m.payout_uids)} to the rao` : ""}</span>`;
  return s;
}

// Where the cause sits, as a static label (not tabs): "Cause: You · Them · Subnet · Chain" with the one that applies marked.
function sideHtml(cls, res) {
  const note = (SIDE[cls] || [null, ""])[1], on = res ? sideOf(res) : (SIDE[cls] || [])[0];
  const items = [["you", "You"], ["them", "Them"], ["subnet", "Subnet"], ["chain", "Chain"]];
  const words = items.map(([k, l]) => `<span class="${k === on ? "on" + (k === "you" ? " you" : "") : ""}">${l}</span>`).join('<span class="sep" aria-hidden="true">·</span>');
  return `<p class="side" role="note" aria-label="Cause: ${on ? items.find(i => i[0] === on)[1] : "none found"}"><span class="side-k" aria-hidden="true">Cause</span><span aria-hidden="true">${words}</span></p><p class="side-note">${esc(note)}</p>`;
}

function evidence(res) {
  const singles = res.singles || [], ms = res.minimal_set || {};
  const inSet = new Set((ms.steps || []).map(s => JSON.stringify(s.input)));
  // Only rows that matter: in the smallest set, or bringing back at least 1% on their own; at most 5.
  let rows = singles.filter(s => inSet.has(JSON.stringify(s.input)) || Math.abs(s.restored) >= 0.01).slice(0, 5);
  if (!rows.length && singles.length) rows = singles.slice(0, 1);
  if (!rows.length) return "";
  const shown = new Set(rows), hidden = singles.filter(s => !shown.has(s));
  const restBig = hidden.filter(s => Math.abs(s.restored) >= 0.01).length, restSmall = hidden.length - restBig;
  const val = isVal(res), me = val ? res.uid : null;
  const what = val ? "dividends" : "pay";
  let h = `<h2>What brings the ${what} back</h2><p class="muted" style="margin:-6px 0 14px;max-width:42em">Epoch ${fmt(res.epochs.E2)} replayed with one input set back to how it was at epoch ${fmt(res.epochs.E1)}; ${singles.length} changed inputs tested, the ones that matter shown. Restored = share of the drop brought back (over 100%: more than the drop). u16 = the ${val ? "Dividends" : "Incentive"} value the chain stores, out of 65,535.</p>
  <div class="tscroll"><table class="t"><thead><tr><th>Input undone</th><th class="r hide-s">Active stake</th>${val ? "" : '<th class="r">Weight on you<br><span class="muted">share of its row</span></th>'}<th class="r">${val ? "Dividends" : "Pay"} restored</th></tr></thead><tbody>`;
  for (const s of rows) {
    const w = s.w_uid_E1 != null ? `${(+s.w_uid_E1).toFixed(3)} → ${(+s.w_uid_E2).toFixed(3)}` : "";
    const stk = val && s.stake_share_E1 != null && s.stake_share_E2 != null && pct(s.stake_share_E1) !== pct(s.stake_share_E2)
      ? pct(s.stake_share_E1) + " → " + pct(s.stake_share_E2) : s.stake_share_E2 != null ? pct(s.stake_share_E2) : "";
    h += `<tr><td>${esc(inputName(s.input, me))}${s.hotkey ? `<br><span class="hk">${esc(short(s.hotkey))}</span>` : ""}${stk ? `<span class="show-s muted">${stk} of active stake</span>` : ""}</td>
      <td class="r hide-s">${stk}</td>${val ? "" : `<td class="r">${w}</td>`}
      <td class="r"><span class="big">${pct(s.restored)}</span><br><span class="muted">${fmt(s.u16)} u16</span>${raoGap(res, s) ? `<br><span class="muted rao-gap">${raoGap(res, s).short}, rounding</span>` : ""}</td></tr>`;
  }
  const span = val ? 2 : 3;
  if (ms.size > 1) {
    const last = ms.steps[ms.steps.length - 1];
    const alts = (ms.last_step_alternatives || []).filter(a => a.restored >= 0.9);
    const lastIn = ms.steps[ms.steps.length - 1].input;
    const allRows = alts.every(a => a.input[0] === "row") && lastIn[0] === "row";
    const altNames = allRows ? "UID " + alts.map(a => a.input[1]).join(", ").replace(/, (\d+)$/, " or $1") : alts.map(a => esc(inputName(a.input, me))).join(" or ");
    const swap = alts.length ? ` <span class="muted">(or ${altNames} in place of ${allRows ? "UID " + lastIn[1] : esc(inputName(lastIn, me))}: the set is not unique)</span>` : "";
    h += `<tr><td colspan="${span}" class="tog"><b>Together:</b> ${ms.steps.map(s => esc(inputName(s.input, me))).join(" + ")}${swap}</td><td class="r"><span class="big">${pct(ms.restored)}</span><br><span class="muted">${fmt(last.u16)} u16</span></td></tr>`;
  }
  const restTxt = [restBig ? `${restBig} more changed input${restBig === 1 ? "" : "s"}, not listed, bring${restBig === 1 ? "s" : ""} back 1% or more alone (the JSON has every one)` : "",
    restSmall ? `${restSmall} other changed input${restSmall === 1 ? "" : "s"}, not listed, each bring${restSmall === 1 ? "s" : ""} back less than 1% alone` : ""].filter(Boolean).join("; ");
  if (restTxt) h += `<tr><td colspan="${span + 1}" class="muted tog">${restTxt}.</td></tr>`;
  h += "</tbody></table></div>";
  const gs = rows.find(s => raoGap(res, s));
  if (gs) h += `<p class="muted rao-why" style="max-width:42em">${esc(raoGapWhy(res, gs, raoGap(res, gs)))}</p>`;
  return h;
}

function whoWeights(res) {
  const w = res.who_weights;
  if (!w || (res.singles || []).length) return "";
  const hist = w.history || {};
  let h = `<h2>Who weights you</h2><p class="muted" style="margin:-6px 0 14px;max-width:42em">Top validators by stake at epoch ${fmt(w.epoch)}, as the epoch read them${w.src && w.src.weights_norm ? ` (${esc(w.src.weights_norm)})` : ""}. Kappa ${pct(w.kappa)}.</p>
  <div class="tscroll"><table class="t"><thead><tr><th>Validator</th><th class="r">Active stake</th><th class="r hide-s">UIDs weighted</th><th class="r">Weight on you<br><span class="muted">share of its row</span></th>${Object.keys(hist).length ? '<th class="r">Samples with weight on you</th>' : ""}</tr></thead><tbody>`;
  const crm = new Map((w.cr_masked || []).map(x => [x.uid, x]));
  // Rows that matter: validators with weight on you, masked by commit-reveal, or holding 1%+ of stake; at most 5.
  const tv = (w.top_validators || []).filter(v => v.w_raw_on_uid > 0 || crm.has(v.uid) || v.stake_share >= 0.01).slice(0, 5);
  for (const v of tv) {
    const hh = hist[String(v.uid)];
    h += `<tr><td>UID ${v.uid}<br><span class="hk">${esc(short(v.hotkey))}</span></td><td class="r">${pct(v.stake_share)}</td><td class="r hide-s">${fmt(v.n_weighted)}</td>
      <td class="r">${(+v.w_raw_on_uid).toFixed(4)}${crm.has(v.uid) ? `<br><span class="muted">dropped: commit pending since ${crm.get(v.uid).pending_commit_block ? fmt(crm.get(v.uid).pending_commit_block) : "before you registered"}</span>` : ""}</td>${Object.keys(hist).length ? `<td class="r">${hh ? (hh.weighted_you_at.length + " of " + hh.sampled_blocks.length) : ""}</td>` : ""}</tr>`;
  }
  return h + "</tbody></table></div>";
}

function validatorRow(res) {
  const V = res.validator;
  if (!isVal(res) || !V || !V.E2) return "";
  const e1 = V.E1, e2 = V.E2, E = res.epochs || {};
  const vt = m => m ? (m.vtrust_u16 != null ? fmt(m.vtrust_u16) : fmt(Math.round((m.vtrust || 0) * 65535))) : "";
  const row = (label, f) => `<tr><td>${label}</td>${e1 ? `<td class="r">${f(e1)}</td>` : ""}<td class="r">${f(e2)}</td></tr>`;
  let h = `<h2>Your validator row</h2><p class="muted" style="margin:-6px 0 14px;max-width:42em">What subtensor's epoch computed for validator UID ${res.uid}${V.src && V.src.vtrust ? ` (${esc(V.src.vtrust)})` : ""}. A validator is paid in dividends: its bonds on the miners it weights, times their incentive. Weight above consensus is clipped, which lowers validator trust.</p>
  <div class="tscroll"><table class="t"><thead><tr><th></th>${e1 ? `<th class="r">Epoch ${fmt(E.E1)}</th>` : ""}<th class="r">Epoch ${fmt(E.E2)}</th></tr></thead><tbody>`;
  h += row("Dividends (u16 of 65,535)", m => m.dividends_u16 != null ? fmt(m.dividends_u16) : fmt(Math.round((m.dividends || 0) * 65535)));
  h += row("Validator trust (u16 of 65,535)", vt);
  h += row("Share of your weight row clipped by consensus", m => m.clipped_share == null ? "no row" : pct(m.clipped_share));
  h += row("Share of active stake", m => pct(m.stake_share));
  h += row("Miners weighted", m => fmt(m.n_weighted));
  h += row("Permit · active", m => (m.permit ? "permit" : "no permit") + " · " + (m.active ? "active" : "inactive"));
  h += "</tbody></table></div>";
  const tc = (e2.top_clipped || []).filter(t => t.consensus != null).slice(0, 4);
  if (tc.length) h += `<p class="muted" style="max-width:42em">Most clipped at epoch ${fmt(E.E2)}: ${tc.map(t => `UID ${t.uid}: you gave ${(+t.w).toFixed(4)} of your row, consensus ${(+t.consensus).toFixed(4)}, kept ${(+t.kept).toFixed(4)}`).map(esc).join("; ")} (normalised shares).</p>`;
  return h;
}

function chain(res) {
  const at = res.attribution || [];
  if (!at.length) return "";
  let h = '<h2>On chain</h2><div class="chain">';
  if (at.some(a => a.history)) h += `<p class="muted">Raw u16 weights as stored in each validator's Weights row (the table above shows them normalised: weight ÷ row sum).</p>`;
  const E = res.epochs || {};
  const share = (w, s) => s ? " (" + (w / s).toFixed(3) + " of its row)" : "";
  for (const a of at) {
    const hs = a.history;
    if (a.validator != null && hs && hs.changes) {
      // every set_weights / reveal between the two epochs, so the table's E1 -> E2 weight is traced call by call
      const val = isVal(res), who = val && a.validator === res.uid ? "You (validator UID " + a.validator + ")" : "Validator UID " + a.validator;
      const k = hs.changes.length;
      const from = hs.e1_row_set_at ? `, from the row it set at block ${blk(hs.e1_row_set_at)}` : "";
      h += `<p><b>${who}</b> <span class="hk mono">${esc(short(a.hotkey))}</span>: ${val ? `at epoch ${fmt(E.E1)} its row${from} summed ${fmt(hs.e1_row_sum)} (raw u16)`
        : `weight on you at epoch ${fmt(E.E1)}: ${fmt(hs.e1_w_u16)} of ${fmt(hs.e1_row_sum)} raw u16${share(hs.e1_w_u16, hs.e1_row_sum)}${from}`}. ${k ? `Between epochs ${fmt(E.E1)} and ${fmt(E.E2)} it ${k === 1 ? "changed its row once" : "sent " + k + " weight updates"}${hs.complete === false ? " (the newest " + k + " listed)" : ""}:` : "Its row did not change between the epochs."}</p>`;
      if (k) h += '<ol class="calls">' + hs.changes.map(c => {
        const what = c.kind === "reveal" ? "reveal" : "set_weights";
        const id = (c.extrinsics || []).map(xt).join(" ");
        const move = val ? `row sum ${fmt(c.row_sum_before)} → ${fmt(c.row_sum_after)}`
          : `on you ${fmt(c.w_u16_before)} → ${fmt(c.w_u16_after)}${c.w_u16_before === c.w_u16_after ? " (unchanged)" : ""}, row sum ${fmt(c.row_sum_after)}`;
        const sb = sameBlock(c.epoch_order);
        return `<li><span>Block ${blk(c.block)}</span><span>${what}${id ? " " + id : ""}${sb ? ` <span class="muted">(${sb})</span>` : ""}</span><span>${move}</span></li>`;
      }).join("") + "</ol>";
      if (!val) h += `<p class="muted">In force at epoch ${fmt(E.E2)}: ${fmt(hs.e2_w_u16)} of ${fmt(hs.e2_row_sum)}${share(hs.e2_w_u16, hs.e2_row_sum)}.</p>`;
      const links = [];
      for (const c of a.commits_consumed || []) for (const x of c.extrinsics || []) links.push(`commit ${xt(x)}`);
      if (links.length) h += `<p class="links">${links.join(" ")}</p>`;
      if (a.ghost_check && a.ghost_check.text) h += `<p class="muted">${esc(a.ghost_check.text)}.</p>`;
    } else if (a.validator != null) {
      const verb = a.kind === "reveal" ? "revealed weights" : "set weights";
      const wb = isVal(res) ? [] : (a.w_on_uid_u16_before_after || []);
      // a verdict stored before every update was traced: when its one change does not start from the table's E1
      // value, say the row changed more than once instead of showing two numbers that disagree
      const s1 = (res.singles || []).find(s => s.input[0] === "row" && s.input[1] === a.validator);
      if (!isVal(res) && wb.length && s1 && s1.w_uid_u16_E1 != null && s1.w_uid_u16_E1 !== wb[0]) {
        h += `<p><b>Validator UID ${a.validator}</b> <span class="hk mono">${esc(short(a.hotkey))}</span>: its weight on you was ${fmt(s1.w_uid_u16_E1)} raw u16 at epoch ${fmt(E.E1)} and ${fmt(s1.w_uid_u16_E2)} at epoch ${fmt(E.E2)}. Its row changed more than once between the epochs; this stored verdict traced only the last change, ${verb} at block ${a.row_change_block ? blk(a.row_change_block) : "?"} (${fmt(wb[0])} → ${fmt(wb[1])}). Rerun it with <code>yuma why ${res.uid} --netuid ${res.netuid} --epoch ${E.E2}</code> to list every update.</p>`;
        continue;
      }
      h += `<p><b>${isVal(res) && a.validator === res.uid ? "You (validator UID " + a.validator + ")" : "Validator UID " + a.validator}</b> <span class="hk mono">${esc(short(a.hotkey))}</span> ${verb} at block ${a.row_change_block ? blk(a.row_change_block) : "?"}${wb.length ? `: its weight on you went ${fmt(wb[0])} → ${fmt(wb[1])} (raw u16 in its row of ${fmt((a.row_sum_before_after || [])[1])})` : ""}.</p>`;
      const links = [];
      for (const c of a.commits_consumed || []) for (const x of c.extrinsics || []) links.push(`commit ${xt(x)}`);
      for (const x of a.extrinsics || []) links.push(`set_weights ${xt(x)}`);
      if (links.length) h += `<p class="links">${links.join(" ")}</p>`;
      if (a.ghost_check && a.ghost_check.text) h += `<p class="muted">${esc(a.ghost_check.text)}.</p>`;
    } else if (a.name) {
      h += `<p><b>${esc(a.name)}</b> changed ${esc(a.E1)} → ${esc(a.E2)}${a.change_block ? " at block " + blk(a.change_block) : ""}.</p>`;
    } else if (a.spec_E1) {
      h += `<p><b>Runtime</b> spec ${a.spec_E1} → ${a.spec_E2}${a.upgrade_block ? " at block " + blk(a.upgrade_block) : ""}.</p>`;
    }
  }
  return h + "</div>";
}

function checks(res) {
  const cs = res.checks || [];
  if (!cs.length) return "";
  return '<h2>Checks</h2><ul class="checks">' + cs.map(c => { const [k, l] = checkStatus(c, res); return `<li><span class="st ${k}">${esc(l)}</span><span><b>${esc(CHECK[c.code] || c.code)}.</b> ${esc(c.text)}</span></li>`; }).join("") + "</ul>";
}

function tval(s) {
  if (!s) return '<span class="muted">–</span>';
  if (s.kind === "column" || s.kind === "row") {
    const top = (s.top || []).slice(0, 3).map(([v, w]) => `UID ${v}: ${num(w)}`).join(", ");
    const unit = s.kind === "row" ? "UID" : "validator";
    return `${num(s.sum)} <span class="col">${s.n_rows} ${unit}${s.n_rows === 1 ? "" : "s"}${top ? " · " + esc(top) : ""}</span>`;
  }
  if (s.kind === "note") return '<span class="muted">logged</span>';
  return esc(num(s.value));
}
function num(v) {
  if (typeof v === "number") return Number.isInteger(v) || Math.abs(v) >= 1e6 ? fmt(Math.round(v)) : (Math.abs(v) < 1e-3 && v !== 0 ? v.toExponential(3) : +v.toFixed(6) + "");
  return String(v);
}
const zeroish = s => s && ((s.kind === "uid" && (s.value === 0 || s.value === false)) || ((s.kind === "column" || s.kind === "row") && !s.n_rows));
const live = s => s && ((s.kind === "uid" && s.value && s.value !== 0) || ((s.kind === "column" || s.kind === "row") && s.n_rows > 0));

// how the epoch was found: the default search over the last ~7 days (res.search) or the run's own search (res.bisect)
function searchView(res) {
  const s = res.search && res.search.probes ? res.search : res.bisect;
  if (!s) return "";
  const E2 = res.epochs && res.epochs.E2;
  const what = s.which === "Dividends" ? "dividends" : "incentive";
  let intro, rows = s.probes || [];
  if (s.method === "pinned") {  // the epoch came with the link (?e=): no search ran, so none is shown as one
    const li = rows.map(([b, v]) => `<li class="hit"><span class="mono">${fmt(b)}</span><span>${fmt(v)}</span></li>`).join("");
    return `<h2>Epoch pinned by the link</h2><p class="detail">${esc(s.text || "")} <a href="${location.pathname}">Search the last ~7 days instead</a>.</p>${li ? `<ol class="probes" aria-label="Epoch block · stored ${what} (u16)"><li class="ph"><span>Epoch block</span><span>stored ${what} (u16)</span></li>${li}</ol>` : ""}`;
  }
  if (s.method === "scan") {
    intro = esc(s.text || "");
  } else if (rows.length) {
    intro = `Bisected blocks ${fmt(s.from)} to ${fmt(s.to)}: ${rows.length} probes, each reading the stored ${what} at one block and halving the range where it changed, down to epoch ${fmt(E2)}.`;
  } else {
    intro = `Found by the pay index scan (stored ${what} at every epoch of every subnet): it fell from ${fmt(s.u16_from)} to ${fmt(s.u16_to)} u16 at epoch ${fmt(E2)}, so this run replayed that one epoch and the one before it.`;
  }
  if (!rows.length) return `<h2>How the epoch was found</h2><p class="detail">${intro}</p>`;
  const d = s.drop || {};
  const hot = new Set([d.E1, d.E2, E2].filter(Boolean));
  const fall = s.method === "scan" && s.falls && s.falls[0];
  if (fall) { hot.add(fall.from_block); hot.add(fall.to_block); }
  let keep = rows.map((_, i) => i);
  if (s.method === "scan" && rows.length > 14) {  // long scans: the ends and the epochs around the drop
    const at = rows.findIndex(r => fall && r[0] === fall.to_block);
    const want = new Set([0, 1, rows.length - 2, rows.length - 1]);
    for (let k = at - 3; k <= at + 2; k++) if (at >= 0 && k >= 0 && k < rows.length) want.add(k);
    for (const f of s.falls || []) {  // the other falls the search saw, each as its pair of epochs
      const j = rows.findIndex(r => r[0] === f.to_block);
      if (j > 0) { want.add(j - 1); want.add(j); }
    }
    keep = [...want].sort((a, b) => a - b);
  }
  let li = "", prev = -1;
  for (const i of keep) {
    if (prev >= 0 && i > prev + 1) li += `<li class="gap">… ${i - prev - 1} more epoch${i - prev - 1 > 1 ? "s" : ""} read</li>`;
    const [b, v] = rows[i];
    li += `<li${hot.has(b) ? ' class="hit"' : ""}><span class="mono">${fmt(b)}</span><span>${fmt(v)}</span></li>`;
    prev = i;
  }
  const label = s.method === "scan" ? `Block · stored ${what} (u16)` : `Probe block, in the order read · stored ${what} (u16)`;
  return `<h2>How the epoch was found</h2><p class="detail">${intro}</p><ol class="probes" aria-label="${esc(label)}"><li class="ph"><span>${esc(label.split(" · ")[0])}</span><span>${esc(label.split(" · ")[1])}</span></li>${li}</ol>`;
}

function trace(res) {
  const t = res.trace || {};
  const t2 = t.E2 || [], t1 = t.E1 || [];
  if (!t2.length) return `<details class="trace"><summary>Trace through run_epoch.rs</summary><p>This answer ran on the ${esc((res.engine || {}).label || "python port")}, which has no line trace. The native engine logs every step of subtensor's epoch with its file and line.</p></details>`;
  const tag = (res.engine || {}).tag_E2 || "main";
  const by1 = new Map(t1.map(s => [s.src + "|" + s.name, s]));
  let first = -1;
  t2.forEach((s, i) => {
    if (first >= 0) return;
    const a = by1.get(s.src + "|" + s.name);
    if (t1.length ? (live(a) && zeroish(s) && !/Inactive|permit/i.test(s.name)) : (zeroish(s) && /Consensus|Incentive|mask\+norm|Clipped/.test(s.name))) first = i;
  });
  const uid = res.uid;
  let h = `<details class="trace" id="trace"><summary>Trace through run_epoch.rs, UID ${uid}</summary>
  <p>Every value subtensor's own epoch code (${esc(tag)}) logged for UID ${uid}, in order, at epoch ${t1.length ? fmt(res.epochs.E1) + " (before) and " : ""}${fmt(res.epochs.E2)}. ${t.row ? "A matrix shows this UID's own row: where its weights and bonds go (normalised, 1 = the whole row)." : "A matrix shows this UID's column: the validators whose weight or bond lands on it."}${first >= 0 ? " The marked row is the first step where the value went to zero." : ""}</p>
  <div class="tscroll"><table class="t"><thead><tr><th>Line</th><th>Step</th>${t1.length ? `<th class="r">Epoch ${fmt(res.epochs.E1)}</th>` : ""}<th class="r">Epoch ${fmt(res.epochs.E2)}</th></tr></thead><tbody>`;
  t2.forEach((s, i) => {
    const a = by1.get(s.src + "|" + s.name);
    const url = `https://github.com/RaoFoundation/subtensor/blob/${encodeURIComponent(tag)}/${s.file || "pallets/subtensor/src/epoch/run_epoch.rs"}#L${s.line || s.src.split(":")[1]}`;
    h += `<tr class="${i === first ? "zero" : ""}"><td class="ln"><a href="${url}" rel="noopener">:${esc(s.src.split(":")[1])}</a></td><td>${esc(s.name)}</td>${t1.length ? `<td class="r">${tval(a)}</td>` : ""}<td class="r">${tval(s)}</td></tr>`;
  });
  return h + "</tbody></table></div></details>";
}

// The verdict: a short plain headline (at most 30 words) and the detail under it.
function headline(res) {
  const v = res.verdict || {}, c = v.class, uid = res.uid, p = res.pay || {}, ms = res.minimal_set || {};
  const at = res.attribution || [], s0 = (res.singles || [])[0], ww = res.who_weights || {};
  const a1 = p.E1 && p.E1.chain_u16, a2 = p.E2 && p.E2.chain_u16;
  const E2 = res.epochs && res.epochs.E2;
  const text = v.text || "No verdict.";
  const vin = s => (s && s.input) || [];
  if (c === "ghost_commit_validator") {
    const g = res.validator_ghost || {}, h = (g.ghosts || []).slice(-1)[0];
    const more = h ? `Your newest weights were live for ${h.newest_row_live_blocks} blocks. Your older commit (block ${fmt(h.older_commit_block)}) carried a later drand round, was revealed at block ${fmt(h.overwritten_at)} and overwrote them${g.row_at_epoch_from_older ? `, so epoch ${fmt(E2)} used the older weights` : ""}.` : text;
    return [`Your older weight commit was revealed after your newest one and overwrote it, so the epoch used your old weights.`, more];
  }
  if (isVal(res) || /^validator_(steady|no_dividends|dividends)/.test(c || "")) {
    if (c === "validator_steady") return [`Validator UID ${uid}'s dividends did not drop: ${fmt(a2 ?? 0)}/65,535 at epoch ${fmt(E2)}.`, text];
    if (c === "validator_no_dividends") {
      const m = text.match(/^Validator UID \d+ earns no dividends at epoch [\d,]+: (.*)$/s);
      return [`Validator UID ${uid} earns no dividends at epoch ${fmt(E2)}.`, m ? "Why: " + m[1] : text];
    }
    const fellV = a1 != null && a2 != null ? `fell from ${fmt(a1)} to ${fmt(a2)}` : "fell";
    const own = s => (vin(s)[1] === uid ? "your own" : `validator UID ${vin(s)[1]}'s`);
    const cause = {
      validator_dividends_weights: s0 && `${own(s0)} weight change explains it`,
      validator_dividends_stake: s0 && `${own(s0)} stake change explains it`,
      validator_dividends_bonds: s0 && `${own(s0)} bond change explains it`,
      hyperparameter: s0 && `a change of ${vin(s0)[1]} explains it`,
      runtime: "a runtime upgrade explains it",
      validator_dividends_set: `no single input explains it; ${(ms.steps || []).length || "several"} together do`,
      validator_dividends_unexplained: "no input we tested explains it",
      validator_dividends_unreplayed: "no native runner for this runtime, so causes were not replayed",
    }[c];
    const more = text.replace(/^Your dividends as validator UID \d+ fell at epoch [\d,]+ \([^)]*\)[.;]\s*/, "");
    if (cause) return [`Your dividends as validator UID ${uid} ${fellV} at epoch ${fmt(E2)}: ${cause}.`, more ? more[0].toUpperCase() + more.slice(1) : ""];
    return splitText(text);
  }
  const fell = a1 != null && a2 != null ? (a2 === 0 ? "fell to zero" : `fell from ${fmt(a1)} to ${fmt(a2)}`) : "fell";
  const act = (vu, s) => {
    const a = at.find(x => x.validator === vu) || {};
    const m = a.moved_at, k = ((a.history || {}).changes || []).length;
    const sb = sameBlock((m && m.epoch_order) || a.epoch_order);
    const paren = [sb, k > 1 ? `one of ${k} updates between the epochs` : ""].filter(Boolean).join("; ");
    if (m) return `${m.kind === "reveal" ? "revealed" : "set"} new weights at block ${fmt(m.block)}${paren ? ` (${paren})` : ""}`;
    if (a.kind === "reveal" && a.row_change_block) return `revealed new weights at block ${fmt(a.row_change_block)}${sb ? ` (${sb})` : ""}`;
    if (a.row_change_block) return `set new weights at block ${fmt(a.row_change_block)}`;
    if (s && s.active_E1 && s.active_E2 === false) return "stopped setting weights";
    return "changed its weights";
  };
  const at2 = ` at epoch ${fmt(E2)}`;
  if (["validator_weights", "activity_cutoff", "ghost_commit"].includes(c) && s0) {
    return [`Validator UID ${s0.input[1]} ${act(s0.input[1], s0)}, and your pay ${fell}.`,
      `That validator holds ${pct(s0.stake_share_E2 ?? s0.stake_share_E1)} of active stake. Undoing that one change in the replay of epoch ${fmt(E2)} brings back ${pct(s0.restored)} of your pay${raoGap(res, s0) ? ` (${raoGap(res, s0).short}, rounding: the same u16)` : ""}.`];
  }
  if (c === "self_weight") return [`UID ${uid}'s stored incentive ${fell}${at2}: it was self-weight, not miner pay.`, text];
  if (c === "validator_stake" && s0) return [`Validator UID ${s0.input[1]}'s stake changed, and your pay ${fell}.`,
    `Its share of active stake went ${pct(s0.stake_share_E1)} → ${pct(s0.stake_share_E2)}. Undoing that change in the replay of epoch ${fmt(E2)} brings back ${pct(s0.restored)} of your pay.`];
  if ((c === "validator_weights_set" || c === "mixed") && ms.steps) {
    const ids = ms.steps.map(s => s.input[0] === "row" || s.input[0] === "stake" ? "UID " + s.input[1] : s.input[1]);
    const list = ids.length > 1 ? ids.slice(0, -1).join(", ") + " and " + ids[ids.length - 1] : ids[0];
    const sm = v.set_members, alts = (ms.last_step_alternatives || []).filter(a => a.restored >= 0.9).length;
    const undo = alts && sm ? `Undoing ${sm} brings back ${pct(ms.restored)}: the set is not unique.` : `Validators ${list} changed their weights at or before epoch ${fmt(E2)}; undoing those ${ids.length} changes brings back ${pct(ms.restored)}${ms.restored > 1.0005 ? " (more than the drop)" : ""}.`;
    const one = s0 ? s0.restored || 0 : 0;
    const single = one < NOTHING ? "No single change brings any of it back on its own." : `No single validator explains it: the most one change brings back alone is ${pct(one)}.`;
    return [`${ids.length} validators changed their weights together, and your pay ${fell}.`, `${single} ${undo}`];
  }
  if (c === "hyperparameter" && s0) return [`The subnet changed ${s0.name}, and your pay ${fell}.`,
    `${s0.name} went ${s0.E1} → ${s0.E2}. Undoing that change in the replay of epoch ${fmt(E2)} brings back ${pct(s0.restored)} of your pay.`];
  if (c === "runtime" && s0) return [`A runtime upgrade changed the epoch code, and your pay ${fell}.`,
    `Replaying epoch ${fmt(E2)} with the previous runtime brings back ${pct(s0.restored)} of it.`];
  if (c === "unexplained") {
    const best = Math.max(0, ms.restored || 0), one = Math.max(0, s0 ? s0.restored || 0 : 0);
    const oneTxt = one < NOTHING ? "No single changed input brings any of it back" : `The most one changed input brings back alone is ${pct(one)}`;
    const bestTxt = best < NOTHING ? "no set of up to 8 brings any back either" : `together, the best set of up to 8 brings back ${pct(best)}`;
    return [`Your pay ${fell}${at2}, and no input we tested explains it.`, `${oneTxt}; ${bestTxt}.`];
  }
  if (c === "nobody_weights_you") {
    const top = (ww.top_validators || []).slice(0, 4), share = top.reduce((a, t) => a + t.stake_share, 0);
    const hist = ww.history || {}, k = top.length && hist[String(top[0].uid)] ? hist[String(top[0].uid)].sampled_blocks.length : 0;
    const ns = [...new Set(top.map(t => t.n_weighted))];
    return [`No validator weights UID ${uid}, so it earns nothing.`,
      `The top ${top.length} validators hold ${pct(share)} of active stake and each weight ${ns.length === 1 ? fmt(ns[0]) : fmt(Math.min(...ns)) + "–" + fmt(Math.max(...ns))} other UIDs${k ? `; none had weight on you at any of ${k} sampled blocks` : ", none of them you"}.`];
  }
  if (c === "consensus_clipped") return [`Too little validator stake weights UID ${uid}, so consensus clips its weight to zero.`,
    `Only ${pct(ww.stake_weighting_uid)} of active stake weights UID ${uid}, below the ${pct(ww.kappa)} that consensus needs, so the epoch clips every weight on it to zero.`];
  if (c === "commit_reveal_mask") {
    const m = ww.cr_masked || [], share = m.reduce((a, x) => a + x.stake_share, 0);
    const reg = (res.registered_at != null) ? ` at block ${fmt(res.registered_at)}` : "";
    return [`Validators weight UID ${uid}, but the epoch drops those weights until their older commits are revealed.`,
      `${m.length === 1 ? "A validator" : m.length + " validators"} holding ${pct(share)} of active stake weight UID ${uid}, but each still had a weight commit pending from before you registered${reg}. They count once those older commits are revealed.`];
  }
  if (c === "weights_masked") return [`Validators' weights on UID ${uid} do not count: the epoch masks them.`,
    "They were set before you registered, or come from validators without a permit."];
  return splitText(text);
}
// fallback for a stored text with no structured headline: its first sentence, cut at a clause if still over 30 words
function splitText(t) {
  const m = t.match(/^(.+?[.!?])\s+(?=[A-Z(])(.*)$/s);
  let [h, r] = m ? [m[1], m[2]] : [t, ""];
  if (words(h) > 30) {
    const c = h.slice(0, 200).search(/[:;]\s/);
    if (c > 0 && words(h.slice(0, c)) <= 30) { r = h.slice(c + 1).trim() + (r ? " " + r : ""); h = h.slice(0, c) + "."; r = r[0].toUpperCase() + r.slice(1); }
  }
  return [h, r];
}
const words = s => (s.trim().match(/\S+/g) || []).length;

// pay in alpha, only when the chain gives it exactly (whyweb.pay_alpha): per epoch from the chain's emission, per day at
// that rate (7,200 blocks a day / blocks per epoch)
function alphaLine(a) {
  if (!a) return "";
  const n = x => x >= 100 ? x.toLocaleString("en-US", {maximumFractionDigits: 1}) : x.toLocaleString("en-US", {maximumFractionDigits: 3});
  return `<p class="paychg">Pay in alpha: ${n(a.E1_alpha_per_epoch)} → ${n(a.E2_alpha_per_epoch)} α per epoch (paid on chain) · ${n(a.E1_alpha_per_day)} → ${n(a.E2_alpha_per_day)} α per day at that rate (${fmt(7200)} blocks a day ÷ ${fmt(a.blocks_per_epoch)} per epoch)</p>`;
}

// the first read (shown while the proof runs) gives stake as stored StakeWeight; the proof gives active stake. When both
// were shown and differ, say why right where the proof's number is.
function stakeNote(res) {
  const f = res.first_read || {};
  let first = null, proof = null, who = null;
  if (isVal(res)) {
    first = (f.stored || {}).stake_weight_share; proof = ((res.validator || {}).E2 || {}).stake_share; who = "UID " + res.uid;
  } else {
    const c = f.candidate, s = c && (res.singles || []).find(x => x.input[0] === "row" && x.input[1] === c.uid);
    if (c && s) { first = c.stake_share_E2; proof = s.stake_share_E2; who = "validator UID " + c.uid; }
  }
  if (first == null || proof == null || pct(first) === pct(proof)) return "";
  return `<p class="hint stake-note">Stake: ${who} holds ${pct(proof)} of active stake in this proof; the first read showed ${pct(first)} of stake weight. The first read uses StakeWeight as stored, shared over permitted validators; the proof uses the epoch's active stake, which leaves out validators past the activity cutoff.</p>`;
}

function renderVerdict(res, el, extra = {}) {
  const v = res.verdict || {cls: "unexplained", text: "No verdict."};
  const [head, more] = headline(res);
  const pay = res.pay || {};
  const hk = res.hotkey;
  const t = res.timings || {};
  const took = t.server_wall_s != null ? (t.first_answer_s != null ? `First read in ${t.first_answer_s.toFixed(1)} s, replaced by this proof at ${t.server_wall_s.toFixed(1)} s on this server` : `Answered in ${t.server_wall_s.toFixed(1)} s on this server`) : t.precompute_wall_s != null ? `Precomputed: the first run took ${t.precompute_wall_s.toFixed(0)} s` : "";
  document.title = `SN${res.netuid} UID ${res.uid ?? res.query.who}: ${(SIDE[v.class] || [])[1] || "verdict"} · Yuma Debugger`;
  el.innerHTML = `
    <p class="who"><b>SN${res.netuid} · UID ${esc(res.uid ?? res.query.who)}</b>${hk ? `<span class="mono">${esc(hk)}</span>` : ""}${res.epochs && res.epochs.E2 ? `<span>epoch ${blk(res.epochs.E2)}${agoText(res.epochs.E2) ? " · " + ago(res.epochs.E2) : ""}</span>` : ""}</p>
    ${res.holder_change ? `<p class="err holder">${esc(res.holder_change.text)}</p>` : ""}
    ${sideHtml(v.class, res)}
    <p class="verdict">${esc(head)}</p>${more ? `<p class="detail verdict-more">${esc(more)}</p>` : ""}${v.why_together ? `<p class="detail verdict-more why-together">${esc(v.why_together)}</p>` : ""}
    ${v.what_you_can_do ? `<p class="todo"><b>What you can do:</b> ${esc(v.what_you_can_do)}</p>` : ""}
    ${pay.E1 && pay.E2 ? (isVal(res)
      ? `<p class="paychg">Dividends ${fmt(pay.E1.chain_u16)} → ${fmt(pay.E2.chain_u16)} (u16 of 65,535, on chain)${pay.E1.replay_rao != null && pay.E2.replay_rao != null ? ` · ${fmt(pay.E1.replay_rao)} → ${fmt(pay.E2.replay_rao)} rao validator emission per epoch (replay)` : ""}</p>`
      : `<p class="paychg">Incentive ${fmt(pay.E1.chain_u16)} → ${fmt(pay.E2.chain_u16)} (u16 of 65,535, on chain)${pay.E1.chain_rao != null && pay.E2.chain_rao != null ? ` · ${fmt(pay.E1.chain_rao)} → ${fmt(pay.E2.chain_rao)} rao per epoch` : ""}</p>${alphaLine(res.pay_alpha)}`) : ""}
    ${stakeNote(res)}
    <p class="proof">${engineLine(res)}</p>
    ${took ? `<p class="proof muted">${took}</p>` : ""}
    <div class="actions"><button class="btn quiet" id="copy-md" type="button">Copy as GitHub issue</button><button class="btn quiet" id="open-trace" type="button" aria-controls="trace" aria-expanded="false">Show the trace</button></div>
    ${evidence(res)}${validatorRow(res)}${whoWeights(res)}${chain(res)}${checks(res)}${searchView(res)}
    <h2>Reproduce</h2><pre class="repro">pip install "git+https://github.com/ToukoUrsin/yuma-replay"
${esc(res.reproduce || "")}</pre>
    ${trace(res)}`;
  $("#copy-md").onclick = () => copyIssue(res, $("#copy-md"));
  const tr = $("details.trace");
  if (tr) {
    tr.id = "trace";
    const sync = () => { $("#open-trace").setAttribute("aria-expanded", String(tr.open)); $("#open-trace").textContent = tr.open ? "Hide the trace" : "Show the trace"; };
    $("#open-trace").onclick = () => { tr.open = !tr.open; sync(); if (tr.open) tr.scrollIntoView({behavior: "smooth", block: "start"}); };
    tr.addEventListener("toggle", sync);
  } else $("#open-trace").remove();
  if (location.hash === "#trace" && $("#trace")) { $("#trace").open = true; $("#trace").scrollIntoView(); }
}

// "Copy as GitHub issue": the button itself says "Copied" (and a toast); when the browser refuses the clipboard (a
// headless or embedded tab, no permission) the markdown opens in a box under the buttons, selected, to copy by hand.
async function copyIssue(res, btn) {
  const q = res.epochs && res.epochs.E2 ? "?e=" + res.epochs.E2 : "";
  const url = `/api/why/${res.netuid}/${res.uid}/issue.md${q}`;
  let md;
  try {
    const r = await fetch(url);
    if (!r.ok) throw new Error();
    md = await r.text();
  } catch (_) { toast("Could not load the issue text; open " + url); return; }
  const done = label => {
    btn.textContent = label; btn.classList.add("done");
    clearTimeout(btn._h); btn._h = setTimeout(() => { btn.textContent = "Copy as GitHub issue"; btn.classList.remove("done"); }, 2500);
  };
  try {
    if (!navigator.clipboard || !navigator.clipboard.writeText) throw new Error("no clipboard");
    await navigator.clipboard.writeText(md);
    done("Copied");
    toast("Copied: paste it into a GitHub issue.");
    const old = $("#md-box"); if (old) old.remove();
  } catch (_) {
    let box = $("#md-box");
    if (!box) {
      box = document.createElement("div"); box.id = "md-box"; box.className = "md-box";
      box.innerHTML = `<p class="hint">Your browser did not allow copying here. The issue text is below, selected: copy it with Ctrl+C (⌘C), or open <a href="${url}">the markdown</a>.</p><textarea readonly rows="10" aria-label="GitHub issue markdown"></textarea>`;
      btn.parentElement.after(box);
    }
    const ta = $("textarea", box);
    ta.value = md; ta.focus(); ta.select();
    done("Shown below");
  }
}

// ---------------------------------------------------------------- pages
function askError(err, inp, msg) {
  err.textContent = msg;
  inp.setAttribute("aria-invalid", "true");
  inp.focus();
  // the same message again (a second empty submit) still visibly answers
  if (err.animate) err.animate([{opacity: 0, transform: "translateY(-3px)"}, {opacity: 1, transform: "none"}], {duration: 260});
}

async function frontPage() {
  if (/[?&]netuid=/.test(location.search) || /^#pf=/.test(location.hash)) { location.replace("/replay" + location.search + location.hash); return; }
  const form = $("#ask"), inp = $("#q"), err = $("#err"), ch = $("#choices");
  inp.oninput = () => { inp.removeAttribute("aria-invalid"); };
  form.onsubmit = async ev => {
    ev.preventDefault();
    err.textContent = ""; ch.innerHTML = "";
    const v = inp.value.trim();
    if (!v) return askError(err, inp, "Paste a hotkey, or type a subnet and UID like \"SN34 86\".");
    // the server reads the input (yumareplay/whyask.py): hotkeys with stray spaces, links, "netuid=50 125", "SN34/86", ...
    const btn = $("button", form); btn.disabled = true;
    try {
      const r = await api("/api/lookup?q=" + encodeURIComponent(v));
      const former = r.former || [];
      if (r.go) { location.href = r.go; return; }
      if (r.matches.length === 1 && !former.length) { const m = r.matches[0]; location.href = `/why/${m.netuid}/${m.uid}`; return; }
      const row = (n, u, note) => `<li><a href="/why/${n}/${u}"><span><b>SN${n}</b> UID ${u}</span><span class="muted">${note}</span></a></li>`;
      const drops = m => m.drops.length ? m.drops.length + " recent drop" + (m.drops.length > 1 ? "s" : "") : esc(m.no_drop_text || "no recent drop");
      if (r.coldkey) {
        const us = r.coldkey.uids, cap = 24;
        ch.innerHTML = `<p class="hint">${esc(r.message)}</p>` + us.slice(0, cap).map(x => row(x.netuid, x.uid, esc(short(x.hotkey)))).join("")
          + (us.length > cap ? `<p class="hint">and ${us.length - cap} more UIDs; type one as "SN${us[cap].netuid} ${us[cap].uid}" to open it.</p>` : "");
      } else {
        const lost = former.map(f => row(f.netuid, f.uid, f.hotkey ? "no longer yours: held by " + esc(short(f.hotkey)) + (f.since ? " since block " + fmt(f.since) : "") : "no longer yours")).join("");
        ch.innerHTML = (r.message ? `<p class="hint">${esc(r.message)}</p>` : r.matches.length > 1 ? '<p class="hint">This hotkey holds a UID on several subnets. Pick one:</p>' : "")
          + r.matches.map(m => row(m.netuid, m.uid, drops(m))).join("")
          + (lost && !r.message ? `<p class="hint">${esc(former.map(f => f.text).join(" "))}</p>` : "") + lost;
      }
    } catch (e) { askError(err, inp, e.message); }
    btn.disabled = false;
  };
  try {
    const [d] = await Promise.all([api("/api/drops?limit=40"), loadClock()]);
    const ready = d.drops.filter(x => x.has_verdict).slice(0, 5);
    // verdict-ready drops come first here, so say so: /drops lists the newest ones, which may be younger
    $("#recent-title").textContent = ready.length ? "Recent pay drops with a verdict ready" : "Recent pay drops on finney";
    $("#recent").innerHTML = dropItems(ready.length ? ready : d.drops.slice(0, 5));
    $("#recent-sec").hidden = false;
    $("#drops-count").textContent = fmt(d.total);
    const line = $("#index-line");
    if (line) line.textContent = indexLine(d);
  } catch (_) {}
}

function dropItems(ds) {
  return ds.map(x => `<li><a href="/why/${x.netuid}/${x.uid}?e=${x.E2}">
    <span class="d-who">SN${x.netuid} · UID ${x.uid}</span><span class="d-pay">${fmt(x.u16_E1)} → ${fmt(x.u16_E2)}</span>
    <span class="d-when">${ago(x.E2) || "epoch " + fmt(x.E2)}</span>
    <span class="d-v ${x.has_verdict ? "ready" : ""}">${x.has_verdict ? esc(x.verdict_short || "Verdict ready") : "Open to run the replay"}</span></a></li>`).join("");
}

async function dropsPage() {
  const el = $("#list"), info = $("#info"), f = $("#f");
  const pre = new URLSearchParams(location.search).get("netuid");
  if (pre && !f.value) f.value = pre;
  const load = async () => {
    const n = f.value.trim().replace(/^sn/i, "");
    try {
      const [d] = await Promise.all([api("/api/drops?limit=300" + (n ? "&netuid=" + encodeURIComponent(n) : "")), CLOCK || loadClock()]);
      info.textContent = `${fmt(d.total)} drops on ${d.subnets} subnets, blocks ${fmt(d.first_point)} to ${fmt(d.last_point)}, newest first. ${indexLine(d)} A drop: ${d.rule || "a fall of more than 30% from one epoch to the next, from at least 1,000 u16"} in the stored incentive; same hotkey, not the owner's UID.`;
      el.innerHTML = dropItems(d.drops) || '<li class="muted" style="padding:14px 0">No drops for that subnet in the window.</li>';
    } catch (e) { info.textContent = e.message; }
  };
  f.oninput = () => { clearTimeout(f._h); f._h = setTimeout(load, 250); };
  load();
}

async function whyPage() {
  const m = location.pathname.match(/^\/why\/(\d+)\/(\d+)/);
  const el = $("#out");
  if (!m) { el.innerHTML = '<p class="err">Bad address.</p>'; return; }
  const [n, u] = [+m[1], +m[2]];
  const e = new URLSearchParams(location.search).get("e");
  const q = e ? "?e=" + encodeURIComponent(e) : "";
  try {
    const [r] = await Promise.all([api(`/api/why/${n}/${u}${q}`), CLOCK || loadClock()]);
    if (r.status === "done") { renderVerdict(r.result, el, {bundled: r.result.timings && r.result.timings.server_wall_s == null}); return; }
    const job = r.status === "running" ? r.job : await api(`/api/why/${n}/${u}${q}`, {method: "POST"});
    poll(job, el, n, u);
  } catch (err) {
    el.innerHTML = `<p class="err">${esc(err.message)}</p><p class="hint"><a href="/">Ask about another UID</a></p>`;
  }
}

function firstView(f) {
  if (!f) return "";
  const checks = (f.checks || []).map(c => `<li>${esc(c.text)}</li>`).join("");
  return `<section class="first" aria-label="First read"><p class="first-tag">First read, proof running · ${(+f.elapsed_s).toFixed(1)} s · storage only</p>
    ${(f.lines || []).map(l => `<p class="verdict">${esc(l)}</p>`).join("")}
    ${checks ? `<ul class="first-checks">${checks}</ul>` : ""}
    ${f.stake_note ? `<p class="hint">${esc(f.stake_note)}</p>` : ""}<p class="hint">${esc(f.note || "")}</p></section>`;
}

// one replay runs at a time on this server: say where this question is in line and about how long until it starts
function queueText(job) {
  const k = job.ahead || 1, w = job.wait_s;
  const est = w == null ? "" : w < 60 ? `, about ${Math.max(5, Math.round(w / 5) * 5)} s` : `, about ${Math.round(w / 60)} min`;
  return `In line: number ${k + 1}, ${k} question${k > 1 ? "s" : ""} ahead (one replay runs at a time here)${est} until this one starts. Answers already computed never wait.`;
}

function runView(job, el, n, u) {
  const steps = job.steps || [];
  el.innerHTML = `<div class="run" aria-live="polite"><p class="who"><b>SN${n} · UID ${u}</b></p>${firstView(job.first)}
    <p class="verdict">${job.first ? "Proof running: r" : "R"}erunning the epoch in subtensor's own code. A new question reads about 250 stored values from the public chain archive, which rate-limits heavy use: usually about a minute, sometimes several when the archive is busy.</p>
    <p class="clock">${job.elapsed_s.toFixed(0)} s</p><div class="bar" role="progressbar" aria-label="Steps done"><i style="width:${Math.min(92, 8 + steps.length * 12)}%"></i></div>
    <ol>${job.status === "queued" ? `<li><span class="t">0 s</span>${queueText(job)}</li>` : ""}${steps.map(s => `<li><span class="t">${s.t.toFixed(1)} s</span>${esc(s.text)}</li>`).join("")}</ol></div>`;
}

async function poll(job, el, n, u) {
  runView(job, el, n, u);
  while (job.status === "queued" || job.status === "running") {
    await new Promise(r => setTimeout(r, 1000));
    try { job = await api("/api/job/" + job.id); } catch (e) { el.innerHTML = `<p class="err">${esc(e.message)}</p>`; return; }
    runView(job, el, n, u);
  }
  if (job.status === "error") {
    el.innerHTML = `<p class="who"><b>SN${n} · UID ${u}</b></p><p class="err">The replay stopped: ${esc(job.error)}</p><p class="hint">The public archive sometimes refuses or lacks a block; <a href="${location.pathname + location.search}">try again</a> in a minute.</p>`;
    return;
  }
  const res = job.result;
  if (res.epochs && res.epochs.E2) history.replaceState(null, "", `/why/${n}/${u}?e=${res.epochs.E2}`);
  renderVerdict(res, el);
}
