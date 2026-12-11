# Native engine validation (finney)

Each row: one finney subnet epoch, read from chain storage, replayed by subtensor's own epoch code built at the git tag of the runtime spec that executed the epoch block, and compared with what the chain stored at that block.

## Method

- **Dump** (`yumareplay/native.py: dump`): every SubtensorModule item keyed by the subnet (and its mechanism indices), plus the account-keyed items of its hotkeys and their parents/children, raw, at block E-1; the weight rows and LastUpdate entries that commit-reveal revealed in `on_initialize` at E (before the epoch) from E; the pending timelocked weight commits (`TimelockedWeightCommits`) as they stand after that reveal, i.e. read at E without the entries committed by extrinsics in block E (the epoch masks a validator's weights to UIDs registered after its earliest pending commit); the Pending* emission at E-2..E+1 for the budgets. The latest epoch is read from the lite endpoint (entrypoint-finney) when it is under 170 blocks old, otherwise from the archive.
- **Replay** (`native/harness/replay_harness.rs`, see BUILD.md): the pallet's unit-test binary at tag vNNN loads that storage and calls `epoch_with_mechanism_budgets`, the call `distribute_emission` makes on chain. No subtensor code is changed.
- **Byte-exact** means all of: every output vector the epoch stores (Incentive and ConsensusByMechanism per mechanism, Dividends, Emission, ValidatorTrust, Consensus, ValidatorPermit, Active, StakeWeight) has identical SCALE bytes; every Bonds row is identical; and every UID's miner payout in each `IncentiveAlphaEmittedToMiners` event at E equals the replay to the rao.
- **Budget pin**: the miner budget is exact (Pending(E-1) + one block, and it equals the chain's event sum). The validator (dividend) budget's last per-block increment is floored per pool and not stored anywhere, so it can be off by 1-3 rao. When only the Emission vector (or, on multi-mechanism subnets, the netuid-level aggregates) differs while payouts and Bonds already match, the replay is rerun with the dividend budget moved by -3..+3 rao. The pin column says how many rao; 0 = as dumped.

## Summary

Runtime spec 502 (tag v502), one recent epoch per subnet:

| Set | Byte-exact / replayed |
|---|---|
| All subnets | **41/41** |
| Commit-reveal | 33/33 |
| Yuma3 | 16/16 |
| Multi-mechanism (2 mechanisms) | 10/10 |
| Liquid alpha | 3/3 |
| Older spec 498 (tag v498) | 3/3 |
| Older spec 499 (tag v499) | 4/4 |
| Older spec 501 (tag v501) | 6/6 |

Miner payouts: 14120/14120 UID payouts equal to the rao over all replayed epochs. Replay time (epoch only, inside the runner): median 5.143 ms, max 80.281 ms; whole runner process median 25.2 ms. Dump median 18.345 s.

Budget pins: SN1 (spec 502) +1 rao, SN3 (spec 502) -1 rao, SN4 (spec 502) -1 rao, SN10 (spec 502) -1 rao, SN15 (spec 502) -1 rao, SN20 (spec 502) -1 rao, SN25 (spec 502) -1 rao, SN30 (spec 502) +1 rao, SN46 (spec 502) -1 rao, SN84 (spec 502) -1 rao, SN89 (spec 502) +1 rao, SN16 (spec 501) -1 rao, SN30 (spec 501) -1 rao, SN1 (spec 499) -1 rao, SN12 (spec 499) +1 rao, SN30 (spec 499) -1 rao, SN1 (spec 498) -1 rao (17 of 54 replays; all others exact with the budgets as dumped).

## Per subnet

| SN | spec / runner | epoch block | n | CR | Y3 | LA | mech | revealed at E | payouts UIDs equal / total | vectors equal | Bonds | byte-exact | pin (rao) | epoch ms | read from |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 502 / v502 | 9696977 | 256 | Y |  |  | 1 | 4 | 256/256 | 9/9 | equal | **yes** | +1 | 4.853 | lite |
| 2 | 502 / v502 | 9695625 | 256 | Y | Y | Y | 1 | 1 | 256/256 | 9/9 | equal | **yes** | 0 | 80.281 | archive |
| 3 | 502 / v502 | 9695624 | 256 | Y |  |  | 1 | 0 | 256/256 | 9/9 | equal | **yes** | -1 | 5.391 | archive |
| 4 | 502 / v502 | 9697063 | 256 | Y |  |  | 1 | 5 | 256/256 | 9/9 | equal | **yes** | -1 | 4.863 |  |
| 5 | 502 / v502 | 9695622 | 256 | Y |  |  | 1 | 3 | 256/256 | 9/9 | equal | **yes** | 0 | 8.862 | archive |
| 6 | 502 / v502 | 9695621 | 256 | Y |  |  | 1 | 3 | 256/256 | 9/9 | equal | **yes** | 0 | 5.149 | archive |
| 7 | 502 / v502 | 9695752 | 256 | Y | Y |  | 1 | 2 | 256/256 | 9/9 | equal | **yes** | 0 | 5.958 |  |
| 8 | 502 / v502 | 9695619 | 256 | Y |  |  | 1 | 9 | 256/256 | 9/9 | equal | **yes** | 0 | 5.662 | archive |
| 9 | 502 / v502 | 9695618 | 256 |  |  |  | 1 | 0 | 256/256 | 9/9 | equal | **yes** | 0 | 5.015 | archive |
| 10 | 502 / v502 | 9695617 | 256 |  |  |  | 1 | 0 | 256/256 | 9/9 | equal | **yes** | -1 | 4.558 | archive |
| 11 | 502 / v502 | 9695616 | 256 | Y |  |  | 1 | 2 | 256/256 | 9/9 | equal | **yes** | 0 | 5.459 | archive |
| 12 | 502 / v502 | 9695615 | 64 | Y | Y |  | 2 | 1 | 128/128 | 11/11 | equal | **yes** | 0 | 3.514 | archive |
| 13 | 502 / v502 | 9695614 | 256 | Y |  |  | 1 | 6 | 256/256 | 9/9 | equal | **yes** | 0 | 5.543 | archive |
| 14 | 502 / v502 | 9695613 | 256 | Y | Y |  | 1 | 4 | 256/256 | 9/9 | equal | **yes** | 0 | 5.452 | archive |
| 15 | 502 / v502 | 9695612 | 256 | Y | Y | Y | 1 | 4 | 256/256 | 9/9 | equal | **yes** | -1 | 36.617 | archive |
| 17 | 502 / v502 | 9695610 | 256 | Y |  |  | 1 | 2 | 256/256 | 9/9 | equal | **yes** | 0 | 4.672 | archive |
| 20 | 502 / v502 | 9695608 | 256 | Y |  |  | 1 | 4 | 256/256 | 9/9 | equal | **yes** | -1 | 5.497 | archive |
| 21 | 502 / v502 | 9695606 | 256 | Y |  |  | 1 | 3 | 256/256 | 9/9 | equal | **yes** | 0 | 5.745 | archive |
| 22 | 502 / v502 | 9695605 | 256 | Y |  |  | 1 | 3 | 256/256 | 9/9 | equal | **yes** | 0 | 4.962 | archive |
| 25 | 502 / v502 | 9697042 | 256 | Y |  |  | 1 | 6 | 256/256 | 9/9 | equal | **yes** | -1 | 5.473 | lite |
| 26 | 502 / v502 | 9695711 | 225 | Y | Y |  | 1 | 2 | 225/225 | 9/9 | equal | **yes** | 0 | 5.103 | archive |
| 27 | 502 / v502 | 9695600 | 256 | Y | Y |  | 1 | 0 | 256/256 | 9/9 | equal | **yes** | 0 | 5.678 | archive |
| 30 | 502 / v502 | 9697037 | 66 |  |  |  | 1 | 0 | 66/66 | 9/9 | equal | **yes** | +1 | 2.557 | lite |
| 35 | 502 / v502 | 9695726 | 256 | Y | Y |  | 1 | 1 | 256/256 | 9/9 | equal | **yes** | 0 | 5.844 | archive |
| 44 | 502 / v502 | 9697023 | 256 |  |  |  | 2 | 0 | 512/512 | 11/11 | equal | **yes** | 0 | 10.605 | lite |
| 46 | 502 / v502 | 9697021 | 256 |  | Y |  | 1 | 0 | 256/256 | 9/9 | equal | **yes** | -1 | 2.986 | lite |
| 57 | 502 / v502 | 9695702 | 10 |  | Y |  | 1 | 0 | 10/10 | 9/9 | equal | **yes** | 0 | 1.247 | archive |
| 62 | 502 / v502 | 9697005 | 256 |  |  |  | 1 | 0 | 256/256 | 9/9 | equal | **yes** | 0 | 4.86 | lite |
| 68 | 502 / v502 | 9696999 | 64 | Y |  |  | 2 | 4 | 128/128 | 11/11 | equal | **yes** | 0 | 3.751 | lite |
| 70 | 502 / v502 | 9696873 | 128 | Y | Y |  | 2 | 2 | 256/256 | 11/11 | equal | **yes** | 0 | 5.061 | lite |
| 82 | 502 / v502 | 9696978 | 82 |  | Y |  | 1 | 0 | 82/82 | 9/9 | equal | **yes** | 0 | 2.031 | lite |
| 84 | 502 / v502 | 9695679 | 256 | Y | Y |  | 1 | 2 | 256/256 | 9/9 | equal | **yes** | -1 | 4.901 | archive |
| 87 | 502 / v502 | 9696980 | 256 | Y |  |  | 2 | 2 | 512/512 | 11/11 | equal | **yes** | 0 | 11.079 | lite |
| 89 | 502 / v502 | 9696979 | 256 | Y |  |  | 2 | 7 | 512/512 | 11/11 | equal | **yes** | +1 | 8.758 | lite |
| 93 | 502 / v502 | 9696974 | 256 | Y |  |  | 2 | 4 | 512/512 | 11/11 | equal | **yes** | 0 | 11.05 | lite |
| 104 | 502 / v502 | 9696963 | 64 | Y |  |  | 2 | 0 | 128/128 | 11/11 | equal | **yes** | 0 | 3.023 | lite |
| 106 | 502 / v502 | 9696961 | 256 | Y | Y | Y | 1 | 6 | 256/256 | 9/9 | equal | **yes** | 0 | 28.627 | lite |
| 107 | 502 / v502 | 9696960 | 100 | Y |  |  | 2 | 7 | 200/200 | 11/11 | equal | **yes** | 0 | 5.396 | lite |
| 115 | 502 / v502 | 9695512 | 256 | Y | Y |  | 1 | 2 | 256/256 | 9/9 | equal | **yes** | 0 | 4.315 | archive |
| 120 | 502 / v502 | 9695507 | 1000 | Y |  |  | 2 | 0 | 2000/2000 | 11/11 | equal | **yes** | 0 | 10.102 | archive |
| 130 | 502 / v502 | 9695729 | 256 | Y | Y |  | 1 | 2 | 256/256 | 9/9 | equal | **yes** | 0 | 6.154 | archive |
| 16 | 501 / v501 | 9694167 | 84 | Y | Y |  | 1 | 1 | 84/84 | 9/9 | equal | **yes** | -1 | 2.449 |  |
| 18 | 501 / v501 | 9695013 | 257 | Y |  |  | 1 | 8 | 257/257 | 9/9 | equal | **yes** | 0 | 6.218 |  |
| 19 | 501 / v501 | 9694529 | 256 |  |  |  | 1 | 0 | 256/256 | 9/9 | equal | **yes** | 0 | 6.151 |  |
| 30 | 501 / v501 | 9695237 | 66 |  |  |  | 1 | 0 | 66/66 | 9/9 | equal | **yes** | -1 | 2.423 |  |
| 62 | 501 / v501 | 9695205 | 256 |  |  |  | 1 | 0 | 256/256 | 9/9 | equal | **yes** | 0 | 5.977 |  |
| 82 | 501 / v501 | 9695178 | 82 |  | Y |  | 1 | 0 | 82/82 | 9/9 | equal | **yes** | 0 | 2.411 |  |
| 1 | 499 / v499 | 9689948 | 256 | Y |  |  | 1 | 4 | 256/256 | 9/9 | equal | **yes** | -1 | 5.137 | archive |
| 12 | 499 / v499 | 9689855 | 64 | Y | Y |  | 2 | 1 | 128/128 | 11/11 | equal | **yes** | +1 | 3.111 | archive |
| 30 | 499 / v499 | 9689837 | 66 |  |  |  | 1 | 0 | 66/66 | 9/9 | equal | **yes** | -1 | 1.905 | archive |
| 82 | 499 / v499 | 9689778 | 82 |  | Y |  | 1 | 0 | 82/82 | 9/9 | equal | **yes** | 0 | 2.223 | archive |
| 1 | 498 / v498 | 9669945 | 256 | Y |  |  | 1 | 5 | 256/256 | 9/9 | equal | **yes** | -1 | 5.303 | archive |
| 30 | 498 / v498 | 9669677 | 66 |  |  |  | 1 | 0 | 66/66 | 9/9 | equal | **yes** | 0 | 2.02 | archive |
| 82 | 498 / v498 | 9669978 | 82 |  | Y |  | 1 | 0 | 82/82 | 9/9 | equal | **yes** | 0 | 2.802 | archive |

## Mismatches

None.

**Resolved: SN13 at E 9,695,614** (was 207 Consensus entries, 7 Bonds rows and 248 payouts off). Cause: the dumper did not copy the pending commits (`TimelockedWeightCommits`, `WeightCommits`; it treated them as not read by the epoch). On a commit-reveal subnet `epoch_mechanism_with_budgets` (run_epoch.rs, "Commit-reveal column mask") masks each validator's weights to every UID registered after that validator's earliest unexpired pending commit. At 9,695,614 SN13 had 10 pending commits (blocks 9,695,266-9,695,612 from validators 3, 72, 89, 121, 174, 227; drand rounds not yet published) after the reveal, and UIDs 222, 28 and 6 had registered at 9,695,342, 9,695,459 and 9,695,556, so the chain masked the weights of validators 3, 89, 121, 174 and 227 to some or all of those UIDs and the replay did not. Most epochs have no UID registered after a pending commit of a weight-setting validator, which is why the other subnets (and SN13 at 9,697,054) matched without it. With the commits dumped (state after the reveal at E) SN13 is byte-exact with the budgets as dumped (re-dumped and replayed on drun, batch val16). The other rows were dumped before the fix and are byte-exact without it. The earlier reading that SN13's epochs had stopped came from a lagging archive backend: on chain SubnetEpochIndex went 26,867 (9,695,614) to 26,871 (LastEpochBlock 9,697,054).

## Limits

- One epoch per subnet, mostly the current spec; older specs only where a runner binary exists (v498, v499, v501) and only a few subnets. Other specs in `spec_tags.json` (last 62 days) have a tag but no built runner here; `native/build.sh` builds one in ~7 min.
- The validator budget's last per-block increment is not stored on chain, so the replay can need a pin of a few rao (above). A pin never changes miner payouts or Bonds: it is only tried after both already match.
- 44 of the 136 subnets were attempted in the time box (commit-reveal, Yuma3 and multi-mechanism ones first). Three first-pass dumps (SN4, SN7, SN30) failed on archive reads (backends that lag or have discarded the state, 'Cannot resolve a block range' / 'State already discarded'); each was retried at its next epoch and the retry is the row shown. A subnet whose latest epoch ran under an older spec (SN16, SN18, SN19: epoch before the v502 upgrade at block 9695242) was replayed with that spec's runner (v501).
- Every row except SN13 was dumped before the pending-commit fix above; they are byte-exact without it.
- Replay reads storage at E-1 and replays the epoch only; the rest of the block (coinbase, swaps, other subnets) is not replayed.

