# How do contracts pay? (Starbound question)

Read-only. Sources: ops/live/leaderboard.json (tick 4259), rfps.json (tick 4261), p2p_listings.json (tick 4261),
p2p_contracts.json, public_comms.json (tick 4260), research/ and research/alt/ leaderboard snapshots, PHYSICS_SPEC.md §6, ACTIONS_REF.md §4.6-4.7.

## Verdict: contracts do NOT explain Starbound's NEV

| tick | Starbound NEV | source |
|---|---|---|
| 2785 | $1.15M | research/leaderboard_t2785.json |
| 3627 | $0.97M | research/alt/leaderboard_3627.json |
| 4235 | $18.79M | caller's figure |
| 4259 | $22.85M (now #2), off-Earth $1.13M, contracts_completed 12, rfp_wins 0, consortium_wins 0, reliability 1.00, utility_revenue $1,600 | ops/live/leaderboard.json |

- Gain since tick 3627: +$21.9M; last 24 ticks alone: +$4.06M (about $170k per tick).
- Starbound's 10 listings are priced at $400 to $75k each (Heavy-A rideshare $26k/t with a 20 t minimum, licenses $500-$75k).
  Even 12 contracts at the $75k top price add up to only $0.9M.
- RFPs: only 3 awards ever, none to Starbound (Bluehats $218k; 8090 Inc $980k + $631.8k). Every bid deadline is past (latest one: tick 2550). The consortiums list is empty (tick 4261).
- So about $21M of Starbound's NEV sits in Earth-side NEV terms: cash, escrow, or "Active Fleets, Stowed Kits, Recovered Boosters & Secondary Earth Pads".
  The public leaderboard shows 0 for those fields on every other team, so we cannot see which one.
  Hypothesis, not verified: its Vandenberg pad plus the Heavy-A fleet and recovered boosters are appraised above cost, or it is selling exports on Earth.
- Orbital Foundry looks the same: NEV $22.04M but off-Earth only $6.84M, so about $15M is also Earth-side.

## Contract farming seen
At tick 3985, co-36926 (Ethical_&_Trustworthy_Spacemen) proposed four $1 contracts to us. All four expired at tick 4285:
1 t lox delivery, 1 t haulage, a 1 kW power_sla for 10 ticks, and a survey_data_transfer.
This is padding the contracts_completed count. It earns about $0 of NEV.
The only effect is on reliability, which feeds the RFP score: ask ÷ (0.7 + 0.3 × reliability).
No RFP is open, so that is worth nothing right now.

## How payment counts in NEV
- The proposer's payment sits in escrow; escrow counts in the proposer's NEV.
- When the contract completes, the payment moves to the counterparty: + for the seller, − for the payer.
- The 10% RFP bond counts in NEV unless it is forfeited.

## What MagicalS could sell, and the expected value by tick 10080
Our NEV is $4.07M (cash $3.91M, fleet $0.16M).
The market has 78 listings, almost all sellers and no visible buyers, so selling would earn little.

| Action | Cost | EV |
|---|---|---|
| Publish a launch_rideshare listing from Esrange using our fueled Starter (about $20k/t) | $0 to list | $0-50k (low demand; Starbound already undercuts) |
| Software or blueprint license listing | $0 | $0-20k (about 10 teams already sell GNC at $3k-$150k) |
| RFPs | none open. A new wave might come near tick 4800 if waves follow the tick-2400 pattern (guess). Earth-delivery RFPs need returned space exports, which we cannot deliver | about $0 |
| Accept $1 contracts only if trivially satisfiable | $0 | $0 NEV; a default would cut our reliability |

Recommendation: do not divert effort into contracts.
The real gap is in the Earth-side NEV terms (fleet, recovered boosters, secondary pads). Next step: check how our own fleet_value changes after we buy or recover a reusable booster, comparing the before and after `fleet_value` in our own leaderboard row.
