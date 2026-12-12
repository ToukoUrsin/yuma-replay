"""Render a yuma why result (yumareplay.why) as terminal text (rich), GitHub-issue markdown, or JSON."""
from __future__ import annotations

import json

FENCE = chr(96) * 3


def _fmt(n):
    return "n/a" if n is None else f"{int(n):,}"


def _pct(x):
    return "n/a" if x is None else f"{100 * x:.1f}%"


def _short(hk: str) -> str:
    return hk[:6] + "…" + hk[-4:] if hk and len(hk) > 12 else (hk or "")


def _inp(i) -> str:
    k, v = i
    return {"row": f"weights of UID {v}", "stake": f"stake of UID {v}", "hyper": f"hyperparameter {v}",
            "runtime": f"runtime {v}", "bonds": f"bonds of UID {v}"}.get(k, f"{k} {v}")


def match_line(res: dict) -> str:
    e, m = res.get("engine") or {}, res.get("match") or {}
    if not e:
        return ""
    parts = []
    for lab in ("E2", "E1"):
        c = m.get(lab)
        if not c:
            continue
        blk = (res.get("epochs") or {}).get(lab)
        s = f"{lab} {blk:,}: {c['uids_equal']}/{c['uids']} UIDs equal" if blk else f"{c['uids_equal']}/{c['uids']} UIDs equal"
        if c.get("engine") == "native":
            s += (f", {c['vectors_equal']}/{c['vectors_total']} stored vectors byte-exact, payouts "
                  f"{c.get('payout_uids_equal')}/{c.get('payout_uids')} to the rao")
        if not c.get("exact"):
            s += " (NOT exact: treat the numbers below with care)"
        parts.append(s)
    if m.get("E1") is None and (res.get("epochs") or {}).get("E1"):
        parts.append(f"E1 not replayed natively (no runner for spec {e.get('spec_E1')}); its chain-stored value is used")
    eng = e["label"]
    if e["kind"] == "python" and "FALLBACK" not in eng:
        eng += f" (no native runner for spec {e['spec_E2']})" if not e.get("native_runner_for_spec") else " (forced)"
    if res.get("native_mismatch"):
        eng += " (native replay did not match the chain at E2; fell back)"
    return f"engine: {eng}; verified against chain: " + "; ".join(parts)


def _validator(res: dict) -> bool:
    return res.get("role") == "validator" or (res.get("pay") or {}).get("metric") == "dividends"


def evidence_rows(res: dict, k: int = 8) -> list[dict]:
    """The rows of the counterfactual table. A validator's (dividends) rows carry the input's active stake at E1 and E2
    instead of a weight on the UID: a validator's weight on its own UID is no part of its dividends."""
    out = []
    val = _validator(res)
    for s in (res.get("singles") or [])[:k]:
        if val:
            a, b = s.get("stake_share_E1"), s.get("stake_share_E2")
            stake = (f"{_pct(a)} -> {_pct(b)}" if a is not None and b is not None else _pct(b if b is not None else a)
                     if (a is not None or b is not None) else "")
            out.append({"input": _inp(s["input"]), "hotkey": _short(s.get("hotkey", "")), "stake": stake, "w_on_you": "",
                        "restored": _pct(s["restored"]), "u16": _fmt(s["u16"]), "rao": _fmt(s.get("rao")) if s.get("rao") is not None else ""})
            continue
        out.append({"input": _inp(s["input"]), "hotkey": _short(s.get("hotkey", "")),
                    "stake": _pct(s.get("stake_share_E2")) if s.get("stake_share_E2") is not None else "",
                    "w_on_you": (f"{s['w_uid_E1']:.4f} -> {s['w_uid_E2']:.4f}" if s.get("w_uid_E1") is not None else
                                 (f"{s.get('E1')} -> {s.get('E2')}" if "E1" in s else "")),
                    "restored": _pct(s["restored"]), "u16": _fmt(s["u16"]), "rao": _fmt(s.get("rao")) if s.get("rao") is not None else ""})
    return out


