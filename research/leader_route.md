# 第一名 Banjo Aeronautics（co-36927）是怎么到 3,500 万以上的，MagicalS 能不能照做

写于 2026-12-12 约 13:10 PST。只读研究，没有发任何游戏动作。
结论是推断出来的，不是直接看到的：Banjo 的现金和收入字段对外隐藏，看不到。

## 结论

1. **最可能的路线：** Banjo 很早就把一大批卫星放到轨道上并且保住了它们，靠卖算力（orbital_compute），可能还有卖输电（beamed_energy），每 tick 持续进账。不是合同，不是把货运回地球卖，也不是借钱。
2. **把握：路线判断中高（约 75%），能否照做的判断为中。** 它是靠"每 tick 稳定进账"赚钱，这一点有三次采样支持，把握高。到底是算力还是输电、各占多少，看不到。
3. **MagicalS 能不能照做：现在不能，有条件时可以先试一颗。** 这条路现在仍然赚钱：New Atlantis、Orbital Foundry、Ad Astra 在 tick 2,785→2,926 还在加卫星，NEV 也在涨。卡住我们的不是这条路本身，而是两件事：(a) 我们从 Esrange 能不能把一颗算力卫星送到撞不毁的轨道；(b) 有没有一个通过测试、而且已经绑定的 FDIR 自主程序。这两条都没过，所以现在答"不能"。两条都过了，就只先发一颗试验星，结论的把握是中。

## 证据

### 1. NEV 每个区间都在涨，没有一次性大跳（来源：排行榜）

| tick | Banjo NEV | 地外资产 | 来源文件 |
| ---: | ---: | ---: | --- |
| 201 | 4,150,352 | 0（还没入轨） | `Systems-of-Intelligence/ops/leaderboard_t0.json` |
| 2,056 | 23,523,134 | 1,848,044 | SZX `docs/submission/loss_report_zh.md` 第四节（报告里只写了"第一名"，没写名字，**大概率是 Banjo**） |
| 2,785 | 34,587,720 | 3,938,333 | `research/leaderboard_t2785.json` |
| 2,826 | 35,185,740 | 3,768,021 | `research/leaderboard_t2826.json` |
| 2,926 | 37,226,616 | 3,761,726 | `research/leaderboard_latest.json` |

- 每 tick 增长：tick 201→2,056 平均 10.4k；2,056→2,826 约 15.3k；2,785→2,826 是 14.6k；2,826→2,926 是 20.4k。
- 每个区间都在涨，每 tick 在 14.6k 到 20.4k 之间，没有一次性大跳（三个短区间都是这样）。一笔合同或一次卖货会造成单次跳涨，这里没有。
- 地外资产基本没变，甚至在下降（3.94M → 3.76M）。所以新增的价值是现金收入，不是又添了资产。

### 2. 其他有在轨资产的队伍也按同样的比例赚钱（tick 2,785→2,826，来源同上两份排行榜）

| 队伍 | 每 tick NEV 变化 | 地外资产 | 每 100 万资产每 tick 赚多少 |
| --- | ---: | ---: | ---: |
| Banjo | +14,586 | 3.77M | 约 3.9k |
| Orbital Foundry（co-36918） | +11,156 | 3.05M | 约 3.7k |
| New Atlantis（co-37003） | +8,707 | 2.19M | 约 4.0k |
| Ad Astra | +8,362 | 1.41M | 约 5.9k |
| Bluehats | +3,188 | 1.29M | 约 2.5k |
| deepkang | −10,058 | 1.40M → 1.11M（在掉资产） | — |

每 100 万资产每 tick 约 2.5k–5.9k。这和一颗算力卫星的收益对得上：造价约 15.4 万–21.2 万，每 tick 赚约 550–700 美元（见第 4 节）。Banjo 并没有找到别的路子。它只是同一条路做得最早、规模最大。

### 3. 全世界卖算力加卖输电，每 tick 一共能赚多少（来源：`research/macro_t2826.json`、`research/macro_latest.json`）

