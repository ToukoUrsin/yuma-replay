# Yuma Replay

Why does this UID earn what it earns? Yuma Replay recomputes a Bittensor subnet's last epoch from chain state and shows which validators scored a UID, where consensus clipped it, and what one change would move it.

**Live:** https://hk-2026-bittensor-global.fly.dev

![Yuma Replay](docs/screenshot.png)

## The number

On 121 subnets running Yuma consensus on finney (blocks 9,636,929–9,643,956), the replay matches the incentive the chain stored on **117 of 121** (L1 distance ≤ 0.01 between the two normalised vectors; median 0.000038). The other 4 (SN22, SN33, SN79, SN101) are within 0.0153. A plain stake-weighted average of weights, which is how incentive is often explained, matches 103 of 121; on the 82 subnets where more than one UID earns, it is 78 for the replay vs 68 for the average. 7 subnets use the Null consensus and are not checked. 39 of the 121 paid all incentive to one UID, usually the owner's.

Per-subnet results: [data/verify.jsonl](data/verify.jsonl). Every number the site shows comes from [numbers.json](numbers.json).

Reproduce from the recorded chain inputs (no network needed):

```
pip install -e ".[test]"
python scripts/make_numbers.py      # recomputes every replay from data/epochs/*.json, rewrites data/verify.jsonl and numbers.json
pytest -q
```

Re-record from the live chain (slow: the public endpoints rate-limit historical reads):

```
python scripts/verify_network.py 1 2 3 ...   # writes data/epochs/<netuid>.json
python scripts/make_numbers.py
```

## Use it

Web: pick a subnet, type a UID or hotkey, press Explain. You get a plain-language verdict, a chart of each validator's weight to that UID against the consensus line, the per-validator table, and a slider that replays the epoch with one validator's weight changed.

CLI:

```
pip install "git+https://github.com/ToukoUrsin/yuma-replay"
yumareplay explain 18 200                       # why UID 200 on SN18 earned what it earned
yumareplay whatif 18 200 --validator 15 --weight 0.2
yumareplay check 18 5 19                        # replay vs chain, L1 per subnet
yumareplay --json explain 18 200                # machine-readable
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

`EpochInputs` round-trips to JSON (`data/epochs/*.json` are examples), so a subnet team can replay its own localnet or testnet epochs in CI, or check an incentive-mechanism change before shipping it.

HTTP API (the site uses it): `/api/explain?netuid=18&uid=200`, `/api/whatif?netuid=18&uid=106&validator=84&weight=0.37`, `/api/subnets`, `/api/numbers`.

## How it works

For a subnet, `yumareplay/chain.py` reads through the official Bittensor SDK (11.x):

- the current metagraph, for the last epoch block E, the owner's hotkey and the incentive the chain stored at E;
- the state at E−1: stake, validator permits, last-update blocks, registration blocks, kappa, activity cutoff;
- the weights at E (on commit-reveal subnets they are revealed in the epoch block).

`yumareplay/yuma.py` then runs Yuma's incentive step in numpy:

1. Active stake: validators with a permit that set weights within the activity cutoff, normalised.
2. Weights: drop rows without a permit, drop self-weights except the owner's UID, drop weights to UIDs registered after the validator last set weights, row-normalise.
3. Consensus per UID: the highest weight that validators holding at least kappa of active stake gave it.
4. Clip every weight at consensus; rank = stake-weighted sum of clipped weights; incentive = rank normalised.

`yumareplay/explain.py` turns that into reasons for one UID and runs what-if replays. `yumareplay/web.py` is a small FastAPI app that serves the bundled snapshot (`data/epochs`) and can refresh one subnet live from the chain.

## Real vs synthetic

- Real: every subnet, UID, hotkey, weight and stake shown comes from Bittensor finney, recorded by `scripts/verify_network.py`. The site opens on the bundled snapshot so it loads fast; `/api/explain?live=1` and the CLI re-read the chain.
- Synthetic: only the unit tests in `tests/test_yuma.py` that build small hand-made epochs. The other tests replay recorded finney epochs from `tests/fixtures`.
- What-if results are counterfactual replays of a recorded epoch, not predictions of the next one.

## Limits

- Incentive only. Dividends, bonds, emission split and liquid alpha are not modelled.
- Subnets on the Null consensus are skipped.
- The snapshot is one epoch per subnet; live refresh depends on the public RPC, which rate-limits historical reads, so the site falls back to the snapshot when the chain does not answer.
- 4 subnets differ from the chain by more than 0.01 L1 (up to 0.0153); all have about 245 earning UIDs. Not yet explained.

## Security

Read-only. No wallet, no keys, no signing. Inputs are validated (UID must be an integer in range, hotkey must be registered on the subnet). Live chain reads are limited to one per subnet per two minutes; on any chain error the site serves the recorded snapshot and says so.

## Who it is for and how it spreads

- Miners, the largest group on the network: "why is my UID at zero?" is the most common question in subnet support channels, and today the answer means reading Subtensor's Rust. Yuma Replay answers it with a link (`?netuid=18&uid=106`) that can be pasted into that channel.
- Validators: see how much of their own weight consensus clipped (vtrust) and why.
- Subnet owners: test an incentive or kappa change against a real epoch before shipping it, and point miners at a page that explains the mechanism instead of answering by hand.

Plan: the web page and CLI stay free and open source. Next are a per-hotkey alert ("your consensus fell below what you need") and a CI check for subnet repos that replays recorded epochs; a hosted version of those for subnet teams is the paid tier.

## Prior work

None. Started during the 2026 Bittensor Global Hackathon.

Built by Touko Ursin with AI agents (Claude). MIT licence.
