"""Offline tests of `yuma why` (yumareplay.why) on five real cases, from a cached archive under tests/fixtures/why/cache.

The cache holds every archive read, native dump and replay output the five questions need, so no test touches the network.
Native cases need the subtensor runner for that runtime (W/native-bin/<tag>/replay-runner, or YUMA_NATIVE_BIN_DIR); they
are skipped when it is missing. With YUMA_WHY_TEST_NO_MEMO=1 the SN34 native test re-runs every replay through the runner.
"""
import os
import shutil
from pathlib import Path

import pytest

from yumareplay import native as N
from yumareplay import why as W
from yumareplay.whydata import Archive, CacheMiss
from yumareplay import verdict as V

FIX = Path(__file__).parent / "fixtures" / "why" / "cache"


@pytest.fixture(scope="module")
def arch(tmp_path_factory):
    if not FIX.exists():
        pytest.skip("why fixture cache missing")
    root = tmp_path_factory.mktemp("whycache")
    shutil.copytree(FIX, root, dirs_exist_ok=True)
    return Archive(root=root, offline=True)


def need_runner(tag):
    if not N.runner_path(tag).exists():
        pytest.skip(f"native runner {tag} not built here")


def ask(arch, netuid, who, frm, to, engine="auto"):
    return W.why(netuid, str(who), frm, to, engine, arch)


def test_sn34_uid86_single_reveal_native(arch):
    need_runner("v499")
    r = ask(arch, 34, 86, 9686000, 9687300)
    assert r["engine"]["kind"] == "native" and r["engine"]["tag_E2"] == "v499"
    assert r["epochs"] == {"E1": 9686593, "E2": 9686953}
    for e in ("E1", "E2"):
        m = r["match"][e]
        assert m["exact"] and m["uids_equal"] == m["uids"] == 256 and m["vectors_equal"] == m["vectors_total"]
    assert r["verdict"]["class"] == "validator_weights"
    ms = r["minimal_set"]
    assert ms["size"] == 1 and ms["steps"][0]["input"] == ["row", 135]
    assert ms["steps"][0]["u16"] == 55704 and ms["restored"] == 1.0
    a = r["attribution"][0]
    assert a["validator"] == 135 and a["row_change_block"] == 9686602 and a["kind"] == "reveal"
    assert [c["commit_block"] for c in a["commits_consumed"]] == [9686295, 9686396, 9686497]
    assert not a["ghost_check"]["is_ghost"]
    assert r["weight_history_reading"]["same_as_replay_top"] is True
    assert "blame" not in r["verdict"]["text"].lower()
    assert "Validator UID 135 (91.3% of active stake) revealed weights at block 9,686,602" in r["verdict"]["text"]


def test_sn34_uid86_python_engine(arch):
    r = ask(arch, 34, 86, 9686000, 9687300, engine="python")
    assert r["engine"]["kind"] == "python"
    assert r["match"]["E2"]["uids_equal"] == r["match"]["E2"]["uids"] == 256
    assert r["minimal_set"]["steps"][0]["input"] == ["row", 135] and r["minimal_set"]["size"] == 1
    assert r["attribution"][0]["row_change_block"] == 9686602


def test_sn17_uid43_needs_two_validators(arch):
    need_runner("v498")
    r = ask(arch, 17, 43, 9654500, 9655000)
    assert r["epochs"]["E2"] == 9654930 and r["match"]["E2"]["exact"]
    assert r["verdict"]["class"] == "validator_weights_set"
    ms = r["minimal_set"]
    assert ms["size"] == 2 and ms["restored"] >= 0.9
    rows = [s["input"][1] for s in ms["steps"]]
    assert rows[0] == 251 and rows[1] in (2, 42, 199, 230)
    # each alone restores nothing
    single = {tuple(s["input"]): s["restored"] for s in r["singles"]}
    assert single[("row", 251)] == 0 and single[("row", rows[1])] == 0
    alts = {a["input"][1] for a in ms["last_step_alternatives"]}
    assert rows[1] not in alts and alts <= {2, 42, 199, 230}