def attrib_lines(res: dict) -> list[str]:
    out = []
    val = _validator(res)
    for a in res.get("attribution") or []:
        if "validator" in a:
            if not a.get("row_change_block"):
                out.append(f"UID {a['validator']}: {a.get('note', 'row unchanged')}")
                continue
            w = a.get("w_on_uid_u16_before_after") or [None, None]
            who = "your own row" if val and a["validator"] == res.get("uid") else f"UID {a['validator']}"
            s = f"{who} ({_short(a['hotkey'])}): row changed at block {a['row_change_block']:,} ({a.get('kind')})"
            if not val and not (a.get("history") or {}).get("changes"):  # a miner is paid by weights on it; a validator by its bonds
                s += f"; its weight on you {w[0]} -> {w[1]} (u16, row sum {a['row_sum_before_after'][0]:,} -> {a['row_sum_before_after'][1]:,})"
            if a.get("extrinsics"):
                s += f"; extrinsic {', '.join(a['extrinsics'])}"
            h = a.get("history")
            if h and h.get("changes"):
                E = res.get("epochs") or {}
                s += (f"; at epoch {E.get('E1', 0):,} its row" + (f" (set at block {h['e1_row_set_at']:,})" if h.get("e1_row_set_at") else "")
                      + (f" gave you {h['e1_w_u16']:,} of {h['e1_row_sum']:,}" if not val else f" summed {h['e1_row_sum']:,}")
                      + "; every update between the epochs: " + ", ".join(
                          f"block {c['block']:,} {c['kind']}" + (f" ({', '.join(c['extrinsics'])})" if c.get("extrinsics") else "")
                          + ("" if val else f" {c['w_u16_before']:,} -> {c['w_u16_after']:,}") for c in h["changes"]))
            ev = sorted({e["event"] for e in a.get("events") or []})
            if ev:
                s += f"; events {', '.join(ev)}"
            cm = a.get("commits_consumed")
            if cm:
                s += "; commits consumed: " + ", ".join(
                    (", ".join(c["extrinsics"]) if c["extrinsics"] else f"block {c['commit_block']:,}") + f" (drand round {c['reveal_round']})" for c in cm)
            g = a.get("ghost_check")
            if g:
                s += f"; {g['text']}"
            out.append(s)
        elif "spec_E1" in a:
            out.append(f"runtime upgrade spec {a['spec_E1']} -> {a['spec_E2']} at block {a['upgrade_block']:,}")
        else:
            s = f"{a['name']}: {a.get('E1')} -> {a.get('E2')}"
            if a.get("change_block"):
                s += f" at block {a['change_block']:,}"
            if a.get("events"):
                s += "; events " + ", ".join(f"{e['module']}.{e['event']} ({e['block']}-{e['xt']})" for e in a["events"])
            out.append(s)
    return out


def top_validator_rows(res: dict) -> list[dict]:
    ww = res.get("who_weights") or {}
    hist = ww.get("history") or {}
    rows = []
    for v in ww.get("top_validators") or []:
        h = hist.get(str(v["uid"]))
        last = ""
        if h:
            last = f"block {h['last_seen']:,}" if h["last_seen"] else f"never ({len(h['sampled_blocks'])} samples)"
        rows.append({"uid": v["uid"], "hotkey": _short(v["hotkey"]), "stake": _pct(v["stake_share"]), "uids_weighted": v["n_weighted"],
                     "w_on_you": f"{v['w_on_uid']:.4f}", "last_weight_to_you": last})
    return rows


