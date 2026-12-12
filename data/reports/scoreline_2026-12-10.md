# Correct-score walk-forward 2026-12-10

Research probabilities only. Production default remains v0.9.8.

Settings file: `configs/MODEL_settings_v0.11.0-exp.json` (`hybrid_clean_cal`).

On these reconciled rows the selection rule's lowest scoreline log-loss is `hybrid_dc_cal` (2.914151), just ahead of `hybrid_clean_cal` (2.920217). Both match v0.9.8 on 1X2 Brier, log-loss, and RPS. The settings file stays `hybrid_clean_cal`: that is the market-lambda matrix this repair is about. Moving the opt-in onto Dixon-Coles lambdas is a separate choice. On the 34 forward matches neither hybrid has a better scoreline log-loss than the v0.9.8 replay.

## One distribution

Hybrid variants keep the v0.9.8 1X2 as the target and move the score matrix onto that marginal. The adjustment is iterative proportional fitting: each score is scaled by a factor for its result and a factor for its total goals. That is the smallest change, in Kullback-Leibler divergence, that hits both margins. The market-calibrated total-goals shape, including over/under 2.5, stays put when the target draw fits inside the even-total bins. Extra draw probability is taken from the home and away cells that share a total with a draw, so 0-0, which is the entire 0-goal bin, does not move. Scaling the three result blocks instead would keep the conditional scoreline given the result and would put the extra draw mass on 0-0 and 1-1, pulling over 2.5 off the market total. When the draw target cannot fit, the last step matches the 1X2 exactly and lets the total-goals shape move.

Per-league rho is loaded whenever the settings name a Dixon-Coles file, including when stacked draw corrections stay on. Both clubs in one league use that league's rho. A cross-league fixture uses the mean of the two clubs' domestic rhos. A club fit in more than one league uses the block with the latest sample end. One resolved club uses that rho. `fallback_rho` remains only when neither club is in the file. Attack and defence rates are not averaged across leagues.

## Before and after

Before is the 2026-12-09 study, when a hybrid score matrix was not fit to the reported 1X2. After is this run. These are research scores, not a recommendation. The earlier walk-forward scored 10395 rows through 2026-12-07. This run reads the current football-data.co.uk files and scores through 2026-12-09, so v0.9.8 and the naive baseline move with the extra rows. The hybrid scoreline change on top of that sample shift is the reconciliation.

| Sample | Stage | Variant | n | top3 | scoreline log-loss | mean predicted goals | 1X2 Brier | 1X2 log-loss | 1X2 RPS |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Walk-forward | before | Naive historical top scores | 10395 | 0.295430 | 3.034910 | 2.757023 | 0.650197 | 1.074480 | 0.230234 |
| Walk-forward | before | v0.9.8 | 10395 | 0.324868 | 2.969086 | 2.453982 | 0.589113 | 0.989466 | 0.199505 |
| Walk-forward | before | hybrid_clean_cal | 10395 | 0.332949 | 2.915123 | 2.809450 | 0.589113 | 0.989466 | 0.199505 |
| Walk-forward | after | Naive historical top scores | 10408 | 0.295254 | 3.034968 | 2.756781 | 0.650280 | 1.074598 | 0.230237 |
| Walk-forward | after | v0.9.8 | 10408 | 0.324750 | 2.969369 | 2.453964 | 0.589299 | 0.989712 | 0.199556 |
| Walk-forward | after | hybrid_clean_cal | 10408 | 0.330611 | 2.920217 | 2.809395 | 0.589298 | 0.989711 | 0.199556 |
| Forward | before | Naive historical top scores | 34 | 0.294118 | 2.790256 | 2.924550 | 0.642762 | 1.063788 | 0.224748 |
| Forward | before | v0.9.8 | 34 | 0.352941 | 2.739218 | 2.500739 | 0.613869 | 1.037994 | 0.216825 |
| Forward | before | hybrid_clean_cal | 34 | 0.411765 | 2.862888 | 3.054563 | 0.613869 | 1.037994 | 0.216825 |
| Forward | after | Naive historical top scores | 34 | 0.294118 | 2.790344 | 2.924758 | 0.642734 | 1.063753 | 0.224731 |
| Forward | after | v0.9.8 | 34 | 0.352941 | 2.739218 | 2.500739 | 0.613869 | 1.037994 | 0.216825 |
| Forward | after | hybrid_clean_cal | 34 | 0.352941 | 2.836519 | 3.054563 | 0.613869 | 1.037994 | 0.216825 |

