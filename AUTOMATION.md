# 自动化任务说明（football-predictor v0.9.8）

仓库：https://github.com/zh1592230-cyber/football-predictor

## 1. GitHub Actions

工作流：`.github/workflows/daily_jingcai.yml`  
测试：`.github/workflows/tests.yml`（push / pull request，不使用密钥，不定时）

- **定时**：每天 UTC 00:00，即北京时间 08:00（中国无夏令时）
- **手动**：Actions → daily-jingcai → Run workflow

定时任务有两段，和本地 `./run_daily.sh` 一样先分析、再刷新赛果。`results` 等 `analyze` 结束，不再各用一份互不相干的 checkout。

```bash
python -m src.pipeline --date <北京时间当天>
python -m src.backtest.runner --sync-recent
python -m src.persist commit --push-ref <当前分支> --day <北京时间当天>
```

本地 `./run_daily.sh` 用同一条 `python -m src.persist commit --day <日期>`，不带 `--push-ref`，所以只在当前分支提交，不推送。

定时 cron 是 `0 0 * * *`（UTC）。中国标准时间是 UTC+8，全年不实行夏令时，所以这是北京时间 08:00，不会随季节漂移。GitHub 仍可能晚点才启动作业。定时运行的日期取本次 workflow run 的 `created_at` 换算成北京时间日历日，而不是作业真正开始时的“今天”。查不到 `created_at` 时，若启动时刻早于北京时间 08:00，日期用前一天。这样一次迟到的运行不会把报告写成下一天。

同一分支同时只保留一次 `daily-jingcai`。后启动的运行会取消仍在进行的上一次。报告、回测、周报和赛果带 `run_started_at`。persist 在推送前会先 rebase，并且不会用较旧的 `run_started_at` 覆盖较新的文件。报告文件名仍是 `report_YYYY-MM-DD`。

第一段的预测名单是目标北京销售日的竞彩足球（`jingcai_only`，工作流设 `JINGCAI_ONLY=true`）。两项密钥都存在时，The Odds API 与 football-data.org 只给这份名单补赔率和战绩，不把其他联赛场次加进来。竞彩赛程不可达且快照缺失或过期，或该销售日场次为 0 时，预测为 0 场并写明需要新的竞彩赛程或快照，退出码为 0。密钥缺失时（定时任务，以及手动 source 为 `auto` 或 `public`）改用公开来源，并成功结束。公开来源不可达时流水线写明来源、不编造数据，退出码为 0。手动 source 为 `keys` 且密钥缺失时，分析步骤失败。赔率密钥不可用且 source 为 `keys` 时，仍不改走公开来源。第二段在 `FOOTBALL_DATA_API_KEY` 已设置且来源不是 `public` 时访问 football-data.org；否则在 `auto`/`public` 下读取竞彩网赛果。公开赛果不可达时不发 football-data.org 请求，仍把手工赛果写入 `data/results/` 并重算日回测和 ISO 周回测，退出码为 0。第三段把有实质变化的产出提交回当前分支。走步回测不按这条销售日过滤。

手动勾选 offline 时，采集追加 `--offline`，赛果同步追加 `--no-network`。填写日期时，赛果同步改为 `--sync --date <该日>`。

### 产出如何留下来

Runner 关机后，只存在于该次作业磁盘上的文件会消失。只上传 artifact 也不能给下一天用：下一次定时任务是新的 checkout，读的是 git 里的文件。

同一次运行：

1. `analyze` 在没有跳过且流水线成功时，把 `report_<date>.json`、`report_<date>.md`、`push_<date>.txt` 上传为 artifact `jingcai-reports-<date>`。
2. `results` 下载这份 artifact 到 `data/reports/`，再跑赛果同步。因此同一天新写出的报告能进入当次回测。
3. `python -m src.persist commit` 在内容有变化时提交并 `git push` 到当前分支。这是普通推送，不会 `--force`。

提交范围只有：

| 路径 | 内容 |
| --- | --- |
| `data/results/YYYY-MM-DD.json` | 终场比分库 |
| `data/reports/report_YYYY-MM-DD.json` | 赛前报告 |
| `data/reports/report_YYYY-MM-DD.md` | 赛前报告 |
| `data/reports/push_YYYY-MM-DD.txt` | 本地报告副本 |
| `data/reports/backtest_YYYY-MM-DD.json` | 日回测 |
| `data/reports/weekly_summary_YYYY-Www.md` | ISO 周回测 |
| `data/raw/YYYY-MM-DD/results_override.json` | 手工赛果，下一次同步还要读 |
| `data/raw/YYYY-MM-DD/injury_override_*.json` | 手工伤停，下一次分析还要读 |

不提交 `data/logs/`、`.env`、`config/config.local.yaml`，也不提交 `data/raw/` 里除上表以外的文件（赛程、赔率、舆情等仍留在当次磁盘）。若允许提交的文件里出现 `THE_ODDS_API_KEY` 或 `FOOTBALL_DATA_API_KEY` 的赋值，提交会中止，日志里只有密钥名称，没有值。`generated_at`、`updated_at`、`run_started_at` 和「生成时间」单独变化不算实质变化，不会多一次提交。

