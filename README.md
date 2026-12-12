# Yuma Debugger

(repo: yuma-replay) Why did my pay drop, or why is it zero? Give it a UID or hotkey. It finds the epoch where the pay dropped, reruns it in subtensor's own Rust epoch code at the runtime that ran it, names the cause and proves it: undo that one input, replay, see how much pay comes back.

```
pip install "git+https://github.com/ToukoUrsin/yuma-replay"
yuma why <uid> --netuid N     # or a hotkey; --md for a GitHub issue, --json for everything
```

One command, `yuma`: `yuma why`, `yuma diff` (a subtensor change replayed on real epochs) and `yuma replay` (replay and pre-flight; `yumareplay` is kept as an alias). Pre-flight (`yuma replay preflight`, the [/replay](https://hk-2026-bittensor-global-next.fly.dev/replay) page, which shows a subnet's epoch math now) shows what consensus would clip from a weight row before you send it. It is not a forecast of validator trust: in its own backtest (528 real weight changes, [numbers.json](numbers.json) `preflight`) "nothing changes" (last epoch's value) was closer to the trust the chain stored, mean error 0.011 against pre-flight's 0.028, and closer in 422 of 528. The /replay page runs the Python port of the epoch; `yuma why` and the verdict pages run subtensor's own code. Hosted (read-only): https://hk-2026-bittensor-global-next.fly.dev

**Platform.** The native engine ships as prebuilt runners for Linux x86_64 (glibc 2.39+). Validator dividends verdicts need it. Elsewhere the CLI uses the labelled Python port, which answers miner incentive only. On macOS or Windows, use the hosted page or its API.

**Fresh install.** Run on a clean Linux machine (Ubuntu 24.04, Python 3.12, empty venv) on 12 Dec 2026, from a copy of this repo; trimmed:

```
$ python3 -m venv /tmp/f && /tmp/f/bin/pip install -q ./
$ /tmp/f/bin/yuma why 43 --netuid 17 --epoch 9654930
yuma why: SN17 UID 43 - first read, proof running            (5.26 s, storage only)
  Pay fell at epoch 9,654,930: stored Incentive 65,535 -> 0 u16 (epoch before: 9,654,570).
  Weight-history candidate: validator UID 251 (33.1% of stake weight) ...
Downloading subtensor's epoch runner v498 (8.5 MB) ...
Runner v498 verified (sha256 7786e5a5021c650b...)
yuma why: SN17 UID 43                                        (validator_weights_set)
  No single input explains the drop at epoch 9,654,930 (65,535 -> 0 u16): the best one
  alone restores 0.0%. Together 2 inputs restore 100.0% (65,535 u16): Validator UID 251
  (33.1% of active stake) revealed weights at block 9,654,576 (alone 0.0%); Validator
  UID 42 (18.0% of active stake) revealed weights at block 9,654,930 (alone 0.0%). ...
engine: subtensor v498 (native Rust epoch); verified against chain: E2 9,654,930:
  256/256 UIDs equal, 9/9 stored vectors byte-exact, payouts 256/256 to the rao ...
reproduce: yuma why 43 --netuid 17 --epoch 9654930 | 23.15 s, archive reads live 254, cached 27
```

## What it finds that a weight-history reading gets wrong

- **Two reveals together.** SN17 UID 43 ([verdict](https://hk-2026-bittensor-global-next.fly.dev/why/17/43?e=9654930), `yuma why 43 --netuid 17 --epoch 9654930`): undoing validator 251's reveal alone brings back 0% of the pay; undoing 251 and 42 together brings back 100%. Together they hold 51.1% of active stake: with their old weights back, the stake weighting UID 43 clears kappa (50%); either one alone does not. The set is not unique, and the page says so: 251 plus any one of 42, 199, 2 or 230 lifts UID 43 back over kappa. Reading weight history names one validator and stops there. SN9 UID 171 ([verdict](https://hk-2026-bittensor-global-next.fly.dev/why/9/171?e=9679778)): 5 set_weights calls restore 98.8%. In the baseline, 26 of 49 drops need 2-6 changes ([cases.jsonl](data/proof/baseline/cases.jsonl), [summary.json](data/proof/baseline/summary.json)).
- **Commit-reveal mask.** SN13 UID 170, a new miner: 3 validators with 67.5% of active stake have it in their stored Weights rows, but each had a commit pending from before it registered, so the epoch drops those weights ([verdict](https://hk-2026-bittensor-global-next.fly.dev/why/13/170?e=9697774)). Storage says "weighted"; the epoch says 0.
- **One validator's weights.** SN34 UID 86 ([verdict](https://hk-2026-bittensor-global-next.fly.dev/why/34/86?e=9686953)): one validator's reveal explains the drop. Here weight history names the same validator; the replay adds how much of the pay that one change brings back, checked against the chain.

![SN34 UID 86 verdict](docs/img/verdict-sn34-uid86.png)

- **Consensus clipping.** SN83 UID 154 ([verdict](https://hk-2026-bittensor-global-next.fly.dev/why/83/154?e=9695184), `yuma why 154 --netuid 83 --epoch 9695184`): weighted by 0.4% of active stake, under kappa, clipped to 0 at run_epoch.rs:1012.
- **Validators' dividends.** SN43 UID 217 ([verdict](https://hk-2026-bittensor-global-next.fly.dev/why/43/217?e=9696304)): dividends 1,624 -> 944 (u16) at epoch 9,696,304; validator UID 20 (93.9% of active stake) revealed new weights (87.8% alone), plus its own bond row: 100.3% together.
- **Ghost commit.** Validator SN54 UID 59 ([verdict](https://hk-2026-bittensor-global-next.fly.dev/why/54/59?e=9690173)): its newest weights lived 4 blocks before an older commit overwrote them.

**Honest baseline** ([cases.jsonl](data/proof/baseline/cases.jsonl), [summary.json](data/proof/baseline/summary.json), [scripts/baseline/](scripts/baseline/)). On 49 real single-epoch drops (32 subnets), undoing the replay's pick restores the same share as undoing the validator with the largest stake x weight drop: 72.9% both. On single-cause drops the replay names the same validator as reading weight history. On 26 of 49, the biggest single change brings back only 49.1% on average; the replay finds the 2-6 changes that together bring back 94.5%. (94.5% is the mean over the 23 of those 26 where such a set reached 90%.) A plain weight-history heuristic does almost as well on those 23: undoing the same number of validators, ranked by stake x weight drop, brings back 94.1% (the 0.3-point difference has a 95% CI of -0.1 to 1.2, which includes 0; numbers.json `baseline.topk_*`). So on these 49 drops the replay does not pick better causes than weight history. What it adds is what weight history cannot give: the answer checked against the chain (the replayed epoch equals what the chain stored, byte for byte, and payouts to the rao, with the share each undo brings back measured, not estimated), and the cases where reading stored Weights rows gets the answer wrong: a commit-reveal mask (validators' rows in storage weight you, the epoch drops them), consensus clipping (weight under kappa clipped to 0), a ghost commit (an older commit overwriting newer weights) and interchangeable sets at kappa (SN17 UID 43 above). Among the 529 stored verdicts (numbers.json `whys.classes`) these are rare: 1 commit-reveal mask, 1 consensus clipping, 2 ghost commits.

## How it works

1. **Search**: the stored Incentive (Dividends for a validator) at every epoch of the window (default: the last ~7 days), from the hosted pay index where it covers the blocks and the archive for the rest. A drop is a fall of more than 30% from one epoch to the next, from at least 1,000 u16: the same rule on the site, /drops, the API and the CLI. The newest drop in the window is explained; the index's pick is read from the archive again. A window without a drop gets a "no drop" answer naming its largest fall. `--epoch E` (the page's `?e=E`) replays the epoch you name without a search.
2. **Proof**: read the storage the epoch reads, run pallet-subtensor's epoch at the runtime's tag, check it against the chain (vectors byte for byte, Bonds, payouts to the rao), replay with one input set back, find the smallest set restoring 90%+, and follow each change to its extrinsic. [Validation](native/VALIDATION.md): 124/124 replayed epochs byte-exact (every finney subnet with a Yuma epoch in 2 days, 124 of 126 replayed), payouts 30,260/30,260 UIDs to the rao. The /replay page's Python port matched 118/121 subnets (recorded 3 Dec).

## Track 2 criteria

- **Problem and users.** "Why is my incentive 0?" recurs in subnet channels and issues; miners, validators, subnet owners answering by hand, and subtensor reviewers.
- **Utility.** One link or command, with a paste-ready GitHub issue ([verdict.py](yumareplay/verdict.py)).
- **Execution.** Subtensor's own code, checked against the chain on every answer; 529 stored verdicts on 74 subnets; `pytest -q` offline on cached real epochs.
- **Developer experience.** `pip install` and one command; `--md` prints a paste-ready GitHub issue, `--json` the full result ([docs/why-schema.md](docs/why-schema.md)); every answer ends with the command that reproduces it; `pytest -q` runs offline on recorded epochs; the hosted page needs no install.
- **Originality.** It answers "why did my pay drop" by rerunning the epoch in subtensor's own code at the runtime that ran it and undoing inputs one at a time, so a cause is measured (how much pay it brings back), not read off weight history, and every answer is checked against the chain.
- **Interoperability.** CLI, HTTP API ([/api/docs](https://hk-2026-bittensor-global-next.fly.dev/api/docs)), JSON schema ([docs/why-schema.md](docs/why-schema.md)), and a GitHub Action for `yuma diff` on subtensor PRs ([examples/subtensor-pr-diff.yml](examples/subtensor-pr-diff.yml); run locally only so far, see below).

## Also here: yuma diff, runtime 481 and the Action

Secondary to `yuma why`; each claim points at its proof file.

- **`yuma diff`** replays real finney epochs with two subtensor versions and lists what changes per UID, to the rao ([data/proof/diff/](data/proof/diff/): reports for v481 -> v482, v479 -> v501 and v501 -> v502, with `-check` files for the first two).
- **Runtime 481 underpaid miners 9,213.5 alpha** on 8 subnets over 343 epochs (blocks 9,319,004 to 9,334,380, 19-21 Oct 2026): funded PendingServerEmission against the IncentiveAlphaEmittedToMiners event, read from the archive by [scripts/rt481_sweep.py](scripts/rt481_sweep.py) ([data/proof/rt481/sweep.json](data/proof/rt481/sweep.json); `--check` re-reads it, 343/343 rows equal). `yuma diff v481 v482` on 16 of those epochs: +602.86 alpha to miners under v482, equal in each epoch to the chain's funded-minus-paid shortfall ([v481-v482.md](data/proof/diff/v481-v482.md)). Subtensor commit 2c7f792f (20 Oct 2026, between v481 and v482) fixed it; [PR #3269](https://github.com/RaoFoundation/subtensor/pull/3269), another author's PR with the same title, was closed unmerged and is used only as a test input.
- **The GitHub Action** ([action.yml](action.yml), [examples/subtensor-pr-diff.yml](examples/subtensor-pr-diff.yml)) runs `yuma diff` on a pull request. It has been run end to end only locally, with `act`, on a v501 -> v502 pull request event ([data/proof/diff/action-v501-v502/](data/proof/diff/action-v501-v502/): job.log, act-steps.txt and the report it wrote). It has not run on a real subtensor PR yet.

## Limits

- **SN50 UID 125** ([synth-subnet #365](https://github.com/synthdataco/synth-subnet/issues/365)): the answer is that no validator weights it; its 4 largest validators (98.8% of active stake) never did in 6 sampled blocks ([verdict](https://hk-2026-bittensor-global-next.fly.dev/why/50/125?e=9695577)). Storage alone gives the same answer. The issue asks why its axon gets no queries; the chain cannot show queries, so this does not answer that.
- Hyperparameter and runtime verdicts exist but have not met a real drop yet.

## Reproduce

```
pip install -e ".[test]" && pytest -q
python scripts/numbers.py     # every number here, from data/ into numbers.json
```

Built by AI agents (Claude) run by Touko Ursin. MIT.
