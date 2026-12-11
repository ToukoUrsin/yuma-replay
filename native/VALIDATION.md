# Native engine validation (finney)

Every finney subnet that ran a Yuma epoch in the last two days, as of block 9,698,025: its latest epoch read from chain storage, replayed by subtensor's own epoch code built at the git tag of the runtime that executed the epoch block (spec 502 at tag v502 for 123 epochs; spec 501 at tag v501 for SN19; the spec column below gives each row's), and compared with what the chain stored at that block. No sampling: the subnet list is every netuid in `NetworksAdded`, minus the exclusions listed below with their reason.

Regenerate (on a drun machine, not the shared box; about 40 min, mostly waiting for each subnet's next epoch to come into the lite endpoint's state window):

```
python native/validate.py --all --at latest BIN_DIR results/w.json [--shard I/K]
python native/validate.py --rereplay BIN_DIR results/all.json results/*/w.json   # merge shards (replays the saved dumps)
python native/validate.py --retry-failed BIN_DIR results/all.json results/retry/all.json   # failed dumps again, same epoch block
python native/validate.py --retry-lite BIN_DIR results/retry/all.json results/retry2/all.json --deadline 30   # still failing: next epoch, lite endpoint
python native/summarize.py native-validation.json native/VALIDATION.md results/retry2/all.json
```

## Result

| Set | Byte-exact / replayed |
|---|---|
| **All subnets with a Yuma epoch in the last 2 days** | **124/124** (126 after exclusions; not replayed: SN18, SN38) |
| Commit-reveal | 94/94 |
| Yuma3 | 41/41 |
| Multi-mechanism | 9/9 |
| Liquid alpha | 7/7 |

Byte-exact here uses the budgets computed from storage with **no pin** (below). For comparison: the earlier budget derivation (block E+1's increment standing in for block E's) gives 91/124 unpinned and 124/124 with a -3..+3 rao pin (33 rows needed one: SN1 +1, SN8 -1, SN12 -1, SN20 -1, SN28 +1, SN29 +1, SN32 +1, SN35 -1, SN50 -1, SN53 -1, SN55 +1, SN60 -1, SN64 -1, SN65 +1, SN66 +1, SN67 +1, SN70 +1, SN71 +1, SN74 +1, SN75 +1, SN76 -1, SN82 -1, SN100 +1, SN101 +1, SN102 +1, SN105 +1, SN111 +1, SN112 -1, SN115 -1, SN121 +1, SN123 -1, SN126 -1, SN131 -1).

Miner payouts: 30260/30260 UID payouts equal to the rao (`IncentiveAlphaEmittedToMiners` at E). Bonds: 30260/30260 rows identical. Read from the finney lite endpoint: 123 of 124 epochs (the rest from the archive). Replay time (epoch only): median 6.339 ms, max 44.12 ms; whole runner process median 36.2 ms. Dump median 39.535 s.

Retried: the sweep's dump of 5 subnets failed because the public archive lagged behind the lite endpoint and could not serve block E+1 yet. Dumped again later: SN86 at the same epoch block; SN76 (E 9,698,208, was 9,697,848), SN78 (E 9,698,206, was 9,697,846), SN90 (E 9,698,220, was 9,697,860), SN96 (E 9,698,411, was 9,698,051) at their next epoch, read from the lite endpoint once it came into its state window. The per-subnet table shows the epoch block each row ran.

Not replayed: SN18: RuntimeError: block 9696814 not produced yet; its next epoch did not reach the lite window before the retry deadline; SN38: RuntimeError: block 9697105 not produced yet; its next epoch did not reach the lite window before the retry deadline

## Excluded netuids

