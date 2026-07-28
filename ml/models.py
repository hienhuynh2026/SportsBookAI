"""
Model classes for player prop probability prediction.

Two model families:
  - NormalStatModel: for PTS, REB, AST. Predicts mean and variance,
    then computes P(over line) via normal CDF.
  - PoissonStatModel: for STL, BLK, FG3M. Predicts lambda of a Poisson
    (or Negative Binomial), then computes P(over line) via Poisson CDF.
"""

import numpy as np
import pandas as pd
from scipy import stats as sp_stats
from sklearn.base import BaseEstimator, RegressorMixin
from xgboost import XGBRegressor
import joblib
import pathlib

import config as cfg
from features import get_feature_columns


class NormalStatModel:
    """
    Predicts a player stat using two XGBoost regressors:
      - mean_model: predicts the expected value of the stat
      - var_model: predicts the variance (trained on squared residuals)

    P(over line) = 1 - Phi((line - mean) / std)
    """

    def __init__(self, stat: str):
        self.stat = stat
        self.mean_model = XGBRegressor(
            n_estimators=500,
            max_depth=5,
            learning_rate=0.05,
            subsample=0.8,
            colsample_bytree=0.8,
            reg_alpha=0.1,
            reg_lambda=1.0,
            random_state=42,
            n_jobs=-1,
        )
        self.var_model = XGBRegressor(
            n_estimators=300,
            max_depth=4,
            learning_rate=0.05,
            subsample=0.8,
            colsample_bytree=0.8,
            random_state=42,
            n_jobs=-1,
        )
        self.feature_cols = get_feature_columns()
        self.is_fitted = False

    def fit(self, X: pd.DataFrame, y: pd.Series, sample_weight: np.ndarray | None = None):
        """Fit both mean and variance models."""
        Xf = X[self.feature_cols].copy()

        # Fit mean model
        self.mean_model.fit(Xf, y, sample_weight=sample_weight)

        # Compute residuals and fit variance model on squared residuals
        mean_pred = self.mean_model.predict(Xf)
        residuals_sq = (y.values - mean_pred) ** 2
        self.var_model.fit(Xf, residuals_sq, sample_weight=sample_weight)

        self.is_fitted = True
        return self

    def predict_mean_var(self, X: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
        """Return (mean, variance) arrays."""
        Xf = X[self.feature_cols].copy()
        mean = self.mean_model.predict(Xf)
        var = np.maximum(self.var_model.predict(Xf), 1.0)  # floor variance at 1
        return mean, var

    def predict_prob_over(self, X: pd.DataFrame, line: float) -> np.ndarray:
        """P(stat > line) using normal CDF."""
        mean, var = self.predict_mean_var(X)
        std = np.sqrt(var)
        # P(X > line) = 1 - Phi((line - mean) / std)
        # Use line + 0.5 for continuity correction since stats are integers
        z = (line + 0.5 - mean) / std
        return 1.0 - sp_stats.norm.cdf(z)

    def predict_prob_under(self, X: pd.DataFrame, line: float) -> np.ndarray:
        """P(stat < line) using normal CDF. Note: exactly equal to line is a push."""
        return 1.0 - self.predict_prob_over(X, line)

    def save(self, directory: pathlib.Path):
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{self.stat.lower()}_model.joblib"
        joblib.dump(self, path)
        print(f"  Saved {path}")

    @staticmethod
    def load(stat: str, directory: pathlib.Path) -> "NormalStatModel":
        path = directory / f"{stat.lower()}_model.joblib"
        return joblib.load(path)


class PoissonStatModel:
    """
    Predicts a low-count player stat (STL, BLK, FG3M) using XGBoost
    to estimate the Poisson rate parameter lambda.

    P(over line) = 1 - P(X <= floor(line))  where X ~ Poisson(lambda)
    """

    def __init__(self, stat: str):
        self.stat = stat
        self.rate_model = XGBRegressor(
            n_estimators=400,
            max_depth=4,
            learning_rate=0.05,
            subsample=0.8,
            colsample_bytree=0.8,
            objective="count:poisson",
            random_state=42,
            n_jobs=-1,
        )
        self.feature_cols = get_feature_columns()
        self.is_fitted = False

    def fit(self, X: pd.DataFrame, y: pd.Series, sample_weight: np.ndarray | None = None):
        Xf = X[self.feature_cols].copy()
        y_clean = np.maximum(y.values, 0)
        self.rate_model.fit(Xf, y_clean, sample_weight=sample_weight)
        self.is_fitted = True
        return self

    def predict_lambda(self, X: pd.DataFrame) -> np.ndarray:
        Xf = X[self.feature_cols].copy()
        lam = self.rate_model.predict(Xf)
        return np.maximum(lam, 0.01)  # floor at small positive

    def predict_prob_over(self, X: pd.DataFrame, line: float) -> np.ndarray:
        """P(stat > line) = 1 - P(X <= floor(line)) for Poisson."""
        lam = self.predict_lambda(X)
        k = int(np.floor(line))
        return 1.0 - sp_stats.poisson.cdf(k, lam)

    def predict_prob_under(self, X: pd.DataFrame, line: float) -> np.ndarray:
        return 1.0 - self.predict_prob_over(X, line)

    def save(self, directory: pathlib.Path):
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{self.stat.lower()}_model.joblib"
        joblib.dump(self, path)
        print(f"  Saved {path}")

    @staticmethod
    def load(stat: str, directory: pathlib.Path) -> "PoissonStatModel":
        path = directory / f"{stat.lower()}_model.joblib"
        return joblib.load(path)


def build_model(stat: str) -> NormalStatModel | PoissonStatModel:
    """Factory: return the right model class for a given stat."""
    if stat in cfg.NORMAL_STATS:
        return NormalStatModel(stat)
    elif stat in cfg.COUNT_STATS:
        return PoissonStatModel(stat)
    else:
        raise ValueError(f"Unknown stat: {stat}")
