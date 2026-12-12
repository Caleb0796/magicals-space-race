# Public tariff at earth_esrange (trade analyst, tick ~4100)
- Action: set_earth_pad_tariff {spaceport_id earth_esrange, public_access true, launch_fee_usd 2900, dish_peering_fee_usd 22}; publish_service_listing {launch_rideshare, earth_esrange, unit_price 2900, capacity 4}.
- Rivals' pick rule is not documented; assume cheapest within max_auto_pad_fee / max_auto_relay_fee. Competitors: Tenerife 3000/24, Alcantara 3800/40, Mojave 4500/45. No Earth pad appears in public_utilities (only orbital assets), so the market is thin.
- Market size (leaderboard.json, 80 teams, cumulative to ~tick 4100): total utility_revenue $85,595; top team $35,962; ~9 teams above $0.
- Estimate to tick 10080: ~$5k (range $0-15k). Polar dish adds a few $22 passes.
- Downside: a rival lease may occupy the pad at our launch time (set public_access false first; tariff is reversible); fees are paid to us. Dish peering shares bandwidth only; no data exposure documented. Unknown: pad occupancy semantics, default rival caps.
