# Football Predictor v0.9.8

赛前足球分析工具。当前每日系统是 v0.9.8，用 Dixon–Coles 得分矩阵、Elo、市场融合和常见比分先验，输出 1X2 与比分概率。运行入口是 `python -m src.pipeline`、`./run_daily.sh`，以及 GitHub Actions 工作流 `daily-jingcai`。

这是研究与赛前复盘软件。报告记录概率和回测命中。

## v0.9.8 模型

生产参数：`configs/MODEL_settings_v0.9.8.json`。历史参数在 `configs/model_history/`。

相对 v0.9.7 的主要参数变化：

| 参数 | v0.9.7 | v0.9.8 |
| --- | --- | --- |
| `common_score_strength` | 0.22 | 0.27 |
| `extreme_total_decay.domestic.6` | 0.58 | 0.62 |

同一份设置还把 `score_refinement.low_score_boost` 调到 1.12、`high_score_decay` 调到 0.85，并增加 `stakes=weakened`。核心引擎是 `src/predict.py`，流水线 `src/pipeline.py` 使用这份 v0.9.8 设置。

## v0.10.0 备选模型

`configs/MODEL_settings_v0.10.0.json` 用 football-data.co.uk 历史比赛的 Dixon–Coles 极大似然代替叠在一起的平局修正（联赛平局放大、固定 0.24 的 Elo 平局、draw_protect、upset floor、常见比分先验）。低比分相关只留拟合得到的 rho。1X2 是同一张比分矩阵的边际。市场信息以 λ 混合进入：`lambda_blend_market_weight` 是市场隐含 λ 的权重，其余是 Dixon–Coles λ。权重由走步验证在窗口开始之前选定。

默认仍是 v0.9.8。2026-12-07 的走步验证在 10318 场成对样本上比较了 Dixon–Coles、收盘去水市场、按窗口选定权重的 λ 混合，以及 v0.9.8。三项评分都是越低越好。收盘市场最好（Brier 0.576658，log-loss 0.969035，RPS 0.195120）。λ 混合（0.589334 / 0.988138 / 0.200659）没有同时优于 v0.9.8（0.588858 / 0.989089 / 0.199409）。v0.9.8 的平均平局概率是 0.310，实际平局率是 0.254，这个偏差还在，但评分规则不足以把默认换成 v0.10.0。

要改用 v0.10.0，把 `config/config.yaml` 的 `model.settings_file` 指到该文件，或设置环境变量 `FOOTBALL_MODEL_SETTINGS`。v0.9.8 的参数数值没有改动。机器本地可以用 gitignore 的 `config/config.local.yaml` 覆盖 `model.settings_file`，不必改已提交的配置。

```bash
python -m src.fit_dc
python -m src.backtest.walkforward
```

`python -m src.fit_dc` 把攻击、防守、主场、rho 和时间衰减 xi 写到 `configs/dc_params_<日期>.json`，并记下样本区间、场次数和联赛。历史 CSV 读不到时只记日志，不编造参数，退出码为 0。每份赛前报告和回测摘要都有 `model_version` 与 `dc_params_file`。v0.9.8 的 `dc_params_file` 为空，表示没有把这份拟合写进概率。

## v0.11.0-exp 比分矩阵试验

`configs/MODEL_settings_v0.11.0-exp.json` 仍是可选项，默认报告继续用 v0.9.8。比分矩阵用市场 λ，在有大小球价格时乘到去水后的大 2.5，ρ 来自 `configs/dc_params_2026-12-07.json`。报告里的 1X2 和这张比分矩阵是同一个分布：矩阵用迭代比例拟合对齐到 v0.9.8 的胜平负，并尽量保住已经校准过的总进球形状。两队在同一个已拟合联赛里时用该联赛的 ρ；跨联赛场次用两队各自国内联赛 ρ 的平均，只有一队能对上时用那一队的 ρ，都对不上才用文件里各位 ρ 的中位数。攻击和防守参数不跨联赛混用。竞彩比分 SP 的混合权重是 0，历史走步里没有这项价格。