## Why the total-goals blend does not move lambda

- estimate_lambda uses a fixed base total of 2.55 and the 1X2 prices only. Market over/under never enters that function.
- Public mode does have a de-vigged over 2.5 at predict time: sporttery total-goals prices become over_implied, then market_totals_from_odds stores over_2.5, and the pipeline passes that dict into predict.
- totals_blend_weight rescales score-matrix cells. It does not change lambda. The ratio is clamped to [0.5, 1.8] and mixed with weight 0.27, and this step runs before the draw alignment.
- draw_protect multiplies the draw probability. align_matrix_to_outcomes then scales every draw cell, including 0-0 and 1-1, up to that probability. That puts mass back on low scores and pulls over 2.5 down.
- base_rho -0.105 raises the Dixon-Coles factors on 0-0 and 1-1. The common-score prior multiplies 1-1 by 1.35 and 0-0 by 1.20 before the alignment.
- league_draw_boost has no 欧冠 key, so that multiplier is 1.0 on these fixtures. The continental 1.07 entry is not used.
- The fixed Elo draw of 0.24 is blended at elo_blend_weight 0.16 when both ratings exist, which on a near-even tie adds another draw push before draw_protect.

Champions League fixtures in the 2026-12-09 report: n=7.

| Stage | mean over 2.5 | mean P(1-1) | mean P(0-0) |
| --- | ---: | ---: | ---: |
| independent_poisson | 0.5230 | 0.1106 | 0.0629 |
| dixon_coles_rho | 0.5230 | 0.1222 | 0.0745 |
| extreme_total_decay | 0.5083 | 0.1259 | 0.0768 |
| totals_reweight | 0.5569 | 0.1134 | 0.0691 |
| common_score_prior | 0.5478 | 0.1188 | 0.0698 |
| after_draw_alignment | 0.5288 | 0.1390 | 0.0820 |

Mean market over 2.5 on these 7 Champions League fixtures: 0.6880.

| Ablation | mean over 2.5 | mean P(1-1) | mean P(0-0) |
| --- | ---: | ---: | ---: |
| v0.9.8 | 0.528799 | 0.139002 | 0.081968 |
| draw_protect_1 | 0.549272 | 0.114897 | 0.067715 |
| no_league_draw_boost | 0.528799 | 0.139002 | 0.081968 |
| rho_0 | 0.527573 | 0.130946 | 0.072113 |
| no_common_score | 0.537046 | 0.133912 | 0.081994 |
| no_totals_reweight | 0.482511 | 0.150438 | 0.088649 |
| no_elo_blend | 0.529065 | 0.139234 | 0.081883 |
| no_market_blend | 0.526571 | 0.142015 | 0.083612 |
| no_stacked_draw_corrections | 0.522957 | 0.122225 | 0.074489 |
| lambda_calibrated_clean_matrix | 0.688029 | 0.091655 | 0.03755 |

## Walk-forward

Leagues: BL1, DED, ELC, FL1, PD, PL, PPL, SA. Matches in those files: 12885. Paired out-of-sample rows are the n column. Scored dates: 2023-02-01 .. 2026-12-09.

