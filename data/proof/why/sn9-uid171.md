### yuma why: SN9 UID 171

**Verdict:** No single input explains the drop at epoch 9,679,778 (27,247 -> 13,139 u16 (61,368,056,037 -> 29,593,546,376 rao)): the best one alone restores 12.7%. Together 5 inputs restore 98.8% (27,080 u16, 60,992,224,157 rao): Validator UID 254 (40.0% of stake) set weights at block 9,679,767 (extrinsic 9679767-25) (alone 12.7%); Validator UID 22 (5.2% of stake) set weights at block 9,679,772 (extrinsic 9679772-8) (alone 1.5%); Validator UID 40 (2.4% of stake) set weights at block 9,679,419 (extrinsic 9679419-9) (alone 0.7%); Validator UID 236 (1.4% of stake) set weights at block 9,679,776 (extrinsic 9679776-5) (alone 0.4%); Validator UID 76 (0.8% of stake) set weights at block 9,679,775 (extrinsic 9679775-26) (alone 0.2%). The last input is interchangeable: undoing instead weights of UID 64 (98.4%) also completes the set.

*engine: subtensor v498 (native Rust epoch); verified against chain: E2 9,679,778: 256/256 UIDs equal, 9/9 stored vectors byte-exact, payouts 256/256 to the rao; E1 9,679,418: 256/256 UIDs equal, 9/9 stored vectors byte-exact, payouts 256/256 to the rao*

Pay: epoch 9,679,418 -> 9,679,778: chain 27,247 -> 13,139 u16, replay 27,247 -> 13,139 u16 (61,368,056,037 -> 29,593,546,376 rao)

Each row: epoch E2 replayed with only that input set back to its E1 value.

| Input undone | Hotkey | Stake (E2) | Weight on you E1 -> E2 | Restored | u16 | rao |
|---|---|---|---|---|---|---|
| weights of UID 254 | 5E2LP6…eZ5u | 40.0% | 0.5000 -> 0.2000 | **12.7%** | 14,936 | 33,640,767,105 |
| weights of UID 22 | 5H3dAo…dXrF | 5.2% | 0.5000 -> 0.2000 | **1.5%** | 13,348 | 30,063,312,583 |
| weights of UID 40 | 5CAQAg…7FmJ | 2.4% | 0.5000 -> 0.2000 | **0.7%** | 13,235 | 29,809,905,676 |
| weights of UID 236 | 5G9hfk…wrc5 | 1.4% | 0.5000 -> 0.2000 | **0.4%** | 13,196 | 29,721,213,263 |
| weights of UID 76 | 5GP7c3…VCMi | 0.8% | 0.5000 -> 0.2000 | **0.2%** | 13,172 | 29,668,741,785 |
| weights of UID 68 | 5FLoWC…Rv8m | 0.5% | 0.5000 -> 0.2000 | **0.1%** | 13,160 | 29,639,658,874 |
| weights of UID 64 | 5DRw8P…ZJs9 | 0.9% | 0.5000 -> 0.3465 | **0.1%** | 13,156 | 29,632,325,721 |
| weights of UID 117 | 5CV1Fd…WSL9 | 0.6% | 0.5000 -> 0.3465 | **0.1%** | 13,151 | 29,620,146,859 |

Greedy set (best first): weights of UID 254 -> 12.7% + weights of UID 22 -> 14.7% + weights of UID 40 -> 15.6% + weights of UID 236 -> 56.3% + weights of UID 76 -> 98.8%

On chain:

- UID 254 (5E2LP6…eZ5u): row changed at block 9,679,767 (set_weights); its weight on you 65535 -> 16384 (u16, row sum 131,070 -> 81,919); extrinsic 9679767-25; events WeightsSet
- UID 22 (5H3dAo…dXrF): row changed at block 9,679,772 (set_weights); its weight on you 65535 -> 16384 (u16, row sum 131,070 -> 81,919); extrinsic 9679772-8; events WeightsSet
- UID 40 (5CAQAg…7FmJ): row changed at block 9,679,419 (set_weights); its weight on you 65535 -> 16384 (u16, row sum 131,070 -> 81,919); extrinsic 9679419-9; events WeightsSet
- UID 236 (5G9hfk…wrc5): row changed at block 9,679,776 (set_weights); its weight on you 65535 -> 16384 (u16, row sum 131,070 -> 81,919); extrinsic 9679776-5; events WeightsSet
- UID 76 (5GP7c3…VCMi): row changed at block 9,679,775 (set_weights); its weight on you 65533 -> 16384 (u16, row sum 131,068 -> 81,919); extrinsic 9679775-26; events WeightsSet

Checks:

- (a) pass: UID 171 has had hotkey 5Gs3QB…4Lnh from block 9,679,300 to 9,679,800.
- (b) pass: Registered at block 8,944,744 (735,056 blocks before 9,679,800; immunity 5,000).
- (c) pass: 11 active validator(s) holding 100.0% of active stake weight UID 171 at epoch 9,679,778.
- (e-hyper) pass: No hyperparameter change between E1 and E2 (all subnet hyperparameters the epoch reads).
- (e-runtime) pass: Same runtime (spec 498) ran E1 and E2.
- (e-activity) pass: No validator holding stake went past the activity cutoff between E1 and E2.
- (e-clipping) info: At E2, consensus clipping removed stake-weighted 0.002467 of UID 171's weight (run_epoch.rs:1012); consensus 0.200002, 100.0% of active stake weights it.
- (honesty) info: A weight-history reading (largest stake x weight drop on you) names the same validator (UID 254); the replay adds how much it explains (12.7%) and the extrinsic.

Reproduce:

```
pip install "git+https://github.com/ToukoUrsin/yuma-replay"
yuma why 171 --netuid 9 --from 9679300 --to 9679800
```

Full trace: {base_url}/why/9/171?e=9679778
