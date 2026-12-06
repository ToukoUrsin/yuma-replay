# Yuma Replay

Know your validator trust before you set weights, and why any UID earns what it earns. Yuma Replay recomputes a Bittensor subnet's epochs from chain state and shows which validators scored a UID, where consensus clipped it, what changed since the epochs before, and what one change would move it.

**Live:** https://hk-2026-bittensor-global.fly.dev · **Demo video (46 s):** https://youtu.be/aESXQjPMBQs

![Yuma Replay](docs/screenshot.png)

## Pre-flight: your validator trust before you set weights

Validators whose weights disagree with consensus get clipped, and lose validator trust and dividends at the next epoch; today they find out after it. At the last recorded epoch of each of 121 subnets, 44 of 950 active validators had more than 10% of their weights clipped away, and 28 lost more than half; 13 of those 28 hold at least 1% of their subnet's stake, the rest are small validators (`numbers.json` `clipping`). `yumareplay preflight` runs the subnet's next epoch on the chain as it stands now, with the row you are about to send swapped in, on the same Yuma code that matches the chain bit for bit on 118 of 121 subnets (below):

```
$ yumareplay preflight 13 3
SN13 validator UID 3 - next epoch at block 9,664,654 (~49 min)
validator trust 0.7000 -> 0.7000   clipped away 30.00% of the row
  miner   your weight  consensus   kept   lost
     72      30.00%      0.00%   0.00%  30.00%
$ yumareplay preflight 13 3 --weights '{"10": 1}' --max-drop 0.05
FAIL: validator trust falls by 0.6986, more than 0.05          (exit 1)
```

- **Python, as a guard around the SDK's own call:** `from yumareplay.preflight import set_weights_checked` then `set_weights_checked(13, {162: 0.7, 72: 0.3}, wallet="my_coldkey", hotkey="my_hotkey", max_drop=0.05)` runs pre-flight and only then calls `bittensor.set_weights`; a failed threshold raises `PreflightBlocked` with the report. By default it also refuses a row that would leave validator trust under 0.5, even when nothing changed (`min_vtrust=None` turns that off).
- **Run for real, on a local chain:** [docs/localnet-set-weights.txt](docs/localnet-set-weights.txt) is a transcript of [scripts/localnet_demo.py](scripts/localnet_demo.py) on the opentensor subtensor localnet image. `set_weights_checked` blocked a row that put everything on a miner nobody else scored (the weights on chain stayed as they were), then sent a good row (extrinsic 345-0002). At the next epoch the chain stored validator trust 0.949996; pre-flight had said 0.950002. The image's runtime is older than SDK 11.3.8 expects, so the script reads three newer storage items from their older equivalents; signing and sending are the SDK's own.
- **HTTP:** `GET /api/preflight?netuid=13&validator=3&weights=162:0.7,72:0.3&max_drop=0.05` (CORS open, read-only; weights also take JSON). The site keeps the check in its link: `/#pf=13:3&w=162:0.7,72:0.3&max_drop=0.05`.
- **Alert for a running validator:** `yumareplay watch 13 3 --min-vtrust 0.9 --webhook https://hooks.slack.com/...` pre-flights the row as it stands once per epoch and posts the report when a threshold fails (`--once` for cron: exit 1 on alert). [docs/watch-webhook-run.txt](docs/watch-webhook-run.txt) is a run against finney with a local server as the webhook ([scripts/watch_webhook_demo.py](scripts/watch_webhook_demo.py)).
- **GitHub Action:** `uses: ToukoUrsin/yuma-replay@main` with `command: preflight` or `command: check` (see [action.yml](action.yml) and [an example workflow](docs/yuma-replay-workflow.yml); [docs/action-local-run.txt](docs/action-local-run.txt) is a run of its three jobs).

**How good is it (backtest, [data/preflight_backtest.jsonl](data/preflight_backtest.jsonl)).** For 528 real weight changes on 31 subnets (epochs 9,636,929–9,664,500), we ran pre-flight on the chain as it stood when the validator sent its row (on commit-reveal subnets: when it committed the row that the chain revealed at that epoch) and compared with the validator trust the chain stored at the epoch. Baseline: last epoch's stored value.

| Sent | Changes | Pre-flight mean error | Last epoch's value | 95% CI of the difference |
|---|---|---|---|---|
| within 60 blocks of the epoch | 288 | 0.0009 | 0.003 | 0 to 0.0047 |
| of those, epochs not used to pick the 60 | 144 | 0.0008 | 0.0026 | -0.0002 to 0.0047 |
| earlier, plain subnets | 109 | 0.0143 | 0.0176 | -0.0039 to 0.0115 |
| earlier, commit-reveal subnets | 131 | 0.1008 | 0.0238 | -0.1156 to -0.0408 |
| **pre-flight's forecast**, every change | 528 | 0.0093 | 0.0111 | -0.0001 to 0.0039 |
| pre-flight's forecast, held-out epochs | 258 | 0.0105 | 0.0127 | -0.001 to 0.0055 |

