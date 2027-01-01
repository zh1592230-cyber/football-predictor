# Observation Registry

BASELINE-001 治理期观察记录。冻结期内只记录、不改模型 v0.9.8；
每条观察给出编号、类别、影响范围和后续处理阶段，基线结束后再逐条关闭。

状态说明：`open` 待处理 / `monitoring` 持续观察 / `closed` 已解决（注明版本）

| 编号 | 首次记录 | 类别 | 观察 | 影响 | 状态 | 处理阶段 |
|---|---|---|---|---|---|---|
| OBS-001 | 2026-12-28 | 数据 | 伤停为 placeholder，无真实伤停输入，模型按正常阵容处理 | 2026-12-28 全部 3 场预测 | open | 补数据 |
| OBS-002 | 2026-12-28 | 数据 | Elo 缺失，未做 Elo 融合；部分球队近期战绩为空 | 悉尼FC vs 麦克阿瑟、吉维森特 vs 阿罗卡 | open | 补数据（队名映射） |
| OBS-003 | 2026-12-28 | 数据 | 舆情 status=need_x_posts，热度为 0 | 2026-12-28 全部 3 场预测 | monitoring | 补数据 |
| OBS-004 | 2026-12-28 | 输出规范 | 报告 JSON 无 decision / risk_level 字段，与冻结规范 Prediction Layer 未对齐 | 全部报告 | open | 调模型（决策层） |
| OBS-005 | 2026-12-28 | 模型 | 报告头显示 DC 参数未使用，Dixon-Coles 低比分修正未生效 | 全部预测 | open | 调模型 |
| OBS-006 | 2026-12-28 | 数据 | 仅有让球胜平负 SP 的场次记为 no_odds，不输出概率（处理正确，属覆盖缺口） | 波尔图 vs 葡国民 | monitoring | 补数据（单独验证后） |
| OBS-007 | 2026-12-28 | 工程/测试 | 数据-only 提交 2baf9d2 触发 CI tests 失败；本机复现确认 test_public_form_changes_lambda_and_missing_had_is_not_scored 与 test_sales_day_keeps_each_match_on_one_date 依赖 data/public/jingcai_calculator.json 快照中的历史场次（断言 0 != 10），快照更新后失败 | CI 信号可信度；每次数据提交后 CI 呈红色 | open | CR-001 (post-baseline, decided 2026-12-29) |

## 记录规则

1. 每日 Review 时发现的新缺口，追加一行，编号递增，不复用。
2. 同一缺口重复出现时，更新原条目的影响范围，不新建条目。
3. 关闭条目时注明解决版本和验证方式（如回测指标变化）。
4. 冻结期内本文件只增改记录，不触发模型或参数变更。

## CR-001 Candidates (2027-01-01, source Shadow v0.9.15)

Status=OBSERVING / Action=NONE / Baseline Impact=NO / Requires Replay=YES / Candidate Version=v0.9.9 / Evidence Required=Benchmark Replay + A/B Test + Statistical Significance

| ID | Item | Source | Status | Action |
|---|---|---|---|---|
| CR001-C01 | Real injury data (replace placeholder) | Shadow v0.9.15 | OBSERVING | Evaluate after BASELINE |
| CR001-C02 | Market odds fusion (BSD/Bet365/Pinnacle) | Shadow v0.9.15 | OBSERVING | A/B test after Benchmark |
| CR001-C03 | Asian handicap / totals as features | Shadow v0.9.15 | OBSERVING | Validate gain independently |
| CR001-C04 | Expected lineup features | Shadow v0.9.15 | OBSERVING | Validate data quality |

## CR-001 Candidates (2027-01-01, source Shadow v0.9.15)

Status=OBSERVING / Action=NONE / Baseline Impact=NO / Requires Replay=YES / Candidate Version=v0.9.9 / Evidence Required=Benchmark Replay + A/B Test + Statistical Significance

| ID | Item | Source | Status | Action |
|---|---|---|---|---|
| CR001-C01 | Real injury data (replace placeholder) | Shadow v0.9.15 | OBSERVING | Evaluate after BASELINE |
| CR001-C02 | Market odds fusion (BSD/Bet365/Pinnacle) | Shadow v0.9.15 | OBSERVING | A/B test after Benchmark |
| CR001-C03 | Asian handicap / totals as features | Shadow v0.9.15 | OBSERVING | Validate gain independently |
| CR001-C04 | Expected lineup features | Shadow v0.9.15 | OBSERVING | Validate data quality |
