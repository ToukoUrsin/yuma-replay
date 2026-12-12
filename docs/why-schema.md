# yuma why: JSON schema `yuma-why/1`

`yuma why <hotkey|uid> --netuid N [--from B] [--to B] --json` prints one JSON object. Fields are stable within
`schema: "yuma-why/1"`; new fields may be added, existing ones are not renamed or retyped. Blocks are integers,
incentive is the chain's u16 (0..65535), payouts are rao (integers), shares are floats 0..1.

## Top level

| field | type | meaning |
|---|---|---|
| `schema` | string | always `"yuma-why/1"` |
| `netuid` | int | subnet |
| `query` | object | `who`, `from`, `to`, `engine` as given; `from_resolved`, `to_resolved` (head / 7-day default filled in); `from_effective` |
| `uid`, `hotkey` | int, ss58 | the miner the answer is about (absent when check (a) ends the run) |
| `registered_at` | int | `BlockAtRegistration` |
| `checks` | array | every check run, cheapest first: `{code, status, text, ...facts}`; see below |
| `verdict` | object | `{class, text, single_cause?, set_size?}`; `text` is the one-paragraph plain answer |
| `bisect` | object | `{from, to, u16_from, u16_to, probes: [[block, u16], ...], n_probes}` (chain `Incentive` reads) |
| `epochs` | object | `{E1, E2}`: last epoch before the drop and the first epoch after it (E1 null if no drop) |
| `engine` | object | `{kind: "native"|"python", label, spec_E2, tag_E2, native_runner_for_spec, spec_E1, tag_E1, native_runner_for_spec_E1}` |
| `match` | object | replay vs chain, per epoch: see below. Always present when a replay ran |
| `native_mismatch` | object | only when the native replay of E2 was not byte-exact and `--engine auto` fell back to python; same shape as `match.E2` |
| `pay` | object | `{E1: {block, chain_u16, chain_rao}, E2: {...}, replay: {E1_u16, E2_u16, E1_rao, E2_rao}, miner_budget_rao?: {E1, E2}}` (native: each epoch's miner budget, so a rao gap between an undo and E1 can be told from a budget change) |
| `axon` | object | only for `nobody_weights_you`: the hotkey's `Axons` entry in chain storage at E2, `{read_at, served, block, ip, port, ip_type, protocol, version}` |
| `who_weights` | object | check (c) facts at E2; see below |
| `commit_reveal` | bool | commit-reveal weights on at E2 |
| `singles` | array | one counterfactual per input, sorted by restored pay; see below |
| `groups` | object | `all_weight_rows`, `all_stake`, `all_hyperparameters`, `everything_tested`: `{n_inputs, u16, rao, restored}` |
| `minimal_set` | object | greedy set: `{steps: [{input, u16, rao, restored}], reached, restored, target, size, pool, last_step_alternatives: [{input, u16, rao, restored}]}` (other inputs that complete the set in place of the last step) |
| `attribution` | array | chain provenance of each input in the minimal set; see below |
| `weight_history_reading` | object | `{validator, restored, same_as_replay_top}`: what "largest stake x weight drop on you" would name, and what undoing it restores |
| `timings` | object | seconds: `identity_s, bisect_s, fetch_s, replay_s, counterfactual_s, history_s?, total_s` |
| `archive_reads` | object | `{live, cached, refusals, retries}` for this run |
| `reproduce` | string | the command that reproduces this answer |
| `link` | string | `{base_url}/why/<netuid>/<uid>?e=<E2>` |

## `checks[]`

`status` is `pass` (rules this cause out), `fail` (this is a cause), or `info` (evidence, not a verdict).

| code | what |
|---|---|
| `a` | registration: UID exists, hotkey unchanged; facts `changed_at`, `moved_at`, `registered_in_window` |
| `b` | immunity / just registered; fact `in_immunity` |
| `c` | who weights you at E2; carries the `who_weights` facts |
| `e-hyper` | subnet hyperparameters that differ between E1 and E2 |
| `e-runtime` | runtime spec at E1 vs E2 |
| `e-activity` | validators that crossed the activity cutoff between E1 and E2 |
| `e-clipping` | stake-weighted weight on the UID removed by consensus clipping at E2, with `run_epoch.rs:LINE` |
| `honesty` | whether a weight-history reading gives the same answer |
| `axon` | the hotkey's axon from chain storage (served or not, last served block), for `nobody_weights_you` |

## `verdict.class`

`not_registered`, `deregistered`, `just_registered`, `nobody_weights_you`, `weights_masked`, `consensus_clipped`,
`no_drop`, `validator_weights`, `validator_stake`, `hyperparameter`, `runtime`, `ghost_commit`, `activity_cutoff`,
`validator_weights_set` (several weight rows together), `mixed`, `unexplained`,
`commit_reveal_mask` (validators weight the UID, but each had a weight commit pending from before it registered, so
run_epoch.rs drops those weights; `who_weights.cr_masked` lists them with `pending_commit_block`),
`ghost_commit_validator` (asked about a validator: its newest commit was revealed and then overwritten a few blocks later
by its own older commit with a later drand round; `validator_ghost.ghosts` has both commits and reveal blocks).

## `match.E1` / `match.E2`

| field | meaning |
|---|---|
| `engine`, `tag` | `native` + runner tag (e.g. `v499`), or `python` |
| `uids_equal` / `uids` | UIDs whose replayed incentive equals the chain's u16 |
| `exact` | true only if every compared value is equal |
| `vectors_equal` / `vectors_total` | native: stored epoch output vectors equal byte for byte |
| `bonds_equal` | native: every Bonds row equal |
| `payout_uids_equal` / `payout_uids` | native: miner payouts equal to the rao (from the chain's emission events) |
| `budget_delta_rao` | native: the emission budget was read at a different block than the epoch used; the replay pins it to the value that reproduces the chain (shown, never hidden) |
| `what` | one-line description of what was compared |

A result from a replay whose `exact` is false is always labelled as such in `verdict.text` and the terminal/markdown output.

## `who_weights`

`{epoch, active_validators, stake_weighting_uid, validators_weighting_uid: [uid], masked: [{uid, outdated, active}],
consensus_uid, kappa, top_validators: [{uid, hotkey, stake_share, n_weighted, w_raw_on_uid, w_on_uid, last_update, active}],
src: {name: "run_epoch.rs:LINE"}, history?}`. `src` names the native trace line each number was read from (native engine only).
`history` (nobody-weights-you case): per top validator `{sampled_blocks, weights_u16: [[block, u16]], weighted_you_at, last_seen, last_weight_u16}` (Weights rows read at 6 evenly spaced blocks).

## `singles[]`

`input` is `["row", uid]` (that validator's weight row and its LastUpdate put back to E1), `["stake", uid]` (every
stake/permit storage value of that hotkey put back), `["hyper", name]`, or `["runtime", tag]` (E2 replayed with the E1
runtime). Each has `u16`, `rao` (native) and `restored` = (cf - E2) / (E1 - E2) of the u16 pay. Row inputs also carry
`validator, hotkey, row_changed, lu_E1, lu_E2, w_uid_E1, w_uid_E2, w_uid_u16_E1, w_uid_u16_E2, stake_share_E1, stake_share_E2, active_E1, active_E2`.

## `attribution[]`

`{validator, hotkey, row_change_block, storage_probes, w_on_uid_u16_before_after, row_sum_before_after,
events: [{block, phase, xt, event, attrs, count}], kind: "set_weights"|"reveal", extrinsics?: ["block-index"],
commits_consumed?: [{commit_block, reveal_round, extrinsics}], ghost_check: {is_ghost, text}}`.
`row_change_block` is the first block whose `Weights` row equals the E2 row (storage bisection). For commit-reveal the reveal
happens in block Initialization (no extrinsic); the commits it consumed are found by diffing `TimelockedWeightCommits`.
A reveal in the epoch's own block (in `history.changes[]`, `moved_at`, or at `row_change_block` = E2) carries `epoch_order:
{block, reveal_event, reveal_phase, reveal_extrinsic, epoch_event, epoch_phase, before_epoch}`: the index of the reveal event
and of the subnet's `IncentiveAlphaEmittedToMiners` event in that block's events, so "before the epoch ran" is read, not assumed.
Hyperparameter inputs get `{name, E1, E2, change_block, storage_probes, events}`; runtime inputs get `{spec_E1, spec_E2, upgrade_block}`.

## Example

```json
{"schema": "yuma-why/1", "netuid": 34, "uid": 86, "epochs": {"E1": 9686593, "E2": 9686953},
 "verdict": {"class": "validator_weights", "single_cause": true,
   "text": "Validator UID 135 (91.3% of stake) revealed weights at block 9,686,602 ... undoing that one input restores 100.0% (55,704 u16, 125,460,700,275 rao)."},
 "engine": {"kind": "native", "tag_E2": "v499"},
 "match": {"E2": {"uids_equal": 256, "uids": 256, "exact": true, "vectors_equal": 9, "vectors_total": 9}},
 "minimal_set": {"size": 1, "restored": 1.0, "steps": [{"input": ["row", 135], "u16": 55704}]}}
```
