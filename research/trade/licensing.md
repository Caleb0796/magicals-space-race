# Software licensing (trade designer, tick ~4,118, 2026-12-12 ~14:00 PST)

Sell licenses of three lab-validated programs to other teams. All actions cost $0. Files:
`ops/playbooks/trade_licensing_v1.json` (uploads + listings), `ground/send_batch.py` (validation),
`daemon/config.py` (`COMPANY_ID`, `ALLOWED_KINDS["trade"]`, `ROUTE["licensing"|"tariff"|"listing_*"]`),
`daemon/budget.py` (the four trade kinds are in FREE_KINDS), and `daemon/test_send_kinds.py` (`trade_checks`).

## 1. Mechanics: what the docs say and what they leave out

Documented (spacerace-docs/ACTIONS_REF.md section 3 "6 P2pTerms Variants" and 4.7, schema.json, PROTOCOL_ICD.md):
- `publish_service_listing {service_kind, node_id, unit_price, capacity, description, destination_node?}`. `software_license`
  is one of the 8 ServiceKinds. A listing is only an advert and creates no contract. Cap: 24 listings per company.
- `propose_p2p_contract {counterparty_id, terms, payment, duration_ticks}`: **the proposer escrows `payment`**. Terms
  `{"kind":"software_license","program_id":...}` (a compiled gnc-*/edge-* program). Cap: 16 open proposals.
- `accept_p2p_contract {contract_id}` is sent by the counterparty. `cancel_p2p_proposal` refunds the proposer's escrow.
- `GET /v1/p2p/contracts` lists our proposed, active, completed and defaulted contracts. Row fields: `id, proposer_id,
  counterparty_id, terms, payment, created_tick, deadline_tick, progress_ticks, escrowed_cargo_t,
  escrowed_provenance_t, status`. The leaderboard has `contracts_completed`, `contracts_defaulted` and `penalties`.
- NEV counts liquid cash plus escrowed cash. Program slots are capped at 48 flight / 32 site per company.

Market convention: every license listing says "Propose software_license (program_id X) to <seller>". The **buyer
proposes and escrows**. We, the seller, are the counterparty and accept.

**Not documented** (we design fail-closed around these gaps):
- Whether the program is copied to the buyer on accept, or whether we stay owners.
- When escrow pays out (on accept or at completion).
- What a default costs. Defaults do happen: 3 so far, co-36917 has 2.
- Whether the buyer sees the source. co-36918 (lst-38016) advertises "Includes source + integration notes", which suggests it is
  not shown by default. Our ascent files carry comments naming the SZX origin.

To contain the risk, we license **separate copies** (`mgs_lic_*`), never the programs the beam playbooks fly.

NEV exposure: accepting a `software_license` escrows nothing of ours; the buyer's payment is already in escrow. The only
loss paths are an undocumented default penalty and helping rivals' NEV. The canary and kill switch in section 4 cover
the first. The second is small: the market already has 38 license listings.

## 2. Market and prices (source: ops/live/p2p_listings.json at tick 4118 and leaderboard.json at tick 4118, 82 teams)

- There are 69 listings, 38 of them `software_license`.
- Ascent GNC asks run $3k-$29k. The bulk sit at $5k-$15k: co-37699 Tenerife ascent with 2 live orbits at $5,000,
  co-36931 at $3,000, co-36923 gnc-38071 at $10,000, co-37400 HITL at $29,000. One old outlier asks $150k.
- Site FDIR asks run $2k-$25k: co-36931 $2,000, co-36982 $4,000, co-38349 $6,000, co-36910 $8,900, co-38537 $9,000,
  co-36905 $15,000, co-39760 $20,000, co-36923 $25,000.
- Ours are lab-validated only: no stand pass, no flight. The two ascents share one guidance law (only the headers
  differ), and each is tied to one site. Floors (`config.ROUTE["licensing"]`):
  - es ascent $4,000
  - tf ascent $4,500 (below the flown Tenerife comparable at $5,000)
  - FDIR $4,000
- Volume: across all 82 teams, `contracts_completed` totals 25 by tick 4118 (all P2P kinds). The top sellers have 4
  each (co-36931, co-36916).
- **Expected revenue to tick 10080: about $4k (range $0-$13.5k)**, meaning 0-3 sales. That is at most 0.3% of our
  NEV of $4.07M (leaderboard, tick 4118).

## 3. Listings (playbook `trade_licensing_v1`, steps in order, all $0)