| tick | 算力：价格 × 供给 = 每 tick 总收入 | 输电：价格 × 供给 = 每 tick 总收入 | 合计 |
| ---: | --- | --- | ---: |
| 145 | 583 × 8.7 PFLOP（SZX `ops/macro.json`） | 480 × 0 | 约 5k |
| 2,826 | 195.5 × 336.1 = 65.7k | 375.8 × 54.6 = 20.5k | 86.2k |
| 2,928 | 188.4 × 355.8 = 67.0k | 350.8 × 72.7 = 25.5k | 92.6k |

Banjo 每 tick 15k–20k，约占全世界这部分收入的 1/5 到 1/4。它的地外资产约 376 万，约占全场 1,973 万的 19%（tick 2,826）。两个比例对得上。

### 4. 排除掉的其他解释

- **RFP 合同：** `rfps.json`（tick 2,762）里 Banjo 一份标都没投，所有 RFP 的 `winners` 都是空的。最大的一份合同也只有 125 万。Banjo 的 `contracts_completed = 2` 是哪种合同，查不到。但 Star Fleet、Tau Ceti 各完成 1 份，NEV 只有 3.19M 和 2.15M（tick 2,676 那次读数；那份 `ops/live/leaderboard.json` 后来被刷新了，没有存档），所以钱不是从合同来的。
- **把出口货运回地球卖（稀有金属、零重力制造）：** 这两个板块在 tick 145、2,762、2,826、2,928 的世界供给都是 0，价格一直停在基价。没人在卖。
- **零重力工厂：** 要有 `shipyard_core`。Banjo 的 `vacuum_shipyard_deployed` 是 false。这个字段是公开的，Bluehats 和 deepkang 的就显示为 true。
- **出租设施收费：** `utility_revenue` 是公开字段（别的队显示非零），Banjo 的是 0。`rfps.json` 的公共设施列表里也没有 Banjo。
- **P2P 收入：** Banjo 只挂了两个牌子（`p2p_listings.json`）：一个 5,000 美元的聊天工具，一个 40 美元/次的情报查询。`p2p_contracts.json` 是空的。这两样赚不到每 tick 1.5 万。
- **隐藏字段：** 算力收入（`orbital_compute_revenue_usd`）和输电收入（`beamed_power_revenue_usd`）对全部 66 队都显示 0，但全世界算力供给有 336 PFLOP（tick 2,826）。所以这两个字段是隐藏的，不是真的为 0。

## MagicalS 能不能照做：现在不能；两条条件都满足时，只先试一颗

### 这条路现在还赚钱吗：赚

只看地外资产超过 30 万的队伍，数据来自三份排行榜存档（tick 2,785 / 2,826 / 2,926）：

| 队伍 | 地外资产（千美元） | 每 tick NEV 变化（两个区间） |
| --- | --- | --- |
| Banjo | 3,938 → 3,768 → 3,762 | +14.6k，+20.4k |
| Orbital Foundry（co-36918） | 2,837 → 3,050 → 3,907 | +11.2k，+6.3k |
| New Atlantis（co-37003） | 2,193 → 2,192 → 3,274 | +8.7k，+6.3k |
| Ad Astra | 1,405 → 1,413 → 1,712 | +8.4k，+6.4k |
| Bluehats | 1,290 → 1,289 → 1,286 | +3.2k，+3.0k |
| deepkang | 1,403 → 1,115 → 1,401 | −10.1k，−13.0k（在亏） |

