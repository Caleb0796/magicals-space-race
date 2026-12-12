# MagicalS trade / arbitrage scan (read-only, tick ~4,080-4,146, ~14:00-14:05 PST)

Sources: free reads via ops/free_read.py into ops/live/ (catalog t4103, orderbooks t4083-4136 for earth,
10 earth_* ports, leo_return, leo_equatorial, leo_freeflyer, sso_polar, geo_ring, meo_ring, llo_depot,
lunar_gateway, eml2_halo, eml4_shipyard; p2p_listings/p2p_contracts t4078-4095; rfps t4095; leaderboard t4146).
Rules: spacerace-docs/ACTIONS_REF.md, PHYSICS_SPEC.md l.205, ops/live/SKILL_live.md 4.3 item 4.
Our row (leaderboard t4146): NEV 4,065,869 = cash 3,906,242 + fleet 159,271 + inventory 356; debt 0.

## Verdict: no proven NEV-positive trade. One cheap-to-test candidate (A) below; everything else is negative or zero.

### Candidate A (UNVERIFIED): buy resting orbital asks below 0.85x hub mid
- leo_return book t4134: metals 11.8 t @1,178.1 (co-38349), 5 t @1,190 (co-37699), 200 t @1,200 (co-39760). Hub mid 2,362.5 (catalog t4103).
  If orbital hub stock is valued at inventory_liquidation_factor 0.85 x hub mid = 2,008/t, net ~ +$800/t after 0.5% fee.
- sso_polar t4086: structural_parts 27.33 t @4,500 vs 0.85 x 5,628 = 4,784 (+$260/t); metals 49.96 t @1,800 vs 1,993 (+$184/t). Avionics @28,000 vs 27,336: negative.
- leo_freeflyer t4133: parts 30.1 t @3,900 (no hub mid in catalog; if like leo_return 5,670 -> +$900/t, unverified).
- Two unknowns, docs do not settle either: (1) whether a buyer with no assembly at the node can take custody ("physical custody required at node", schema.json post_market_order; hub_base_storage_t 65 suggests base storage may exist); (2) which factor/basis values orbital hub stock (0.85 x hub mid vs 0.08).
- Evidence on factor: our own inventory_value 356 for ~3 t leftover propellant (~$102-119/t, close to 0.85 x LOX mid 140.4) fits 0.85x better than 0.08x; earth_levers.md's 0.08 reading looks doubtful. Not conclusive (leftover mix unknown).
- Outcomes on 65 t metals at leo_return (~$78k cost, inside $400k cap): about +$52k if 0.85x hub mid; about -$66k if 0.08x.
- Test: post_market_order buy 1 t metals @1,200 at leo_return (~$1.2k at risk). If it fills, read inventory_value/depot_inventory_value on our leaderboard row next tick, then scale to the storage cap. If rejected, custody is required: kill it.


| # | Avenue | Best case found | EV (NEV) | Risk |
|---|---|---|---|---|
| 1 | Esrange pad tariff (set_earth_pad_tariff public, ~$800-3,000/launch) | zero cost; field top utility_revenue is $36k over 4,146 ticks (BnL, leaderboard t4146) | +$0..5k | low; config change, needs owner OK; possible pad contention (unverified) |
| 2 | Earth spot cross-port arbitrage | best pair lox tanegashima->uchinoura: sell 0.5x*326.6 - buy 1.07x*mid - $0.08/t-km = **-$8.6/t before AMM/bid side**; every other commodity -$28 to -$138k/t | negative | — |
| 3 | Buy and hold Earth stock | pay 1.07x mid + AMM; held stock worth 0.85x mid at best (0.08x per earth_levers.md) | -21% to -92% of spend | — |
| 4 | Build kits/assemblies on Earth | appraisal 0.8x (salvage_value_factor); cheapest mfg mult 0.84 (Jiuquan), Esrange 0.92 | -4%..-13% of spend at best | — |
| 5 | P2P orderbooks | 0 orders and 0 trades at earth + all 50 earth_* ports (t4122-4250). Only bid anywhere was Ad Astra (co-36897) 8 t refined_rare @ $120k at leo_freeflyer, **expired t4101**. Rest are orbital sell orders (metals $1,178-2,200, parts $3,900-5,200) | see Candidate A | custody rule unverified |
| 6 | P2P contracts to us | 4 proposals from co-36926, $1 each, all expired | 0 | — |
| 7 | P2P listings (66) | all sellers; one demand signal: BnLSatellites (co-40217) wants a 9.8 t ride to leo_freeflyer | see #9 | — |
| 8 | RFPs / consortiums | 10 RFPs, all bid deadlines past (latest 2,550); no wave at 3,600, so next likely t4800 (~14:30 PST) if waves are every 2,400 ticks. Earth delivery needs reentry/off-Earth provenance; consortiums empty | 0 | bond 10% lost on default |
| 9 | Rent out our fueled rocket | must lose ~$159k appraisal (upper stage ends in orbit; no flown booster landing). Break-even fee if paid on success p: $161k/p -> $230k (p=0.7) to $320k (p=0.5) = $23-33k/t for 9.8 t. Rivals: $26k/t (co-36931, 4/4 proven), $45k/t. Esrange (67.9 deg) cannot reach leo_freeflyer (28.5 deg); cheap target is sso_polar only. No rideshare contract type exists, so the kit has to move by transfer_cargo, which is a trust risk | negative | high |
| 10 | Credit / escrow | draw_credit: -2% fee + 0.00015/tick; escrow counts 1:1 (neutral) | negative / 0 | — |

## Watch item (not a trade now)
A refined_rare bid of $120-135k/t in orbit (Ad Astra; Albion advertises $135k at leo_return but is not on the book) vs Earth ask
~$65k/t (58,500 x 1.07 x AMM 1.04) is a ~$55k/t gross spread. Taking it means launching (go/no-go says NO-GO), staying under the $400k cap (<= 6 t),
the bid still being there on arrival, and Earth-sourced cargo being accepted (unverified). If no buyer, the cargo is valued at ~0.85 x $4,374/t, so a ~$390k loss + $159k rocket. EV clearly negative unless all three hold.
