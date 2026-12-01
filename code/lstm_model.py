"""sklearn-compatible LSTM for 72-hour water-level forecasting.

``LSTMRegressor`` can be used with forecast_eval.evaluate_model,
forecast_eval.tune_hyperparameters / cv_experiment and final_evaluation, so it
goes through exactly the same folds, weights and metrics as the sklearn models.
"""
from __future__ import annotations

import copy
import re

import joblib
import numpy as np
import pandas as pd
import torch
from sklearn.base import BaseEstimator, RegressorMixin
from sklearn.impute import SimpleImputer
from sklearn.preprocessing import StandardScaler
from sklearn.utils.validation import check_is_fitted
from torch import nn
from torch.utils.data import DataLoader, TensorDataset

from forecast_eval import RANDOM_STATE, defined_extreme_weights

LAG_PATTERN = re.compile(r'^(?P<base>.+)_lag_(?P<lag>\d+)h$')


class _LSTMNetwork(nn.Module):
    def __init__(self, input_size, hidden_size, num_layers, dropout, output_size):
        super().__init__()
        self.lstm = nn.LSTM(input_size, hidden_size, num_layers=num_layers, batch_first=True,
                            dropout=dropout if num_layers > 1 else 0.0)
        self.dropout = nn.Dropout(dropout)
        self.output = nn.Linear(hidden_size, output_size)

    def forward(self, inputs):
        sequence_output, _ = self.lstm(inputs)
        return self.output(self.dropout(sequence_output[:, -1, :]))


def build_sequence_layout(columns):
    """Map flat feature columns to (time step, feature) positions of an LSTM input.

    ``<base>_lag_<h>h`` columns form a sequence ordered from oldest (largest lag)
    to newest. A column named exactly ``<base>`` (the current value) is lag 0
    of that sequence. All other columns (e.g. rolling features) are static and
    repeated at every time step.
    """
    columns = list(columns)
    lagged = {}
    for column in columns:
        match = LAG_PATTERN.match(column)
        if match:
            lagged.setdefault(match['base'], set()).add(int(match['lag']))
    for column in columns:
        if column in lagged:
            lagged[column].add(0)

    bases = [base for base in dict.fromkeys(LAG_PATTERN.match(c)['base'] for c in columns if LAG_PATTERN.match(c))]
    static = [c for c in columns if not LAG_PATTERN.match(c) and c not in lagged]
    if lagged:
        max_lag = max(max(lags) for lags in lagged.values())
        min_lag = min(min(lags) for lags in lagged.values())
    else:
        max_lag = min_lag = 0
    n_steps = max_lag - min_lag + 1

    positions = []  # (column index, time step or None for static, feature index)
    for index, column in enumerate(columns):
        match = LAG_PATTERN.match(column)
        if match:
            positions.append((index, max_lag - int(match['lag']), bases.index(match['base'])))
        elif column in lagged:
            positions.append((index, max_lag, bases.index(column)))
        else:
            positions.append((index, None, len(bases) + static.index(column)))
    return {'n_steps': n_steps, 'n_features': len(bases) + len(static), 'positions': positions,
            'sequence_features': bases, 'static_features': static}


def _to_sequences(X_2d, layout):
    sequences = np.zeros((len(X_2d), layout['n_steps'], layout['n_features']), dtype=np.float32)
    for column_index, step, feature in layout['positions']:
        if step is None:
            sequences[:, :, feature] = X_2d[:, column_index, None]
        else:
            sequences[:, step, feature] = X_2d[:, column_index]
    return sequences


