# Player Prop Model Evaluation Report
Generated: 2026-05-13 11:11

## Weighting Scheme
The model uses two layers of sample weighting:
1. **Time decay**: weight = 0.5 ^ (days_since_game / 180). More recent games contribute more. Half-life = 180 days.
2. **Playoff multiplier**: When training to predict playoff games, playoff training samples receive a 1.75x weight multiplier on top of time decay. Regular-season samples keep 1.0x.

### Tradeoff
- Too much playoff weight (>2.5x) overfits the small playoff sample. Playoff games are roughly 10-15% of all games in a 3-season window, so heavy weighting can make the model ignore the much larger regular-season signal.
- Too little playoff weight (<1.25x) ignores the regime shift: in playoffs, minutes concentrate on starters, role players see reduced usage, pace slows, and defensive intensity rises. A model that treats playoffs identically to regular season will systematically over-predict role players and under-predict stars.
- Current setting: 1.75x, which is a moderate compromise.

## Model Architecture
- **PTS, REB, AST**: Two XGBoost regressors per stat. One predicts the mean, the other predicts the variance (trained on squared residuals). P(over line) = 1 - Phi((line + 0.5 - mean) / std) with continuity correction.
- **STL, BLK, FG3M**: Single XGBoost with Poisson objective predicting the rate parameter lambda. P(over line) = 1 - PoissonCDF(floor(line), lambda).
- All models use isotonic calibration on the holdout set.

## Features
All features are strictly pregame (available at tipoff minus one second):
- Rolling averages over last 5, 10, 20 games for each stat
- Separate rolling averages for playoff games only
- Season-to-date averages (excluding target game)
- Minutes projection (rolling avg, blowout-filtered)
- Opponent defensive rating
- Matchup pace estimate
- Home/away
- Rest days and back-to-back flag
- is_playoffs flag
- Series game number (1-7) for playoff games

## Train/Test Split
- Strictly temporal: oldest 85% train, newest 15% holdout.
- Holdout includes postseason games to evaluate playoff prediction.

## Results

### Full Holdout
| Stat | Line | N | Log Loss | Brier | Acc@50% | Baseline Over | Baseline Under |
|------|------|---|----------|-------|---------|---------------|----------------|
| PTS | 9.0 | 12526 | 0.4982 | 0.1653 | 0.7504 | 0.4822 | 0.5178 |
| REB | 3.0 | 12526 | 0.5332 | 0.1787 | 0.734 | 0.4775 | 0.5225 |
| AST | 2.0 | 12526 | 0.4781 | 0.1567 | 0.771 | 0.3767 | 0.6233 |
| STL | 0.0 | 12526 | 0.8251 | 0.2501 | 0.6297 | 0.4903 | 0.5097 |
| BLK | 0.0 | 12526 | 0.5532 | 0.1851 | 0.7219 | 0.303 | 0.697 |
| FG3M | 1.0 | 12526 | 0.5001 | 0.1693 | 0.7409 | 0.3292 | 0.6708 |

### Playoff-Only Holdout
| Stat | Line | N | Log Loss | Brier | Acc@50% | Baseline Over | Baseline Under |
|------|------|---|----------|-------|---------|---------------|----------------|
| PTS | 7.0 | 1461 | 0.4019 | 0.1269 | 0.8207 | 0.4853 | 0.5147 |
| REB | 3.0 | 1461 | 0.4719 | 0.1526 | 0.783 | 0.4463 | 0.5537 |
| AST | 1.0 | 1461 | 0.4705 | 0.1537 | 0.7755 | 0.4524 | 0.5476 |
| STL | 0.0 | 1461 | 0.825 | 0.2366 | 0.679 | 0.4339 | 0.5661 |
| BLK | 0.0 | 1461 | 0.5291 | 0.1764 | 0.7276 | 0.3012 | 0.6988 |
| FG3M | 1.0 | 1461 | 0.4389 | 0.1457 | 0.7803 | 0.2772 | 0.7228 |

### Regular-Season-Only Holdout
| Stat | Line | N | Log Loss | Brier | Acc@50% | Baseline Over | Baseline Under |
|------|------|---|----------|-------|---------|---------------|----------------|
| PTS | 9.0 | 11065 | 0.513 | 0.171 | 0.7402 | 0.4917 | 0.5083 |
| REB | 3.0 | 11065 | 0.5413 | 0.1822 | 0.7275 | 0.4816 | 0.5184 |
| AST | 2.0 | 11065 | 0.4908 | 0.1614 | 0.7641 | 0.386 | 0.614 |
| STL | 0.0 | 11065 | 0.8252 | 0.2519 | 0.6231 | 0.4978 | 0.5022 |
| BLK | 0.0 | 11065 | 0.5564 | 0.1862 | 0.7211 | 0.3032 | 0.6968 |
| FG3M | 1.0 | 11065 | 0.5082 | 0.1724 | 0.7357 | 0.336 | 0.664 |

## Calibration Diagrams
![Full Holdout Calibration](reports/calibration.png)
![Playoff-Only Calibration](reports/calibration_playoff.png)