| Variant | n | top1 | top3 | scoreline log-loss | O/U2.5 Brier | mean predicted goals | mean actual goals | 1X2 Brier | 1X2 log-loss | 1X2 RPS |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| De-vigged market (1X2 and totals only) | 10408 | — | — | — | 0.237263 | — | 2.808609 | 0.577320 | 0.969998 | 0.195342 |
| Naive historical top scores | 10408 | 0.118082 | 0.295254 | 3.034968 | 0.246852 | 2.756781 | 2.808609 | 0.650280 | 1.074598 | 0.230237 |
| v0.9.8 | 10408 | 0.129420 | 0.324750 | 2.969369 | 0.249941 | 2.453964 | 2.808609 | 0.589299 | 0.989712 | 0.199556 |
| Market/DC lambda blend | 10408 | 0.123271 | 0.332148 | 2.938898 | 0.247248 | 2.673552 | 2.808609 | 0.589926 | 0.989074 | 0.200854 |
| Dixon-Coles | 10408 | 0.123463 | 0.323117 | 2.953607 | 0.248332 | 2.749490 | 2.808609 | 0.597647 | 1.001432 | 0.204702 |
| v0.9.8 + lambda scaled to market total | 10408 | 0.129516 | 0.332629 | 2.927172 | 0.241034 | 2.554763 | 2.808609 | 0.588017 | 0.987937 | 0.199142 |
| v0.9.8 + lambda scale and totals reweight | 10408 | 0.129996 | 0.331860 | 2.926198 | 0.240519 | 2.564696 | 2.808609 | 0.587867 | 0.987720 | 0.199110 |
| Dixon-Coles + lambda scaled to market total | 10408 | 0.130477 | 0.334070 | 2.918192 | 0.237253 | 2.810468 | 2.808609 | 0.596081 | 0.998754 | 0.204295 |
| Dixon-Coles + per-league lambda scale | 10408 | 0.121829 | 0.321483 | 2.965342 | 0.251298 | 2.798216 | 2.808609 | 0.598322 | 1.002770 | 0.204818 |
| Dixon-Coles + per-league scale + market total | 10408 | 0.130477 | 0.334070 | 2.918189 | 0.237247 | 2.810436 | 2.808609 | 0.596073 | 0.998743 | 0.204293 |
| Market lambda, league rho, no draw stack | 10408 | 0.123463 | 0.327152 | 2.954159 | 0.250032 | 2.631553 | 2.808609 | 0.588740 | 0.987526 | 0.200226 |
| Market lambda scaled to total, league rho, no draw stack | 10408 | 0.126826 | 0.332821 | 2.915519 | 0.237263 | 2.809395 | 2.808609 | 0.589192 | 0.988414 | 0.200565 |
| v0.9.8 1X2, Dixon-Coles score matrix | 10408 | 0.129131 | 0.323021 | 2.955345 | 0.248331 | 2.749556 | 2.808609 | 0.589298 | 0.989711 | 0.199556 |
| v0.9.8 1X2, Dixon-Coles matrix scaled to total | 10408 | 0.129804 | 0.333301 | 2.914151 | 0.237253 | 2.810468 | 2.808609 | 0.589298 | 0.989711 | 0.199556 |
| v0.9.8 1X2, Dixon-Coles matrix with league scale | 10408 | 0.128075 | 0.318409 | 2.971278 | 0.251288 | 2.798355 | 2.808609 | 0.589298 | 0.989711 | 0.199556 |
| v0.9.8 1X2, calibrated market-lambda matrix | 10408 | 0.128651 | 0.330611 | 2.920217 | 0.237263 | 2.809395 | 2.808609 | 0.589298 | 0.989711 | 0.199556 |

## Settled forward samples

Stored reports do not keep the Jingcai total-goals price. Forward over/under prices are the football-data.co.uk closing 2.5 line joined on club names when the dates are within two days. Dixon-Coles rho comes from configs/dc_params_2026-12-07.json, whose samples end between 2026-11-29 and 2026-12-03. Those rates are not a pure holdout for matches on or before that end date. The walk-forward table is the selection sample. A match whose clubs share one league block uses that block's rho. A cross-league match uses the mean of the two domestic rhos, or the one club that resolves. fallback_rho is used only when neither club is in the file. Attack rates are not mixed across leagues, so the score matrix otherwise keeps the stored lambda.

Settled matches: 34. Issued score labels, from the stored top scores across model versions {'0.9.5': 9, '0.9.6': 5, '0.9.7': 9, '0.9.8': 11}: top1 0.176471, top3 0.411765. Closing totals joined from football-data.co.uk: 32. A v0.9.8 replay of the stored lambdas matched the stored top-score label on 21 matches (max absolute probability gap 0.049). The replay gap is expected where the stored report used an earlier settings file.