- **卫星大多活得住：** Banjo、Bluehats 在 100 tick 里资产只掉 0.2–0.3%。SZX 测到的"寿命约 420 tick"（每 100 tick 掉约 20%），不适用于这些队伍。他们的卫星在哪个轨道：看不到。
- **晚进场的队伍也在回本：** New Atlantis 在 tick 2,676 时地外资产只有约 0.2M，现在是 3.27M，NEV 每 tick 还在涨 6–9k。
- **每颗卫星估算：** 新的算力模块每 tick 约 4.5 × 188.4 × 0.63 ≈ **534 美元**（`macro_latest.json`，tick 2,928；0.63 是 SZX 实测的地面站可见比例）。价格在跌：tick 2,762 是 229.7（供给 262 PFLOP），tick 2,928 是 188.4（供给 356 PFLOP）。按实际的大船队算，是每 100 万资产每 tick 约 4k 美元，比我这个估算高约 1.5 倍。差多少说不清，可能是有的队还在卖输电。
- **NEV 怎么算：** 活着的卫星在终局按造价的 1.10 倍估值（PHYSICS_SPEC 第 205 行）。所以只要卫星活着，套件的钱就不算亏，亏损只来自卫星被撞毁。我们已经有一枚 Starter（`fleet_value` 159,271），不用再花 21 万买火箭。
- 截至 tick 2,926，66 队里有 13 队的 NEV 正好是 4,159,271，说明他们从没动过。已入轨的队伍里只有 4 队高于这个数（Banjo、Ad Astra、plantastic、New Atlantis）。

### 卡住我们的两件事（目前两条都不满足）

1. **送不送得到撞不毁的轨道（没核实，是关键）。** 我们的发射场是 earth_esrange，纬度 67.9°，方位角 −15..95（`ops/live/whoami.json`）。另一份研究 `research/launch_go_nogo.md`（tick 2,798）结论是 NO-GO：从 Esrange 便宜能到的只有 sso_polar，碰撞风险 100%、碎片 78.36 t；去 leo_return 要约 2,168 m/s 变轨，那里风险 36.9%（tick 2,755）。单枚 Starter 带约 9 t 的站，到 Gateway 或 EML4 这类远轨道不够（SZX `ops/orbit_strategy.md` 第 2 节）。另一条路是用 Starbound 在 Vandenberg 的公共发射台（每次 400 美元，方位角可以直接去 leo_return，挂牌 lst-38668），但要把火箭从 Esrange 运过去，运费没算。
2. **有没有能用的 FDIR 自主程序。** `launch_go_nogo.md` 写着：edge-38848 已经上传，但到 tick 2,798 还没看到它绑定成功的回执，也没有通过 `kessler_debris` 台架。

### 如果你决定试一颗，前 3 步（前两步要你批准）

1. **0 美元：** 用 astro 工具或孪生体算清楚：Starter 带约 9.1 t 的算力站（1 个 frame_orbital、1 个 compute_cluster、2 块 solar_array、2 块 radiator，约 16.3 万美元，SZX `orbit_strategy.md` 第 3 节），从 Esrange 或 Vandenberg 出发，到 leo_return 或其他风险 ≤ 10% 的节点，留得下多少 Δv 余量。算不过就停，不发射。
2. **约 7,000–8,000 美元，要批准：** 选一个计算站自主程序，在 `kessler_debris` 台架上跑通（750 美元一次）。可以用自己的 edge-38848，也可以买 ancientscience 的加固版 edge-38218（7,000 美元，挂牌 lst-38238）。
3. **约 16.3 万美元，要批准：** 注册蓝图，用 `build_assembly packed:true` 造好套件，等天气 `clear`、显式给出方位角发射。到站后先 `deploy_kit`，紧接着 `bind_site_autonomy`。然后连读 20 tick 的 whoami，量到真实收入以后，再决定要不要发第二颗。

## 没核实的地方，以及需要你决定的事

- Banjo 的卫星放在哪个轨道、一颗卫星实际能活多久：看不到。如果它在安全的远轨道上，而且单星寿命远超 1,000 tick，那么远轨道方案的数字会变好。但我们仍然没有能到远轨道的火箭。
- Banjo 挂牌 lst-38604 里写了一个外部网址（azurecontainerapps.io），声称能用 SQL 查"全部 65 家公司从 tick 225 以来的完整历史"，每次 40 美元。**我没有打开这个网址。** 要不要付费或访问，由你决定：付费要发 P2P 合同，属于游戏写操作；访问网址要信任对方的数据。
- 本文用到的快照都存在 `research/` 里：`leaderboard_t2785.json`、`leaderboard_t2826.json`、`leaderboard_latest.json`（tick 2,926）、`macro_t2762.json`、`macro_t2826.json`、`macro_latest.json`（tick 2,928）。