选择依据是八个联赛走步样本上的比分对数损失，同时要求 1X2 的 Brier、对数损失和 RPS 不差于 v0.9.8。修订后的数字在 `data/reports/scoreline_2026-12-10.md`。修订前、矩阵和 1X2 还不一致时的表留在 `data/reports/scoreline_2026-12-09.md`。对齐之后，同一条规则会把 `hybrid_dc_cal` 排在 `hybrid_clean_cal` 前面一点，1X2 仍然与 v0.9.8 相同。设置文件仍是 `hybrid_clean_cal`。34 场已结算前向样本里，这两个混合矩阵的比分对数损失都没有好过 v0.9.8 回放，所以不要把这份文件改成默认。

```bash
FOOTBALL_MODEL_SETTINGS=configs/MODEL_settings_v0.11.0-exp.json python -m src.pipeline
python -m src.backtest.scoreline_study
```

## 无市场与进球状态走步

`src/backtest/no_odds_form_study.py` 是离线走步，不改生产默认。`config/config.yaml` 和 `src/runtime_config.py` 仍指向 v0.9.8。

它在八个联赛上比较：关闭 1X2 市场融合和大小球 2.5 重加权后的 v0.9.8、市场融合的 v0.9.8、Dixon–Coles，以及去水后的收盘市场。可选的赛前特征用开赛日前最近 5 场的进球和失球调整 λ，并单独使用主队的主场记录和客队的客场记录。权重只在每个测试窗开始之前的验证切片上选取。

```bash
python -m src.backtest.no_odds_form_study
```

结果写在 `data/reports/no_odds_form_2026-12-12.md`。这是研究概率。

## 旧适配器

`src/model/predict.py` 里的 `run_daily`、`src/data/schedule.py` 和 `src/data/nowgoal.py` 是早先的赛程适配器，只保留给现有单元测试。每日任务不要调用它们。`python -m src.model.predict` 会退出。现行参数是 `configs/MODEL_settings_v0.9.8.json`（或显式选中的 v0.10.0）。`load_params()` 在不给路径时只返回代码里的适配器默认值，不会再读取已经删掉的旧参数文件。

## 环境变量

密钥只从环境变量或 GitHub Actions secrets 读取。不要把密钥写进 `config/config.yaml`、`.env` 以外的文件，或提交记录。`.env.example` 只列出名称。

| 变量 | 用途 |
| --- | --- |
| `DATA_SOURCE` | `auto`（默认）、`keys`、`public` 或 `manual`。环境变量优先于 `config/config.yaml` 的 `data_source` |
| `JINGCAI_ONLY` | 默认 true。每日预测只覆盖目标北京销售日的竞彩足球场次。设为 false 才按密钥赛程扩场 |
| `THE_ODDS_API_KEY` | The Odds API，实时赔率。`keys` 或 `auto` 且两项密钥都在时使用 |
| `FOOTBALL_DATA_API_KEY` | football-data.org，请求头 `X-Auth-Token`。赛程在两项密钥都在时使用；赛果在该密钥存在且来源不是 `public` 时使用 |
| `ODDS_API_REGIONS` | 可选。覆盖 `regions`，默认 `eu` |
| `ODDS_API_MARKETS` | 可选。覆盖 `markets`，默认 `h2h,totals` |
| `ODDS_API_SPORTS` | 可选。逗号分隔的 sport key，覆盖 `api.the_odds_api.sports` |
| `TELEGRAM_BOT_TOKEN` | 预留。当前构建不发送远程消息 |
| `TELEGRAM_CHAT_ID` | 预留 |
| `FEISHU_WEBHOOK_URL` | 预留 |
| `FOOTBALL_DATA_ROOT` | 测试或隔离运行时改写 `data/` 位置 |