def test_sn9_uid171_five_validators(arch):
    need_runner("v498")
    r = ask(arch, 9, 171, 9679300, 9679800)
    assert r["epochs"] == {"E1": 9679418, "E2": 9679778}
    assert r["match"]["E1"]["exact"] and r["match"]["E2"]["exact"]
    ms = r["minimal_set"]
    assert ms["size"] == 5 and abs(ms["restored"] - 0.988163) < 1e-6
    assert [s["input"][1] for s in ms["steps"]] == [254, 22, 40, 236, 76]
    kinds = {a["validator"]: a["kind"] for a in r["attribution"]}
    assert kinds[22] == "set_weights" and r["attribution"][1]["extrinsics"] == ["9679772-8"]
    # UID 254's hotkey also validates on SN16; its SN16 reveal in the same block must not be attributed here
    assert kinds[254] == "set_weights" and r["attribution"][0]["extrinsics"] == ["9679767-25"]


def test_sn50_uid125_nobody_weights_you(arch):
    need_runner("v502")
    r = ask(arch, 50, 125, None, 9695792)
    assert r["verdict"]["class"] == "nobody_weights_you"
    ww = r["who_weights"]
    assert ww["stake_weighting_uid"] == 0 and ww["validators_weighting_uid"] == []
    assert ww["top_validators"][0]["uid"] == 1 and ww["top_validators"][0]["n_weighted"] == 148
    assert all(not h["weighted_you_at"] for h in ww["history"].values())
    assert r["match"]["E2"]["exact"]


def test_sn83_uid154_consensus_clipped(arch):
    need_runner("v501")
    r = ask(arch, 83, 154, 9694500, 9695184)
    assert r["verdict"]["class"] == "consensus_clipped"
    ww = r["who_weights"]
    assert ww["validators_weighting_uid"] == [233] and ww["consensus_uid"] == 0
    assert ww["src"]["clipped"].startswith("run_epoch.rs:") and ww["src"]["consensus"].startswith("run_epoch.rs:")
    assert "run_epoch.rs:" in r["verdict"]["text"]


def test_outputs_markdown_and_json(arch):
    need_runner("v499")
    r = ask(arch, 34, 86, 9686000, 9687300)
    md = V.to_markdown(r, "https://example.test")
    assert "https://example.test/why/34/86?e=9686953" in md
    assert "yuma why 86 --netuid 34 --from 9686000 --to 9687300" in md
    assert "256/256" in md
    j = V.to_json(r)
    assert '"schema": "yuma-why/1"' in j


def test_offline_cache_miss_is_explicit(arch):
    with pytest.raises(CacheMiss):
        arch.storage("Kappa", [34], 1)


@pytest.mark.skipif(not os.environ.get("YUMA_WHY_TEST_NO_MEMO"), reason="set YUMA_WHY_TEST_NO_MEMO=1 to re-run replays")
def test_sn34_native_replays_without_memo(arch, monkeypatch):
    need_runner("v499")
    monkeypatch.setenv("YUMA_WHY_NO_MEMO", "1")
    r = ask(arch, 34, 86, 9686000, 9687300)
    assert r["match"]["E2"]["exact"] and r["minimal_set"]["steps"][0]["u16"] == 55704



# ------------------------------------------------------------------------- drop search (12 Dec): the whole window
def _scan_arch(tmp_path, values, hosted=None):
    """An offline Archive whose chain has epochs every 360 blocks from 1,000 with these stored Incentive values (UID 3)."""
    from yumareplay.whydata import Archive
    a = Archive(root=tmp_path, offline=True)
    eps = [1000 + 360 * i for i in range(len(values))]
    val = dict(zip(eps, values))
    a.last_epoch = lambda n, b: max(e for e in eps if e <= b)
    a.storage = lambda item, params, b: 360 if item == "Tempo" else None
    a.incentive = lambda n, b: [0, 0, 0, val[a.last_epoch(n, b)]]
    if hosted is not None:
        a.index_url = "http://index.test"
        a._hosted[(7, 3)] = {"blocks": eps, "u16": hosted, "seen_until": eps[-1] + 100, "tempo": 360}
    return a, eps


def test_scan_finds_the_drop_inside_the_window(tmp_path):
    # SN2 UID 126's shape: 682 at the start, 4,096 at the end, and a 12,287 -> 5,320 fall in between
    vals = [682, 3000, 12287, 5320, 5000, 4096]
    a, eps = _scan_arch(tmp_path, vals)
    w = W.Why(7, "3", arch=a)
    ep, bis = w.bisect(3, eps[0] + 10, eps[-1] + 50)
    assert ep == (eps[2], eps[3]) and bis["drop"]["u16_E1"] == 12287 and bis["drop"]["u16_E2"] == 5320
    assert bis["method"] == "scan" and bis["n_probes"] == len(vals) and bis["archive_reads"] == len(vals)
    assert [p[1] for p in bis["probes"]] == vals
    assert any(c["code"] == "d" and "the drop is at epoch 2,080: 12,287 -> 5,320 u16, the newest drop (a fall of more than 30%" in c["text"] for c in w.res["checks"])


