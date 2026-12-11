# Yuma Debugger

Why did my miner's pay drop, or why is it zero? Give it a UID or hotkey. It finds the epoch where the pay changed, reruns it in subtensor's own Rust epoch code at the runtime that ran it, names the cause and proves it: undo that one input, replay, see how much pay comes back.

```
pip install "git+https://github.com/ToukoUrsin/yuma-replay"
yuma why <uid> --netuid N     # or a hotkey; --md for a GitHub issue, --json for everything
```

On linux x86_64 (glibc 2.39+) `yuma why` fetches subtensor's runner for the epoch's runtime (7.5-8.7 MB; 14 runtimes), checks the sha256 pinned in `native/runners.json` and caches it in `~/.cache/yumareplay/runners/`; otherwise it runs the Python port, labelled PYTHON FALLBACK.

Hosted page: https://hk-2026-bittensor-global-next.fly.dev (read-only)

## The real moment

On 7 Dec 2026 a miner opened [synth-subnet #365](https://github.com/synthdataco/synth-subnet/issues/365): SN50 UID 125 had incentive 0 since registering. `yuma why 125 --netuid 50`: at epoch 9,695,577 the 4 validators holding 98.8% of stake each weight the same 148 UIDs, and none weighted UID 125 at any of 6 sampled blocks since it registered. Replay matched the chain, 256/256 UIDs ([verdict](https://hk-2026-bittensor-global-next.fly.dev/why/50/125)).

## How it works

1. **First read** (storage only, labelled "first read, proof running"): registration and immunity, who has you in their Weights row at the latest epoch, the epoch where stored Incentive fell, and the weight-history candidate.
2. **Proof**: read the storage the epoch reads and run pallet-subtensor's own `epoch_with_mechanism_budgets` at the runtime's tag (subtensor code unchanged); check it against the chain (output vectors byte for byte, Bonds, payouts to the rao); replay with one input set back, find the smallest set restoring 90%+, follow each change to its extrinsic or commits. It replaces the first read, in the CLI and on the page.

[Validation](native/VALIDATION.md): at spec 502, 41/41 subnets byte-exact (commit-reveal 33/33, Yuma3 16/16, two mechanisms 10/10); specs 498, 499, 501: 13/13; 14,120/14,120 payouts equal to the rao. Disclosure: the last per-block step of the validator budget is not stored, so 17 of 54 replays pin it by 1 rao, only after payouts and Bonds match.

**Speed.** First read: median 6.7 s, slowest 20.3 s, 19/20 under 20 s (20 fresh questions in a row, empty cache, from a cloud machine). Full proof on the hosted page: median 63 s, p90 236 s (20 fresh questions); a repeat, under 1 s.

## What it finds

- **One reveal.** SN34 UID 86: 55,704 to 0 (u16). Validator UID 135 (91.3% of stake) revealed weights at block 9,686,602; undoing it gives back 55,704 exactly ([run_epoch.rs:1012](https://github.com/RaoFoundation/subtensor/blob/v499/pallets/subtensor/src/epoch/run_epoch.rs#L1006-L1012)).
- **Several validators.** SN17 UID 43: 2 reveals, each 0% alone, 100% together. SN9 UID 171: 5 set_weights calls restore 98.8%.
- **Nobody weights you.** SN50 UID 125, above. **Consensus clipping.** SN83 UID 154: weighted by 0.4% of stake, under kappa, clipped to 0.
- **Ghost commit.** Validator SN54 UID 59: its newest weights lived 4 blocks, then its older commit (later drand round) was revealed at block 9,689,822 and epoch 9,690,173 used the old row ([verdict](https://hk-2026-bittensor-global-next.fly.dev/why/54/59?e=9690173)). SN21 UID 64: same, 2 blocks ([verdict](https://hk-2026-bittensor-global-next.fly.dev/why/21/64?e=9692366)).
- **Commit-reveal mask.** SN13 UID 170, new miner: 3 validators with 67.5% of stake have it in their Weights rows, but each had a commit pending from before it registered, so the epoch drops their weights to it; replay 256/256 UIDs ([verdict](https://hk-2026-bittensor-global-next.fly.dev/why/13/170?e=9697774)).

The page holds 526 stored verdicts (73 subnets) and 5,802 drops from 14.5 days on 136 subnets.

## Does it beat reading weight history? No

On 49 real drops (32 subnets), undoing the replay's pick restores the same share as undoing the validator with the largest stake x weight drop: 72.9% both, +0.0 pp (95% CI 0.0 to 0.0). What it adds is proof and size: one change explains 90%+ in only 23/49; the other 26 need 2-6 changes, found for 23 ([scripts/baseline/](scripts/baseline/), Python replay).

## Before a runtime ships: `yuma diff`

`yuma diff --base vA --head vB` replays real epochs on two subtensor refs and diffs every UID's pay; the Action runs it on PRs ([example](examples/subtensor-pr-diff.yml)). v501 -> v502: 25 subnets, 5,305 UIDs, no change. v481 -> v482: on 8 subnets with uneven emission splits the diff moves +602.86 alpha to miners over 16 epochs, equal to the chain's funded-minus-paid on 16/16 ([commit 2c7f792f](https://github.com/RaoFoundation/subtensor/commit/2c7f792fd430a37c129358d59fa7a60a82d14667)).

## Real public artefacts

- [synth-subnet #365](https://github.com/synthdataco/synth-subnet/issues/365); subtensor [PR #3269](https://github.com/RaoFoundation/subtensor/pull/3269), [#3238](https://github.com/RaoFoundation/subtensor/issues/3238), [#3368](https://github.com/RaoFoundation/subtensor/issues/3368)
- [Tags](https://github.com/RaoFoundation/subtensor/tags) replayed: v479, v481, v482, v498, v499, v501, v502
- SN34 reveal [block 9686602](https://taostats.io/block/9686602)

## Limits

- Prebuilt runners: linux x86_64, glibc 2.39+; elsewhere the labelled Python port, or build one (`native/build.sh`).
- The first read is storage only; masking, clipping and cause sizes come with the proof.
- Hyperparameter and runtime verdicts exist but have not met a real drop yet.
- Verdicts explain incentive (miner pay), not dividends.

## Reproduce

```
pip install -e ".[test]" && pytest -q
python scripts/numbers.py     # every number here, from data/proof/ into numbers.json
```

Yuma Replay stays: `yumareplay explain / whatif / history / check / preflight` and /replay.

Built by AI agents (Claude) run by Touko Ursin