A positive difference means pre-flight was closer. Read it plainly. Within 60 blocks of the epoch pre-flight's mean error was a third of last epoch's value's, and of the 9 times trust moved by more than 0.01 there it called the direction 8 times (last epoch's value cannot call any); most of the gain comes from those few moves, so the interval touches zero: likely, not proven. On plain subnets it stays ahead when sent earlier. On commit-reveal subnets a committed row is used an epoch later, against other validators' rows that are still encrypted (that is what commit-reveal is for; we do not decrypt them), and there last epoch's value was clearly closer. So pre-flight's **forecast** field is the replay, except on commit-reveal subnets, where it is the last stored value; the replay is still shown, as how your row compares with the rows revealed so far. Pre-flight also gives a **range**, from the replay to the last stored value, ±0.01; the stored value landed in it for 508 of 528 changes (246 of 258 on held-out epochs). That rule was picked on the epochs listed in [data/preflight_backtest_rule_epochs.json](data/preflight_backtest_rule_epochs.json) and is scored on the rest. On the 27 changes where trust moved by more than 0.05, the forecast was off by 0.1348 on average, last epoch's value by 0.1854. What pre-flight always gets right is the part you control: which of your miners consensus will clip, given everyone else's rows as they stand. Recompute every number: `python scripts/make_numbers.py`.

## The number

The chain stores each UID's incentive as a 16-bit integer, a share of 65,535. We store the replay the same way (`floor(x * 65535)`) and compare integers. On the last epoch of each of the 121 subnets running Yuma consensus on finney (blocks 9,642,813–9,644,316, recorded 3 Dec 2026):

- **118 of 121 subnets are bit-exact**: our number equals the chain's for every UID. A plain stake-weighted average of weights, which is how incentive is often explained, is bit-exact on 70.
- Across all 28,749 UIDs, 18 values differ (average: 1,924). The 3 subnets that are not exact: SN45 (16 UIDs, at most 7 of 65,535 off), SN60 (1 UID, at most 1 of 65,535 off), SN91 (1 UID, at most 1 of 65,535 off).
- On the 82 subnets where more than one UID earns: 79 bit-exact vs 38 for the average.
- The same check on 475 earlier epochs of 120 subnets (back to block 9,615,329): 468 bit-exact; 7 of 112,690 UID values differ.
- Looser test, L1 distance ≤ 0.01 between the two normalised vectors: 121 of 121 match (largest 0.0037); the average passes 104.

7 subnets use the Null consensus and are not replayed. 39 of the 121 paid all incentive to one UID, usually the owner's.

An earlier run matched 117 of 121 at L1 ≤ 0.01. The 4 misses were subnets with about 245 earning UIDs, where some UIDs were re-registered between the epoch and our read; a new registration resets that UID's stored incentive. Reading the incentive at the epoch block itself fixed all 4.

### Dividends, consensus and emission

Validators are paid dividends from bonds, a moving average of the weights each validator set. We record the bonds the chain held one block before each epoch and run the bonds step: original Yuma on 86 subnets, Yuma3 on 35 (5 with liquid alpha). 9 subnets run more than one mechanism (SN12, SN44, SN68, SN70, SN87, SN89, SN93, SN104, SN107); each mechanism is replayed on its own weights and bonds and folded by its emission split, as the chain does.

- **Dividends: 119 of 121 subnets bit-exact** for every UID; 4 of 28,749 values differ (SN45: 2 UIDs, at most 2 of 65,535 off; SN106: 2 UIDs, at most 1 of 65,535 off).
- **Consensus** (the stored per-UID consensus): 119 of 121 bit-exact.
- Original Yuma's bonds step runs in 32.32 fixed point on chain; rounding every intermediate down to 2⁻³² the same way is what makes the last units match (in plain floating point SN18's largest validator lands 1 of 65,535 short).
- Of the 22,550 miner UIDs the chain paid nothing at these epochs: 21,138 got no weight from any validator, 1,284 sit on multi-mechanism subnets, 122 were scored but clipped to zero by consensus, 6 registered after their validators last set weights; 743 were still inside their immunity period.

The page turns this into alpha: the emission the chain recorded for the UID at that epoch and, for a what-if, the miner pool times the new incentive share.

Per-subnet results: [data/verify.jsonl](data/verify.jsonl). Every number the site shows comes from [numbers.json](numbers.json).