def test_scan_reports_no_drop_honestly(tmp_path):
    a, eps = _scan_arch(tmp_path, [100, 200, 300, 295])
    w = W.Why(7, "3", arch=a)
    ep, bis = w.bisect(3, eps[0], eps[-1])
    assert ep is None and bis["falls"] == [] and f"no drop ({W.DROP_RULE})" in bis["text"]
    assert "its largest fall was 300 -> 295 u16" in bis["text"]

def test_hosted_index_answers_then_archive_confirms(tmp_path):
    vals = [682, 3000, 12287, 5320, 5000, 4096]
    a, eps = _scan_arch(tmp_path, vals, hosted=vals)
    ep, bis = W.Why(7, "3", arch=a).bisect(3, eps[0] + 10, eps[-1] + 50)
    assert ep == (eps[2], eps[3]) and bis["index_reads"] == len(vals) and bis["archive_reads"] == 0
    # a hosted index that disagrees with the archive is dropped and every epoch read again
    bad = [682, 3000, 30000, 100, 5000, 4096]
    a, eps = _scan_arch(tmp_path / "b", vals, hosted=bad)
    w = W.Why(7, "3", arch=a)
    ep, bis = w.bisect(3, eps[0] + 10, eps[-1] + 50)
    assert ep == (eps[2], eps[3]) and bis["index_reads"] == 0 and a.index_url is None
    assert any("disagreed with the archive" in c["text"] for c in w.res["checks"])


def test_cli_uses_the_hosted_index_unless_told_not_to(monkeypatch):
    from yumareplay import whycli, whydata, why
    seen = []

    class Stop(Exception):
        pass

    def fake_archive(*a, **kw):
        seen.append(kw)
        raise Stop
    monkeypatch.setattr(whydata, "Archive", fake_archive)
    for extra in ([], ["--no-index"]):
        with pytest.raises(Stop):
            whycli.main(["why", "126", "--netuid", "2", "--base-url", "https://x.test", *extra])
    assert seen == [{"index_url": "https://x.test"}, {"index_url": None}]


def test_newest_major_drop_wins_over_a_larger_older_one():
    # SN2 UID 126 in the index: 16,369 -> 0 at 9,693,105, 12,286 -> 0 at 9,694,545, 12,287 -> 5,320 at 9,695,985
    pts = [[9692745, 16369], [9693105, 0], [9693825, 12126], [9694185, 12286], [9694545, 0], [9695625, 12287], [9695985, 5320]]
    f = W._falls(pts, W.MIN_REL_DROP)
    assert f[0]["to_block"] == 9695985 and f[0]["major"] and len(f) == 3
    # no fall of more than 30% from >= 1,000: no drop (one rule), and the largest fall is only named
    pts = [[1, 900], [2, 100], [3, 5000], [4, 4000]]
    assert W._falls(pts) == []
    assert W.largest_fall(pts)["to_block"] == 4


# ---- build 13: a pinned epoch is not a search; validators by permit and stake; why a set takes several inputs
def test_pinned_epoch_reads_two_epochs_and_says_so(arch):
    """--epoch (the page's ?e=) reads the pinned epoch and the one before it, calls that "pinned", never a search, and
    the reproduce command pins the same epoch."""
    need_runner("v499")
    r = W.why(34, "86", arch=arch, pin=9686953)
    b = r["bisect"]
    assert b["method"] == "pinned" and b["n_probes"] == 2 and b["probes"] == [[9686593, 55704], [9686953, 0]]
    assert b["text"].startswith("Epoch 9,686,953 pinned by --epoch: stored incentive 55,704 -> 0 u16")
    assert "No search was run" in b["text"] and "search" not in b["text"].split("No search was run")[0]
    d = [c for c in r["checks"] if c["code"] == "d"]
    assert len(d) == 1 and d[0]["text"] == b["text"]
    assert r["reproduce"] == "yuma why 86 --netuid 34 --epoch 9686953"
    assert r["query"]["epoch"] == 9686953 and r["query"]["from"] is None
    assert r["epochs"] == {"E1": 9686593, "E2": 9686953} and r["verdict"]["class"] == "validator_weights"


