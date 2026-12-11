"""Offline tests of the native-engine wrapper (no chain, no runner needed). A live replay test runs only when a
dump and runner are given through YUMA_NATIVE_TEST_DUMP / YUMA_NATIVE_TEST_BIN."""
import os

import pytest

from yumareplay import native as N


def test_compact_roundtrip():
    for n in (0, 1, 63, 64, 255, 16383, 16384, 2 ** 30 - 1, 2 ** 30, 2 ** 40):
        b = N.enc_compact(n)
        assert N.compact(b) == (n, len(b))


def test_drop_commits_from():
    # VecDeque<(AccountId, commit_block, BoundedVec<u8>, round)>: entries committed at or after the block are dropped
    ent = lambda b, payload: bytes(32) + b.to_bytes(8, "little") + N.enc_compact(len(payload)) + payload + (7).to_bytes(8, "little")
    v = N.enc_compact(3) + ent(100, b"ab") + ent(105, b"x" * 70) + ent(110, b"")
    assert N.drop_commits_from(v, 105) == (N.enc_compact(1) + ent(100, b"ab")).hex()
    assert N.drop_commits_from(v, 111) == v.hex()
    assert N.drop_commits_from(v, 100) is None


def test_vec_and_pairs():
    h = (N.enc_compact(3) + b"".join(x.to_bytes(2, "little") for x in (1, 65535, 7))).hex()
    assert N.vec(h, 2) == [1, 65535, 7]
    row = [(0, 100), (5, 65535)]
    assert N.pairs(N.enc_pairs(row)) == row
    assert N.vec("", 2) == []


def test_xxh64_known_values():
    # reference values of xxh64 with seed 0
    assert N.xxh64(b"") == 0xEF46DB3751D8E999
    assert N.xxh64(b"a") == 0xD24EC4F1A98C6E5B
    assert N.xxh64(b"abc") == 0x44BC2CF5AD770999
    # twox128("System") starts with xxh64(seed 0), as in every Substrate storage key
    assert N.xxh64(b"System").to_bytes(8, "little").hex() == "26aa394eea5630e0"


def _dump_stub():
    pre = "0x" + "ab" * 32
    return {"netuid": 7, "mech_idx": [7, 4103], "items": {
        "Weights": {"prefix": pre, "params": ["NetUidStorageIndex", "u16"], "hashers": ["Identity", "Identity"], "value": "Vec<(u16, u16)>"},
        "Kappa": {"prefix": "0x" + "cd" * 32, "params": ["NetUid"], "hashers": ["Identity"], "value": "u16"},
        "Yuma3On": {"prefix": "0x" + "ef" * 32, "params": ["NetUid"], "hashers": ["Blake2_128Concat"], "value": "bool"},
        "TaoWeight": {"prefix": "0x" + "12" * 32, "params": [], "hashers": [], "value": "u64"},
    }}


def test_storage_keys_and_overrides():
    d = _dump_stub()
    assert N.storage_key(d, "Weights", (7, 3)) == "0x" + "ab" * 32 + "0700" + "0300"
    k = N.storage_key(d, "Yuma3On", (7,))
    assert len(k) == 2 + 64 + 32 + 4 and k.endswith("0700")
    lines = N.make_overrides(d, weights={3: [(5, 10), (1, 20)], 4: []}, values={"Kappa": 32767, "Yuma3On": True, "TaoWeight": 5},
                             budgets=(1, 2, 3))
    assert lines[0] == f"kv {'0x' + 'ab' * 32}07000300 {N.enc_pairs([(1, 20), (5, 10)])}"
    assert lines[1] == f"del {'0x' + 'ab' * 32}07000400"
    assert lines[2].endswith(" ff7f") and lines[3].endswith(" 01") and lines[4].endswith(" 0500000000000000")
    assert lines[-1] == "budgets 1 2 3"
    # second mechanism uses its own storage index
    assert N.make_overrides(d, weights={0: [(1, 1)]}, mech=1)[0].startswith(f"kv {'0x' + 'ab' * 32}0710")