| netuid | reason |
|---|---|
| 0 | root network (netuid 0): no Yuma epoch, root weights only |
| 23 | Null epoch consensus (largest-stake validator's weights), not Yuma |
| 24 | Null epoch consensus (largest-stake validator's weights), not Yuma |
| 37 | Null epoch consensus (largest-stake validator's weights), not Yuma |
| 42 | Null epoch consensus (largest-stake validator's weights), not Yuma |
| 46 | Null epoch consensus (largest-stake validator's weights), not Yuma |
| 57 | Null epoch consensus (largest-stake validator's weights), not Yuma |
| 58 | Null epoch consensus (largest-stake validator's weights), not Yuma |
| 116 | Null epoch consensus (largest-stake validator's weights), not Yuma |
| 120 | Null epoch consensus (largest-stake validator's weights), not Yuma |
| 135 | Null epoch consensus (largest-stake validator's weights), not Yuma |

## Budgets: where the 1 rao came from, and the exact derivation

The epoch at block E is handed `PendingServerEmission`, `PendingValidatorEmission` and `PendingRootAlphaDivs` as `drain_pending` reads them in block E, i.e. Pending(E-1) plus block E's own increment, added just before by `emit_to_subnets` (run_coinbase.rs). The chain stores the totals only after the drain (0 at E), so block E's increment is in no storage item. The first dumper used block E+1's increment instead. The miner increment is the same every block (floor(alpha_out x miner share)), but the validator / root split is not: root's share is min(V0 x root_proportion, validator share) with root_proportion = root TAO x TaoWeight / (root TAO x TaoWeight + alpha issuance), recomputed from live state each block, and the two pools are floored separately (floor(x - r) + floor(r) is floor(x) or floor(x) - 1). The alpha issuance moves every block, so block E's root increment differs from block E+1's by a few to a few hundred rao, and the validator+root sum (what a single-mechanism epoch sees) by 0 or 1 rao. That was the +-1 rao pin.

`native.budgets_exact` now recomputes block E's increment the way the chain does: alpha_out = `SubnetAlphaOutEmission(E)`, the subnet's `SubnetEmissionWeights`, and the alpha issuance at that point of on_initialize = `SubnetAlphaIn(E-1) + SubnetAlphaOut(E-1)` + this block's injection (`SubnetAlphaInEmission(E) + BalancerAlphaReservoir(E)`, which equals reservoir(E-1) + alpha injected) + alpha_out - its recycle slot; root TAO `SubnetTAO[0]` and `TaoWeight` at E-1; all in U96F32 fixed point as substrate_fixed computes it. The same formula is checked on blocks E-1 and E+1 of every dump, where the chain's per-block increments are known pool by pool: it reproduces all three pools exactly in 122 of 124 dumps. (`RootProp(E)` cannot stand in for block E: it is written after the epoch, which recycles alpha.)

## Per subnet

| SN | epoch block | spec | n | CR | Y3 | LA | mech | revealed at E | payouts UIDs equal / total | vectors equal | Bonds rows equal | byte-exact (no pin) | old derivation: pin needed (rao) | epoch ms | read from |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 9697967 | 502 | 256 | Y |  |  | 1 | 2 | 256/256 | 9/9 | 256/256 | **yes** | +1 | 10.401 | lite |
| 2 | 9698145 | 502 | 256 | Y | Y | Y | 1 | 1 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 36.131 | lite |
| 3 | 9698144 | 502 | 256 | Y |  |  | 1 | 0 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 5.95 | lite |
| 4 | 9698143 | 502 | 256 | Y |  |  | 1 | 5 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 7.77 | lite |
| 5 | 9698142 | 502 | 256 | Y |  |  | 1 | 3 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 6.404 | lite |
| 6 | 9698141 | 502 | 256 | Y |  |  | 1 | 3 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 8.763 | lite |
| 7 | 9697912 | 502 | 256 | Y | Y |  | 1 | 2 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 5.69 | lite |
| 8 | 9698139 | 502 | 256 | Y |  |  | 1 | 8 | 256/256 | 9/9 | 256/256 | **yes** | -1 | 9.307 | lite |
| 9 | 9698138 | 502 | 256 |  |  |  | 1 | 0 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 8.024 | lite |
| 10 | 9698137 | 502 | 256 |  |  |  | 1 | 0 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 7.334 | lite |
| 11 | 9698136 | 502 | 256 | Y |  |  | 1 | 2 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 6.202 | lite |
| 12 | 9698135 | 502 | 64 | Y | Y |  | 2 | 1 | 128/128 | 11/11 | 128/128 | **yes** | -1 | 4.197 | lite |
| 13 | 9698134 | 502 | 256 | Y |  |  | 1 | 6 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 6.163 | lite |
| 14 | 9698133 | 502 | 256 | Y | Y |  | 1 | 4 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 5.833 | lite |
| 15 | 9698132 | 502 | 256 | Y | Y | Y | 1 | 4 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 44.12 | lite |
| 16 | 9698127 | 502 | 84 | Y | Y |  | 1 | 1 | 84/84 | 9/9 | 84/84 | **yes** | 0 | 3.259 | lite |
| 17 | 9698130 | 502 | 256 | Y |  |  | 1 | 2 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 6.115 | lite |
| 18 |  | | | | | | | | | | | not replayed: RuntimeError: block 9696814 not produced yet; its next epoch did not reach the lite window | | | |
| 19 | 9694529 | 501 | 256 |  |  |  | 1 | 0 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 6.699 | archive |
| 20 | 9698128 | 502 | 256 | Y |  |  | 1 | 4 | 256/256 | 9/9 | 256/256 | **yes** | -1 | 7.917 | lite |
| 21 | 9698126 | 502 | 256 | Y |  |  | 1 | 3 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 5.696 | lite |
| 22 | 9698125 | 502 | 256 | Y |  |  | 1 | 3 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 6.313 | lite |
| 25 | 9698122 | 502 | 256 | Y |  |  | 1 | 6 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 5.46 | lite |
| 26 | 9697871 | 502 | 225 | Y | Y |  | 1 | 2 | 225/225 | 9/9 | 225/225 | **yes** | 0 | 4.951 | lite |
| 27 | 9698120 | 502 | 256 | Y | Y |  | 1 | 0 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 5.804 | lite |
| 28 | 9698119 | 502 | 256 | Y |  |  | 1 | 4 | 256/256 | 9/9 | 256/256 | **yes** | +1 | 8.281 | lite |
| 29 | 9698118 | 502 | 256 | Y |  |  | 1 | 2 | 256/256 | 9/9 | 256/256 | **yes** | +1 | 8.394 | lite |
| 30 | 9698117 | 502 | 66 |  |  |  | 1 | 0 | 66/66 | 9/9 | 66/66 | **yes** | 0 | 2.275 | lite |
| 31 | 9698116 | 502 | 256 |  |  |  | 1 | 0 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 8.058 | lite |
| 32 | 9698115 | 502 | 256 | Y |  |  | 1 | 2 | 256/256 | 9/9 | 256/256 | **yes** | +1 | 6.077 | lite |
| 33 | 9698114 | 502 | 256 |  |  |  | 1 | 0 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 9.025 | lite |
| 34 | 9698113 | 502 | 256 | Y |  |  | 1 | 1 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 7.609 | lite |
| 35 | 9697886 | 502 | 256 | Y | Y |  | 1 | 1 | 256/256 | 9/9 | 256/256 | **yes** | -1 | 5.224 | lite |
| 36 | 9698083 | 502 | 87 | Y | Y |  | 1 | 2 | 87/87 | 9/9 | 87/87 | **yes** | 0 | 2.607 | lite |
| 38 |  | | | | | | | | | | | not replayed: RuntimeError: block 9697105 not produced yet; its next epoch did not reach the lite window | | | |
| 39 | 9698108 | 502 | 256 |  |  |  | 1 | 0 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 6.31 | lite |
| 40 | 9698107 | 502 | 256 |  | Y |  | 1 | 0 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 7.124 | lite |
| 41 | 9698106 | 502 | 256 | Y |  |  | 1 | 1 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 6.94 | lite |
| 43 | 9698104 | 502 | 256 | Y |  |  | 1 | 0 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 6.102 | lite |
| 44 | 9698103 | 502 | 256 |  |  |  | 2 | 0 | 512/512 | 11/11 | 512/512 | **yes** | 0 | 11.587 | lite |
| 45 | 9698102 | 502 | 256 |  |  |  | 1 | 0 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 8.788 | lite |
| 47 | 9697873 | 502 | 219 | Y | Y |  | 1 | 1 | 219/219 | 9/9 | 219/219 | **yes** | 0 | 5.32 | lite |
| 48 | 9698099 | 502 | 256 | Y |  |  | 1 | 1 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 6.337 | lite |
| 49 | 9698098 | 502 | 256 | Y |  |  | 1 | 4 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 7.743 | lite |
| 50 | 9698097 | 502 | 256 |  |  |  | 1 | 0 | 256/256 | 9/9 | 256/256 | **yes** | -1 | 5.795 | lite |
| 51 | 9698096 | 502 | 256 | Y |  |  | 1 | 3 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 7.446 | lite |
| 52 | 9698095 | 502 | 256 |  |  |  | 1 | 0 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 7.675 | lite |
| 53 | 9698094 | 502 | 256 | Y |  |  | 1 | 5 | 256/256 | 9/9 | 256/256 | **yes** | -1 | 7.71 | lite |
| 54 | 9698093 | 502 | 256 | Y |  |  | 1 | 0 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 6.577 | lite |
| 55 | 9698092 | 502 | 256 |  |  |  | 1 | 0 | 256/256 | 9/9 | 256/256 | **yes** | +1 | 6.032 | lite |
| 56 | 9698091 | 502 | 256 |  |  |  | 1 | 0 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 6.341 | lite |
| 59 | 9697952 | 502 | 256 | Y | Y |  | 1 | 2 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 8.398 | lite |
| 60 | 9698087 | 502 | 256 | Y |  |  | 1 | 3 | 256/256 | 9/9 | 256/256 | **yes** | -1 | 8.801 | lite |
| 61 | 9698086 | 502 | 256 | Y |  |  | 1 | 9 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 7.104 | lite |
| 62 | 9698085 | 502 | 256 |  |  |  | 1 | 0 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 5.805 | lite |
| 63 | 9698084 | 502 | 256 | Y |  |  | 1 | 3 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 6.321 | lite |
| 64 | 9698083 | 502 | 256 |  |  |  | 1 | 0 | 256/256 | 9/9 | 256/256 | **yes** | -1 | 5.797 | lite |
| 65 | 9698082 | 502 | 256 | Y |  |  | 1 | 4 | 256/256 | 9/9 | 256/256 | **yes** | +1 | 5.902 | lite |
| 66 | 9698081 | 502 | 256 |  |  |  | 1 | 0 | 256/256 | 9/9 | 256/256 | **yes** | +1 | 5.995 | lite |
| 67 | 9698080 | 502 | 256 | Y |  |  | 1 | 7 | 256/256 | 9/9 | 256/256 | **yes** | +1 | 5.709 | lite |
| 68 | 9698079 | 502 | 64 | Y |  |  | 2 | 3 | 128/128 | 11/11 | 128/128 | **yes** | 0 | 3.405 | lite |
| 69 | 9698078 | 502 | 256 | Y | Y |  | 1 | 4 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 6.021 | lite |
| 70 | 9697953 | 502 | 128 | Y | Y |  | 2 | 2 | 256/256 | 11/11 | 256/256 | **yes** | +1 | 8.454 | lite |
| 71 | 9698076 | 502 | 256 | Y | Y |  | 1 | 2 | 256/256 | 9/9 | 256/256 | **yes** | +1 | 8.091 | lite |
| 72 | 9698075 | 502 | 256 | Y |  |  | 1 | 2 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 7.228 | lite |
| 73 | 9698074 | 502 | 256 | Y |  |  | 1 | 3 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 6.56 | lite |
| 74 | 9698073 | 502 | 256 | Y |  | Y | 1 | 4 | 256/256 | 9/9 | 256/256 | **yes** | +1 | 8.464 | lite |
| 75 | 9698072 | 502 | 256 |  |  |  | 1 | 0 | 256/256 | 9/9 | 256/256 | **yes** | +1 | 7.382 | lite |
| 76 | 9698208 | 502 | 256 | Y | Y |  | 1 | 2 | 256/256 | 9/9 | 256/256 | **yes** | -1 | 3.271 | lite |
| 77 | 9698070 | 502 | 256 |  |  |  | 1 | 0 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 7.354 | lite |
| 78 | 9698206 | 502 | 256 | Y | Y |  | 1 | 2 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 3.136 | lite |
| 79 | 9698068 | 502 | 256 | Y |  |  | 1 | 0 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 5.492 | lite |
| 80 | 9698067 | 502 | 256 | Y |  |  | 1 | 5 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 6.132 | lite |
| 81 | 9698066 | 502 | 256 | Y |  |  | 1 | 1 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 6.388 | lite |
| 82 | 9698058 | 502 | 82 |  | Y |  | 1 | 0 | 82/82 | 9/9 | 82/82 | **yes** | -1 | 3.18 | lite |
| 83 | 9698064 | 502 | 256 |  |  |  | 1 | 0 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 6.152 | lite |
| 84 | 9698199 | 502 | 256 | Y | Y |  | 1 | 2 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 5.158 | lite |
| 85 | 9698062 | 502 | 256 | Y |  |  | 1 | 1 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 7.963 | lite |
| 86 | 9698193 | 502 | 8 | Y | Y |  | 1 | 1 | 8/8 | 9/9 | 8/8 | **yes** | 0 | 1.368 | lite |
| 87 | 9698060 | 502 | 256 | Y |  |  | 2 | 2 | 512/512 | 11/11 | 512/512 | **yes** | 0 | 13.079 | lite |
| 88 | 9698059 | 502 | 256 | Y |  |  | 1 | 9 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 6.169 | lite |
| 89 | 9698059 | 502 | 256 | Y |  |  | 2 | 7 | 512/512 | 11/11 | 512/512 | **yes** | 0 | 11.798 | lite |
| 90 | 9698220 | 502 | 165 |  | Y |  | 1 | 0 | 165/165 | 9/9 | 165/165 | **yes** | 0 | 2.146 | lite |
| 91 | 9698056 | 502 | 256 | Y |  |  | 1 | 5 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 6.834 | lite |
| 92 | 9698088 | 502 | 256 | Y | Y |  | 1 | 3 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 6.332 | lite |
| 93 | 9698054 | 502 | 256 | Y |  |  | 2 | 4 | 512/512 | 11/11 | 512/512 | **yes** | 0 | 13.807 | lite |
| 94 | 9698053 | 502 | 256 | Y |  |  | 1 | 1 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 5.373 | lite |
| 95 | 9698052 | 502 | 256 | Y |  |  | 1 | 5 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 8.005 | lite |
| 96 | 9698411 | 502 | 256 | Y | Y | Y | 1 | 1 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 22.933 | lite |
| 97 | 9698050 | 502 | 256 |  |  |  | 1 | 0 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 5.777 | lite |
| 98 | 9698049 | 502 | 256 | Y |  |  | 1 | 2 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 7.999 | lite |
| 99 | 9698041 | 502 | 256 | Y | Y |  | 1 | 1 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 5.778 | lite |
| 100 | 9698047 | 502 | 256 | Y |  |  | 1 | 4 | 256/256 | 9/9 | 256/256 | **yes** | +1 | 7.211 | lite |
| 101 | 9698046 | 502 | 256 | Y |  |  | 1 | 5 | 256/256 | 9/9 | 256/256 | **yes** | +1 | 6.783 | lite |
| 102 | 9698045 | 502 | 256 |  |  |  | 1 | 0 | 256/256 | 9/9 | 256/256 | **yes** | +1 | 7.076 | lite |
| 103 | 9698047 | 502 | 256 | Y | Y |  | 1 | 1 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 7.194 | lite |
| 104 | 9698043 | 502 | 64 | Y |  |  | 2 | 0 | 128/128 | 11/11 | 128/128 | **yes** | 0 | 4.598 | lite |
| 105 | 9698042 | 502 | 256 | Y |  |  | 1 | 5 | 256/256 | 9/9 | 256/256 | **yes** | +1 | 7.474 | lite |
| 106 | 9698041 | 502 | 256 | Y | Y | Y | 1 | 6 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 40.886 | lite |
| 107 | 9698040 | 502 | 100 | Y |  |  | 2 | 7 | 200/200 | 11/11 | 200/200 | **yes** | 0 | 4.948 | lite |
| 108 | 9697945 | 502 | 226 | Y | Y |  | 1 | 2 | 226/226 | 9/9 | 226/226 | **yes** | 0 | 5.903 | lite |
| 109 | 9698177 | 502 | 256 | Y | Y |  | 1 | 2 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 6.114 | lite |
| 110 | 9698037 | 502 | 256 |  |  |  | 1 | 0 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 8.264 | lite |
| 111 | 9698036 | 502 | 256 | Y |  | Y | 1 | 2 | 256/256 | 9/9 | 256/256 | **yes** | +1 | 6.793 | lite |
| 112 | 9698035 | 502 | 256 | Y |  |  | 1 | 2 | 256/256 | 9/9 | 256/256 | **yes** | -1 | 7.879 | lite |
| 113 | 9698169 | 502 | 256 |  | Y |  | 1 | 0 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 6.299 | lite |
| 114 | 9698033 | 502 | 256 |  |  |  | 1 | 0 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 6.37 | lite |
| 115 | 9698032 | 502 | 256 | Y | Y |  | 1 | 2 | 256/256 | 9/9 | 256/256 | **yes** | -1 | 7.853 | lite |
| 117 | 9698030 | 502 | 208 | Y | Y | Y | 1 | 0 | 208/208 | 9/9 | 208/208 | **yes** | 0 | 26.011 | lite |
| 118 | 9698029 | 502 | 256 | Y |  |  | 1 | 4 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 8.796 | lite |
| 119 | 9698028 | 502 | 256 | Y | Y |  | 1 | 1 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 6.198 | lite |
| 121 | 9698026 | 502 | 256 |  |  |  | 1 | 0 | 256/256 | 9/9 | 256/256 | **yes** | +1 | 5.652 | lite |
| 122 | 9698025 | 502 | 102 | Y | Y |  | 1 | 1 | 102/102 | 9/9 | 102/102 | **yes** | 0 | 2.514 | lite |
| 123 | 9698024 | 502 | 256 | Y |  |  | 1 | 3 | 256/256 | 9/9 | 256/256 | **yes** | -1 | 8.871 | lite |
| 124 | 9698023 | 502 | 256 | Y |  |  | 1 | 4 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 5.855 | lite |
| 125 | 9698022 | 502 | 256 | Y |  |  | 1 | 5 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 5.227 | lite |
| 126 | 9698021 | 502 | 256 | Y |  |  | 1 | 3 | 256/256 | 9/9 | 256/256 | **yes** | -1 | 6.102 | lite |
| 127 | 9698020 | 502 | 256 |  |  |  | 1 | 0 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 6.189 | lite |
| 128 | 9698019 | 502 | 256 |  |  |  | 1 | 0 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 6.0 | lite |
| 129 | 9698010 | 502 | 228 | Y | Y |  | 1 | 2 | 228/228 | 9/9 | 228/228 | **yes** | 0 | 5.165 | lite |
| 130 | 9697889 | 502 | 256 | Y | Y |  | 1 | 2 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 7.559 | lite |
| 131 | 9698071 | 502 | 9 | Y | Y |  | 1 | 1 | 9/9 | 9/9 | 9/9 | **yes** | -1 | 1.181 | lite |
| 132 | 9697887 | 502 | 256 | Y | Y |  | 1 | 1 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 7.821 | lite |
| 133 | 9698023 | 502 | 26 | Y | Y |  | 1 | 1 | 26/26 | 9/9 | 26/26 | **yes** | 0 | 1.347 | lite |
| 134 | 9698036 | 502 | 256 | Y | Y |  | 1 | 2 | 256/256 | 9/9 | 256/256 | **yes** | 0 | 7.967 | lite |
| 136 | 9697913 | 502 | 37 | Y | Y |  | 1 | 1 | 37/37 | 9/9 | 37/37 | **yes** | 0 | 1.484 | lite |

## Mismatches (no pin)

None.

## Limits

- One epoch per subnet (the latest at dump time): spec 502 at tag v502 for 123 epochs; spec 501 at tag v501 for SN19. Older runtimes: runners for 21 tags are built (`runners.json`); the previous run replayed 13 epochs at specs 498/499/501 byte-exact (git history of this file, commit 0cb3aed).
- The replay reads storage at E-1 (plus the commit-reveal state after the reveal in block E) and replays the epoch only; the rest of block E (coinbase, swaps, other subnets) is not replayed, only the budget formula above.
- The exact budget assumes nothing in block E's on_initialize before `emit_to_subnets` moves the subnet's alpha issuance or root TAO, and that no extrinsic in block E changes `BalancerAlphaReservoir`; the E-1 / E+1 model check tests the same formula on the neighbouring blocks.

