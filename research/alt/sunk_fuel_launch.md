# Sunk-fuel launch: does launching the fueled Starter raise NEV? (read-only, tick ~4,100, 2026-12-12 ~14:00 PST)

**Verdict: (d) keep it on the pad.** The rules give a short-lived bump only. The value at match end is negative in every launch case.

## What we hold now (leaderboard t4093, our unredacted row; whoami t4099)
- NEV 4,065,869.34 = cash 3,906,242.19 + fleet_value 159,271.12 + inventory_value 356.03. This matches to the cent.
- earth_pads_and_boosters_value 0; physical_off_earth_assets_value 0; asset_salvage_value 159,271.12 (the same number as fleet_value).
- 159,271.12 = 0.8 x 199,089, the Starter import price times `salvage_value_factor` 0.8. Every team that never moved has had NEV 4,159,271 since t201. So the 520 t of fuel ($90.8k) counts $0.
- The pad value is flat from t2759 to t4093 (no decay, no boil-off).

## What "placement value" is
- Neither the docs nor the catalog define it. The catalog (`ops/live/catalog.json`) has only `salvage_value_factor` 0.8 and the wear keys (`base_wear_per_tick` 5.5e-5, `overheat_wear_multiplier` 4.5). It has no booster or placement multiplier.
- The best datapoint: SZX `physical_off_earth_assets_value` went from 313,576 (t3627) to 531,472 (t4093), +217.9k, after one more Starter flight (boosters 1 -> 2). That is about 1.10 x 199,089 = 219.0k.
- First sightings of p0 (213,693 at t3506) and Astro Ridge (213,812 at t2785) sit just under that.
- So placement is about the Starter import price, not the fuel. A fresh stage in orbit is worth about +60k over the pad value. The early ~275-295k figures for Bluehats and thecompany (SZX asset.md 2.4, about t201) are unexplained.

## How it decays: two regimes (leaderboard snapshots t2785-t4093)
- **High-risk node, or no FDIR: falls to the wreck floor.**
  - thecompany: 294,599 -> 54,670, flat.
  - Kevin Swarm: 499,568 -> 12,428.
  - SZX and Ethical: 26,927 each.
  - Wreck units are about 2,071.
  - Starter cooling is only 15 kW: it reaches 430 K within 8 ticks (SZX KNOWN_ISSUES #6). Above 395 K it loses 28% health per tick (PHYSICS_SPEC:176).
- **Lower-risk node with FDIR: decays slowly, and the value seems to scale with health.**
  - SZX: 314,096 -> 313,576 over t3506-t3627.
  - plantastic: about 181k, flat over t3592-t4093.
  - Astro Ridge: 213,812 -> 134,171 over 1,308 ticks.
  - p0: 213,693 -> 141,996 over 587 ticks, about 0.04-0.07% per tick.
- **Break-even:** an orbiting stage beats the pad only if 1.10 x health > 0.8, so health must stay above about 0.73 at tick 10,080. At those rates over about 5,980 ticks it does not.

## Recovered booster
- Needs a `booster_landing` program bound at launch. There is none in `flight_sw/`, so it would need paid stand runs ($2k each, owner approval).
- The value is redacted for other teams (they show earth_pads_and_boosters_value 0). The guess is 0.8 x the Stage-1 share, about 80-130k. The only other evidence is thecompany's NEV at about t201, +175k (SZX asset.md), which is one team with its cash unknown.

## Expected NEV change at tick 10,080 (about 5,980 ticks away)
| Option | Probabilities | Expected change | Range |
|---|---|---|---|
| (a) sso_polar, empty | RUD 0.10; orbit then wreck 0.90 | about -152k | -145k to -159k |
| (b) same plus booster | land given orbit 0.3-0.5 (unqualified program) | about -100k to -125k | best case about -30k |
| (c) Tenerife then leo_freeflyer | RUD 0.10; overheat or wear leaves health below 0.73 at about 0.85 | about -150k (dry mass billed) to -350k (fuel billed) | best case +39k (health stays 1.0, dry mass billed) |
| (d) keep on pad | P about 1 | 0 | |

## Late insertion near the scoring tick
- The gain is only +60k x 0.9 x P(not yet degraded about 0.7). Against that sit a 10% RUD (-159k) and late overheating.
- Net expected value is about -20k. Not recommended.