`config/config.yaml` 里的 `api.*.key` 会被忽略。

## The Odds API 额度

一次 `/v4/sports/{sport}/odds` 的费用是 **regions 个数 × markets 个数**。`/v4/sports?all=true` 和 `/v4/sports/{sport}/events` 不计费。官方说明里，赔率响应体为空的那一次也不计费；不过庄家经常提前挂出下一轮，那种非空响应仍会计费，所以采集前会用免费的 events 列表看目标北京日有没有开球。

`reweight_by_totals`（`totals_blend_weight` 0.28）用大小球价格重分配比分矩阵。只有一边的价格不会参与。拿掉 `totals` 不会让预测报错，但密钥路径上的这场大小球混合会整段跳过。因此默认仍请求 `h2h,totals`，并把地区从 `eu,uk` 收成 `eu`。

| 项目 | 默认 |
| --- | --- |
| regions | `eu`（1） |
| markets | `h2h,totals`（2） |
| 每次 `/odds` | 2 |
| 联赛 | 英超、西甲、意甲、德甲、法甲、荷甲、葡超、英冠（`soccer_efl_champ`）共 8 个 |
| 忙日上限 | 2 × 8 = **16** / 次 |
| 每天 1 次、30 天 | 16 × 30 = **480**，低于免费 Starter 的 500，余 20 |
| 旧默认 | `eu,uk` × `h2h,totals` × 7 联赛 = 28/次，约 840/月 |

休赛（`/sports` 里 `active: false`）或目标北京日没有 events 的联赛不会打 `/odds`，实际月耗低于这个上限。每次响应的 `x-requests-remaining`、`x-requests-used`、`x-requests-last` 写进 `data/raw/<date>/odds_meta.json`，摘要同时放在报告的 `sources.odds_quota`。这两个文件都不含密钥。`data/raw` 里的 `odds_meta.json` 不进入 git；报告会。

`soccer_japan_j_league`（联赛代码 `J1`）已经在映射里，默认不请求。把它加进第 9 个联赛后，忙日上限是 18/次、约 **540/月**，超过 500。要打开它，把 sport key 追加到 `ODDS_API_SPORTS` 或 `config.yaml` 的 `sports`，并同时拿掉一个联赛，或把 `ODDS_API_MARKETS` 设成 `h2h`（只剩胜平负时 9 个联赛约 270/月）。英冠的书商队名（例如 Derby County、Bolton Wanderers，以及 `data/raw/*/odds.json` 里的 Coventry City、Hull City、Ipswich Town）已经能对上别名表。日职示例里的 `Fagiano Okayama`、`Hiroshima Sanfrecce FC` 也已加入别名。

## 无密钥公开来源

`pipeline.jingcai_only` 默认为 true（定时工作流再设 `JINGCAI_ONLY=true`）。每日预测的场次只来自目标北京销售日 `businessDate` 的竞彩足球：实时 `sporttery.cn`、未过期的 `data/public/jingcai_calculator.json`，或 `DATA_SOURCE=manual` 下 `data/manual/<日期>/`。`THE_ODDS_API_KEY` 与 `FOOTBALL_DATA_API_KEY` 只给已经在这份销售日上的场次补赔率和战绩，按队名别名和开球时间窗口对齐。不在该销售日上的联赛场次不会进入预测。竞彩赛程不可达且快照缺失或过期，或该 `businessDate` 场次为 0 时，当日预测为 0 场，报告和日志写明这是 Jingcai-only、需要一份新的竞彩赛程或快照。`--offline` 和走步回测仍重放已保存或历史样本，不受这条销售日限制。

