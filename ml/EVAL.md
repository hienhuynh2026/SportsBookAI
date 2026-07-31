# Player Prop Model Evaluation Report
Generated: 2026-07-30 18:30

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
| PTS | 8.0 | 2193 | 0.4825 | 0.1571 | 0.7711 | 0.4546 | 0.5454 |
| REB | 2.0 | 2193 | 0.5261 | 0.1764 | 0.7355 | 0.4993 | 0.5007 |
| AST | 1.0 | 2193 | 0.5272 | 0.1761 | 0.7437 | 0.4902 | 0.5098 |
| STL | 0.0 | 2193 | 0.6473 | 0.2279 | 0.658 | 0.4724 | 0.5276 |
| BLK | 0.0 | 2193 | 0.5038 | 0.165 | 0.7674 | 0.2727 | 0.7273 |
| FG3M | 0.0 | 2193 | 0.5719 | 0.194 | 0.7182 | 0.4724 | 0.5276 |

### Regular-Season-Only Holdout
| Stat | Line | N | Log Loss | Brier | Acc@50% | Baseline Over | Baseline Under |
|------|------|---|----------|-------|---------|---------------|----------------|
| PTS | 8.0 | 2193 | 0.4825 | 0.1571 | 0.7711 | 0.4546 | 0.5454 |
| REB | 2.0 | 2193 | 0.5261 | 0.1764 | 0.7355 | 0.4993 | 0.5007 |
| AST | 1.0 | 2193 | 0.5272 | 0.1761 | 0.7437 | 0.4902 | 0.5098 |
| STL | 0.0 | 2193 | 0.6473 | 0.2279 | 0.658 | 0.4724 | 0.5276 |
| BLK | 0.0 | 2193 | 0.5038 | 0.165 | 0.7674 | 0.2727 | 0.7273 |
| FG3M | 0.0 | 2193 | 0.5719 | 0.194 | 0.7182 | 0.4724 | 0.5276 |

## Calibration Diagrams
![Full Holdout Calibration](reports/calibration.png)
![Playoff-Only Calibration](reports/calibration_playoff.png)
