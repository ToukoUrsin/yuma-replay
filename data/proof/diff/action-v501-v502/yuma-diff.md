### yuma diff: `5e9fae3aad` → `5bc718c48d` on 25 real finney epochs (25 subnets)

**No UID's incentive, dividends or payout changes** on any of the 25 subnets (5,305 UID-epochs replayed).

Fidelity: `5e9fae3aad` reproduces what the chain stored on 25/25 epochs, `5bc718c48d` on 25/25 (every stored output vector byte for byte and every miner payout to the rao; only the runtime that actually ran an epoch is expected to match it).

| Subnet | Kind | Epochs | UIDs changed | Max per-UID (rao) | Miners (rao) | Validators (rao) | Net (rao) | Chain match base / head |
|---|---|---|---|---|---|---|---|---|
| SN1 | CR Yuma2 | 1 | 0/256 | 0 | 0 | 0 | 0 | 1/1 / 1/1 |
| SN2 | CR Yuma3 LA | 1 | 0/256 | 0 | 0 | 0 | 0 | 1/1 / 1/1 |
| SN4 | CR Yuma2 | 1 | 0/256 | 0 | 0 | 0 | 0 | 1/1 / 1/1 |
| SN7 | CR Yuma3 split 25/38/33 | 1 | 0/256 | 0 | 0 | 0 | 0 | 1/1 / 1/1 |
| SN8 | CR Yuma2 | 1 | 0/256 | 0 | 0 | 0 | 0 | 1/1 / 1/1 |
| SN9 | Yuma2 | 1 | 0/256 | 0 | 0 | 0 | 0 | 1/1 / 1/1 |
| SN11 | CR Yuma2 | 1 | 0/256 | 0 | 0 | 0 | 0 | 1/1 / 1/1 |
| SN12 | CR Yuma3 2 mech | 1 | 0/64 | 0 | 0 | 0 | 0 | 1/1 / 1/1 |
| SN15 | CR Yuma3 LA | 1 | 0/256 | 0 | 0 | 0 | 0 | 1/1 / 1/1 |
| SN16 | CR Yuma3 | 1 | 0/84 | 0 | 0 | 0 | 0 | 1/1 / 1/1 |
| SN19 | Yuma2 | 1 | 0/256 | 0 | 0 | 0 | 0 | 1/1 / 1/1 |
| SN20 | CR Yuma2 split 33/7/60 | 1 | 0/256 | 0 | 0 | 0 | 0 | 1/1 / 1/1 |
| SN30 | Yuma2 | 1 | 0/66 | 0 | 0 | 0 | 0 | 1/1 / 1/1 |
| SN35 | CR Yuma3 | 1 | 0/256 | 0 | 0 | 0 | 0 | 1/1 / 1/1 |
| SN41 | CR Yuma2 split 15/35/50 | 1 | 0/256 | 0 | 0 | 0 | 0 | 1/1 / 1/1 |
| SN44 | Yuma2 2 mech | 1 | 0/256 | 0 | 0 | 0 | 0 | 1/1 / 1/1 |
| SN47 | CR Yuma3 | 1 | 0/219 | 0 | 0 | 0 | 0 | 1/1 / 1/1 |
| SN50 | Yuma2 | 1 | 0/256 | 0 | 0 | 0 | 0 | 1/1 / 1/1 |
| SN62 | Yuma2 | 1 | 0/256 | 0 | 0 | 0 | 0 | 1/1 / 1/1 |
| SN70 | CR Yuma3 2 mech | 1 | 0/128 | 0 | 0 | 0 | 0 | 1/1 / 1/1 |
| SN73 | CR Yuma2 split 33/6/61 | 1 | 0/256 | 0 | 0 | 0 | 0 | 1/1 / 1/1 |
| SN82 | Yuma3 | 1 | 0/82 | 0 | 0 | 0 | 0 | 1/1 / 1/1 |
| SN96 | CR Yuma3 LA split 33/34/33 | 1 | 0/256 | 0 | 0 | 0 | 0 | 1/1 / 1/1 |
| SN117 | CR Yuma3 LA split 33/34/33 | 1 | 0/208 | 0 | 0 | 0 | 0 | 1/1 / 1/1 |
| SN122 | CR Yuma3 split 18/18/64 | 1 | 0/102 | 0 | 0 | 0 | 0 | 1/1 / 1/1 |

Runners: `5e9fae3aad` 5e9fae3aadde (spec 501), `5bc718c48d` 5bc718c48d93 (spec 502): pallet-subtensor's own test binary at each ref, running `epoch_with_mechanism_budgets` on raw finney storage read at the block before each epoch. Epochs: SN1@9697274, SN2@9695625, SN4@9695623, SN7@9697192, SN8@9695619, SN9@9695618, SN11@9697416, SN12@9695615, SN15@9695612, SN16@9697407, SN19@9694529, SN20@9697408, SN30@9697397, SN35@9695726, SN41@9697386, SN44@9697383, SN47@9695713, SN50@9697377, SN62@9697365, SN70@9695793, SN73@9697354, SN82@9697338, SN96@9697331, SN117@9695870, SN122@9695865.
