# Yuma Debugger

(repo: yuma-replay) Why did my pay drop, or why is it zero? Give it a UID or hotkey. It finds the epoch where the pay dropped, reruns it in subtensor's own Rust epoch code at the runtime that ran it, names the cause and proves it: undo that one input, replay, see how much pay comes back.

```
pip install "git+https://github.com/ToukoUrsin/yuma-replay"
yuma why <uid> --netuid N     # or a hotkey; --md for a GitHub issue, --json for everything
```

One command, `yuma`: `yuma why`, `yuma diff` (a subtensor change replayed on real epochs) and `yuma replay` (replay and pre-flight; `yumareplay` is kept as an alias). Hosted (read-only): https://hk-2026-bittensor-global-next.fly.dev

**Platform.** The native engine ships as prebuilt runners for Linux x86_64 (glibc 2.39+). Validator dividends verdicts need it. Elsewhere the CLI uses the labelled Python port, which answers miner incentive only.

![SN34 UID 86 verdict](docs/img/verdict-sn34-uid86.png)

## What it finds that a weight-history reading gets wrong

- **Commit-reveal mask.** SN13 UID 170, a new miner: 3 validators with 67.5% of stake have it in their stored Weights rows, but each had a commit pending from before it registered, so the epoch drops those weights ([verdict](https://hk-2026-bittensor-global-next.fly.dev/why/13/170?e=9697774)). Storage says "weighted"; the epoch says 0.
- **Two reveals together.** SN17 UID 43: 2 reveals, each restoring 0% alone, 100% together. SN9 UID 171: 5 set_weights calls restore 98.8%. In the baseline, 26 of 49 drops need 2-6 changes.
- **Consensus clipping.** SN83 UID 154: weighted by 0.4% of stake, under kappa, clipped to 0 at run_epoch.rs:1012.
- **Validators' dividends.** SN43 UID 217: dividends 1,624 -> 944 (u16) at epoch 9,696,304; validator UID 20 (93.9% of stake) revealed new weights (87.8% alone), plus its own bond row: 100.3% together.
- **Ghost commit.** Validator SN54 UID 59: its newest weights lived 4 blocks before an older commit overwrote them.

**Honest baseline.** On 49 real single-epoch drops (32 subnets), undoing the replay's pick restores the same share as undoing the validator with the largest stake x weight drop: 72.9% both. On single-cause drops it does not beat reading weight history; it adds the proof, the size, and the cases above ([scripts/baseline/](scripts/baseline/)).

## Runtime 481 underpaid miners 9,213.5 alpha

Spec 481 ran from block 9,319,004 to 9,334,380 (19-21 Oct 2026, ~2.1 days). On 8 subnets (16, 35, 36, 41, 47, 59, 70, 122) miners were paid 9,213.5 alpha less than their epochs funded, over 343 epochs (254 short by more than 0.001 alpha; 4.8 alpha overpaid). [scripts/rt481_sweep.py](scripts/rt481_sweep.py) measured it from the archive: per epoch, the funded PendingServerEmission against the IncentiveAlphaEmittedToMiners event ([sweep.json](data/proof/rt481/sweep.json); `--check` re-reads it, 343/343 rows equal). Subtensor commit 2c7f792f "Fix Yuma miner payouts to honor funded emission budgets" (20 Oct 2026) lies between tags v481 and v482. [PR #3269](https://github.com/RaoFoundation/subtensor/pull/3269), another author's PR with the same title, was closed unmerged; we use it only as a test input.

`yuma diff v481 v482` replays 16 of those epochs (2 per subnet) on both tags: miners get +602.86 alpha net under v482 (314 UID-epochs change). v481 matches the chain on 16/16, and in each epoch the change equals the chain's funded-minus-paid shortfall. So 602.86 is the part of the 9,213.5 total that falls in those 16 epochs, not a second estimate.

## How it works

1. **Search**: the stored Incentive (Dividends for a validator) at every epoch of the window (default: the last ~7 days), from the hosted pay index where it covers the blocks and the archive for the rest. The drop is the newest fall of more than 30% between two epochs (else the largest fall), the same one the site shows; the index's pick is read from the archive again.
2. **Proof**: read the storage the epoch reads, run pallet-subtensor's epoch at the runtime's tag, check it against the chain (vectors byte for byte, Bonds, payouts to the rao), replay with one input set back, find the smallest set restoring 90%+, and follow each change to its extrinsic. [Validation](native/VALIDATION.md): 124/124 replayed epochs byte-exact (every finney subnet with a Yuma epoch in 2 days, 124 of 126 replayed), payouts 30,260/30,260 UIDs to the rao. The /replay page's Python port matched 118/121 subnets (recorded 3 Dec).

## Track 2 criteria

- **Problem and users.** "Why is my incentive 0?" recurs in subnet channels and issues; miners, validators, subnet owners answering by hand, and subtensor reviewers.
- **Utility.** One link or command, with a paste-ready GitHub issue ([verdict.py](yumareplay/verdict.py)).
- **Execution.** Subtensor's own code, checked against the chain on every answer; 529 stored verdicts on 74 subnets; `pytest -q` offline on cached real epochs.
- **Interoperability.** CLI, HTTP API ([/api/docs](https://hk-2026-bittensor-global-next.fly.dev/api/docs)), JSON schema ([docs/why-schema.md](docs/why-schema.md)), and a GitHub Action running `yuma diff` per subtensor PR ([examples/subtensor-pr-diff.yml](examples/subtensor-pr-diff.yml)).

## Limits

- **SN50 UID 125** ([synth-subnet #365](https://github.com/synthdataco/synth-subnet/issues/365)): the answer is that no validator weights it; its 4 largest validators (98.8% of stake) never did in 6 sampled blocks ([verdict](https://hk-2026-bittensor-global-next.fly.dev/why/50/125)). Storage alone gives the same answer. The issue asks why its axon gets no queries; the chain cannot show queries, so this does not answer that.
- Hyperparameter and runtime verdicts exist but have not met a real drop yet.

## Reproduce

```
pip install -e ".[test]" && pytest -q
python scripts/numbers.py     # every number here, from data/ into numbers.json
```

Built by AI agents (Claude) run by Touko Ursin. MIT.