`config/config.local.yaml` 是机器本地配置。它存在时会盖过 `config/config.yaml` 的同名字段（例如 `data_source`、`model.settings_file`）。`api.*.key` 仍然忽略。该文件已在 `.gitignore` 中，persist 不会提交它。

定时 analyze 在密钥缺失时会跑公开来源。若公开来源不可达，可能没有新报告可交接。`results` 仍会合并已在仓库里的 `results_override.json`。`FOOTBALL_DATA_API_KEY` 未设置时不访问 football-data.org，改为尝试竞彩网赛果；该页也不可达时保留已有比分。然后重算回测，并把有变化的结果、日回测和周回测推回仓库。下一次运行 checkout 到的就是这些文件，而不是只停留在最初随仓库附带的 2026-12-01 至 2026-12-06 快照。

Artifact `jingcai-results-<date>` 仍可下载，方便看这一次的文件。下一天的输入是 git 提交。

### 必配 Secret

只在仓库 Settings → Secrets and variables → Actions 中配置名称，不要把值写进仓库。

| Name | 说明 |
| --- | --- |
| `THE_ODDS_API_KEY` | The Odds API |
| `FOOTBALL_DATA_API_KEY` | football-data.org，作为 `X-Auth-Token` |

可选、当前构建不会真正外发：

| Name | 说明 |
| --- | --- |
| `TELEGRAM_BOT_TOKEN` | 预留 |
| `TELEGRAM_CHAT_ID` | 预留 |
| `FEISHU_WEBHOOK_URL` | 预留 |

`.env.example` 列出上表这些名称，另有非密钥的 `DATA_SOURCE`。不要在示例文件里填写密钥值。

### 定时任务为什么曾经每天失败

`daily-jingcai` 从 2026-11-09 到 2026-12-06 共 28 次定时运行，结论全部是 failure，没有成功记录。最近一次（2026-12-06，run `47614835707`）在 “Run daily prediction” 约 1 秒内退出，日志为：

`FOOTBALL_SCHEDULE_URL` 为空，`FOOTBALL_PREDICTOR_DEMO` 为空，然后 `::error::` 且 exit 1。

demo 只在 `workflow_dispatch` 的输入里赋值，cron 到不了那个分支。密钥一直没配，所以每个定时跑都会失败并触发失败通知。

现在的行为：

- **schedule**，且 `THE_ODDS_API_KEY` 或 `FOOTBALL_DATA_API_KEY` 为空：`DATA_SOURCE=public`，读取竞彩网在售赛程/SP 和 football-data.co.uk 历史 CSV。公开页不可达时 exit 0。`results` 仍刷新赛果和回测，并在内容有变化时提交回当前分支。
- **workflow_dispatch**，勾选 offline：运行 `python -m src.pipeline --offline`。
- **workflow_dispatch**，source 为 `auto` 或留空，且密钥齐全：`DATA_SOURCE=auto`，使用 v0.9.8，预测名单仍是当天竞彩销售日。若 The Odds API 鉴权失败、额度用尽或没有可用赔率，同一次运行改用公开来源，报告 `odds_route.fallback=true` 并写明 `reason`。公开来源不可达时 exit 0。竞彩销售日不可用时预测 0 场，不改去预测其他联赛。
- **workflow_dispatch**，source 为 `auto`、`public`，或定时任务，且密钥缺失：公开来源。不可达则 exit 0。
- **workflow_dispatch**，source 为 `keys` 且密钥齐全：`DATA_SOURCE=keys`。赔率不可用时不改走公开来源，分析步骤失败，便于确认密钥。赔率可用时，预测名单仍是当天竞彩销售日；销售日不可用则预测 0 场并 exit 0，不使用非竞彩场次。
- **workflow_dispatch**，source 为 `keys` 且密钥缺失：exit 1，便于手动排查。`results` 仍会跑完并保存有变化的赛果刷新。

密钥路径的默认额度是 `regions=eu`、`markets=h2h,totals`、8 个联赛（含英冠，不含日职）。忙日 16 分，按每天 1 次、30 天约 480，低于免费 500。响应头 `x-requests-remaining` / `x-requests-used` / `x-requests-last` 写在当次 `data/raw/<date>/odds_meta.json` 和报告 `sources.odds_quota`。见 README 的额度一节。

### 公开来源与请求节制

无密钥时的赛程和胜平负 SP 来自竞彩网（sporttery.cn）公开 JSON，不是 The Odds API。赛果来自竞彩网已公布比分。历史比分和收盘赔率来自 football-data.co.uk 的免费 CSV：分季文件是英超、英冠、西甲、意甲、德甲、法甲、荷甲、葡超；`/new/JPN.csv` 等额外联赛文件用 `Home` / `HG` 表头，日职能进入 Elo 和 Dixon–Coles。韩职没有这份 CSV。

GitHub 托管 runner 读取 sporttery.cn 时经常得到 HTTP 567（腾讯 EdgeOne）。`daily-jingcai` 的分析作业仍先请求一次。失败时若 `data/public/jingcai_calculator.json` 的 `fetched_at` 在 TTL 内（默认 36 小时），报告用这份快照并写 `sources.schedule_fallback=committed_snapshot`。没有未过期快照时，分析空跑并 exit 0。定时任务的结果提交名单不包含这份快照。

