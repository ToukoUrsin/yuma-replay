"""yuma diff: offline pipeline test with two fake runners (same input/output protocol as the real harness)."""
import json
import stat
import sys
from pathlib import Path

from yumareplay import diff, native

HK = ["11" * 32, "22" * 32, "33" * 32]


def u16vec(xs):
    return (native.enc_compact(len(xs)) + b"".join(x.to_bytes(2, "little") for x in xs)).hex()


def fake_runner(path: Path, inc, div, emit, event):
    out = [f"OUT Incentive[35] {u16vec(inc)}", f"OUT Dividends {u16vec(div)}"]
    out += [f"EMIT {h} {s} {v}" for h, (s, v) in zip(HK, emit)]
    out += [f"EVENT IncentiveAlphaEmittedToMiners NetUidStorageIndex(35) {','.join(map(str, event))}"]
    path.write_text(f"#!{sys.executable}\n"
                    "import os\n"
                    f"open(os.environ['REPLAY_OUTPUT'], 'w').write('epoch_us 1000\\n' + {json.dumps(chr(10).join(out) + chr(10))})\n")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def dump():
    return {"format": "yuma-native-dump/1", "netuid": 35, "epoch_block": 100, "spec_E-1": 501, "mech_idx": [35],
            "flags": {"yuma3": True, "liquid_alpha": False, "commit_reveal": True, "mech_count": 1, "n": 3},
            "budgets": {"miner": 1000, "local": 500, "root": 0}, "hotkeys": HK, "kv": {"aa": "01"},
            "out_keys": {"Incentive[35]": "0x01", "Dividends": "0x02"}, "outp_prefixes": {},
            "chain_at_E": {"Incentive[35]": u16vec([65535, 0, 0]), "Dividends": u16vec([0, 65535, 0])},
            "chain_maps_at_E": {}, "chain_miner_events": {"35": [990, 0, 0]}, "items": {}}


def test_diff_epoch_and_markdown(tmp_path):
    base = fake_runner(tmp_path / "base", [65535, 0, 0], [0, 65535, 0], [(990, 0), (0, 500), (0, 0)], [990, 0, 0])
    head = fake_runner(tmp_path / "head", [65535, 0, 0], [0, 65535, 0], [(1000, 0), (0, 500), (0, 0)], [1000, 0, 0])
    r = diff.diff_epoch(dump(), base, head)
    assert r["base_matches_chain"] and not r["head_matches_chain"]
    assert (r["uids_changed"], r["payout_changed"], r["incentive_changed"]) == (1, 1, 0)
    assert (r["max_uid"], r["max_uid_change_rao"], r["miners_change_rao"], r["validators_change_rao"]) == (0, 10, 10, 0)
    assert r["paid_rao"]["base"]["miners"] == 990 and r["paid_rao"]["head"]["miners"] == 1000
    rep = {"base": {"label": "v1"}, "head": {"label": "v2"}, "summary": diff.summarize([r]), "epochs": [r]}
    md = diff.to_markdown(rep)
    assert "**1 of 3 UID-epochs change** on 1 of 1 subnets" in md and "+10 rao" in md
    same = diff.diff_epoch(dump(), base, base)
    assert same["uids_changed"] == 0 and same["total_change_rao"] == 0
    assert "No UID's incentive" in diff.to_markdown({"base": {"label": "a"}, "head": {"label": "b"},
                                                     "summary": diff.summarize([same]), "epochs": [same]})


def test_cli_offline(tmp_path, capsys):
    base = fake_runner(tmp_path / "base", [65535, 0, 0], [0, 65535, 0], [(990, 0), (0, 500), (0, 0)], [990, 0, 0])
    pack = tmp_path / "pack"; pack.mkdir()
    native.save(dump(), pack / "35_100.json.gz")
    rc = diff.main(["--base-runner", str(base), "--head-runner", str(base), "--inputs", str(pack), "--subnets", "35",
                    "--offline", "--cache", str(tmp_path / "c"), "--json", str(tmp_path / "r.json"), "--md", str(tmp_path / "r.md"),
                    "--fail-on-change"])
    assert rc == 0
    rep = json.loads((tmp_path / "r.json").read_text())
    assert rep["summary"]["epochs"] == 1 and rep["summary"]["uid_epochs_changed"] == 0
    assert diff._subnets("default")[:3] == [1, 2, 4] and len(diff._subnets("default")) >= 20
    assert diff._subnets("1-3,30") == [1, 2, 3, 30] and diff._at("30:9_695_237") == (30, 9695237)