Reproduce from the recorded chain inputs (no network needed):

```
pip install -e ".[test]"
python scripts/make_numbers.py      # recomputes every replay from data/epochs/*.json, rewrites data/verify.jsonl and numbers.json
pytest -q                           # 47 tests: Yuma math on hand-made and recorded finney epochs, history, pre-flight, the CLI, the HTTP API
```

Re-record from the live chain (about 4 minutes for all 128 subnets on the public endpoint; it backs off when rate-limited):

```
python scripts/verify_network.py             # or a list of netuids; writes data/epochs/<netuid>.json
python scripts/record_history.py --epochs 4  # earlier epochs, data/history/<netuid>.json.gz (needs archive state; slower)
python scripts/make_numbers.py
```

[scripts/ci.sh](scripts/ci.sh) is the CI check: it runs the tests, recomputes every number and fails if `data/verify.jsonl` changes (it works in a git checkout or a plain copy), then replays recorded epochs with `yumareplay check`. [docs/ci-example.yml](docs/ci-example.yml) is a GitHub Actions job that runs it.

## Use it

Web: pick a subnet (you get its top earners, its validators and some UIDs that earned nothing, one click each), or type a UID or hotkey and press Explain. You get a plain-language verdict, the alpha the chain paid that UID at that epoch, the UID's incentive over the recorded epochs with the validator whose weight moved most, a chart of each validator's weight to that UID against the consensus line, the per-validator table, and a what-if: change one validator's weight to the UID and kappa together and see the new share, what it is worth in alpha per epoch and per day, and what the same change does to that validator's dividends. A miner that earned nothing gets the reason and, if it is out of immunity, its place in line to be replaced. A validator's UID shows its dividends (replayed from bonds), which miners they came from, its own weights, its validator trust and what consensus kept of each. Every result's link carries its epoch block, so a shared link shows the same numbers later. The page opens on each subnet's newest epoch it holds: the site starts from the 3 Dec recording and, within minutes of starting, re-reads every subnet's newest epoch from the chain in the background (again whenever the held one is over 3 hours old, and when anyone presses "Replay the latest epoch"); every result's link is pinned to its epoch block. If the replay and the chain disagree for a UID, the page says so and shows the chain's number.

CLI:

```
pip install "git+https://github.com/ToukoUrsin/yuma-replay"
yumareplay explain 18 200                       # why UID 200 on SN18 earned what it earned
yumareplay explain 18 84                        # a validator: its weights, validator trust, what was clipped
yumareplay history 18 106                       # one UID over the bundled epochs, and which validator's weight moved
yumareplay whatif 18 200 --validator 15 --weight 0.2
yumareplay whatif 18 106 --kappa 0.3            # or --drop 84 to remove one validator
yumareplay whatif 18 106 --validator 84 --weight 0.37   # prints the new share and alpha per epoch and per day
yumareplay check 18 5 19                        # incentive, dividends, consensus vs chain, per UID; exits 1 on any difference, 2 if a subnet could not be read
yumareplay check 45 --max-units 7               # allow up to 7 of 65,535 per UID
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

HTTP API (the site uses it; OpenAPI docs at [/api/docs](https://hk-2026-bittensor-global.fly.dev/api/docs)): `/api/explain?netuid=18&uid=200` (add `&live=1` to re-read the chain, or `&block=E` to pin an epoch), `/api/summary?netuid=18`, `/api/history?netuid=18&uid=106`, `/api/whatif?netuid=18&uid=106&validator=84&weight=0.37` (changes combine: add `&kappa=0.3`, `&drop=84`; the answer includes alpha per epoch and per day, and with `&dividends_of=84` that validator's dividends before and after), `/api/subnets`, `/api/numbers`. Read-only JSON with open CORS, so a dashboard, notebook or bot can call it from anywhere.

## How it works

For a subnet, `yumareplay/chain.py` reads through the official Bittensor SDK (11.x):

- the current metagraph, for the last epoch block E and the owner's hotkey;
- the metagraph at E, for the incentive the chain stored at that epoch;
- the state at E−1: stake, validator permits, last-update blocks, registration blocks, kappa, activity cutoff;
- the weights at E (on commit-reveal subnets they are revealed in the epoch block);
- for dividends (`scripts/record_bonds.py`, `data/bonds`): the bonds at E−1 of every mechanism, the bonds hyperparameters (moving average, penalty, Yuma3, liquid alpha and its range), the previous consensus, each mechanism's weights and emission split, and the dividends, consensus, incentive and emission the chain stored at E.

`yumareplay/yuma.py` then runs Yuma's incentive step in numpy:

1. Active stake: validators with a permit that set weights within the activity cutoff, normalised.
2. Weights: drop rows without a permit, drop self-weights except the owner's UID, drop weights to UIDs registered after the validator last set weights, row-normalise.
3. Consensus per UID: the highest weight that validators holding at least kappa of active stake gave it.
4. Clip every weight at consensus; rank = stake-weighted sum of clipped weights; incentive = rank normalised.

Incentive is then stored as the chain stores it, `floor(I * 65535)`. `yumareplay/bonds.py` runs the bonds step on top: bonds move toward the clipped weights (bonds penalty 1 on every subnet we saw) by a fixed step, or a per-weight step under liquid alpha; original Yuma normalises stake-weighted bonds per miner and pays each validator its bond share of each miner's incentive, Yuma3 normalises first and multiplies by stake. Multi-mechanism subnets are folded the way the chain folds them (`floor(acc + v·w)` per mechanism). `yumareplay/explain.py` turns that into reasons for one UID, compares epochs and runs what-if replays. `yumareplay/web.py` is a small FastAPI app that serves the bundled epochs (`data/epochs`, `data/history`) and can refresh one subnet live from the chain.

## Real vs synthetic

- Real: every subnet, UID, hotkey, weight and stake shown comes from Bittensor finney, recorded by `scripts/verify_network.py` and `scripts/record_history.py` on 3 Dec 2026. The site starts from that recording so it loads fast, then moves each subnet to its newest epoch on chain in the background; every result names its epoch block and whether it came from the recording or a live read. "Replay the latest epoch", `/api/explain?live=1` and the CLI re-read the chain on demand.
- Synthetic: only the unit tests in `tests/test_yuma.py` that build small hand-made epochs. The other tests replay recorded finney epochs from `tests/fixtures`.
- What-if results are counterfactual replays of a recorded epoch, not predictions of the next one.

## Limits

- Dividends are not bit-exact on SN45 (2 UIDs, at most 2 of 65,535) and SN106 (2 UIDs, at most 1 of 65,535).
- On the 9 multi-mechanism subnets the explanation and what-if use the mechanism that carries the most emission, and the page says so; history is recorded for mechanism 0 only, so the page hides it there. The what-if runs the bonds step for one epoch on single-mechanism subnets; it does not project bonds over later epochs.
- The replacement line (who gets deregistered next) treats only the owner's UID as exempt; the chain also exempts other owner hotkeys.
- Subnets on the Null consensus are not replayed: they are left out of the list and the API refuses them.
- History covers the epochs bundled in `data/history` (up to 5 per subnet), not a live archive. Live refresh depends on the public RPC; when the chain does not answer, the site shows the epoch it has and says so.
- 3 of 121 subnets are not bit-exact (SN45 (16 UIDs, at most 7 of 65,535 off), SN60 (1 UID, at most 1 of 65,535 off), SN91 (1 UID, at most 1 of 65,535 off)); the page flags any UID where its number and the chain's differ by more than 0.05 points.

## Security

Read-only. No wallet, no keys, no signing. Inputs are validated (UID must be an integer in range, hotkey must be registered on the subnet). "Replay the latest epoch" re-reads the chain at most once per subnet per two minutes. A link pinned to an epoch the server does not hold re-reads the chain too: at most 12 such reads a minute for all visitors, one at a time, at most 64 such epochs kept in memory, and they are never added to the history other visitors see. On any chain error the site serves the recorded snapshot and says so.

## Who it is for and how it spreads

- Miners: when a UID earns nothing, the reason sits in the weight matrix and in Subtensor's Rust epoch code. Yuma Replay answers it with a link (`?netuid=18&uid=106`) that can be pasted into a subnet's support channel.
- Validators: see their validator trust (the share of their own weights that survived consensus) and, for each UID they scored, the consensus line and what was kept.
- Subnet owners: test a kappa change or one validator's weights against a real epoch before shipping it, and point miners at a page that explains the mechanism instead of answering by hand.

Plan: the web page, CLI, pre-flight, `watch` and the Action stay free and open source. The paid tier is a hosted watch for validator and subnet teams: every hotkey checked each epoch, alerts without running anything.

## Related tools and prior work

- [bactensor/yuma-simulation](https://github.com/bactensor/yuma-simulation) simulates Yuma versions on synthetic cases and archived metagraphs and compares dividends between simulated runs. Yuma Replay does a different job: it reproduces the incentive the chain actually stored, checks itself against it, and explains one UID.
- Taostats and similar explorers show each UID's trust, consensus and validator trust as the chain stored them; they do not replay the epoch, so they cannot say which validator's weight was clipped or what a different row would have done.

Yuma Replay itself has no prior work: started during the 2026 Bittensor Global Hackathon.

Built by Touko Ursin with AI agents (Claude). MIT licence.