def test_pinned_set_explains_the_kappa_crossing(arch):
    """SN17 UID 43: two reveals, 0% each alone, 100% together. The verdict says why in plain words from the replay's
    own numbers: the stake still weighting UID 43 is under kappa; the two validators' stake lifts it over."""
    need_runner("v498")
    r = W.why(17, "43", arch=arch, pin=9654930)
    wt = r["verdict"]["why_together"]
    assert "100.0% of active stake weighted UID 43 at epoch 9,654,570 and 6.1% at 9,654,930; kappa is 50.0%" in wt
    assert "(run_epoch.rs:1012)" in wt and "The stake weighting it fell below kappa" in wt
    assert "(UID 251 and UID 42: 57.1%)" in wt and "no one of them alone does" in wt


# ---- build 15
def test_sn17_uid43_set_is_not_unique_and_says_so(arch):
    """Fix 3: the smallest set is not unique (UID 42 can be swapped for 199, 2 or 230). The verdict, the page's
    list line and the issue name every interchangeable member, and frame the drop as stake falling under kappa."""
    need_runner("v498")
    from yumareplay import whyweb as WW
    r = W.why(17, "43", arch=arch, pin=9654930)
    assert W.set_members(r) == "UID 251 plus any one of UID 42, 199, 2 or 230"
    wt = r["verdict"]["why_together"]
    assert "undoing UID 251 plus any one of UID 42, 199, 2 or 230 lifts it back over" in wt
    assert r["who_weights_E1"]["stake_weighting_uid"] > 0.99   # every validator weighted UID 43 at E1
    p = WW.present(r)
    assert p["verdict"]["set_members"] == "UID 251 plus any one of UID 42, 199, 2 or 230"
    line = WW.short_line(p)
    assert line == ("100% → 6.1% of active stake weighted UID 43; kappa is 50%. Undoing UID 251 plus any one of UID 42, "
                    "199, 2 or 230 lifts it back over.")
    md = V.to_markdown(p, "https://x")
    assert "any one of UID 42, 199, 2 or 230" in md and "**What you can do:**" in md
    js = (Path(W.__file__).parents[1] / "static" / "why" / "why.js").read_text()
    assert "in place of" in js and "the set is not unique" in js


def test_sn50_uid38_on_chain_traces_every_update(arch):
    """Fix 2: the table credits validator UID 1 with 0.087 -> 0.024 of its row on UID 38. Its row changed four times
    between the epochs (set_weights at 9,706,779 moved 20,052 -> 5,723 raw; 9,707,083 only 5,723 -> 5,694): the On
    chain section lists every update, and its first "before" and last "after" are the table's E1 and E2 values."""
    need_runner("v502")
    r = W.why(50, "38", arch=arch, pin=9707097)
    assert r["epochs"] == {"E1": 9706737, "E2": 9707097}
    by = {a["validator"]: a for a in r["attribution"] if a.get("validator") is not None}
    h = by[1]["history"]
    assert [c["block"] for c in h["changes"]] == [9706779, 9706881, 9706982, 9707083]
    assert [(c["w_u16_before"], c["w_u16_after"]) for c in h["changes"]] == [(20052, 5723), (5723, 5723), (5723, 5723), (5723, 5694)]
    assert h["e1_row_set_at"] == 9706678 and h["changes"][0]["extrinsics"] == ["9706779-11"]
    assert by[1]["moved_at"]["block"] == 9706779
    assert "set weights at block 9,706,779 (extrinsic 9706779-11; update 1 of 4 between the epochs)" in r["verdict"]["text"]
    # every table row is traced, and the trace agrees with the table
    for s in W.table_rows(r["singles"], r["minimal_set"]):
        a = by[s["input"][1]]["history"]
        assert a["e1_w_u16"] == s["w_uid_u16_E1"] and a["e2_w_u16"] == s["w_uid_u16_E2"]
        assert a["changes"][0]["w_u16_before"] == a["e1_w_u16"] and a["changes"][-1]["w_u16_after"] == a["e2_w_u16"]
        assert abs(a["e1_w_u16"] / a["e1_row_sum"] - s["w_uid_E1"]) < 1e-9
    md = V.to_markdown(r, "https://x")
    assert "every update between the epochs: block 9,706,779 set_weights (9706779-11) 20,052 -> 5,723" in md