# ------------------------------------------------------------------------------------------------ markdown
def to_markdown(res: dict, base_url: str = "{base_url}") -> str:
    v = res.get("verdict") or {}
    L = [f"### yuma why: SN{res['netuid']} UID {res.get('uid', res['query']['who'])}", "", f"**Verdict:** {v.get('text', 'no verdict')}", ""]
    if v.get("why_together"):
        L += [v["why_together"], ""]
    if v.get("what_you_can_do"):
        L += [f"**What you can do:** {v['what_you_can_do']}", ""]
    ml = match_line(res)
    if ml:
        L += [f"*{ml}*", ""]
    pay = res.get("pay") or {}
    if pay.get("E1") and pay.get("metric") == "dividends":
        r = pay.get("replay", {})
        L += [f"Dividends (validator UID): epoch {pay['E1']['block']:,} -> {pay['E2']['block']:,}: chain {_fmt(pay['E1']['chain_u16'])} -> "
              f"{_fmt(pay['E2']['chain_u16'])} u16 of 65,535" + (f" ({_fmt(r.get('E1_rao'))} -> {_fmt(r.get('E2_rao'))} rao validator emission, replay)"
                                                               if r.get("E1_rao") is not None else ""), ""]
    elif pay.get("E1"):
        r = pay.get("replay", {})
        L += [f"Pay: epoch {pay['E1']['block']:,} -> {pay['E2']['block']:,}: chain {_fmt(pay['E1']['chain_u16'])} -> {_fmt(pay['E2']['chain_u16'])} u16"
              + (f", replay {_fmt(r.get('E1_u16'))} -> {_fmt(r.get('E2_u16'))} u16" if r else "")
              + (f" ({_fmt(r.get('E1_rao'))} -> {_fmt(r.get('E2_rao'))} rao)" if r.get("E1_rao") is not None else ""), ""]
    rows = evidence_rows(res)
    if rows and _validator(res):
        L += ["Each row: epoch E2 replayed with only that input set back to its E1 value. Active stake: that validator's share "
              "of active stake at E1 -> E2 (dividends are shared over validators by stake and bonds). Restored: share of the "
              "dividend drop brought back. Dividends: your stored Dividends in that replay, out of 65,535; rao: your validator "
              "emission in that replay.", "",
              "| Input undone | Hotkey | Active stake E1 -> E2 | Restored | Dividends (u16) | rao |", "|---|---|---|---|---|---|"]
        L += [f"| {r['input']} | {r['hotkey']} | {r['stake']} | **{r['restored']}** | {r['u16']} | {r['rao']} |" for r in rows]
        L.append("")
    elif rows:
        L += ["Each row: epoch E2 replayed with only that input set back to its E1 value. Weight on you: share of the validator's row "
              "(normalised). Restored: share of the drop brought back. u16: the stored value out of 65,535.", "",
              "| Input undone | Hotkey | Active stake (E2) | Weight on you E1 -> E2 | Restored | u16 | rao |", "|---|---|---|---|---|---|---|"]
        L += [f"| {r['input']} | {r['hotkey']} | {r['stake']} | {r['w_on_you']} | **{r['restored']}** | {r['u16']} | {r['rao']} |" for r in rows]
        L.append("")
    ms = res.get("minimal_set")
    if ms and ms.get("steps") and len(ms["steps"]) > 1:
        L += ["Greedy set (best first): " + " + ".join(f"{_inp(s['input'])} -> {_pct(s['restored'])}" for s in ms["steps"]), ""]
    al = attrib_lines(res)
    if al:
        L += ["On chain:", ""] + [f"- {a}" for a in al] + [""]
    tv = top_validator_rows(res)
    if tv and not rows:
        L += ["| Validator UID | Hotkey | Active stake | UIDs weighted | Weight on you | Last weight to you |", "|---|---|---|---|---|---|"]
        L += [f"| {r['uid']} | {r['hotkey']} | {r['stake']} | {r['uids_weighted']} | {r['w_on_you']} | {r['last_weight_to_you']} |" for r in tv]
        L.append("")
    L += ["Checks:", ""] + [f"- ({c['code']}) {c['status']}: {c['text']}" for c in res.get("checks") or []] + [""]
    L += ["Reproduce:", "", FENCE, 'pip install "git+https://github.com/ToukoUrsin/yuma-replay"', res.get("reproduce", ""), FENCE, ""]
    link = (res.get("link") or "").replace("{base_url}", base_url)
    L += [f"Full trace: {link}", ""]
    return "\n".join(L)