`DATA_SOURCE=auto` 时，两项密钥都在就先读 The Odds API。若赔率鉴权失败、额度用尽，或所有请求的联赛都没有可用赔率，同一次运行改读公开来源，日志写明原因，报告 `odds_route` 记录实际来源（`used`）、原计划（`requested`）、`fallback` 和 `reason`。赔率可用时，预测名单仍是当天竞彩销售日，密钥赔率和 football-data.org 战绩只做对齐补全。缺任何一项密钥时，不先打 The Odds API，赛前赛程和胜平负 SP 直接改读中国体育彩票竞彩网公开给浏览器的 JSON（`webapi.sporttery.cn` 的在售计算器）。历史赛果和收盘赔率改读 football-data.co.uk 的免费 CSV，供 Elo 和 Dixon–Coles 的 rho 估计。公开模式下的近期战绩也用这些已经踢完的比分：近 5 场、最旧的一场在字符串左边，窗口停在开球的 UTC 日期之前；同一对阵在 UTC 前一天的记录也丢掉，避免把欧洲深夜或美洲当晚的本场比分算进去。权重仍是原来的 λ 权重（胜 ×1.04、负 ×0.96，限制在 0.85–1.15）。报告战绩来源写 `football-data.co.uk`。CSV 里没有的球队保持缺失，不编造战绩。日终比分在没有 `FOOTBALL_DATA_API_KEY` 时先读竞彩网已公布赛果；竞彩没有终场比分时，再用当天已保存赛程对上 football-data.co.uk 的全场比分。对不上的场次保持未结算。手工 `results_override.json` 只在 CSV 没有这场已赛比分时作为后备。

`DATA_SOURCE=keys` 只走原来的密钥路径，赔率不可用时不改走公开页，进程以非零状态结束并写明原因（不含密钥）。`DATA_SOURCE=public` 即使密钥存在也只用公开页。

公开页读不到时会写明来源并干净跳过：不编造赛程、SP 或比分，工作流以退出码 0 结束。已经有概率的当日报告不会被一份空报告覆盖。每份报告的 `data_source` 和 `sources` 记录实际来源。

GitHub 托管 runner 访问 `sporttery.cn` 时，腾讯 EdgeOne 经常直接返回 HTTP 567，换请求头也读不到在售 JSON。流水线仍先请求一次，不重试。失败后如果仓库里的 `data/public/jingcai_calculator.json` 未超过 TTL（默认 36 小时，可用 `JINGCAI_SNAPSHOT_TTL_SECONDS` 调整），就用这份已提交快照映射当天赛程和胜平负 SP，并在报告 `sources.schedule_fallback` 写上 `committed_snapshot`，同时记下 `live_fetch=blocked` 和快照时间。场次按竞彩销售日 `businessDate` 划分。开球在北京时间次日凌晨时，`matchDate` 会落到下一天，不再把同一场同时算进两个日期。没有胜平负 SP 的场次进「数据不足，不输出概率」，不用让球 SP 填胜平负。快照过期或不存在时，仍然空跑并 exit 0，不编造场次。

这份快照不会由定时任务自动提交。能打开竞彩网的电脑（例如中国大陆的本机）执行：

```bash
python scripts/refresh_jingcai_snapshot.py --commit --push
```

Windows 可以用 `py scripts/refresh_jingcai_snapshot.py --commit --push`。脚本只用 Python 标准库，会校验在售 JSON，再写入 `data/public/jingcai_calculator.json`。文件里有 `fetched_at`（UTC）、`fetched_at_beijing`（北京时间）、`source_url` 和 `sha256`。`--commit` 只提交这一份文件，`--push` 再推送，不用 `--force`。不想提交就去掉这两个参数。

同一份写入函数是 `src.data.public_sporttery.write_snapshot`。`python -m src.data.public_sporttery --write-snapshot` 和 GitHub 上的 `refresh-jingcai-snapshot` 都走它。托管 runner 上通常仍是 HTTP 567，工作流不写文件、不提交，退出码为 0。流水线在实时请求失败且 `fetched_at` 未超过 36 小时（`JINGCAI_SNAPSHOT_TTL_SECONDS`）时使用这份快照，并在报告里写 `sources.schedule_fallback=committed_snapshot`。

