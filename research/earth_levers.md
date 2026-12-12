# NEV 下降原因与 Earth-only 杠杆 (tick ~2765; 来源 ops/live/*.json、本地 ledger、PHYSICS_SPEC §6、ACTIONS_REF)

## A. NEV 下降分解
NEV = 现金 + 托管现金 + 链外基础设施 + 舰队/套件/回收助推器/次级地球发射台 + 保守枢纽库存 - 信贷债务。
当前 (leaderboard tick 2759): cash 3,906,262 + fleet_value 159,271 (= asset_salvage_value, 起飞器 Starter Lifter) + inventory_value 356 = 4,065,889 (与 whoami 一致)。

- 起点：tick 2516 NEV 4,159,214 = cash 3,999,943 + 159,271。其他不发射的队 4,159,271 = 4,000,000 + 159,271。我们低 57 美元，纯粹是 tick 2516 前已漏掉的现金 (见 DSN 漏费)，不是估值规则差异。
- 4,159,214 -> 4,101,114 (约 tick 2675)：-58,100 = 买推进剂的现金流出 (LOX 416t $54,780 + LCH4 91t $26,988 + LH2 16.5t $9,046 = $90,814，tick 2675 回执)，一部分仍计入 inventory (356) ，其余在 refuel 后(tick 2682)转入火箭内。排行榜快照时间点不同，所以是中间值。
- -> 4,065,939 (tick 2696)：再 -35k，是 2682 的 refuel 把枢纽库存装进火箭 + $750 自治台架 (tick 2682) + $2,000 飞行台架 (tick 2687)。
- 关键结论：**火箭箱内推进剂 NEV 估值为 0**。证据：refuel 前后 fleet_value 恒为 159,271.12 (salvage 0.8x 干重)，520t 燃料 (tick 2685 fuel_t 0 -> 520) 没增加任何价值；inventory_value 只剩 356 (约 3.5t 剩余在枢纽，按 surface_inventory_liquidation_factor 0.08 估)。因此 $90,814 推进剂 + $2,750 台架费 = $93.6k 是纯沉没成本；总 NEV 下降 93,325 = 现金减 93,681 - inventory 356。
- Esrange 发射台/碟：起始 earth_pads_and_boosters_value = 0；home pad 不单独估值 (排行榜无队伍在此项上非零)。
- 货币手续费：台架 $2,000/$750 为一次性 (catalog hitl_flight_fee/hitl_autonomy_fee)。

### 持续每 tick 成本
| 项 | $/tick | 证据 |
|---|---|---|
| DSN 下行/轮询漏费 | 约 0.86/tick (每 8-tick 窗口扣 $6.8-7.4，现金序列: 2698 -7.42, 2706 -7.35, 2722 -7.02, 2730 -6.87, 2738 -6.94, 2747 -6.81, 2755 -6.88)；7,300 tick 约 $6.3k | ledger telemetry_pulse cash；economy.company dsn_downlink_fee_per_mb=180 / dsn_window_ticks=8 / 每窗 2 次免费全量拉取；score.dsn_downlink_cost=174.13 累计。推断为我方对 /v1/company/telemetry|state 的超额拉取 ($180/MB × ~0.04MB)。减少非免费轮询可能降到 0，但我无法确认哪个调用在计费 |
| LH2/LOX 沸腾蒸发 (火箭在台上) | 0 (观测) | tick 2685-2765 fuel_t 恒为 520.0，battery_kwh 恒 60；catalog 有 lh2_boiloff_per_tick=0.0022 但未在已装满的箭上体现 |
| 维护/资产保险 | 0 观测 | cash 其余时间平直 (如 tick 2706-2713 为 0 变动) |
| 信贷利息 | 0 | credit_debt = 0 |
| 地面碟 | 0 (我们无额外碟) | — |

## B. Earth-only 杠杆
| 杠杆 | 机制 | 期望 $ (剩余 ~7,300 tick) | 风险 |
|---|---|---|---|
| set_earth_pad_tariff (租 Esrange 台/碟) | 公开租金；对手自动付费受其 max_auto_pad_fee 限制 | 近 0 到数千。全部 67 队 utility_revenue 总和仅 $56,902 (7 队非零，最大 $21k BnL)。同类挂牌价 $400-$4,500/次 (Vandenberg $400, Wallops $2,000, SaxaVord $3,500, Alcantara $3,800, Woomera $3,900)，且 31 队已入轨、大多有自己的台。Esrange 方位仅 -15..95 度，极地专用。乐观: 每次 $2-3.5k，也许 0-3 次 = $0-10k | 低：只改定价；唯一担心是公开访问让对手占用台上存储 (earth_pad_storage 2400t) 或在我们发射窗口争用，未验证 |
| earth_surface_transfer | $0.08/t-km，2-10 tick，只搬货物 | 负值 (只花钱) | 无益 |
| spot_trade 买卖 | 买入 ask=1.07x 中价 + AMM 冲击；卖回非出口品 0.5x scrap；枢纽库存按 0.08x (surface) / 0.85x (inventory_liquidation) 估 | 负值：每买 $1 库存 NEV 最多回 $0.08 | 纯亏，不要买。三个循环无套利 |
| draw_credit | 债务从 NEV 扣；2% 手续费 + 0.00015/tick (约 $15 per $10k per 100 tick) | 负值 (-2% 一次 + 利息)；现金放着不生息 | 纯亏 |
| escrow / 悬赏 (RFP, p2p) | 托管现金计入 NEV，但 RFP 均需轨道交付；p2p 服务挂牌需实物 | 0 (无轨道资产) | — |
| 未用推进剂/箭 | 无法回收出售；箭内燃料估值 0 | 0 | 已沉没 |

结论: 没有零风险且有意义的 Earth-only 提升 NEV 的杠杆；唯一明确可止血的是 DSN 漏费 ~$0.86/tick (~$6k 合计)。真正抬 NEV 需要成功入轨/交付 (其他 31 队已入轨，榜首 $32.9M)。
