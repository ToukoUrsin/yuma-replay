### yuma why: SN34 UID 86

**Verdict:** Validator UID 135 (91.3% of stake) revealed weights at block 9,686,602 (commit 9686295-12, 9686396-7, 9686497-26) that dropped you at epoch 9,686,953 (55,704 -> 0 u16 (125,460,700,338 -> 0 rao)); undoing that one input restores 100.0% (55,704 u16, 125,460,700,275 rao).

*engine: subtensor v499 (native Rust epoch); verified against chain: E2 9,686,953: 256/256 UIDs equal, 9/9 stored vectors byte-exact, payouts 256/256 to the rao; E1 9,686,593: 256/256 UIDs equal, 9/9 stored vectors byte-exact, payouts 256/256 to the rao*

Pay: epoch 9,686,593 -> 9,686,953: chain 55,704 -> 0 u16, replay 55,704 -> 0 u16 (125,460,700,338 -> 0 rao)

Each row: epoch E2 replayed with only that input set back to its E1 value.

| Input undone | Hotkey | Stake (E2) | Weight on you E1 -> E2 | Restored | u16 | rao |
|---|---|---|---|---|---|---|
| weights of UID 135 | 5HjBSe…68LQ | 91.3% | 0.8500 -> 0.0000 | **100.0%** | 55,704 | 125,460,700,275 |
| stake of UID 44 | 5H9UA4…4wsh | 0.0% |  | **0.0%** | 0 | 0 |
| weights of UID 47 | 5E4z3h…ULde | 1.2% | 0.8500 -> 0.8500 | **0.0%** | 0 | 0 |
| stake of UID 47 | 5E4z3h…ULde | 1.2% |  | **0.0%** | 0 | 0 |
| weights of UID 72 | 5E2LP6…eZ5u | 0.2% | 0.8500 -> 0.0000 | **0.0%** | 0 | 0 |
| stake of UID 72 | 5E2LP6…eZ5u | 0.2% |  | **0.0%** | 0 | 0 |
| weights of UID 134 | 5CAQAg…7FmJ | 1.3% | 0.0000 -> 0.0000 | **0.0%** | 0 | 0 |
| stake of UID 134 | 5CAQAg…7FmJ | 1.3% |  | **0.0%** | 0 | 0 |

On chain:

- UID 135 (5HjBSe…68LQ): row changed at block 9,686,602 (reveal); its weight on you 65535 -> 0 (u16, row sum 77,100 -> 68,984); events TimelockedWeightsRevealed, WeightsSet; commits consumed: 9686295-12 (drand round 34680000), 9686396-7 (drand round 34680001), 9686497-26 (drand round 34680000); checked: one reveal changed the row in this window

Checks:

- (a) pass: UID 86 has had hotkey 5FvYcv…9T8U from block 9,686,000 to 9,687,300.
- (b) pass: Registered at block 9,338,351 (348,949 blocks before 9,687,300; immunity 5,000).
- (c) fail: Weighted by 3 validator(s) holding 7.2% of active stake, below kappa (50.0%): consensus for UID 86 is 0 (run_epoch.rs:1008) and every weight on it is clipped to 0 (run_epoch.rs:1012).
- (e-hyper) pass: No hyperparameter change between E1 and E2 (all subnet hyperparameters the epoch reads).
- (e-runtime) pass: Same runtime (spec 499) ran E1 and E2.
- (e-activity) pass: No validator holding stake went past the activity cutoff between E1 and E2.
- (e-clipping) info: At E2, consensus clipping removed stake-weighted 0.061315 of UID 86's weight (run_epoch.rs:1012); consensus 0.000000, 7.2% of active stake weights it.
- (honesty) info: A weight-history reading (largest stake x weight drop on you) names the same validator (UID 135); the replay adds how much it explains (100.0%) and the extrinsic.

Reproduce:

```
pip install "git+https://github.com/ToukoUrsin/yuma-replay"
yuma why 86 --netuid 34 --from 9686000 --to 9687300
```

Full trace: {base_url}/why/34/86?e=9686953