## 手工导入

密钥和竞彩网都没有时，可以把自己核对过的赛程、赔率和伤停放进 `data/manual/<日期>/`。格式见 [data/manual/README.md](data/manual/README.md)。每一行必须有 `source` 和带时区的 `captured_at`。赔率还要有 `market` 和 `bookmaker`。

`DATA_SOURCE=manual` 只读这些文件，不访问网络，并把它们当作当日竞彩销售日名单。`DATA_SOURCE=auto` 在 `jingcai_only` 打开时，只用手工记录给已经在竞彩销售日上、且还没有胜平负价格的场次补价格，不会把销售日以外的手工场次加进预测。实际用到的行会归档到 `data/raw/<日期>/manual_used.json`，方便以后用 `--offline` 重放。

竞彩胜平负、竞彩让球、国际胜平负、亚盘会分开标注。不是竞彩的价格不会写成竞彩 SP，让球和亚盘也不会拿去填胜平负概率。

带数字的 λ 调整必须同时有出处、时间和数值。缺出处的覆盖会被拒绝并写进日志。绝对值超过 `config/config.yaml` 的 `injury.max_lambda_adjustment`（默认 0.40）时截断，报告的「调整出处」会写上请求值、采用值和来源。

报告只保留概率、市场隐含对照、数据完整度（赔率 / 战绩 / 历史是否齐）和出处。概率在大约 200 场向前样本之前都算未校准。数据不够的场次放在「数据不足，不输出概率」，不给概率。

限制：

- 这些 JSON 地址不是带版本号的开放平台接口，页面改版后可能变化。
- 数据中心 IP 可能被站点安全策略拦截（本环境曾收到 HTTP 567）。拦截时不会重试刷接口，也不会用验证码或借来的 Cookie 绕过。
- 在售计算器通常只覆盖正在销售的场次，不是完整赛历。没有胜平负 SP 的场次不会用让球 SP 补上，模型会跳过该场。
- 竞彩没有单独的 2.5 大小球价格。只有总进球 SP 八档都在时，才把去水后的 3 球及以上概率写入 `totals.over_implied`，否则该字段为缺失。
- 队名是竞彩中文简称。Elo 只在能对上 football-data.co.uk 队名时填入，对不上就记为缺失，模型用自己的默认 Elo，不另造评分。中文别名是整名对照，不会把 city / united 从队名里剥掉。
- Dixon–Coles 的 rho 估计只写在报告里，不改 `configs/MODEL_settings_v0.9.8.json`。
- football-data.co.uk 的分季文件覆盖英超、英冠、西甲、意甲、德甲、法甲、荷甲、葡超，以及土耳其 `T1`、比利时 `B1`、希腊 `G1`（`mmz4281/<赛季>/`，表头 `HomeTeam` / `FTHG`）。`/new/` 下的 JPN、ARG、BRA、CHN、MEX、USA、AUT、NOR、POL 使用另一套表头（`Home` / `HG`），解析后按比赛日期落入所请求的欧洲赛季。某一个文件下载失败只记入错误，其余联赛继续。`new/CZE.csv` 在 2026-12-09 返回 HTTP 404，捷克不在加载列表里。韩职仍然没有对应 CSV。CSV 里没有的球队，Elo 和近期战绩保持缺失，不另造评分。
- 请求使用浏览器 User-Agent、12 秒超时、失败最多再试一次（仅超时和 429/5xx），联赛 CSV 之间间隔 0.5 秒。赛程和赛果按日期缓存在 `data/cache/public/`，CSV 缓存 12 小时。该目录已在 `.gitignore` 中。已提交的竞彩快照在 `data/public/`，不在这个缓存目录里。

## 本地运行

Python 3.10+，运行时只用标准库。