# ------------------------------------------------------------------------------------------------ terminal
def first_read_terminal(f: dict, console=None) -> None:
    """Phase 1 of `yuma why`: the storage-only first read, printed before the replay starts."""
    from rich.console import Console
    from rich.markup import escape
    from rich.panel import Panel
    con = console or Console()
    marks = {"pass": "ok", "fail": "!!", "info": "--"}
    body = "\n".join([f"{marks.get(c['status'], c['status'])} ({c['code']}) {escape(c['text'])}" for c in f.get("checks") or []]
                     + [escape(x) for x in f.get("lines") or []])
    con.print(Panel(body or "no first read", title=f"yuma why: SN{f['netuid']} UID {f['uid']} - first read, proof running",
                    subtitle=f"{f.get('elapsed_s')} s, storage only", border_style="yellow"))
    con.print(f"[dim]{escape(f.get('note', ''))}[/dim]")


def to_terminal(res: dict, console=None) -> None:
    from rich.console import Console
    from rich.markup import escape
    from rich.panel import Panel
    from rich.table import Table
    con = console or Console()
    v = res.get("verdict") or {}
    con.print(Panel(escape(v.get("text", "no verdict") + ("\n\n" + v["why_together"] if v.get("why_together") else "")
                           + ("\n\nWhat you can do: " + v["what_you_can_do"] if v.get("what_you_can_do") else "")), title=f"yuma why: SN{res['netuid']} UID {res.get('uid', res['query']['who'])}",
                    subtitle=v.get("class", ""), border_style="bold"))
    ml = match_line(res)
    if ml:
        con.print(f"[dim]{escape(ml)}[/dim]")
    pay = res.get("pay") or {}
    if pay.get("E1"):
        r = pay.get("replay", {})
        con.print(f"pay: epoch {pay['E1']['block']:,} -> {pay['E2']['block']:,}: chain {_fmt(pay['E1']['chain_u16'])} -> "
                  f"{_fmt(pay['E2']['chain_u16'])} u16" + (f" ({_fmt(r.get('E1_rao'))} -> {_fmt(r.get('E2_rao'))} rao)" if r.get("E1_rao") is not None else ""))
    rows = evidence_rows(res)
    if rows:
        val = _validator(res)
        t = Table(title="E2 replayed with one input set back to E1", title_justify="left")
        cols = (("input undone", "hotkey", "stake E1 -> E2", "restored", "dividends u16", "rao") if val else
                ("input undone", "hotkey", "stake E2", "weight on you", "restored", "u16", "rao"))
        for c in cols:
            t.add_column(c, justify="left" if c in ("input undone", "hotkey") else "right")
        for r in rows:
            t.add_row(*([r["input"], r["hotkey"], r["stake"], r["restored"], r["u16"], r["rao"]] if val else
                        [r["input"], r["hotkey"], r["stake"], r["w_on_you"], r["restored"], r["u16"], r["rao"]]))
        con.print(t)
    ms = res.get("minimal_set")
    if ms and ms.get("steps") and len(ms["steps"]) > 1:
        con.print("greedy set: " + " + ".join(f"{_inp(s['input'])} -> {_pct(s['restored'])}" for s in ms["steps"]))
    for a in attrib_lines(res):
        con.print(f"on chain: {escape(a)}")
    tv = top_validator_rows(res)
    if tv and not rows:
        t = Table(title="Top validators by active stake", title_justify="left")
        for c in ("UID", "hotkey", "stake", "UIDs weighted", "weight on you", "last weight to you"):
            t.add_column(c)
        for r in tv:
            t.add_row(str(r["uid"]), r["hotkey"], r["stake"], str(r["uids_weighted"]), r["w_on_you"], r["last_weight_to_you"])
        con.print(t)
    for c in res.get("checks") or []:
        mark = {"pass": "[green]ok[/green]", "fail": "[red]!![/red]", "info": "[yellow]--[/yellow]"}.get(c["status"], c["status"])
        con.print(f"{mark} ({c['code']}) {escape(c['text'])}")
    tm = res.get("timings") or {}
    rd = res.get("archive_reads") or {}
    con.print(f"[dim]reproduce: {escape(res.get('reproduce', ''))} | {tm.get('total_s')} s, archive reads live {rd.get('live', 0)}, cached {rd.get('cached', 0)}[/dim]")


def to_json(res: dict) -> str:
    return json.dumps(res, indent=1, default=str)
