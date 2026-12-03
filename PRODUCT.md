# Product

<!-- impeccable:product-schema 1 -->
<!-- Written without an interview: this entry runs with no human reachable (orchestrator brief forbids asking). Every fact below comes from the brief, requirements.md or measured chain data; INFERRED marks assumptions. -->

## Platform

web (plus a pip CLI)

## Stack

Python 3.12, FastAPI + uvicorn, Bittensor SDK 11 (read-only), plain static HTML/CSS/JS (no build step). Deploy: Fly.io, one shared-cpu machine, scale-to-zero. (delegated by the brief)

## Users and job

- Primary: a Bittensor miner whose UID earns little or nothing and who wants to know why, within one look. (INFERRED from the hackathon's Track 2 brief and the chain data: in the latest epochs 40 of 121 Yuma subnets paid all incentive to one UID.)
- Secondary: validators checking how much of their weight consensus clipped; subnet owners checking where incentive flows; hackathon judges (Bittensor SDK engineers, investors) verifying the claim.

## What it makes possible

Paste a netuid and a UID or hotkey: Yuma Replay recomputes that subnet's last epoch from chain state (weights, stake, permits, kappa, owner) and shows which validators scored the UID, where the stake-weighted consensus clipped it, and the one change that would move it. The replay matches the chain's own stored incentive, so the explanation is checkable, not a guess.

## Evidence

- Replay vs chain incentive L1 distance per subnet, measured on finney (numbers.json, data/verify.jsonl). Never shown without its source block.
- Baseline: stake-weighted average of raw weights (no consensus clipping).

## Voice

Plain, exact, numerate. Says "consensus clipped 41% of the weight you got" rather than jargon-only. No hype, no invented users or traction.

## Constraints

- Public pages name Touko Ursin only; no company branding.
- Every displayed number comes from numbers.json or a live API response.
- Cold start must show the product within 5 s (bundled snapshot first, live refresh after).