```bash
pip install -r requirements.txt
cp .env.example .env
# 在 .env 中填写 THE_ODDS_API_KEY 与 FOOTBALL_DATA_API_KEY

python -m src.pipeline
python -m src.pipeline --date 2026-12-06
python -m src.pipeline --date 2026-12-06 --offline
python -m src.backtest.runner --sync --date 2026-12-06
python -m src.backtest.runner --sync-recent
python -m src.backtest.runner --weekly

./run_daily.sh
./run_daily.sh 2026-12-06 --offline
python -m unittest discover -s tests -v
```

`--offline` 只读取 `data/raw/<date>/fixtures.json` 和 `odds.json`，不访问外部 API。仓库里带有 2026-12-01 至 2026-12-06 的原始快照和当时的报告。`DATA_SOURCE=auto` 且缺少任一实时采集密钥时，`./run_daily.sh` 改用公开来源；公开来源不可达时退出码仍为 0。`DATA_SOURCE=keys` 且密钥缺失时，脚本跳过现场采集，仍会把已有赛果写入结果库并刷新回测，退出码为 0。

伤停覆盖文件：`data/raw/<date>/injury_override_<Home>_vs_<Away>.json`。手工赛果：`data/raw/<date>/results_override.json`，由结果采集写入 `data/results/<date>.json`。这两类手工文件在 persist 允许列表里，下一次 checkout 还能读到。其它 `data/raw/` 文件不提交。`config/config.local.yaml` 只留在本机。

## 赛果与回测

终场比分只从 `data/results/YYYY-MM-DD.json` 进入回测。采集步骤会：

1. 读入手工 `results_override.json`（延期、取消、没有比分的记录会留下，但不算终场样本）。手工记录优先于竞彩网赛果。
2. 若来源是密钥路径且环境里有 `FOOTBALL_DATA_API_KEY`，再请求 football-data.org 的 `FINISHED` 比赛。该官方终场比分优先于手工记录。`DATA_SOURCE=keys` 且没有这个变量时不发请求。`auto` 或 `public` 在没有这个变量时改读竞彩网已公布赛果；延期、取消和没有全场比分的场次不记为终场。公开页不可达时保留已保存的比分。
3. 用同一份结果库重算 `data/reports/backtest_YYYY-MM-DD.json`，并按 ISO 周重写 `weekly_summary_YYYY-Www.md`。

因此日回测和周回测的场次数、命中数一致。2026-12-01 至 2026-12-06 属于 ISO 周 `2026-W49`。早先用 `%W` 写成的 `weekly_summary_2026-W48.md` 停在 12 月 4 日的部分样本上，不能当作这几天的汇总。

## 自动化

定时与手动步骤见 [AUTOMATION.md](AUTOMATION.md)。GitHub Actions 的 `daily-jingcai` 先调用 `python -m src.pipeline`，再调用 `python -m src.backtest.runner`，与 `./run_daily.sh` 的顺序一致。定时触发在 `THE_ODDS_API_KEY` 或 `FOOTBALL_DATA_API_KEY` 缺失时改用公开来源并成功结束；公开来源不可达时同样以退出码 0 结束。赛果刷新仍会执行。手动运行可以选择 offline。手动把 source 设为 `keys` 且密钥缺失时，分析步骤失败，便于确认密钥。

分析作业若写出了新的 `report_<date>`，同一次运行的赛果作业会先拿到这些报告再回测。随后有实质变化的 `data/results/`、赛前报告、`backtest_*.json`、`weekly_summary_*.md`，以及手工 `results_override.json` / `injury_override_*.json` 会提交回当前分支。仅有生成时间或 `run_started_at` 变化时不提交。日志、其它原始采集文件、`.env` 和 `config/config.local.yaml` 不会进入这次提交。本地 `./run_daily.sh` 走同一允许列表并在当前分支提交，不自动 push。定时任务的日期是北京时间 08:00 那一档；迟到的运行不会把报告写成下一天。

Governance: See `AGENTS.md` for AI Working Rules v1.0.
