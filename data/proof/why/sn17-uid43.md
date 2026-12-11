### yuma why: SN17 UID 43

**Verdict:** No single input explains the drop at epoch 9,654,930 (65,535 -> 0 u16 (147,600,823,680 -> 0 rao)): the best one alone restores 0.0%. Together 2 inputs restore 100.0% (65,535 u16, 147,600,823,680 rao): Validator UID 251 (33.1% of stake) revealed weights at block 9,654,576 (commit 9654498-10) (alone 0.0%); Validator UID 42 (18.0% of stake) revealed weights at block 9,654,930 (commit 9654719-18) (alone 0.0%). The last input is interchangeable: undoing instead weights of UID 199 (100.0%), weights of UID 2 (100.0%), weights of UID 230 (100.0%) also completes the set.

*engine: subtensor v498 (native Rust epoch); verified against chain: E2 9,654,930: 256/256 UIDs equal, 9/9 stored vectors byte-exact, payouts 256/256 to the rao; E1 9,654,570: 256/256 UIDs equal, 9/9 stored vectors byte-exact, payouts 256/256 to the rao*

Pay: epoch 9,654,570 -> 9,654,930: chain 65,535 -> 0 u16, replay 65,535 -> 0 u16 (147,600,823,680 -> 0 rao)

Each row: epoch E2 replayed with only that input set back to its E1 value.

| Input undone | Hotkey | Stake (E2) | Weight on you E1 -> E2 | Restored | u16 | rao |
|---|---|---|---|---|---|---|
| weights of UID 2 | 5CAQAg…7FmJ | 12.2% | 1.0000 -> 0.0000 | **0.0%** | 0 | 0 |
| stake of UID 2 | 5CAQAg…7FmJ | 12.2% |  | **0.0%** | 0 | 0 |
| weights of UID 42 | 5CcEPL…Rt5N | 18.0% | 1.0000 -> 0.0000 | **0.0%** | 0 | 0 |
| stake of UID 42 | 5CcEPL…Rt5N | 18.0% |  | **0.0%** | 0 | 0 |
| stake of UID 81 | 5E21RZ…XK17 | 0.2% |  | **0.0%** | 0 | 0 |
| weights of UID 106 | 5CsvRJ…2zVp | 2.1% | 1.0000 -> 0.0000 | **0.0%** | 0 | 0 |
| stake of UID 106 | 5CsvRJ…2zVp | 2.1% |  | **0.0%** | 0 | 0 |
| weights of UID 122 | 5EX79x…SL17 | 0.7% | 1.0000 -> 0.0000 | **0.0%** | 0 | 0 |

Greedy set (best first): weights of UID 251 -> 0.0% + weights of UID 42 -> 100.0%

On chain:

- UID 251 (5EhrAF…gsWL): row changed at block 9,654,576 (reveal); its weight on you 65535 -> 0 (u16, row sum 65,535 -> 65,535); events TimelockedWeightsRevealed, WeightsSet; commits consumed: 9654498-10 (drand round 34551901); checked: one reveal changed the row in this window
- UID 42 (5CcEPL…Rt5N): row changed at block 9,654,930 (reveal); its weight on you 65535 -> 0 (u16, row sum 65,535 -> 65,535); events TimelockedWeightsRevealed, WeightsSet; commits consumed: 9654719-18 (drand round 34553271); checked: one reveal changed the row in this window

Checks:

- (a) pass: UID 43 has had hotkey 5H4SRD…C8X2 from block 9,654,500 to 9,655,000.
- (b) pass: Registered at block 9,401,168 (253,832 blocks before 9,655,000; immunity 5,000).
- (c) fail: Weighted by 2 validator(s) holding 6.1% of active stake, below kappa (50.0%): consensus for UID 43 is 0 (run_epoch.rs:1008) and every weight on it is clipped to 0 (run_epoch.rs:1012).
- (e-hyper) pass: No hyperparameter change between E1 and E2 (all subnet hyperparameters the epoch reads).
- (e-runtime) pass: Same runtime (spec 498) ran E1 and E2.
- (e-activity) pass: No validator holding stake went past the activity cutoff between E1 and E2.
- (e-clipping) info: At E2, consensus clipping removed stake-weighted 0.060685 of UID 43's weight (run_epoch.rs:1012); consensus 0.000000, 6.1% of active stake weights it.
- (honesty) info: A weight-history reading would name UID 251; undoing it restores 0.0%.

Reproduce:

```
pip install "git+https://github.com/ToukoUrsin/yuma-replay"
yuma why 43 --netuid 17 --from 9654500 --to 9655000
```

Full trace: {base_url}/why/17/43?e=9654930