def test_sn73_uid58_permit_holder_gets_its_incentive_drop_explained(arch):
    """Fix 1: SN73 UID 58 holds a validator permit (inactive, no stake, no dividends) and its stored Incentive fell
    65,535 -> 0 at epoch 9,707,074. The answer explains that incentive drop, not "dividends never fell"."""
    need_runner("v502")
    # the default window the staging page asked (the head sees permit, no incentive, no dividends: a validator)
    r = W.why(73, "58", 9656907, 9707307, "auto", arch)
    assert r["role"] == "miner" and r["role_facts"]["routed"] == "incentive_drop" and r["role_facts"]["permit"]
    assert r["role_facts"]["dividends_search"]["n_probes"] == 141 and r["role_facts"]["dividends_search"]["u16_to"] == 0
    assert r["epochs"] == {"E1": 9706714, "E2": 9707074}
    assert r["pay"]["E1"]["chain_u16"] == 65535 and r["pay"]["E2"]["chain_u16"] == 0
    assert r["verdict"]["class"] == "validator_weights" and r["singles"][0]["input"] == ["row", 0]
    role = [c for c in r["checks"] if c["code"] == "role"]
    assert len(role) == 1 and "holds a validator permit, but its dividends did not drop (0 -> 0 u16 over the searched blocks)" in role[0]["text"]
    d = [c for c in r["checks"] if c["code"] == "d"]
    assert len(d) == 1 and "stored incentive read at 141 epochs" in d[0]["text"] and "65,535 -> 0 u16" in d[0]["text"]
    assert "dividends" not in r["verdict"]["text"]
    # the /drops link (?e=) pins the epoch: the same incentive answer
    p = W.why(73, "58", arch=arch, pin=9707074)
    assert p["role"] == "miner" and p["verdict"]["class"] == "validator_weights" and p["singles"][0]["input"] == ["row", 0]


def test_validator_with_no_dividend_drop_keeps_the_validator_question(arch):
    """A real dividends answer is not rerouted: SN64 UID 252 has no dividends drop and no incentive drop."""
    need_runner("v502")
    r = W.why(64, "252", 9645976, 9696376, "auto", arch)
    assert r["role"] == "validator" and "routed" not in r.get("role_facts", {})
    assert len([c for c in r["checks"] if c["code"] == "d"]) == 1


def test_pin_text_never_calls_two_epochs_a_search():
    t = W.pin_text(100, 460, 5000, 4900, "dividends", "link")
    assert t.startswith("Epoch 460 pinned by the link (?e=): stored dividends 5,000 -> 4,900 u16 from epoch 100 to 460")
    assert f"a fall of 2.0%: smaller than a drop ({W.DROP_RULE})" in t and "without ?e= the page searches the last ~7 days" in t
    assert "epochs read" not in t and "Searched" not in t


def test_role_rule_permit_and_material_stake_make_a_validator():
    """SN7 UID 0 (permit, 61.6% of stake weight) earned incentive only from its own weight row: it is a validator, asked
    about its dividends, not told "your pay fell to zero"."""
    assert W.role_rule(True, 0.616, 0, 65535) == "validator"
    assert W.role_rule(True, None, 0, 0) == "validator"            # permit, no incentive: validator
    assert W.role_rule(False, 0.0, 120, 40) == "validator"         # more dividends than incentive
    assert W.role_rule(True, 0.004, 0, 5000) == "miner"            # a permit on a sliver of stake: still a miner
    assert W.role_rule(False, 0.0, 0, 5000) == "miner"



# ---- build 16
def test_cli_md_and_json_print_only_their_payload(arch, monkeypatch, capfd):
    """Fix 9: `yuma why ... --md` prints only the markdown on stdout and --json only the JSON; anything else written
    during the run (progress lines, a library's print, a write to file descriptor 1) goes to stderr."""
    need_runner("v498")
    import json
    from yumareplay import whycli
    monkeypatch.setenv("YUMA_WHY_CACHE", str(arch.root))
    orig = W.Why.identity

    def noisy(self):
        print('{"progress": "print"}')
        os.write(1, b'{"progress": "fd"}\n')
        return orig(self)
    monkeypatch.setattr(W.Why, "identity", noisy)
    base = ["why", "43", "--netuid", "17", "--epoch", "9654930", "--offline"]
    assert whycli.main(base + ["--md"]) == 0
    out, err = capfd.readouterr()
    assert out.startswith("### yuma why: SN17 UID 43") and "progress" not in out
    assert '{"progress": "print"}' in err and '{"progress": "fd"}' in err
    assert whycli.main(base + ["--json"]) == 0
    out, err = capfd.readouterr()
    assert json.loads(out)["uid"] == 43 and '{"progress": "fd"}' in err
