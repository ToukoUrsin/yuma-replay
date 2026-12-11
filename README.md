# Yuma Debugger

Why did my miner's pay drop, or why is it zero? Give it a UID or hotkey. It finds the epoch where the pay changed, reruns it in subtensor's own Rust epoch code at the runtime that ran it, names the cause and proves it: undo that one input, replay, see how much pay comes back.

```
pip install "git+https://github.com/ToukoUrsin/yuma-replay"
yuma why <uid> --netuid N     # or a hotkey; --md for a GitHub issue, --json for everything
```

Hosted page: https://hk-2026-bittensor-global-next.fly.dev (read-only, no keys)

## The real moment

On 7 Dec 2026 a miner opened [synth-subnet #365](https://github.com/synthdataco/synth-subnet/issues/365): SN50 UID 125 had incentive 0 since registering, with a healthy server. `yuma why 125 --netuid 50` answers from the chain: at epoch 9,695,577 the 4 validators holding 98.8% of stake each weight the same 148 UIDs, and none weighted UID 125 at any of 6 sampled blocks since it registered. Nobody weights it. Replay matched the chain, 256/256 UIDs ([verdict](https://hk-2026-bittensor-global-next.fly.dev/why/50/125)).

## How it works

1. Bisect archive blocks to the epoch where the pay fell.
2. Read the storage the epoch reads and run pallet-subtensor's own `epoch_with_mechanism_budgets`, built at the tag of the runtime that ran it. Subtensor code is unchanged.
3. Check against the chain: stored output vectors byte for byte, Bonds rows, miner payouts to the rao.
4. Replay with one input set back (a validator's weights, a stake, a hyperparameter, the runtime), find the smallest set restoring 90%+, and follow each change to its extrinsic or commit-reveal commits.

[Validation](native/VALIDATION.md): at spec 502, 41/41 subnets byte-exact (commit-reveal 33/33, Yuma3 16/16, two mechanisms 10/10, liquid alpha 3/3); specs 498, 499, 501: 13/13; 14,120/14,120 payouts equal to the rao. Disclosure: the last per-block step of the validator budget is not stored, so 17 of 54 replays pin it by 1 rao, only after payouts and Bonds match.

## What it finds

- **One reveal.** SN34 UID 86: 55,704 to 0 (u16). Validator UID 135 (91.3% of stake) revealed weights at block 9,686,602. Undoing it gives back 55,704 exactly; the zero happens at [run_epoch.rs:1012](https://github.com/RaoFoundation/subtensor/blob/v499/pallets/subtensor/src/epoch/run_epoch.rs#L1006-L1012).
- **Several validators.** SN17 UID 43: 2 reveals, each 0% alone, 100% together. SN9 UID 171: 5 set_weights calls restore 98.8%; the top one alone 12.7%, where a stake x weight-drop split says 78.2%.
- **Nobody weights you.** SN50 UID 125, above.
- **Consensus clipping.** SN83 UID 154: one validator with 0.4% of stake weights it, under kappa (50%), so it is clipped to 0.

The page holds 228 stored verdicts (71 subnets) and 5,693 drops from 14.5 days on 136 subnets.

## Does it beat reading weight history? No

On 49 real drops (32 subnets), undoing the replay's pick restores the same share as undoing the validator with the largest stake x weight drop: 72.9% both, +0.0 pp (95% CI 0.0 to 0.0). Same validator in 45/49; the other 4 are ties where no single validator restores anything. What it adds is proof and size: one change explains 90%+ in only 23/49; the other 26 need 2-6 changes, found for 23. ([scripts/baseline/](scripts/baseline/), Python replay.)

## Before a runtime ships: `yuma diff`

`yuma diff --base vA --head vB` replays the same real epochs with two subtensor refs and diffs every UID's pay; the Action runs it on PRs ([example](examples/subtensor-pr-diff.yml)). Real results:

- v501 -> v502, via the Action: 25 subnets, 5,305 UIDs, no change; both refs match the chain.
- v479 -> v501: 171 of 404 UIDs change, at most 260 rao each, +5,183 rao in total.
- v481 -> v482: runtime 481 ran 19-21 Oct 2026 (2.1 days). On 8 subnets with uneven emission splits the diff moves +602.86 alpha to miners over 16 epochs, equal to the chain's funded-minus-paid on 16/16. Over all 343 epochs there, miners were credited 9,213.5 alpha less than funded and 4.8 more. The change is commit 2c7f792f, first in v482.

## Real public artefacts

- [synth-subnet #365](https://github.com/synthdataco/synth-subnet/issues/365); verdicts [SN50 UID 125](https://hk-2026-bittensor-global-next.fly.dev/why/50/125), [SN34 UID 86](https://hk-2026-bittensor-global-next.fly.dev/why/34/86)
- subtensor [PR #3269](https://github.com/RaoFoundation/subtensor/pull/3269), [commit 2c7f792f](https://github.com/RaoFoundation/subtensor/commit/2c7f792fd430a37c129358d59fa7a60a82d14667)
- [Tags](https://github.com/RaoFoundation/subtensor/tags) replayed: v479, v481, v482, v498, v499, v501, v502
- SN34 reveal [block 9686602](https://taostats.io/block/9686602) of commits [9686295-12](https://taostats.io/extrinsic/9686295-0012), [9686396-7](https://taostats.io/extrinsic/9686396-0007), [9686497-26](https://taostats.io/extrinsic/9686497-0026)
- SN17 [9654498-10](https://taostats.io/extrinsic/9654498-0010), [9654719-18](https://taostats.io/extrinsic/9654719-0018); SN9 [set_weights 9679767-25](https://taostats.io/extrinsic/9679767-0025)
- subtensor [#3238](https://github.com/RaoFoundation/subtensor/issues/3238) (multi-mechanism Emission), [#3368](https://github.com/RaoFoundation/subtensor/issues/3368) (commits that cannot be revealed)

## Limits

- The pip package has no runner binaries: locally `yuma why` uses the Python replay and says so, unless you build a runner (`native/build.sh`). The hosted page has them.
- Hyperparameter, runtime and ghost-commit verdicts exist but have not met a real drop yet.
- A first question reads the public archive: 23 s to 307 s in our 5 cases; a repeat, under 1 s.
- Verdicts explain incentive (miner pay), not dividends.

## Reproduce

```
pip install -e ".[test]" && pytest -q
python scripts/numbers.py     # every number here, from data/proof/ into numbers.json
```

Yuma Replay (started during this hackathon) stays: `yumareplay explain / whatif / history / check / preflight` and /replay.

Built by AI agents (Claude) run by Touko Ursin