要更新快照，在能打开竞彩网的机器上运行 `python scripts/refresh_jingcai_snapshot.py --commit --push`。脚本和 `refresh-jingcai-snapshot` 都调用 `write_snapshot`：校验在售 JSON，写入 `fetched_at`（UTC 与北京时间）、`source_url` 和 `sha256`。该工作流在托管 runner 上通常同样收到 HTTP 567，这时不写文件、不提交，退出码为 0。手工赛程和赔率放在 `data/manual/<日期>/`，说明见 `data/manual/README.md`。`DATA_SOURCE=manual` 只读这些文件，作为当日名单。`auto` 在竞彩销售日限制下，只给已经在名单上的场次补还没有的胜平负价格。

客户端使用浏览器 User-Agent，超时 12 秒。只有超时和 HTTP 429/500/502/503/504 会再试一次，间隔 0.8 秒。HTTP 403/567 这类拒绝立即停止，避免对着拦截页反复请求。同日赛程、赔率、赛果缓存在 `data/cache/public/`，CSV 默认缓存 12 小时。联赛文件之间间隔 0.5 秒。这些缓存不进入 git。已提交快照在 `data/public/`。

字段缺失就保持缺失：没有胜平负就不拿让球赔率冒充；延期、取消、没有全场比分的比赛不写入终场样本；手工 `results_override.json` 优先于竞彩网赛果。football-data.org 的终场比分在密钥路径上仍优先于手工记录。报告里的 `sources` 写明用了哪一路。

这些地址没有稳定性承诺，站点改版或拦截数据中心 IP 时，公开模式会空跑而不是猜数据。赔率覆盖只限在售场次，可能不完整。

### 配置后验证

1. Actions → **daily-jingcai** → **Run workflow**
2. 尚未配置密钥时勾选 **offline**，并填写已有快照的日期，例如 `2026-12-06`
3. 成功后查看 Summary。同一次运行的报告在 artifact `jingcai-reports-YYYY-MM-DD`，赛果和回测在 `jingcai-results-YYYY-MM-DD`。有实质变化时，这些文件也会出现在该分支的新提交里。

## 2. 本地 cron

```bash
chmod +x run_daily.sh
cp .env.example .env
# 在 .env 写入 THE_ODDS_API_KEY 与 FOOTBALL_DATA_API_KEY

./run_daily.sh
./run_daily.sh 2026-12-06
./run_daily.sh 2026-12-06 --offline

# crontab（北京 08:00）。密钥未设置时走公开来源；公开来源不可达时退出码为 0。
# GITHUB_EVENT_NAME=schedule 让过了 0 点才启动的任务落到前一天，而不是下一天的报告。
# 0 8 * * * TZ=Asia/Shanghai GITHUB_EVENT_NAME=schedule /bin/bash -lc 'cd /path/to/football-predictor && ./run_daily.sh'
```

`./run_daily.sh` 在赛果刷新之后执行 `python -m src.persist commit --day <日期>`。允许列表和密钥检查与 Actions 相同。本地提交不推送。

## 3. 赛果闭环

结果库：`data/results/YYYY-MM-DD.json`。

```bash
python -m src.backtest.runner --sync --date 2026-12-06
python -m src.backtest.runner --sync-recent
python -m src.backtest.runner --sync-recent --no-network
python -m src.backtest.runner --weekly
python -m src.backtest.runner --week 2026-W49
```

`--sync` 先合并 `data/raw/<date>/results_override.json`，再在 `FOOTBALL_DATA_API_KEY` 已设置且来源不是 `public` 时拉取 football-data.org 的终场比分。没有该密钥时，`auto` 和 `public` 改读竞彩网赛果。最后写回测。`--weekly` 不访问网络，只按 ISO 周把结果库和 `report_*.json` 汇总成 `weekly_summary_YYYY-Www.md`。周文件里的命中数等于该周各日 `backtest_*.json` 的合计。

2026-12-07 前后的两份周报对不上，是因为它们不是同一条计算：

- `backtest_2026-12-06.json` 当时把已有比分的场次都算进样本，包括延期且没有比分的一场，所以样本数比后来的周报叙事多 1。
- `weekly_summary_2026-W48.md` 由旧的 `%W` 周编号在 2026-12-04 生成，只含 12 月 1–2 日（n=9）。12 月 5–6 日的回测文件已经存在，但这份周报没有再读它们。
- 手写的 `weekly_summary_2026-W49.md` 用 ISO 周覆盖 12 月 1–6 日，和 `%W` 的 W49（从 12 月 7 日开始）不是同一周。

现在周编号固定为 ISO。12 月 1–6 日写入 `weekly_summary_2026-W49.md`。延期和无比分记录不进入终场样本。

## 4. 其他入口

```bash
python -m src.pipeline --date 2026-12-06
python -m src.pipeline --date 2026-12-06 --offline
python -m unittest discover -s tests -v
```