def test_parse_output_and_compare():
    v = lambda xs, w: (N.enc_compact(len(xs)) + b"".join(x.to_bytes(w, "little") for x in xs)).hex()
    text = "\n".join([
        "epoch_us 4400", "kv_loaded 10", "overrides 0", "budgets 10 5 1",
        f"OUT Incentive[7] {v([0, 65535], 2)}", f"OUT Emission {v([5, 11], 8)}",
        f"OUTP Bonds[7] {'aa' * 32}07000100 {N.enc_pairs([(0, 65535)])}",
        "EMIT " + "11" * 32 + " 10 0", "EVENT IncentiveAlphaEmittedToMiners NetUidStorageIndex(7) 0,10"])
    o = N.parse_output(text)
    assert o["events"]["7"] == [0, 10] and o["meta"]["epoch_us"] == "4400"
    d = {"chain_at_E": {"Incentive[7]": v([0, 65535], 2), "Emission": v([5, 12], 8)},
         "chain_maps_at_E": {"Bonds[7]": {"0x" + "aa" * 32 + "07000100": N.enc_pairs([(0, 65535)])}},
         "chain_miner_events": {"7": [0, 10]}}
    c = N.compare(d, o)
    assert c["vectors"]["Incentive[7]"]["bytes_equal"]
    assert c["vectors"]["Emission"] == {"bytes_equal": False, "n_chain": 2, "n_replay": 2, "entries_differ": 1, "first_uids": [1], "max_abs_off": 1}
    assert c["bonds_equal"] and c["payouts_equal"] and not c["byte_exact"]
    d["chain_at_E"]["Emission"] = v([5, 11], 8)
    assert N.compare(d, o)["byte_exact"]


TRACE = """pallets/subtensor/src/epoch/run_epoch.rs:715: tempo: 360
pallets/subtensor/src/epoch/run_epoch.rs:1008: Consensus: [0.5, 0, 0.25]
pallets/subtensor/src/epoch/run_epoch.rs:857: Weights: [[(1, 0.5), (2, 0.5)], [], [(2, 1)]]
pallets/subtensor/src/epoch/run_epoch.rs:1227: Server Emission: [AlphaBalance(0), AlphaBalance(10), AlphaBalance(3)]
pallets/subtensor/src/coinbase/run_coinbase.rs:12: other: 1
"""


def test_uid_trace():
    rows = N.uid_trace(TRACE, 2, 3)
    assert [r["line"] for r in rows] == [715, 1008, 857, 1227]
    assert rows[1]["value"] == 0.25
    assert rows[2]["column"] == {0: 0.5, 2: 1} and rows[2]["row"] == {2: 1}
    assert rows[3]["value"] == 3


def test_spec_map_covers_60_days():
    m = N.spec_tags()
    days = (m["head"] - m["ranges"][0]["first_block"]) / 7200
    assert days >= 60
    assert N.spec_for_block(9_334_380) == 481 and N.spec_for_block(9_334_381) == 482
    assert N.spec_for_block(9_695_241) == 501 and N.spec_for_block(9_695_242) == 502
    assert N.tag_for_spec(502) == "v502" and all(t["tag_spec_matches"] for t in m["tags"].values())


@pytest.mark.skipif(not (os.environ.get("YUMA_NATIVE_TEST_DUMP") and os.environ.get("YUMA_NATIVE_TEST_BIN")),
                    reason="needs a recorded dump and a built runner")
def test_live_replay_is_byte_exact(tmp_path):
    d = N.load(os.environ["YUMA_NATIVE_TEST_DUMP"])
    o = N.run(d, binary=os.environ["YUMA_NATIVE_TEST_BIN"], workdir=tmp_path, trace=True)
    assert N.compare(d, o)["byte_exact"]
    rows = N.uid_trace(open(o["trace_path"]).read(), 0, d["flags"]["n"])
    assert rows and all(r["file"].endswith(".rs") and r["line"] > 0 for r in rows)
