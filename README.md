# Yuma Debugger

Why did my pay drop, or why is it zero? Give it a UID or hotkey. It finds the epoch where the pay changed, reruns it in subtensor's own Rust epoch code at the runtime that ran it, names the cause and proves it: undo that one input, replay, see how much pay comes back. Miners get their incentive explained; validators get their dividends.

```
pip install "git+https://github.com/ToukoUrsin/yuma-replay"
yuma why <uid> --netuid N     # or a hotkey; --md for a GitHub issue, --json for everything
```

Hosted (read-only): https://hk-2026-bittensor-global-next.fly.dev

![SN34 UID 86 verdict](docs/img/verdict-sn34-uid86.png)

## What it finds that a weight-history reading can't

- **Commit-reveal mask.** SN13 UID 170, a new miner: 3 validators with 67.5% of stake have it in their stored Weights rows, but each had a commit pending from before it registered, so the epoch drops those weights ([verdict](https://hk-2026-bittensor-global-next.fly.dev/why/13/170?e=9697774)). Storage says "weighted"; the epoch says 0.
- **Consensus clipping.** SN83 UID 154: weighted by 0.4% of stake, under kappa, clipped to 0 at run_epoch.rs:1012.
- **Multi-change drops.** SN17 UID 43: 2 reveals, each 0% alone, 100% together. SN9 UID 171: 5 set_weights calls restore 98.8%. In the baseline, 26 of 49 drops need 2-6 changes.
- **Validators' dividends.** SN43 UID 217: dividends 1,624 -> 944 (u16) at epoch 9,696,304; validator UID 20 (93.9% of stake) revealed new weights (87.8% alone), plus its own bond row: 100.3% together; 80.0% of its own row is clipped by consensus. SN2 UID 124: its own reveal moved its dividends 12,003 -> 6,896. SN64 UID 252, the subnet's largest validator: steady dividends 18,581, trust 65,534 ([verdict](https://hk-2026-bittensor-global-next.fly.dev/why/64/252)).
- **Ghost commit.** Validator SN54 UID 59: its newest weights lived 4 blocks before an older commit overwrote them.

**Honest baseline.** On 49 real single-epoch drops (32 subnets), undoing the replay's pick restores the same share as undoing the validator with the largest stake x weight drop: 72.9% both, +0.0 pp (95% CI 0.0 to 0.0). On single-cause drops it does not beat reading weight history; it adds the proof, the size, and the cases above ([scripts/baseline/](scripts/baseline/)).

## How it works

1. **First read** (storage only, labelled): registration, who has you in their Weights row, the epoch where stored Incentive (or Dividends) fell.
2. **Proof**: read the storage the epoch reads, run pallet-subtensor's `epoch_with_mechanism_budgets` at the runtime's tag, check it against the chain (output vectors byte for byte, Bonds, payouts to the rao), then replay with one input set back (a validator's weights, stake, bonds; a hyperparameter; the runtime), find the smallest set restoring 90%+, and follow each change to its extrinsic or commits. [Validation](native/VALIDATION.md): every finney subnet with a Yuma epoch in the last 2 days (126; root and 10 Null-consensus subnets excluded): 124/124 replayed epochs byte-exact with no budget pin (spec 502, SN19 at spec 501; SN18 and SN38 not replayed, the archive lagged). Commit-reveal 94/94, Yuma3 41/41, multi-mechanism 9/9, liquid alpha 7/7; payouts 30,260/30,260 UIDs to the rao, Bonds 30,260/30,260 rows.

Units: u16 values are what the chain stores, out of 65,535; "share of row" is a validator's normalised weight (1 = its whole row).

## Track 2 criteria

- **Problem relevance.** "Why is my incentive 0?" is a recurring miner question in subnet channels and issues, e.g. [synth-subnet #365](https://github.com/synthdataco/synth-subnet/issues/365) (SN50 UID 125: [verdict](https://hk-2026-bittensor-global-next.fly.dev/why/50/125)).
- **Practical utility.** One link or one command answers it, with a paste-ready GitHub issue ([yumareplay/verdict.py](yumareplay/verdict.py), "Copy as GitHub issue").
- **Technical execution.** subtensor's own code, checked against the chain on every answer; 529 stored verdicts on 74 subnets; `pytest -q` offline on cached real epochs ([tests/](tests/)).
- **Originality.** Counterfactual replay of real epochs, per input, to the rao; we found no explorer or dashboard that replays an epoch per input.
- **Developer experience.** `pip install`, prebuilt runners fetched and sha256-checked, JSON schema ([docs/why-schema.md](docs/why-schema.md)), API at [/api/docs](https://hk-2026-bittensor-global-next.fly.dev/api/docs).
- **Interoperability.** CLI, HTTP API, markdown and JSON output, and a GitHub Action: `yuma diff` replays real epochs on two subtensor refs per PR ([examples/subtensor-pr-diff.yml](examples/subtensor-pr-diff.yml)). Tested on [PR #3269](https://github.com/RaoFoundation/subtensor/pull/3269), another author's closed PR, used only as a test input.

## Who it is for and how it spreads

- **Miners** asking "why is my incentive 0" or "why did it drop": a verdict link or the issue markdown, pasted into a subnet's support channel or GitHub issue.
- **Validators** asking why their dividends dropped: own weights clipped vs consensus, trust, bonds, other validators, stake, commit-reveal timing.
- **Subnet owners**, who answer those questions by hand today: point miners at the page.
- **Subtensor developers** reviewing runtime PRs: the Action posts each PR's pay impact per UID.

It spreads through the answers themselves: each verdict is a shareable link and a GitHub issue body. Model (a plan, no users yet): the CLI, page, API and Action stay free and open source; a possible paid tier is a hosted watch with drop alerts for validator and subnet teams.

## Limits

- Prebuilt runners: linux x86_64, glibc 2.39+; elsewhere the labelled Python port (incentive only).
- Hyperparameter and runtime verdicts exist but have not met a real drop yet.
- /replay (Yuma Replay) holds recorded epochs; a stale subnet is re-read when opened.

## Reproduce

```
pip install -e ".[test]" && pytest -q
python scripts/numbers.py     # every number here, from data/ into numbers.json
```

Built by AI agents (Claude) run by Touko Ursin. MIT.