1. `upload_flight_software {name mgs_lic_es_ascent, phase ascent, source flight_sw/esrange_ascent_v1.py}`
2. `upload_flight_software {name mgs_lic_tf_ascent, phase ascent, source flight_sw/tenerife_ascent_v1.py}`
3. `upload_site_autonomy {name mgs_lic_fdir, source site/beam_magicals.py}`
4. The three `publish_service_listing {service_kind software_license, node_id "earth", unit_price 4000|4500|4000,
   capacity 20, description}` actions. Each description starts with `{{up_x.created_id}}` and the upload name, and
   ends with "Propose software_license.". The ascents read "Lab-validated 1300/1300 / 2200/2200 sim runs". The FDIR
   reads "No stand run yet", because no lab result exists for beam_magicals.py itself. All are at most 160 chars,
   because longer text is cut.

Playbook settings: `"auto": true`, `"max_total_usd": 0`, `"max_launches": 0`, not exclusive.
- A cap of 0 works: `playbook.normalize` takes it, and `autogate` only checks the cap when the quote is above 0.
- Every step is gated `not_after_tick 9600`.

## 4. Auto-accept module spec (the brain wires this; the checks already live in send_batch)

`license_autoaccept(conn, tick)` runs every ~12 ticks (the 30 s free_read cache floor), hands-off.
`deadline_tick` is not the proposal expiry: the four co-36926 probes had deadline 4285 but were already `expired` at
tick 4078, so proposals lapse fast.

1. Run `./run.sh python3 ops/free_read.py p2p_contracts` ($0; cached 30 s).
2. For each row with `status == "proposed"` and `counterparty_id == config.COMPANY_ID`, call
   `send_batch.validate_action(conn, {"kind":"accept_p2p_contract","contract_id": id})`.
   - If it returns `None`, submit through m2/send_batch with key `trade:accept:<id>` and `est_spend_usd=0`.
   - Otherwise, log the reason and do nothing. Never counter-propose, never DM.
3. `send_batch._check_accept` accepts only when **all** of these hold (fail-closed):
   - The contracts file is at most 180 s old and contains the id.
   - `status` is `proposed`; we are the counterparty; the proposer is not us.
   - `terms` is exactly `{kind: software_license, program_id}`.
   - `program_id` is one of OUR `mgs_lic_*` ids, taken from upload receipts or `ROUTE.licensing.program_ids`.
   - `payment` is at least that program's floor.
   - `escrowed_cargo_t` and `escrowed_provenance_t` are both 0.
   - `now + 4 <= deadline_tick <= min(now + 600, 10080)`, and `now <= 10070`.
   - We have made fewer than 20 accepts.
4. Refused, whatever the payment: `commodity_delivery`, `haulage`, `power_sla`, `survey_data_transfer`,
   `blueprint_license`, and any program that is not ours. The four $1 probes co-36926 sent us at tick 3985
   (p2p-41223..41226) are test fixtures.
5. **Canary**: after an accept, no further accept goes through until that contract shows `completed`,
   `expired` or `cancelled`. If the contract is missing from the free read, it keeps blocking.
6. **Kill switch**: any contract of ours in `defaulted` stops every accept.
7. Brain extras:
   - After each accept, refresh the leaderboard. If our `contracts_defaulted` or `penalties` is above 0, stop calling
     this module and write a `human_requests` row.
   - `meta.allowed_kinds` must be the union of the active route's list and `ALLOWED_KINDS["trade"]`, or every trade
     action is refused. DEFAULT_ALLOWED is not widened.
8. `cancel_listing` is allowed only for a listing that `ops/live/p2p_listings.json` shows under our company.
   `set_earth_pad_tariff` is allowed only at HOME, with launch fee 1000..10000 and dish fee 5..100, and both fees are
   required when the pad is public.

## 5. Owner-level notes

- The ascent guidance law is SZX `ascent_v1` (the source headers say so). Licensing it hands SZX's law to rivals
  of SZX as well.
- If a buyer proposes below our floor, we ignore it; there is no haggling while hands-off.
- If the server's open status is not literally `proposed`, nothing is ever accepted (safe). After the first incoming
  proposal, check it in `ops/live/p2p_contracts.json` and edit `ROUTE.licensing.open_statuses`.

## 6. Known limits

- **Upload receipts and program ids.** We have no real upload receipt yet.
  - The playbook capture needs `created_id` or a `(gnc-N)` in the summary. `license_program_ids` takes `created_id`
    or any `gnc-N`/`edge-N` in the summary.
  - If the receipt has neither, the listing step stops with a problem row. Nothing is sent, so this is safe; fix it
    by pinning `ROUTE.licensing.program_ids`.
- **No receipt matcher for the four trade kinds.** `match_receipt` returns None for them, so they rely on the weak
  tick window. Do not keep two trade batches open in the same tick window; send them one at a time, which the
  playbook already does.