class LSTMRegressor(BaseEstimator, RegressorMixin):
    """LSTM with internal imputation, scaling and chronological early stopping.

    fit() keeps the last ``val_fraction`` of its own training rows (after a
    ``gap``) as the early-stopping set, so early stopping never sees CV
    validation folds, calibration or test data. ``sample_weight`` turns on a
    weighted loss; early stopping uses the weighted MSE from
    ``weight_function`` (plain MSE if None).
    """

    def __init__(self, hidden_size=32, num_layers=1, dropout=0.0, learning_rate=1e-3,
                 batch_size=2048, epochs=100, patience=10, tolerance=1e-4,
                 scheduler='reduce_lr_on_plateau', scheduler_factor=0.5, scheduler_patience=5,
                 val_fraction=0.2, gap=72, weight_function=defined_extreme_weights,
                 device=None, random_state=RANDOM_STATE, verbose=0):
        self.hidden_size = hidden_size
        self.num_layers = num_layers
        self.dropout = dropout
        self.learning_rate = learning_rate
        self.batch_size = batch_size
        self.epochs = epochs
        self.patience = patience
        self.tolerance = tolerance
        self.scheduler = scheduler
        self.scheduler_factor = scheduler_factor
        self.scheduler_patience = scheduler_patience
        self.val_fraction = val_fraction
        self.gap = gap
        self.weight_function = weight_function
        self.device = device
        self.random_state = random_state
        self.verbose = verbose

    # -- helpers ---------------------------------------------------------
    def _device(self):
        if self.device is not None:
            return torch.device(self.device)
        if torch.cuda.is_available():
            return torch.device('cuda')
        if torch.backends.mps.is_available():
            return torch.device('mps')
        return torch.device('cpu')

    def _set_seed(self):
        np.random.seed(self.random_state)
        torch.manual_seed(self.random_state)
        if torch.cuda.is_available():
            torch.cuda.manual_seed_all(self.random_state)

    def _prepare_X(self, X):
        if isinstance(X, pd.DataFrame):
            columns = list(X.columns)
            values = X.apply(pd.to_numeric, errors='coerce').to_numpy(dtype=np.float64)
        else:
            values = np.asarray(X, dtype=np.float64)
            columns = [f'x{index}' for index in range(values.shape[1])]
        return columns, values

    def _scaled_sequences(self, values):
        scaled = self.x_scaler_.transform(self.imputer_.transform(values))
        return _to_sequences(scaled.astype(np.float32), self.layout_)

    def _predict_scaled(self, sequences, device):
        self.model_.to(device).eval()
        outputs = []
        with torch.no_grad():
            for start in range(0, len(sequences), 16384):
                batch = torch.from_numpy(sequences[start:start + 16384]).to(device)
                outputs.append(self.model_(batch).cpu().numpy())
        return np.concatenate(outputs, axis=0)

    @staticmethod
    def _weighted_mse(prediction, target, weights):
        row_mse = np.mean((prediction - target) ** 2, axis=1)
        return float(np.average(row_mse, weights=weights))

    # -- sklearn API -----------------------------------------------------
    def fit(self, X, y, sample_weight=None):
        self._set_seed()
        device = self._device()
        columns, values = self._prepare_X(X)
        y = np.asarray(y, dtype=np.float64)
        if y.ndim == 1:
            y = y.reshape(-1, 1)

        n_rows = len(values)
        n_val = max(1, int(np.floor(n_rows * self.val_fraction)))
        n_fit = n_rows - n_val - self.gap
        if n_fit <= 1:
            raise ValueError('Not enough rows for the internal early-stopping split.')
        fit_rows, val_rows = slice(0, n_fit), slice(n_fit + self.gap, n_rows)

        self.feature_names_in_ = np.asarray(columns, dtype=object)
        self.n_features_in_ = len(columns)
        self.layout_ = build_sequence_layout(columns)
        self.imputer_ = SimpleImputer(strategy='median', keep_empty_features=True).fit(values[fit_rows])
        self.x_scaler_ = StandardScaler().fit(self.imputer_.transform(values[fit_rows]))
        self.y_scaler_ = StandardScaler().fit(y[fit_rows])

        X_fit = self._scaled_sequences(values[fit_rows])
        X_val = self._scaled_sequences(values[val_rows])
        y_fit = self.y_scaler_.transform(y[fit_rows]).astype(np.float32)
        y_val = self.y_scaler_.transform(y[val_rows]).astype(np.float32)

        if sample_weight is not None:
            train_weights = np.asarray(sample_weight, dtype=np.float32).reshape(-1)[fit_rows]
        else:
            train_weights = np.ones(len(y_fit), dtype=np.float32)
        val_weights = (np.asarray(self.weight_function(y[val_rows]), dtype=float)
                       if self.weight_function is not None else np.ones(len(y_val)))

        self.model_ = _LSTMNetwork(self.layout_['n_features'], self.hidden_size, self.num_layers,
                                   self.dropout, y.shape[1]).to(device)
        optimizer = torch.optim.Adam(self.model_.parameters(), lr=self.learning_rate)
        if self.scheduler in (None, False):
            lr_scheduler = None
        elif str(self.scheduler).lower() in ('plateau', 'reduce_lr_on_plateau'):
            lr_scheduler = torch.optim.lr_scheduler.ReduceLROnPlateau(
                optimizer, mode='min', factor=self.scheduler_factor, patience=self.scheduler_patience)
        elif str(self.scheduler).lower() in ('step', 'step_lr'):
            lr_scheduler = torch.optim.lr_scheduler.StepLR(
                optimizer, step_size=max(1, self.scheduler_patience), gamma=self.scheduler_factor)
        else:
            raise ValueError("scheduler must be None, 'reduce_lr_on_plateau' or 'step_lr'.")

        generator = torch.Generator().manual_seed(self.random_state)
        loader = DataLoader(
            TensorDataset(torch.from_numpy(X_fit), torch.from_numpy(y_fit), torch.from_numpy(train_weights)),
            batch_size=min(self.batch_size, len(X_fit)), shuffle=True, generator=generator,
        )

        history = {'epoch': [], 'train_weighted_mse': [], 'validation_weighted_mse': []}
        best_score, best_state, best_epoch, stale_epochs = np.inf, None, 0, 0
        for epoch in range(1, self.epochs + 1):
            self.model_.train()
            loss_sum, weight_sum = 0.0, 0.0
            for X_batch, y_batch, w_batch in loader:
                X_batch, y_batch, w_batch = X_batch.to(device), y_batch.to(device), w_batch.to(device)
                optimizer.zero_grad()
                row_mse = ((self.model_(X_batch) - y_batch) ** 2).mean(dim=1)
                loss = (row_mse * w_batch).sum() / w_batch.sum()
                loss.backward()
                optimizer.step()
                loss_sum += float((row_mse * w_batch).sum().item())
                weight_sum += float(w_batch.sum().item())

            val_score = self._weighted_mse(self._predict_scaled(X_val, device), y_val, val_weights)
            if lr_scheduler is not None:
                if isinstance(lr_scheduler, torch.optim.lr_scheduler.ReduceLROnPlateau):
                    lr_scheduler.step(val_score)
                else:
                    lr_scheduler.step()
            history['epoch'].append(epoch)
            history['train_weighted_mse'].append(loss_sum / weight_sum)
            history['validation_weighted_mse'].append(val_score)
            if self.verbose:
                print(f'Epoch {epoch:3d}: train={loss_sum / weight_sum:.5f}, validation={val_score:.5f}')

            if val_score < best_score - self.tolerance:
                best_score, best_epoch, stale_epochs = val_score, epoch, 0
                best_state = copy.deepcopy(self.model_.state_dict())
            else:
                stale_epochs += 1
                if stale_epochs >= self.patience:
                    break

        if best_state is not None:
            self.model_.load_state_dict(best_state)
        self.model_.cpu()
        self.history_ = pd.DataFrame(history)
        self.best_epoch_ = best_epoch
        self.best_validation_score_ = best_score
        if self.verbose:
            print(f'Best epoch {best_epoch} (scaled weighted validation MSE {best_score:.5f})')
        return self

    def predict(self, X):
        check_is_fitted(self, 'model_')
        columns, values = self._prepare_X(X)
        if list(columns) != list(self.feature_names_in_) and isinstance(X, pd.DataFrame):
            raise ValueError('X has different columns than during fit.')
        scaled_prediction = self._predict_scaled(self._scaled_sequences(values), self._device())
        self.model_.cpu()
        return self.y_scaler_.inverse_transform(scaled_prediction)


def save_lstm(model, path):
    """Save a fitted LSTMRegressor (weights on CPU) with joblib."""
    model.model_.cpu()
    joblib.dump(model, path)


def load_lstm(path):
    return joblib.load(path)