| Variant | n | top1 | top3 | scoreline log-loss | O/U2.5 Brier | mean predicted goals | mean actual goals | 1X2 Brier | 1X2 log-loss | 1X2 RPS |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| De-vigged market (1X2 and totals only) | 34 | — | — | — | 0.258441 | — | 2.705882 | 0.617754 | 1.037638 | 0.217750 |
| Naive historical top scores | 34 | 0.147059 | 0.294118 | 2.790344 | 0.255189 | 2.924758 | 2.705882 | 0.642734 | 1.063753 | 0.224731 |
| v0.9.8 | 34 | 0.147059 | 0.352941 | 2.739218 | 0.253192 | 2.500739 | 2.705882 | 0.613869 | 1.037994 | 0.216825 |
| Market/DC lambda blend | 34 | 0.205882 | 0.411765 | 2.776966 | 0.244943 | 2.717637 | 2.705882 | 0.620127 | 1.052976 | 0.218914 |
| Dixon-Coles | 34 | 0.235294 | 0.411765 | 2.770039 | 0.248754 | 2.932822 | 2.705882 | 0.585334 | 0.995375 | 0.202883 |
| v0.9.8 + lambda scaled to market total | 34 | 0.147059 | 0.382353 | 2.754339 | 0.256512 | 2.747506 | 2.705882 | 0.609861 | 1.031692 | 0.215666 |
| v0.9.8 + lambda scale and totals reweight | 34 | 0.147059 | 0.352941 | 2.755088 | 0.256743 | 2.759658 | 2.705882 | 0.609746 | 1.031461 | 0.215643 |
| Dixon-Coles + lambda scaled to market total | 34 | 0.176471 | 0.382353 | 2.768361 | 0.259646 | 3.057442 | 2.705882 | 0.592464 | 1.007238 | 0.203835 |
| Dixon-Coles + per-league lambda scale | 34 | 0.147059 | 0.411765 | 2.838031 | 0.265434 | 3.255742 | 2.705882 | 0.594584 | 1.007280 | 0.206300 |
| Dixon-Coles + per-league scale + market total | 34 | 0.176471 | 0.382353 | 2.762545 | 0.260602 | 3.088974 | 2.705882 | 0.595126 | 1.009925 | 0.205555 |
| Market lambda, league rho, no draw stack | 34 | 0.147059 | 0.382353 | 2.817062 | 0.249720 | 2.654244 | 2.705882 | 0.637517 | 1.086819 | 0.226999 |
| Market lambda scaled to total, league rho, no draw stack | 34 | 0.117647 | 0.411765 | 2.862888 | 0.259646 | 3.054563 | 2.705882 | 0.637915 | 1.086405 | 0.227109 |
| v0.9.8 1X2, Dixon-Coles score matrix | 34 | 0.176471 | 0.323529 | 2.810359 | 0.248754 | 2.932822 | 2.705882 | 0.613869 | 1.037994 | 0.216825 |
| v0.9.8 1X2, Dixon-Coles matrix scaled to total | 34 | 0.176471 | 0.323529 | 2.808091 | 0.259646 | 3.057442 | 2.705882 | 0.613869 | 1.037994 | 0.216825 |
| v0.9.8 1X2, Dixon-Coles matrix with league scale | 34 | 0.088235 | 0.323529 | 2.878582 | 0.265434 | 3.255742 | 2.705882 | 0.613869 | 1.037994 | 0.216825 |
| v0.9.8 1X2, calibrated market-lambda matrix | 34 | 0.147059 | 0.352941 | 2.836519 | 0.259646 | 3.054563 | 2.705882 | 0.613869 | 1.037994 | 0.216825 |

## Later, once about 200 forward samples exist

Do not make the opt-in file the default from the 34 settled reports alone. Keep v0.9.8 until a later walk-forward, refit only on matches before each window, still prefers an opt-in file on scoreline log-loss without a worse 1X2 Brier, log-loss, or RPS, and the forward sample is large enough to show the same direction. The Jingcai 比分 blend cannot be judged on the football-data.co.uk history. Revisit that weight when about 200 settled forward samples have stored 比分 prices. Until then leave correct_score_blend_weight at 0.
