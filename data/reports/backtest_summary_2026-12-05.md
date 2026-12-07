# 竞彩足球赛后回测报告 2026-12-05

模型: **v0.9.8** (common_score_strength=0.27) | 流水线 v0.9.7  
生成时间: 2026-12-06 08:15 CST

## 概览

- **评估场次**: 8 / 9（Man United vs Coventry City 开球延迟，status=no_result_yet，待补）
- **1X2 命中**: 1/8 (12.5%)
- **TOP3 比分命中**: 2/8 (25.0%)
- **主要问题**: 深盘热门大量爆冷（客胜/平局）、极端进球方差、常见比分先验提升有限

## 详细评估

| 比赛 | 联赛 | 实际比分 | 预测主推 | 概率 | 1X2 | TOP3 | stakes | 伤停override | 置信度 |
|------|------|----------|----------|------|-----|------|--------|--------------|--------|
| Chelsea vs Liverpool | PL | 3-0 | 客胜 | 38.9% | ❌ | ❌ | in_form | 无 | medium |
| Santander vs Deportivo | PD | 1-2 | 主胜 | 46.4% | ❌ | ❌ | normal | 无 | medium |
| Monza vs Como 1907 | SA | 2-0 | 客胜 | 58.0% | ❌ | ❌ | normal | 无 | medium |
| Freiburg vs Hoffenheim | BL1 | 1-1 | 主胜 | 53.8% | ❌ | ✅ (1-1) | normal | 无 | medium |
| Union Berlin vs HSV | BL1 | 1-2 | 主胜 | 40.0% | ❌ | ❌ | normal | 无 | medium |
| RB Leipzig vs Mainz | BL1 | 1-3 | 主胜 | 59.0% | ❌ | ❌ | normal | 无 | medium |
| Augsburg vs 1. FC Köln | BL1 | 2-0 | 主胜 | 47.6% | ✅ | ✅ (2-0) | normal | 无 | medium |
| Bournemouth vs Hull City | PL | 0-2 | 主胜 | 62.9% | ❌ | ❌ | normal | 无 | medium |
| Man United vs Coventry City | PL | 待定 | 主胜 | 57.1% | - | - | normal | 无 | medium |

## 分析

### 1X2 表现
当日主推方向大面积失误，仅 Augsburg 主胜命中。多数热门主胜被客胜或平局逆转（Chelsea 3-0、Bournemouth 0-2、Leipzig 1-3、Monza 2-0 等）。市场融合与深盘保护在本日未能有效过滤冷门。

### TOP3 比分与 common_score_strength
- 命中: Freiburg 1-1、Augsburg 2-0
- v0.9.8 common_score_strength=0.27 对 2-0/1-1 有一定覆盖，但整体 TOP3 仍偏低（25%）。实际比分中 2-0×1、1-1×1、1-2×2、0-2×1、3-0×1、1-3×1，高进球与客胜比分未充分覆盖。
- 建议观察：2-1 等常见比分仍需更多样本验证提升效果。

### 伤停与 stakes
本日所有场次伤停均为 placeholder（无有效 injury_override），λ 未做关键缺阵调整。stakes 多为 normal，Chelsea 标记 in_form 但实际大胜客队，战意标签未带来明显校正。

### 联赛拆分
- PL: 0/2（Chelsea/Bournemouth 均客胜爆冷）
- BL1: 1/4（仅 Augsburg）
- SA: 0/1
- PD: 0/1

### 平局与冷门偏差
平局仅 Freiburg 1-1 被 TOP3 覆盖，但主推未选平。多场深盘热门冷门（尤其 PL 与德甲客胜），与近期回测中深盘问题一致。

## 建议（供周度/月度校准）
- 维持当前参数，观察 common_score_strength 对更多样本的 TOP3 影响。
- 关注深盘热门客胜冷门模式，考虑强化 upset 保护或盘口深度阈值。
- 补齐 Man United 结果后更新样本。
- 伤停源仍为半自动，建议继续完善关键场次 override。

**待人工确认**: Man United vs Coventry City（开球因抗议延迟，最终比分未获取）。
