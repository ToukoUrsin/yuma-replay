"""Bit-exact u16 agreement, history across epochs, the validator view and kappa what-ifs, on bundled data."""
import json, subprocess, sys
from pathlib import Path

from fastapi.testclient import TestClient

from yumareplay import explain, yuma
from yumareplay.web import app, store

ROOT = Path(__file__).resolve().parents[1]
c = TestClient(app)


def test_sn18_bit_exact_all_epochs():
    for x in store.history(18):
        assert (yuma.run_epoch(x).incentive_u16 == yuma.chain_u16(x)).all(), x.block


def test_history_names_the_validator_that_moved():
    h = c.get("/api/history", params={"netuid": 18, "uid": "106"}).json()
    eps = h["epochs"]
    assert len(eps) >= 2 and all(e["exact"] for e in eps)
    assert eps[-2]["incentive"] > 0.3 and eps[-1]["incentive"] == 0
    assert h["change"]["validator"] == 84 and h["change"]["weight_to"] == 0


def test_validator_view():
    d = c.get("/api/explain", params={"netuid": 18, "uid": "84"}).json()
    assert d["is_validator"] and 0 <= d["vtrust"] <= 1 and d["own_weights"]
    assert all(o["kept"] <= o["weight"] + 1e-12 for o in d["own_weights"])


def test_kappa_whatif_and_range():
    r = c.get("/api/whatif", params={"netuid": 18, "uid": "106", "kappa": 0.3}).json()
    assert {"before", "after", "earning_before", "earning_after"} <= set(r)
    assert c.get("/api/whatif", params={"netuid": 18, "uid": "106", "kappa": 1.5}).status_code == 422


def _cli(*args):
    return subprocess.run([sys.executable, "-m", "yumareplay.cli", *args], cwd=ROOT, capture_output=True, text=True)


def test_cli_errors_are_one_line():
    r = _cli("--offline", "data/epochs/18.json", "explain", "19", "1")
    assert r.returncode == 1 and "holds subnet 18, not subnet 19" in r.stderr and "Traceback" not in r.stderr
    r = _cli("--offline", "missing.json", "explain", "18", "1")
    assert r.returncode == 1 and "no such file" in r.stderr
    r = _cli("--offline", "data/epochs/18.json", "whatif", "18", "106", "--validator", "84", "--weight", "2")
    assert r.returncode == 1 and "between 0 and 1" in r.stderr


def test_cli_check_reports_exact():
    r = _cli("--offline", "data/epochs/18.json", "check", "18")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "incentive 257/257, dividends 257/257, consensus 257/257" in r.stdout and "PASS" in r.stdout


def test_cli_check_fails_on_any_difference():
    # SN45's incentive replay is a few units off on 16 UIDs: strict check must fail, a loose bound passes
    r = _cli("--offline", "data/epochs/45.json", "check", "45")
    assert r.returncode == 1 and "FAIL" in r.stdout
    assert _cli("--offline", "data/epochs/45.json", "check", "45", "--max-units", "10").returncode == 0


def test_cli_rejects_non_hotkey_and_prices_whatif():
    r = _cli("--offline", "data/epochs/18.json", "explain", "18", "abc")
    assert r.returncode == 1 and "neither a UID" in r.stderr
    r = _cli("--offline", "data/epochs/18.json", "whatif", "18", "106", "--validator", "84", "--weight", "0.37")
    assert r.returncode == 0 and "α per epoch" in r.stdout
