"""Pre-flight on a recorded epoch (SN13, validator UID 3 gave 30% of its row to a miner with zero consensus)."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from yumareplay import bonds, preflight as pf, yuma

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def sn13():
    x = yuma.EpochInputs.from_dict(json.loads((ROOT / "data/epochs/13.json").read_text()))
    b = bonds.BondInputs.load(ROOT / "data/bonds/13.json.gz")
    return x, (b if b.block == x.block else None)


def test_current_row_matches_replay(sn13):
    x, b = sn13
    out = pf.preflight(x, b, 3, None)
    r = yuma.run_epoch(x)
    assert out["vtrust_after"] == out["vtrust_before"] == round(float(r.Wc[3].sum()), 6)
    assert abs(out["clipped_share"] - 0.30) < 0.01
    assert out["clipped"][0]["uid"] == 72 and out["clipped"][0]["kept"] == 0
    assert out["miners_moved"] == 0 and out["pass"]


def test_dropping_the_clipped_miner_restores_trust(sn13):
    x, b = sn13
    # moving the 30% from miner 72 (consensus 0) to the miner the other validators back next lifts validator trust
    c = yuma.run_epoch(x).consensus
    rest = [int(u) for u in range(x.n) if c[u] > 0 and u not in (72, 162)]
    row = {162: 0.7, **{u: 0.3 / len(rest) for u in rest}}
    out = pf.preflight(x, b, 3, row, min_vtrust=0.9)
    assert out["vtrust_after"] > out["vtrust_before"] + 0.2 and out["pass"]
    assert out["clipped_share"] < 0.1


def test_bad_row_is_blocked(sn13):
    x, b = sn13
    out = pf.preflight(x, b, 3, {10: 1.0}, max_drop=0.05)
    assert not out["pass"] and "falls by" in out["fails"][0]
    assert out["vtrust_after"] < 0.05


def test_quantise_is_max_upscaled():
    assert pf.quantise({1: 0.5, 2: 0.25, 3: 0}) == {1: 65535.0, 2: 32768.0}


def test_errors(sn13):
    x, b = sn13
    with pytest.raises(ValueError):
        pf.preflight(x, b, 3, {99999: 1.0})
    with pytest.raises(ValueError):
        pf.preflight(x, b, 3, {5: 0.0})


def test_cli_exit_codes():
    base = [sys.executable, "-m", "yumareplay.cli", "--offline", str(ROOT / "data/epochs/13.json"), "preflight", "13", "3"]
    ok = subprocess.run(base + ["--max-clipped", "0.5"], capture_output=True, text=True)
    assert ok.returncode == 0 and "PASS" in ok.stdout
    bad = subprocess.run(base + ["--weights", '{"10": 1}', "--max-drop", "0.05"], capture_output=True, text=True)
    assert bad.returncode == 1 and "FAIL" in bad.stdout


def test_forecast_on_commit_reveal_is_the_last_stored_value(sn13):
    import copy
    x, b = copy.deepcopy(sn13[0]), sn13[1]
    x.meta["vtrust_last"] = [0.5] * x.n
    out = pf.preflight(x, b, 3, None)
    assert out["commit_reveal"] and out["forecast_basis"] == "last_stored" and out["forecast"] == 0.5
    x.meta["commit_reveal"] = False
    out = pf.preflight(x, b, 3, None)
    assert out["forecast_basis"] == "replay" and out["forecast"] == out["vtrust_after"]


def test_watch_once_alerts_and_posts(tmp_path):
    import http.server, threading
    got = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200); self.end_headers()

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.handle_request, daemon=True).start()
    base = [sys.executable, "-m", "yumareplay.cli", "--offline", str(ROOT / "data/epochs/13.json"), "watch", "13", "3", "--once"]
    alert = subprocess.run(base + ["--min-vtrust", "0.9", "--webhook", f"http://127.0.0.1:{srv.server_port}/"], capture_output=True, text=True)
    assert alert.returncode == 1 and "ALERT" in alert.stdout
    assert got and got[0]["report"]["validator"] == 3 and "below 0.9" in got[0]["text"]
    ok = subprocess.run(base + ["--min-vtrust", "0.5"], capture_output=True, text=True)
    assert ok.returncode == 0 and "- ok" in ok.stdout


def test_range_spans_replay_and_last_stored(sn13):
    x, b = sn13
    out = pf.preflight(x, b, 3, {10: 1.0})
    lo, hi = out["range"]
    assert lo <= out["vtrust_after"] and hi >= out.get("vtrust_last", out["vtrust_before"])


def test_rejects_bad_weights_and_self_only_rows(sn13):
    x, b = sn13
    for spec in ("200:-1,10:1", "200:NaN,10:1", '{"10": Infinity}'):
        with pytest.raises(ValueError):
            pf.parse_row(spec)
    with pytest.raises(ValueError, match="Nothing in this row would count"):
        pf.preflight(x, b, 3, {3: 1.0})   # only itself: the chain masks it


def test_stale_validator_is_explained_and_can_send_a_new_row(sn13):
    import copy
    x, b = copy.deepcopy(sn13[0]), sn13[1]
    x.last_update[3] = int(x.block) - int(x.activity_cutoff) - 10   # its weights will be too old at the next epoch
    with pytest.raises(ValueError, match="activity cutoff"):
        pf.preflight(x, b, 3, None)
    out = pf.preflight(x, b, 3, {162: 0.7, 72: 0.3})
    assert "before_note" in out and out["vtrust_before"] > 0


def test_validator_targets_are_named(sn13):
    x, b = sn13
    out = pf.preflight(x, b, 3, None)
    r = yuma.run_epoch(x)
    assert out["validator_targets"] == sorted(int(u) for u in x.weights[3] if r.stake[int(u)] > 0)
