"""Shared data loading, weighting, tuning and evaluation for the 72-hour forecasts.

Protocol (used by models.ipynb, lstm.ipynb and final_model.ipynb):

    | train (CV: tuning + model selection) | gap | calibration | gap | test |

1. ``load_splits`` creates the chronological splits. All notebooks that use the
   same data config get identical rows, folds, calibration and test periods.
2. ``cv_experiment`` tunes and scores candidates with chronological
   cross-validation on the training period only. Results land on one shared
   leaderboard (``load_cv_comparison``).
3. ``final_evaluation`` is run once for the chosen model: fit on train,
   conformal radii from the calibration period, honest metrics and interval
   coverage on the test period.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import re
import warnings
from dataclasses import dataclass, field
from pathlib import Path

import joblib
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import seaborn as sns
from sklearn.base import BaseEstimator, RegressorMixin, clone
from sklearn.metrics import make_scorer, mean_absolute_error, mean_squared_error
from sklearn.model_selection import RandomizedSearchCV, TimeSeriesSplit
from sklearn.multioutput import MultiOutputRegressor
from sklearn.pipeline import Pipeline
from sklearn.svm import SVR

# ---------------------------------------------------------------------------
# Paths and constants
# ---------------------------------------------------------------------------
PROJECT_DIR = Path(__file__).resolve().parents[1]
DATA_PATH = (
    PROJECT_DIR.parent / 'data' / 'final'
    / 'pegel_weather_6_hourly_lags12_days_weather_lags_forecast_72h.parquet'
)
OUT_DIR = PROJECT_DIR / 'out'
MODEL_DIR = OUT_DIR / 'models'
COMPARISON_DIR = MODEL_DIR / 'comparison'
FINAL_DIR = MODEL_DIR / 'final'

FORECAST_HORIZONS = 72
N_SPLITS = 3
GAP = FORECAST_HORIZONS
RANDOM_STATE = 42
CALIBRATION_FRACTION = 0.1
TEST_FRACTION = 0.2

# Shared data config: pass it to load_splits in every notebook (load_splits(pattern, **DATA_CONFIG))
# so all models are compared on identical rows, folds, calibration and test periods.
DATA_CONFIG = {
    'start_date': '2000-01-01',
    'end_date': '2026-11-24',
    'calibration_fraction': CALIBRATION_FRACTION,
    'test_fraction': TEST_FRACTION,
    'gap': GAP,
}


def make_cv(n_splits=N_SPLITS, gap=GAP):
    """Chronological CV splitter shared by every model."""
    return TimeSeriesSplit(n_splits=n_splits, gap=gap)


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------
def _select_columns(data_path, predictor_pattern):
    import pyarrow.parquet as pq
    columns = pq.read_schema(data_path).names
    pattern = re.compile(predictor_pattern)
    predictor_columns = [
        column for column in columns
        if pattern.search(column) and column not in ('timestamp', 'water_levels')
    ]
    if not predictor_columns:
        raise ValueError(f'No predictors found for pattern {predictor_pattern!r}.')
    return predictor_columns

# water_level is also a predictor column
def _read_frame(data_path, predictor_columns, start_date, end_date):
    read_columns = list(dict.fromkeys(['timestamp', 'water_level', 'water_levels', *predictor_columns]))
    df = pd.read_parquet(data_path, columns=read_columns)
    df['timestamp'] = pd.to_datetime(df['timestamp'], errors='coerce')
    df = df.dropna(subset=['timestamp']).sort_values('timestamp').reset_index(drop=True)
    if start_date is not None:
        df = df[df['timestamp'] >= pd.Timestamp(start_date)]
    if end_date is not None:
        df = df[df['timestamp'] <= pd.Timestamp(end_date)]

    y = np.stack(df['water_levels'].to_numpy()).astype(float)
    if y.ndim != 2 or y.shape[1] != FORECAST_HORIZONS + 1:
        raise ValueError(f'Expected water_levels shape (n_rows, {FORECAST_HORIZONS + 1}), got {y.shape}.')
    if not np.allclose(y[:, 0], df['water_level'].to_numpy(dtype=float), equal_nan=True):
        raise ValueError('The first water_levels value is not the current water_level.')

    y = y[:, 1:]
    valid_rows = np.isfinite(y).all(axis=1)
    df = df.loc[valid_rows].reset_index(drop=True)
    y = y[valid_rows]
    X = df[predictor_columns].apply(pd.to_numeric, errors='coerce')
    return df, X, y


@dataclass
class DataSplits:
    """Chronological train / calibration / test splits.

    Only ``X_train``/``y_train`` may be used for tuning and model selection.
    ``X_cal``/``y_cal`` and ``X_test``/``y_test`` are reserved for
    ``final_evaluation``.
    """
    X_train: pd.DataFrame
    y_train: np.ndarray
    X_cal: pd.DataFrame
    y_cal: np.ndarray
    X_test: pd.DataFrame
    y_test: np.ndarray
    timestamps_train: pd.Series
    timestamps_cal: pd.Series
    timestamps_test: pd.Series
    current_level_cal: np.ndarray
    current_level_test: np.ndarray
    feature_columns: list
    data_config: dict = field(default_factory=dict)

    @property
    def split_id(self):
        """Identifies the rows/periods; equal ids mean identical train folds, cal and test."""
        config = {key: value for key, value in self.data_config.items() if key != 'predictor_pattern'}
        config['n_train'] = len(self.X_train)
        payload = json.dumps(config, sort_keys=True, default=str).encode()
        return hashlib.sha1(payload).hexdigest()[:10]

    def summary(self):
        rows = []
        for name, timestamps in (('train', self.timestamps_train),
                                 ('calibration', self.timestamps_cal),
                                 ('test', self.timestamps_test)):
            rows.append({'split': name, 'rows': len(timestamps),
                         'start': timestamps.iloc[0], 'end': timestamps.iloc[-1]})
        return pd.DataFrame(rows)


def load_splits(predictor_pattern, data_path=DATA_PATH, start_date=None, end_date=None,
                calibration_fraction=CALIBRATION_FRACTION, test_fraction=TEST_FRACTION,
                gap=GAP, verbose=True):
    """Load predictors and split them into train | gap | calibration | gap | test.

    Rows with missing predictors are kept (models impute them inside each fit),
    so the rows only depend on the dates, fractions and gap -- not on the
    predictor pattern. Different feature sets therefore share the same folds.
    ``gap`` rows are dropped between consecutive splits because every target
    spans the next 72 hours.
    """
    if not 0 < calibration_fraction < 1 or not 0 < test_fraction < 1:
        raise ValueError('calibration_fraction and test_fraction must be in (0, 1).')
    if calibration_fraction + test_fraction >= 1:
        raise ValueError('calibration_fraction + test_fraction must be < 1.')

    data_path = Path(data_path)
    predictor_columns = _select_columns(data_path, predictor_pattern)
    df, X, y = _read_frame(data_path, predictor_columns, start_date, end_date)

    n_rows = len(X)
    n_test = int(np.floor(n_rows * test_fraction))
    n_cal = int(np.floor(n_rows * calibration_fraction))
    test_start = n_rows - n_test
    cal_end = test_start - gap
    cal_start = cal_end - n_cal
    train_end = cal_start - gap
    if min(n_test, n_cal, train_end) <= 0:
        raise ValueError('Not enough rows for train/calibration/test splits with the requested gap.')

    def part(start, stop):
        return X.iloc[start:stop].reset_index(drop=True), y[start:stop]

    X_train, y_train = part(0, train_end)
    X_cal, y_cal = part(cal_start, cal_end)
    X_test, y_test = part(test_start, n_rows)
    timestamps = df['timestamp']
    current_level = df['water_level'].to_numpy(dtype=float)

    splits = DataSplits(
        X_train=X_train, y_train=y_train, X_cal=X_cal, y_cal=y_cal,
        X_test=X_test, y_test=y_test,
        timestamps_train=timestamps.iloc[:train_end].reset_index(drop=True),
        timestamps_cal=timestamps.iloc[cal_start:cal_end].reset_index(drop=True),
        timestamps_test=timestamps.iloc[test_start:].reset_index(drop=True),
        current_level_cal=current_level[cal_start:cal_end],
        current_level_test=current_level[test_start:],
        feature_columns=predictor_columns,
        data_config={
            'predictor_pattern': predictor_pattern,
            'data_path': str(data_path),
            'start_date': None if start_date is None else str(start_date),
            'end_date': None if end_date is None else str(end_date),
            'calibration_fraction': calibration_fraction,
            'test_fraction': test_fraction,
            'gap': gap,
        },
    )
    if verbose:
        print(f'Loaded {n_rows:,} valid rows and selected {len(predictor_columns)} predictors.')
        print(splits.summary().to_string(index=False))
    return splits


def load_data(data_path, predictor_pattern, start_date=None, end_date=None, test_fraction=0.2):
    """Legacy train/test split without calibration set or gap (kept for old cells)."""
    if not 0 < test_fraction < 1:
        raise ValueError('test_fraction must be strictly between 0 and 1.')
    predictor_columns = _select_columns(Path(data_path), predictor_pattern)
    _, X, y = _read_frame(Path(data_path), predictor_columns, start_date, end_date)
    if len(X) < 2:
        raise ValueError('At least two valid rows are required for a train/test split.')
    split_index = int(np.floor(len(X) * (1 - test_fraction)))
    split_index = min(max(split_index, 1), len(X) - 1)
    X_train, y_train = X.iloc[:split_index].reset_index(drop=True), y[:split_index]
    X_test, y_test = X.iloc[split_index:].reset_index(drop=True), y[split_index:]
    print(f'Loaded {len(X):,} valid rows')
    print(f'Selected {len(X.columns)} predictors with the supplied regular expression')
    print(f'Train: {len(X_train):,} rows; test: {len(X_test):,} rows ({test_fraction:.0%} test fraction)')
    return X_train, y_train, X_test, y_test


# ---------------------------------------------------------------------------
# Weight functions: y (n_rows[, n_horizons]) -> one non-negative weight per row
# ---------------------------------------------------------------------------
def _as_2d(y):
    y = np.asarray(y, dtype=float)
    if y.ndim == 1:
        y = y.reshape(-1, 1)
    if y.ndim != 2:
        raise ValueError('y must be a one- or two-dimensional array.')
    return y


def _row_mean_ignoring_nan(values, empty_value=1.0):
    finite = np.isfinite(values)
    total = np.where(finite, values, 0.0).sum(axis=1)
    count = finite.sum(axis=1)
    return np.where(count > 0, total / np.maximum(count, 1), empty_value)


def defined_extreme_weights(y, low_threshold=120, high_threshold=200, strength=5.0):
    """Create one weight per row, increasing linearly outside fixed thresholds."""
    y = _as_2d(y)
    level_span = max(high_threshold - low_threshold, np.finfo(float).eps)
    low_excess = np.maximum((low_threshold - y) / level_span, 0.0)
    high_excess = np.maximum((y - high_threshold) / level_span, 0.0)
    extreme_excess = _row_mean_ignoring_nan(np.maximum(low_excess, high_excess), empty_value=0.0)
    return 1.0 + strength * extreme_excess


def extreme_water_weights(y, low_quantile=0.10, high_quantile=0.90, strength=5.0):
    """Like defined_extreme_weights, but with thresholds at quantiles of y."""
    y = _as_2d(y)
    finite = y[np.isfinite(y)]
    if finite.size == 0:
        raise ValueError('y contains no finite values.')
    low_level = np.nanquantile(finite, low_quantile)
    high_level = np.nanquantile(finite, high_quantile)
    return defined_extreme_weights(y, low_threshold=low_level, high_threshold=high_level,
                                   strength=strength)


def extreme_bimodal_weights(y, low_threshold=140, high_threshold=180, upper_range=40,
                            lower_range=40, peak=5.0):
    """Create one training weight per row, based on defined extreme water levels.

    Water levels between low_threshold and high_threshold get a weight of 1.
    Below low_threshold the weight increases linearly to peak at
    low_threshold - lower_range / 2 and then decreases linearly back to 1 at
    low_threshold - lower_range. Above high_threshold the weight increases
    linearly to peak at high_threshold + upper_range / 2 and then decreases
    linearly back to 1 at high_threshold + upper_range.
    Water levels beyond these ranges get a weight of 1.
    For multi-horizon targets (2-D y), the weights are averaged over each row;
    missing values are ignored, and rows without any value get a weight of 1.
    """
    y = _as_2d(y)
    if low_threshold > high_threshold:
        raise ValueError('low_threshold must not be greater than high_threshold.')
    if lower_range <= 0 or upper_range <= 0:
        raise ValueError('lower_range and upper_range must be positive.')
    level_points = [
        low_threshold - lower_range,
        low_threshold - lower_range / 2,
        low_threshold,
        high_threshold,
        high_threshold + upper_range / 2,
        high_threshold + upper_range,
    ]
    weight_points = [1.0, peak, 1.0, 1.0, peak, 1.0]
    element_weights = np.interp(y, level_points, weight_points, left=1.0, right=1.0)
    return _row_mean_ignoring_nan(element_weights, empty_value=1.0)


def _bimodal_default(name):
    return inspect.signature(extreme_bimodal_weights).parameters[name].default


def water_level_regime_masks(values, low_threshold=None, high_threshold=None,
                             lower_range=None, upper_range=None):
    """Boolean mask per water level regime, matching extreme_bimodal_weights.

    Thresholds default to the defaults of extreme_bimodal_weights.
      very_low  : y <  low_threshold - lower_range
      low       : low_threshold - lower_range <= y < low_threshold
      normal    : low_threshold <= y <= high_threshold
      high      : high_threshold < y <= high_threshold + upper_range
      very_high : y >  high_threshold + upper_range
    """
    low = _bimodal_default('low_threshold') if low_threshold is None else low_threshold
    high = _bimodal_default('high_threshold') if high_threshold is None else high_threshold
    lower = _bimodal_default('lower_range') if lower_range is None else lower_range
    upper = _bimodal_default('upper_range') if upper_range is None else upper_range
    values = np.asarray(values, dtype=float)
    return {
        'very_low': values < low - lower,
        'low': (values >= low - lower) & (values < low),
        'normal': (values >= low) & (values <= high),
        'high': (values > high) & (values <= high + upper),
        'very_high': values > high + upper,
    }


def _evaluation_weights(weight_function, y):
    if weight_function is None:
        return None
    weights = np.asarray(weight_function(y), dtype=float).reshape(-1)
    if len(weights) != len(y):
        raise ValueError('weight_function must return one value per row.')
    if not np.isfinite(weights).all() or np.any(weights < 0):
        raise ValueError('weight_function must return finite, non-negative values.')
    return weights


def _function_name(function):
    if function is None:
        return None
    return getattr(function, '__name__', None) or getattr(getattr(function, 'func', None), '__name__', repr(function))


# ---------------------------------------------------------------------------
# Models shared by the notebooks
# ---------------------------------------------------------------------------
class PersistenceModel(BaseEstimator, RegressorMixin):
    """Predicts the current water level for all future horizons."""

    def __init__(self, level_column='water_level'):
        self.level_column = level_column

    def _levels(self, X):
        if not hasattr(X, 'columns') or self.level_column not in X.columns:
            raise ValueError(f'X must contain the {self.level_column!r} column '
                             f'(include it in the predictor pattern).')
        return pd.to_numeric(X[self.level_column], errors='coerce')

    def fit(self, X, y, sample_weight=None):
        self.fallback_level_ = self._levels(X).median()
        if not np.isfinite(self.fallback_level_):
            raise ValueError(f'{self.level_column} contains no finite values.')
        return self

    def predict(self, X):
        levels = self._levels(X).fillna(self.fallback_level_).to_numpy()
        return np.tile(levels.reshape(-1, 1), (1, FORECAST_HORIZONS))


def sample_weight_fit_params(estimator, sample_weight):
    """Fit kwargs that pass sample_weight to the estimator (or a Pipeline's last step)."""
    if sample_weight is None:
        return {}
    if isinstance(estimator, Pipeline):
        step_name, final_step = estimator.steps[-1]
        if 'sample_weight' in inspect.signature(final_step.fit).parameters:
            return {f'{step_name}__sample_weight': sample_weight}
    elif 'sample_weight' in inspect.signature(estimator.fit).parameters:
        return {'sample_weight': sample_weight}
    warnings.warn(f'{type(estimator).__name__} does not accept sample_weight; training is unweighted.')
    return {}


class _ChronologicalSuperLearner(BaseEstimator, RegressorMixin):
    """Superlearner that can fit and predict all horizons at once."""

    def __init__(self, estimators, meta_learner, n_splits=N_SPLITS, gap=GAP):
        self.estimators = estimators
        self.meta_learner = meta_learner
        self.n_splits = n_splits
        self.gap = gap

    @staticmethod
    def _fit_estimator(estimator, X, y, sample_weight=None):
        estimator = clone(estimator)
        if np.asarray(y).ndim == 2 and np.asarray(y).shape[1] > 1:
            named_steps = getattr(estimator, 'named_steps', {})
            final_step = next(reversed(named_steps.values()), estimator)
            if isinstance(final_step, SVR):
                estimator = MultiOutputRegressor(estimator)
        return estimator.fit(X, y, **sample_weight_fit_params(estimator, sample_weight))

    def fit(self, X, y, sample_weight=None):
        y = np.asarray(y)
        y_was_1d = y.ndim == 1
        if y_was_1d:
            y = y.reshape(-1, 1)
        n_targets = y.shape[1]
        sample_weight = None if sample_weight is None else np.asarray(sample_weight)
        base_oof_predictions = np.full((len(X), len(self.estimators), n_targets), np.nan)

        for train_idx, validation_idx in make_cv(self.n_splits, self.gap).split(X):
            X_train = X.iloc[train_idx] if hasattr(X, 'iloc') else X[train_idx]
            X_validation = X.iloc[validation_idx] if hasattr(X, 'iloc') else X[validation_idx]
            train_weight = None if sample_weight is None else sample_weight[train_idx]
            for learner_index, (_, learner) in enumerate(self.estimators):
                fitted = self._fit_estimator(learner, X_train, y[train_idx], train_weight)
                base_oof_predictions[validation_idx, learner_index, :] = np.asarray(
                    fitted.predict(X_validation)
                ).reshape(len(validation_idx), n_targets)

        # (n, learners, targets) -> (n, learners * targets), one block per learner
        oof_features = base_oof_predictions.reshape(len(X), -1)
        self.oof_feature_predictions_ = oof_features
        self.y_was_1d_ = y_was_1d
        complete_rows = np.isfinite(oof_features).all(axis=1)
        if not complete_rows.any():
            raise ValueError('No complete out-of-fold rows were produced.')

        meta_weight = None if sample_weight is None else sample_weight[complete_rows]
        self.meta_learner_ = clone(self.meta_learner)
        self.meta_learner_.fit(oof_features[complete_rows], y[complete_rows],
                               **sample_weight_fit_params(self.meta_learner_, meta_weight))

        self.base_learners_ = [
            (name, self._fit_estimator(learner, X, y, sample_weight))
            for name, learner in self.estimators
        ]
        return self

    def predict(self, X):
        base_predictions = np.concatenate([
            np.asarray(learner.predict(X)).reshape(len(X), -1)
            for _, learner in self.base_learners_
        ], axis=1)
        predictions = np.asarray(self.meta_learner_.predict(base_predictions))
        return predictions.reshape(-1) if self.y_was_1d_ else predictions


def superlearner(base_learner, meta_learner, n_splits=N_SPLITS, gap=GAP):
    """Create a chronological superlearner for multi-horizon regression."""
    if isinstance(base_learner, dict):
        estimators = list(base_learner.items())
    elif isinstance(base_learner, (list, tuple)):
        estimators = [
            learner if isinstance(learner, tuple) and len(learner) == 2 else (f'base_{index}', learner)
            for index, learner in enumerate(base_learner)
        ]
    else:
        estimators = [('base_learner', base_learner)]
    if not estimators:
        raise ValueError('base_learner must contain at least one estimator.')
    return _ChronologicalSuperLearner(estimators=estimators, meta_learner=meta_learner,
                                      n_splits=n_splits, gap=gap)


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------
def _regime_metrics(actual, errors):
    """MSE/RMSE/MAE and value count per water level regime (by the actual value).

    Every (row, horizon) value is assigned to a regime by its actual water
    level, see water_level_regime_masks. Empty regimes get NaN metrics.
    """
    result = {}
    for regime, mask in water_level_regime_masks(actual).items():
        regime_errors = errors[mask]
        count = regime_errors.size
        regime_mse = np.mean(regime_errors ** 2) if count else np.nan
        result[f'n_{regime}'] = int(count)
        result[f'mse_{regime}'] = regime_mse
        result[f'rmse_{regime}'] = np.sqrt(regime_mse)
        result[f'mae_{regime}'] = np.mean(np.abs(regime_errors)) if count else np.nan
    return result


def compute_metrics(actual, predicted, model_name, weight_function=defined_extreme_weights):
    """Overall and per-horizon metrics. Used for every model and every stage.

    The overall metrics also contain n/mse/rmse/mae per water level regime
    (columns like 'rmse_very_high'); regimes follow extreme_bimodal_weights'
    default thresholds, see water_level_regime_masks.
    """
    actual = _as_2d(actual)
    predicted = _as_2d(predicted)
    if actual.shape != predicted.shape:
        raise ValueError(f'actual {actual.shape} and predicted {predicted.shape} differ in shape.')
    evaluated = np.isfinite(actual).all(axis=1) & np.isfinite(predicted).all(axis=1)
    actual, predicted = actual[evaluated], predicted[evaluated]
    errors = actual - predicted
    weights = _evaluation_weights(weight_function, actual)

    mse = mean_squared_error(actual.ravel(), predicted.ravel())
    mae = mean_absolute_error(actual.ravel(), predicted.ravel())
    if weights is not None:
        row_weights = np.broadcast_to(weights[:, None], actual.shape).ravel()
        weighted_mse = np.average(errors.ravel() ** 2, weights=row_weights)
        weighted_mae = np.average(np.abs(errors).ravel(), weights=row_weights)
        horizon_weighted_mse = np.average(errors ** 2, axis=0, weights=weights)
        horizon_weighted_mae = np.average(np.abs(errors), axis=0, weights=weights)
    else:
        weighted_mse = weighted_mae = np.nan
        horizon_weighted_mse = horizon_weighted_mae = np.full(actual.shape[1], np.nan)

    metrics = pd.DataFrame([{
        'model': model_name,
        'rows': len(actual),
        'mse': mse,
        'rmse': np.sqrt(mse),
        'mae': mae,
        'weighted_mse': weighted_mse,
        'weighted_rmse': np.sqrt(weighted_mse),
        'weighted_mae': weighted_mae,
        'weight_function': _function_name(weight_function),
        **_regime_metrics(actual, errors),
    }])
    horizon_mse = np.mean(errors ** 2, axis=0)
    horizon_metrics = pd.DataFrame({
        'model': model_name,
        'horizon': np.arange(1, actual.shape[1] + 1),
        'mse': horizon_mse,
        'rmse': np.sqrt(horizon_mse),
        'mae': np.mean(np.abs(errors), axis=0),
        'weighted_mse': horizon_weighted_mse,
        'weighted_rmse': np.sqrt(horizon_weighted_mse),
        'weighted_mae': horizon_weighted_mae,
    })
    # Add project reporting regimes without changing Laurens' original five regimes,
    # scoring, tuning or winner selection. Masks use the ACTUAL target level.
    for regime, mask in {
        'project_low_90_130': (actual >= 90) & (actual <= 130),
        'project_normal_130_200': (actual > 130) & (actual <= 200),
        'project_high_gt200': actual > 200,
    }.items():
        count = mask.sum(axis=0)
        ae = np.where(mask, np.abs(errors), 0).sum(axis=0)
        se = np.where(mask, errors ** 2, 0).sum(axis=0)
        h_mae = np.divide(ae, count, out=np.full(count.shape, np.nan), where=count > 0)
        h_rmse = np.sqrt(np.divide(se, count, out=np.full(count.shape, np.nan), where=count > 0))
        horizon_metrics[f'n_{regime}'] = count
        horizon_metrics[f'mae_{regime}'] = h_mae
        horizon_metrics[f'rmse_{regime}'] = h_rmse
        metrics[f'n_{regime}'] = int(count.sum())
        metrics[f'mae_{regime}'] = np.nanmean(h_mae) if count.sum() else np.nan
        metrics[f'rmse_{regime}'] = np.sqrt(se.sum() / count.sum()) if count.sum() else np.nan
    return metrics, horizon_metrics

# Necessary, because during random grid search, sklearn interprets higher values
# as better
def _neg_weighted_mse(y_true, y_pred, weight_function=None):
    y_true, y_pred = _as_2d(y_true), _as_2d(y_pred)
    row_mse = np.mean((y_true - y_pred) ** 2, axis=1)
    weights = _evaluation_weights(weight_function, y_true)
    return -float(np.average(row_mse, weights=weights))


def weighted_mse_scorer(weight_function=defined_extreme_weights):
    """sklearn scorer: negative weighted MSE (equals compute_metrics' weighted_mse)."""
    return make_scorer(_neg_weighted_mse, weight_function=weight_function)


# ---------------------------------------------------------------------------
# Cross-validation and tuning (training data only)
# ---------------------------------------------------------------------------
def evaluate_model(model, model_name, X, y, n_splits=N_SPLITS, gap=GAP,
                   weight_function=defined_extreme_weights, use_weights=False,
                   cross_fit=True, test_X=None, test_y=None, verbose=True):
    """Chronological cross-fitting (default) or a single fit/predict.

    weight_function maps target values y to one non-negative weight per row.
    It is always used for the weighted metrics; use_weights=True also uses it
    as sample weights during training. Returns (predictions, metrics,
    horizon_metrics); with cross_fit=True, predictions are out-of-fold and NaN
    for rows in the first training block.
    """
    if use_weights and weight_function is None:
        raise ValueError('use_weights=True requires a weight_function.')
    y = np.asarray(y, dtype=float)
    sample_weights = _evaluation_weights(weight_function, y) if use_weights else None

    if not cross_fit:
        fitted = clone(model)
        fitted.fit(X, y, **sample_weight_fit_params(fitted, sample_weights))
        if test_X is not None and test_y is None:
            raise ValueError('test_y is required when test_X is supplied.')
        evaluation_X, actual = (X, y) if test_X is None else (test_X, np.asarray(test_y, dtype=float))
        predictions = _as_2d(fitted.predict(evaluation_X))
        metrics, horizon_metrics = compute_metrics(actual, predictions, model_name, weight_function)
        return predictions, metrics, horizon_metrics

    predictions = np.full(y.shape, np.nan, dtype=float)
    for fold, (train_idx, validation_idx) in enumerate(make_cv(n_splits, gap).split(X), start=1):
        fold_model = clone(model)
        fold_weights = None if sample_weights is None else sample_weights[train_idx]
        fold_model.fit(X.iloc[train_idx], y[train_idx], **sample_weight_fit_params(fold_model, fold_weights))
        predictions[validation_idx] = _as_2d(fold_model.predict(X.iloc[validation_idx]))
        if verbose:
            print(f'{model_name}: completed fold {fold}/{n_splits}')

    evaluated = np.isfinite(predictions).all(axis=1)
    metrics, horizon_metrics = compute_metrics(y[evaluated], predictions[evaluated], model_name, weight_function)
    return predictions, metrics, horizon_metrics


def tune_hyperparameters(model, param_distributions, X, y, n_iter=50,
                         n_splits=N_SPLITS, gap=GAP,
                         weight_function=defined_extreme_weights, use_weights=False,
                         n_jobs=1, random_state=RANDOM_STATE, verbose=1,
                         return_cv_results=False):
    """Tune hyperparameters with randomized search and chronological cross-validation.

    The score is the weighted MSE (weight_function) averaged over the CV folds.
    Returns (best_model, best_params, best_score): best_model is an *unfitted*
    clone with the best parameters, best_score the mean CV weighted MSE.
    With return_cv_results=True, the full cv_results_ DataFrame is appended.
    """
    if use_weights and weight_function is None:
        raise ValueError('use_weights=True requires a weight_function.')
    y = np.asarray(y, dtype=float)
    search = RandomizedSearchCV(
        model,
        param_distributions,
        n_iter=n_iter,
        scoring=weighted_mse_scorer(weight_function),
        cv=make_cv(n_splits, gap),
        refit=False,
        n_jobs=n_jobs,
        random_state=random_state,
        verbose=verbose,
        error_score='raise',
    )
    sample_weights = _evaluation_weights(weight_function, y) if use_weights else None
    with warnings.catch_warnings():
        # The scorer derives its weights from y_true itself, so it needs no sample_weight.
        warnings.filterwarnings('ignore', message='.*does not support sample_weight.*')
        search.fit(X, y, **sample_weight_fit_params(model, sample_weights))

    best_params = search.best_params_
    best_model = clone(model).set_params(**best_params)
    best_score = -float(search.best_score_)
    if return_cv_results:
        cv_results = pd.DataFrame(search.cv_results_).sort_values('rank_test_score')
        cv_results['mean_weighted_mse'] = -cv_results['mean_test_score']
        return best_model, best_params, best_score, cv_results
    return best_model, best_params, best_score


def _safe_name(name):
    return re.sub(r'[^A-Za-z0-9_.-]+', '_', name).strip('_')


def _json_ready(value):
    if isinstance(value, dict):
        return {key: _json_ready(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_ready(item) for item in value]
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        return float(value)
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return repr(value)


def cv_experiment(experiment_name, candidates, splits, weight_function=defined_extreme_weights,
                  use_weights=False, n_splits=N_SPLITS, gap=GAP, default_n_iter=20,
                  out_dir=None, verbose=True):
    """Tune and cross-validate candidates on the training period only.

    candidates: {model_name: estimator} for untuned models, or
    {model_name: {'estimator': ..., 'param_distributions': {...}, 'n_iter': 20}}.
    Only splits.X_train / splits.y_train are used; calibration and test data
    are never touched here.

    Writes per experiment to out_dir:
      <experiment>_cv_metrics.csv, <experiment>_cv_horizon_metrics.csv,
      <experiment>__<model>_search.csv (tuned models),
      <experiment>__<model>.json (best params, config) and
      <experiment>__<model>.joblib (unfitted best estimator for final_evaluation).
    Returns (cv_metrics, cv_horizon_metrics, best_estimators).
    """
    out_dir = Path(out_dir or COMPARISON_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)
    X_train, y_train = splits.X_train, splits.y_train
    all_metrics, all_horizon_metrics, best_estimators = [], [], {}

    for model_name, candidate in candidates.items():
        if not isinstance(candidate, dict):
            candidate = {'estimator': candidate}
        estimator = candidate['estimator']
        param_distributions = candidate.get('param_distributions')
        file_stem = f'{_safe_name(experiment_name)}__{_safe_name(model_name)}'

        search_score = None
        if param_distributions:
            if verbose:
                print(f'--- Tuning {model_name} ---')
            best_model, best_params, search_score, cv_results = tune_hyperparameters(
                estimator, param_distributions, X_train, y_train,
                n_iter=candidate.get('n_iter', default_n_iter),
                n_splits=n_splits, gap=gap, weight_function=weight_function,
                use_weights=use_weights, n_jobs=candidate.get('n_jobs', 1),
                verbose=int(verbose), return_cv_results=True,
            )
            cv_results.to_csv(out_dir / f'{file_stem}_search.csv', index=False)
        else:
            best_model, best_params = clone(estimator), {}

        if verbose:
            print(f'--- Cross-validating {model_name} {best_params} ---')
        _, metrics, horizon_metrics = evaluate_model(
            best_model, model_name, X_train, y_train, n_splits=n_splits, gap=gap,
            weight_function=weight_function, use_weights=use_weights, verbose=verbose,
        )
        info = {
            'experiment': experiment_name,
            'split_id': splits.split_id,
            'use_weights': use_weights,
            'n_features': len(splits.feature_columns),
            'search_mean_fold_weighted_mse': search_score,
        }
        for frame in (metrics, horizon_metrics):
            for key, value in info.items():
                frame[key] = value

        spec = {
            'experiment': experiment_name,
            'model': model_name,
            'estimator': best_model,
            'best_params': best_params,
            'weight_function': weight_function,
            'use_weights': use_weights,
            'data_config': splits.data_config,
            'split_id': splits.split_id,
            'feature_columns': splits.feature_columns,
            'n_splits': n_splits,
            'gap': gap,
        }
        joblib.dump(spec, out_dir / f'{file_stem}.joblib')
        with open(out_dir / f'{file_stem}.json', 'w') as handle:
            json.dump(_json_ready({key: value for key, value in spec.items() if key != 'estimator'}
                                  | {'estimator': repr(best_model),
                                     'cv_weighted_mse': float(metrics['weighted_mse'].iloc[0])}),
                      handle, indent=2)

        all_metrics.append(metrics)
        all_horizon_metrics.append(horizon_metrics)
        best_estimators[model_name] = best_model

    cv_metrics = pd.concat(all_metrics, ignore_index=True)
    cv_horizon_metrics = pd.concat(all_horizon_metrics, ignore_index=True)
    # Merge with earlier runs of the same experiment: rows of re-run models are replaced.
    for frame, suffix in ((cv_metrics, 'cv_metrics'), (cv_horizon_metrics, 'cv_horizon_metrics')):
        path = out_dir / f'{_safe_name(experiment_name)}_{suffix}.csv'
        if path.is_file():
            previous = pd.read_csv(path)
            previous = previous[~previous['model'].isin(frame['model'].unique())]
            frame = pd.concat([previous, frame], ignore_index=True)
        frame.to_csv(path, index=False)
    if verbose:
        print(f'Saved CV results for {experiment_name!r} to {out_dir}')
    return cv_metrics, cv_horizon_metrics, best_estimators


def load_cv_comparison(out_dir=None, sort_by='weighted_mse'):
    """Leaderboard of all CV experiments (from every notebook) in out_dir."""
    out_dir = Path(out_dir or COMPARISON_DIR)
    metric_files = sorted(out_dir.glob('*_cv_metrics.csv'))
    if not metric_files:
        raise FileNotFoundError(f'No *_cv_metrics.csv files in {out_dir}.')
    leaderboard = pd.concat([pd.read_csv(path) for path in metric_files], ignore_index=True)
    horizon_metrics = pd.concat(
        [pd.read_csv(path) for path in sorted(out_dir.glob('*_cv_horizon_metrics.csv'))],
        ignore_index=True,
    )
    if leaderboard['split_id'].nunique() > 1:
        warnings.warn('The leaderboard mixes different data splits (split_id); '
                      'only compare rows with the same split_id.')
    leaderboard = leaderboard.sort_values(sort_by).reset_index(drop=True)
    return leaderboard, horizon_metrics


def load_candidate(experiment, model, out_dir=None):
    """Load the spec (unfitted best estimator + configs) saved by cv_experiment."""
    path = Path(out_dir or COMPARISON_DIR) / f'{_safe_name(experiment)}__{_safe_name(model)}.joblib'
    return joblib.load(path)


# ---------------------------------------------------------------------------
# Final evaluation: fit on train, calibrate on calibration, test once
# ---------------------------------------------------------------------------
def conformal_radii(actual, predicted, coverage=0.95):
    """Return horizon-specific split-conformal absolute-error radii.

    Returns (radii, empirical coverage of the radii on the same data).
    """
    actual = np.asarray(actual)
    predicted = np.asarray(predicted)
    if actual.shape != predicted.shape:
        raise ValueError('actual and predicted must have the same shape')
    if not 0 < coverage < 1:
        raise ValueError('coverage must be strictly between 0 and 1')
    actual, predicted = _as_2d(actual), _as_2d(predicted)

    radii = np.full(actual.shape[1], np.nan, dtype=float)
    coverage_by_horizon = np.full(actual.shape[1], np.nan, dtype=float)
    for horizon in range(actual.shape[1]):
        valid = np.isfinite(actual[:, horizon]) & np.isfinite(predicted[:, horizon])
        absolute_errors = np.abs(actual[valid, horizon] - predicted[valid, horizon])
        if absolute_errors.size == 0:
            continue
        rank = min(int(np.ceil((absolute_errors.size + 1) * coverage)), absolute_errors.size)
        radii[horizon] = np.sort(absolute_errors)[rank - 1]
        coverage_by_horizon[horizon] = np.mean(absolute_errors <= radii[horizon])
    return radii, coverage_by_horizon


def interval_coverage(actual, predicted, radii):
    """Per-horizon share of actual values inside predicted +- radii."""
    absolute_errors = np.abs(_as_2d(actual) - _as_2d(predicted))
    return np.mean(absolute_errors <= np.asarray(radii)[None, :], axis=0)


def final_evaluation(spec, splits, coverages=(0.80, 0.90, 0.95), out_dir=None,
                     name=None, save_model=True):
    """Fit the chosen model on train, calibrate intervals, evaluate once on test.

    spec: dict from load_candidate (or cv_experiment's saved spec). The model is
    fitted on the training period only, so calibration residuals come from
    unseen data. Persistence is evaluated on the same test rows as a baseline.
    """
    if spec.get('split_id') not in (None, splits.split_id):
        raise ValueError('splits differ from the splits used in cross-validation; '
                         'call load_splits(**spec["data_config"]).')
    if list(splits.feature_columns) != list(spec.get('feature_columns', splits.feature_columns)):
        raise ValueError('splits use different predictor columns than the CV experiment.')

    weight_function = spec['weight_function']
    name = name or f"{spec['experiment']}__{spec['model']}"
    out_dir = Path(out_dir or FINAL_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)

    model = clone(spec['estimator'])
    sample_weights = _evaluation_weights(weight_function, splits.y_train) if spec['use_weights'] else None
    model.fit(splits.X_train, splits.y_train, **sample_weight_fit_params(model, sample_weights))

    cal_predictions = _as_2d(model.predict(splits.X_cal))
    test_predictions = _as_2d(model.predict(splits.X_test))
    persistence_predictions = np.tile(splits.current_level_test.reshape(-1, 1), (1, FORECAST_HORIZONS))

    test_metrics, test_horizon_metrics = compute_metrics(
        splits.y_test, test_predictions, spec['model'], weight_function)
    persistence_metrics, persistence_horizon_metrics = compute_metrics(
        splits.y_test, persistence_predictions, 'Persistence (baseline)', weight_function)

    radii = {}
    for coverage in coverages:
        label = int(round(coverage * 100))
        radii[coverage], cal_coverage = conformal_radii(splits.y_cal, cal_predictions, coverage)
        test_coverage = interval_coverage(splits.y_test, test_predictions, radii[coverage])
        test_horizon_metrics[f'radius_{label}_cm'] = radii[coverage]
        test_horizon_metrics[f'interval_width_{label}_cm'] = 2 * radii[coverage]
        test_horizon_metrics[f'calibration_coverage_{label}'] = cal_coverage
        test_horizon_metrics[f'test_coverage_{label}'] = test_coverage
        test_metrics[f'test_coverage_{label}'] = float(np.mean(test_coverage))
        test_metrics[f'mean_interval_width_{label}_cm'] = float(np.mean(2 * radii[coverage]))

    metrics = pd.concat([test_metrics, persistence_metrics], ignore_index=True)
    horizon_metrics = pd.concat([test_horizon_metrics, persistence_horizon_metrics], ignore_index=True)
    metrics.to_csv(out_dir / f'{_safe_name(name)}_test_metrics.csv', index=False)
    horizon_metrics.to_csv(out_dir / f'{_safe_name(name)}_test_horizon_metrics.csv', index=False)
    radii_frame = pd.DataFrame({'horizon': np.arange(1, FORECAST_HORIZONS + 1),
                                **{f'radius_{int(round(c * 100))}_cm': r for c, r in radii.items()}})
    radii_frame.to_csv(out_dir / f'{_safe_name(name)}_conformal_radii.csv', index=False)
    if save_model:
        joblib.dump({'model': model, 'radii': radii, 'spec': {k: v for k, v in spec.items() if k != 'estimator'}},
                    out_dir / f'{_safe_name(name)}_final_model.joblib')
    print(f'Saved final evaluation for {name!r} to {out_dir}')

    return {
        'model': model,
        'radii': radii,
        'metrics': metrics,
        'horizon_metrics': horizon_metrics,
        'test_predictions': test_predictions,
        'calibration_predictions': cal_predictions,
    }


# ---------------------------------------------------------------------------
# Plots
# ---------------------------------------------------------------------------
def plot_horizon_metrics(horizon_metrics, output_path=None, weights=False, with_mse=False):
    """Plot RMSE/MAE (optionally MSE, optionally weighted) by horizon for each model."""
    metric_names = ['rmse', 'mse', 'mae'] if with_mse else ['rmse', 'mae']
    if weights:
        metric_names = [f'weighted_{metric}' for metric in metric_names]
    fig, axes = plt.subplots(1, len(metric_names), figsize=(6 * len(metric_names), 5), sharex=True)
    for ax, metric in zip(axes, metric_names):
        for model_name, model_data in horizon_metrics.groupby('model', sort=False):
            ax.plot(model_data['horizon'], model_data[metric], marker='o', markersize=2, label=model_name)
        ax.set_title(metric.replace('_', ' ').upper())
        ax.set_xlabel('Forecast horizon (hours)')
        ax.set_ylabel(metric.replace('_', ' ').upper())
        ax.grid(True, alpha=0.25)
    axes[0].legend(fontsize=8)
    fig.suptitle(f'Forecast error by horizon{" (weighted)" if weights else ""}', fontsize=14)
    fig.tight_layout()
    if output_path is not None:
        output_path = Path(output_path).expanduser().resolve()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(output_path, dpi=180, bbox_inches='tight')
        print(f'Saved horizon metrics plot to {output_path}')
    plt.show()
    return fig, output_path


def plot_actual_vs_predicted(actual, predictions, output_path=None):
    """Scatter actual versus predicted values for each model, coloured by horizon."""
    model_names = list(predictions)
    fig, axes = plt.subplots(1, len(model_names), figsize=(8 * len(model_names), 6), squeeze=False)
    all_values = np.concatenate([actual.ravel()] + [pred.ravel() for pred in predictions.values()])
    all_values = all_values[np.isfinite(all_values)]
    padding = 0.03 * (all_values.max() - all_values.min())
    plot_min, plot_max = all_values.min() - padding, all_values.max() + padding

    scatter = None
    for ax, model_name in zip(axes[0], model_names):
        actual_flat = actual.ravel()
        predicted_flat = predictions[model_name].ravel()
        horizon_flat = np.tile(np.arange(1, actual.shape[1] + 1), actual.shape[0])
        valid = np.isfinite(actual_flat) & np.isfinite(predicted_flat)
        scatter = ax.scatter(actual_flat[valid], predicted_flat[valid], c=horizon_flat[valid],
                             cmap='viridis', s=8, alpha=0.25, linewidths=0)
        ax.plot([plot_min, plot_max], [plot_min, plot_max], 'k--', linewidth=1.5)
        mse = mean_squared_error(actual_flat[valid], predicted_flat[valid])
        mae = mean_absolute_error(actual_flat[valid], predicted_flat[valid])
        ax.text(0.05, 0.95, f'RMSE: {np.sqrt(mse):.2f}\nMSE: {mse:.2f}\nMAE: {mae:.2f}\nn = {valid.sum():,}',
                transform=ax.transAxes, verticalalignment='top',
                bbox={'boxstyle': 'round', 'facecolor': 'white', 'edgecolor': 'gray', 'alpha': 0.85})
        ax.set(title=model_name, xlabel='Actual water level', ylabel='Predicted water level',
               xlim=(plot_min, plot_max), ylim=(plot_min, plot_max))
        ax.set_aspect('equal', adjustable='box')
        ax.grid(True, alpha=0.25)
    fig.colorbar(scatter, ax=axes[0], pad=0.02).set_label('Forecast horizon (hours)')
    fig.suptitle('Actual versus predicted water levels', fontsize=14)
    if output_path is not None:
        fig.savefig(output_path, dpi=180, bbox_inches='tight')
    plt.show()
    return fig


def plot_interval_coverage(horizon_metrics, model_name=None, output_path=None):
    """Plot calibration/test coverage and interval width by horizon (from final_evaluation)."""
    data = horizon_metrics
    if model_name is not None:
        data = data[data['model'] == model_name]
    data = data.dropna(axis=1, how='all')
    labels = sorted(int(column.split('_')[-1]) for column in data.columns if column.startswith('test_coverage_'))
    fig, axes = plt.subplots(1, 2, figsize=(14, 5), sharex=True)
    for label in labels:
        line, = axes[0].plot(data['horizon'], data[f'test_coverage_{label}'], label=f'{label}% test')
        axes[0].plot(data['horizon'], data[f'calibration_coverage_{label}'], linestyle=':',
                     color=line.get_color(), label=f'{label}% calibration')
        axes[0].axhline(label / 100, color=line.get_color(), linestyle='--', linewidth=0.8)
        axes[1].plot(data['horizon'], data[f'interval_width_{label}_cm'], label=f'{label}%')
    axes[0].set(title='Empirical coverage by horizon', ylabel='Coverage')
    axes[1].set(title='Interval width by horizon', ylabel='Width (cm)')
    for ax in axes:
        ax.set_xlabel('Forecast horizon (hours)')
        ax.grid(True, alpha=0.25)
        ax.legend(fontsize=8)
    fig.tight_layout()
    if output_path is not None:
        fig.savefig(output_path, dpi=180, bbox_inches='tight')
    plt.show()
    return fig


def plot_forecast_with_intervals(model, radii, X_row, y_row=None, current_level=None, title=None):
    """Plot one 72-hour forecast with conformal bands (radii: {coverage: array})."""
    if isinstance(X_row, pd.Series):
        X_row = X_row.to_frame().T
    point = _as_2d(model.predict(X_row))[0]
    horizons = np.arange(1, point.size + 1)
    fig, ax = plt.subplots(figsize=(12, 5))
    for coverage in sorted(radii, reverse=True):
        r = np.asarray(radii[coverage])
        ax.fill_between(horizons, np.maximum(point - r, 0.0), point + r, alpha=0.15,
                        color='tab:blue', label=f'{coverage:.0%} conformal interval')
    ax.plot(horizons, point, color='tab:blue', linewidth=2, label='Prediction')
    if y_row is not None:
        ax.plot(horizons, np.asarray(y_row).reshape(-1), color='black', linewidth=1.5, label='Observed')
    if current_level is not None:
        ax.axhline(current_level, color='gray', linestyle='--', linewidth=1, label='Persistence')
    ax.set(title=title or '72-hour forecast with conformal intervals',
           xlabel='Forecast horizon (hours)', ylabel='Water level (cm)', xlim=(1, point.size))
    ax.grid(True, alpha=0.25)
    ax.legend(fontsize=8)
    fig.tight_layout()
    plt.show()
    return fig
