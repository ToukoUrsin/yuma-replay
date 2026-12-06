"""History names the validator whose weight moved, and says when epochs in between were not recorded."""
import copy
import json
from pathlib import Path

from yumareplay import explain, yuma

ROOT = Path(__file__).resolve().parents[1]


def test_history_marks_unrecorded_epochs_between():
    x1 = yuma.EpochInputs.from_dict(json.loads((ROOT / "data/epochs/13.json").read_text()))
    r = yuma.run_epoch(x1)
    uid = int(r.incentive_u16.argmax())
    tempo = int(x1.meta.get("tempo") or 360)
    x0 = copy.deepcopy(x1)
    x0.block = x1.block - 5 * tempo   # five epochs back, none recorded in between
    v = max((v for v in x0.weights if r.stake[v] > 0 and x0.weights[v].get(uid)), key=lambda v: r.stake[v])
    x0.weights[v] = {u: w for u, w in x0.weights[v].items() if u != uid} or {uid: 1.0}
    h = explain.history([x0, x1], uid)
    c = h["change"]
    assert c is not None and c["validator"] == v and c["epochs_apart"] == 5 and c["unrecorded"] == 4
