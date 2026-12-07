# 竞彩足球赛后回测简报 2026-12-06

模型版本: **v0.9.8** | common_score_strength=0.27  
回测时间: 2026-12-07 08:15 CST  
数据来源: results_override.json（web_search 可靠赛报核实）

## 总览

- 预测场次: 12
- 有效评估场次: **11**（Den Haag vs Excelsior 因病毒爆发延期，status=POSTPONED，不计入命中）
- **1X2 命中: 5/11 (45.5%)**
- **TOP3 比分命中: 5/11 (45.5%)**
- 精确比分命中: 0/11（无完全精确）
- 平均总进球: 约 2.73（11场）

### 1X2 命中明细
| 比赛 | 预测主推 | 概率 | 实际比分 | 结果 | TOP3 |
|------|----------|------|----------|------|------|
| Heerenveen vs Cambuur | 主胜 | 60.7% | 2-1 | ✅ | ✅ (2-1) |
| Osasuna vs Elche | 主胜 | 50.4% | 2-0 | ✅ | ✅ (2-0) |
| Ajax vs Utrecht | 主胜 | 66.7% | 4-0 | ✅ | ❌ (4-0超出) |
| Troyes vs Lyon | 客胜 | 37.1% | 1-2 | ✅ | ✅ (1-2) |
| Schalke vs Dortmund | 客胜 | 44.4% | 0-1 | ✅ | ✅ (0-1) |
| Genoa vs Torino | 主胜 | 46.6% | 2-2 | ❌ | ❌ |
| Go Ahead vs Twente | 客胜 | 50.6% | 3-2 | ❌ | ❌ |
| Newcastle vs Sunderland | 主胜 | 53.3% | 0-1 | ❌ | ❌ |
| Lazio vs Atalanta | 主胜 | 49.5% | 2-2 | ❌ | ❌ |
| Everton vs Fulham | 主胜 | 40.9% | 2-2 | ❌ | ❌ |
| Athletic vs Real Madrid | 客胜 | 47.0% | 1-1 | ❌ | ✅ (1-1) |

## 按联赛拆分
- DED (荷甲): 3/4 有效（Heerenveen/Ajax 命中，Go Ahead 未中；Den Haag 延期）
- SA (意甲): 0/2（均平局）
- PD (西甲): 1/2（Osasuna 命中，Athletic 平局）
- PL (英超): 0/2（均爆冷/平局）
- FL1 (法甲): 1/1
- BL1 (德甲): 1/1

## 平局偏差分析
实际平局 4 场（Genoa 2-2, Lazio 2-2, Everton 2-2, Athletic 1-1），模型主推均未选平，但部分平局概率较高（Everton 37.6%, Genoa 33.9%）。  
PL 平局偏差明显（2/2 平局未中）。建议周度观察 draw_protect 是否需微调。

## TOP3 / common_score_strength=0.27 效果
- TOP3 命中 5/11，覆盖常见比分（2-1、2-0、1-2、0-1、1-1）良好。
- Ajax 4-0 属于极端进球，TOP3 未覆盖（最高 3-0），符合极端衰减预期。
- 精确比分 0，但方向+TOP3 部分有效。

## 伤停 override 场次
- Newcastle (override, stakes=weakened): 预测主胜 53%，实际 0-1 客胜大冷（红牌+点球）。λ 下调不足，客队伤停未充分反映进攻减弱。
- Everton (override, weakened): 预测主 40.9%，实际 2-2。方向未中但平局概率最高之一。
- Schalke (override): 客胜命中 0-1，合理。
- Athletic (override): 客胜未中但 1-1 进 TOP3，红牌影响大。

## 异常场次
- **Den Haag vs Excelsior**: 延期（Excelsior 病毒爆发），待补赛后更新。
- **Newcastle 0-1**: 深盘热门爆冷，红牌+点球决定，模型伤停处理偏乐观。
- **Ajax 4-0**: 主胜命中但进球超出 TOP3，极端进球样本。

## 建议（供周度/月度参考，当日不改参数）
- 维持 v0.9.8 参数。
- 观察 PL 平局保护与深盘伤停 λ 调整。
- common_score_strength=0.27 对 TOP3 有正向贡献，继续跟踪。

**今日评估: 11场有效 | 1X2 5/11 | TOP3 5/11 | 异常: 延期1场 + Newcastle 冷门**
