# Yuma Replay

Why does this UID earn what it earns? Yuma Replay recomputes a Bittensor subnet's last epoch from chain state and shows which validators scored a UID, where consensus clipped it, and what one change would move it.

**Live:** https://hk-2026-bittensor-global.fly.dev · **Demo video (85 s):** https://youtu.be/W1UwDB7zXZI

![Yuma Replay](docs/screenshot.png)

## The number

On all 121 subnets running Yuma consensus on finney (each subnet's last epoch, blocks 9,642,813–9,644,316, recorded 3 Dec 2026), the replay matches the incentive the chain stored at that epoch: **121 of 121** within L1 distance 0.01 between the two normalised vectors (median 0.000043, largest 0.0037). A plain stake-weighted average of weights, which is how incentive is often explained, matches 104 of 121. At a stricter 0.001 it is 99 for the replay vs 74 for the average; on the 82 subnets where more than one UID earns, 60 vs 42. 7 subnets use the Null consensus and are not replayed. 39 of the 121 paid all incentive to one UID, usually the owner's.

An earlier run matched 117 of 121. The 4 misses were subnets with about 245 earning UIDs, where some UIDs were re-registered between the epoch and our read; a new registration resets that UID's stored incentive. Reading the incentive at the epoch block itself fixed all 4.

Per-subnet results: [data/verify.jsonl](data/verify.jsonl). Every number the site shows comes from [numbers.json](numbers.json).

Reproduce from the recorded chain inputs (no network needed):

```
pip install -e ".[test]"
python scripts/make_numbers.py      # recomputes every replay from data/epochs/*.json, rewrites data/verify.jsonl and numbers.json
pytest -q                           # 15 tests: Yuma math on hand-made and recorded finney epochs, the HTTP API
```

Re-record from the live chain (about 4 minutes for all 128 subnets on the public endpoint; it backs off when rate-limited):

```
python scripts/verify_network.py             # or a list of netuids; writes data/epochs/<netuid>.json
python scripts/make_numbers.py
```

[scripts/ci.sh](scripts/ci.sh) is the CI check: it runs the tests, recomputes every number and fails if `data/verify.jsonl` changes, then replays recorded epochs with `yumareplay check`. [docs/ci-example.yml](docs/ci-example.yml) is a GitHub Actions job that runs it.

## Use it

Web: pick a subnet, type a UID or hotkey, press Explain. You get a plain-language verdict, a chart of each validator's weight to that UID against the consensus line, the per-validator table, and a slider that replays the epoch with one validator's weight changed. The page opens on the recorded epochs; "Replay the latest epoch" re-reads the chain for that subnet. If the replay and the chain disagree for a UID, the page says so and shows the chain's number.

CLI:

```
pip install "git+https://github.com/ToukoUrsin/yuma-replay"
yumareplay explain 18 200                       # why UID 200 on SN18 earned what it earned
yumareplay whatif 18 200 --validator 15 --weight 0.2
yumareplay check 18 5 19                        # replay vs chain, L1 per subnet; exits 1 on a mismatch
yumareplay --json explain 18 200                # machine-readable
yumareplay --offline data/epochs/18.json explain 18 200   # replay a saved epoch, no network
yumareplay --network test explain 1 3           # testnet, or --network ws://127.0.0.1:9944 for a local chain
```

Read-only: no wallet, no keys.

As a library:

```python
from yumareplay import chain, explain
st = chain.connect()                            # finney; or chain.connect("test") / a ws:// URL for a local chain
x = chain.fetch_epoch_inputs(st, 18)            # one epoch's inputs as a plain dataclass (EpochInputs)
print(explain.explain_uid(x, 200)["reasons"])
print(explain.what_if(x, 200, validator=15, weight=0.2))
```

`EpochInputs` is a plain dataclass that round-trips to JSON (`data/epochs/*.json` are examples). A subnet team can save epochs from its localnet or testnet and replay them in CI with `yumareplay --offline FILE check NETUID`, as [scripts/ci.sh](scripts/ci.sh) does, or use `what_if` to see how one validator's weights move a UID before changing a validator.

HTTP API (the site uses it; OpenAPI docs at [/api/docs](https://hk-2026-bittensor-global.fly.dev/api/docs)): `/api/explain?netuid=18&uid=200` (add `&live=1` to re-read the chain), `/api/whatif?netuid=18&uid=106&validator=84&weight=0.37`, `/api/subnets`, `/api/numbers`.

## How it works

For a subnet, `yumareplay/chain.py` reads through the official Bittensor SDK (11.x):

- the current metagraph, for the last epoch block E and the owner's hotkey;
- the metagraph at E, for the incentive the chain stored at that epoch;
- the state at E−1: stake, validator permits, last-update blocks, registration blocks, kappa, activity cutoff;
- the weights at E (on commit-reveal subnets they are revealed in the epoch block).

`yumareplay/yuma.py` then runs Yuma's incentive step in numpy:

1. Active stake: validators with a permit that set weights within the activity cutoff, normalised.
2. Weights: drop rows without a permit, drop self-weights except the owner's UID, drop weights to UIDs registered after the validator last set weights, row-normalise.
3. Consensus per UID: the highest weight that validators holding at least kappa of active stake gave it.
4. Clip every weight at consensus; rank = stake-weighted sum of clipped weights; incentive = rank normalised.

`yumareplay/explain.py` turns that into reasons for one UID and runs what-if replays. `yumareplay/web.py` is a small FastAPI app that serves the bundled snapshot (`data/epochs`) and can refresh one subnet live from the chain.

## Real vs synthetic

- Real: every subnet, UID, hotkey, weight and stake shown comes from Bittensor finney, recorded by `scripts/verify_network.py` on 3 Dec 2026. The site opens on that recording so it loads fast and says so on each result; "Replay the latest epoch", `/api/explain?live=1` and the CLI re-read the chain.
- Synthetic: only the unit tests in `tests/test_yuma.py` that build small hand-made epochs. The other tests replay recorded finney epochs from `tests/fixtures`.
- What-if results are counterfactual replays of a recorded epoch, not predictions of the next one.

## Limits

- Incentive only. Dividends, bonds, emission split and liquid alpha are not modelled.
- Subnets on the Null consensus are not replayed: they are left out of the list and the API refuses them.
- One epoch per subnet, no history across epochs yet. Live refresh depends on the public RPC; when the chain does not answer, the site shows the epoch it has and says so.
- The replay differs from the chain by up to 0.0037 L1 on a subnet (22 subnets are above 0.001). The page flags any UID where its number and the chain's differ by more than 0.05 points.

## Security

Read-only. No wallet, no keys, no signing. Inputs are validated (UID must be an integer in range, hotkey must be registered on the subnet). Live chain reads are limited to one per subnet per two minutes; on any chain error the site serves the recorded snapshot and says so.

## Who it is for and how it spreads

- Miners: when a UID earns nothing, the reason sits in the weight matrix and in Subtensor's Rust epoch code. Yuma Replay answers it with a link (`?netuid=18&uid=106`) that can be pasted into a subnet's support channel.
- Validators: see their validator trust (the share of their own weights that survived consensus) and which of their weights were clipped.
- Subnet owners: test an incentive or kappa change against a real epoch before shipping it, and point miners at a page that explains the mechanism instead of answering by hand.

Plan: the web page and CLI stay free and open source. Next are a per-hotkey alert ("your consensus fell below what you need") and a CI check for subnet repos that replays recorded epochs; a hosted version of those for subnet teams is the paid tier.

## Prior work

None. Started during the 2026 Bittensor Global Hackathon.

Built by Touko Ursin with AI agents (Claude). MIT licence.
