import numpy as np
import torch
import torch.nn as nn
import torch.optim as optim
from sklearn.preprocessing import MinMaxScaler
from datetime import datetime
import random

# Set random seeds for reproducibility
RANDOM_SEED = 42

def set_seed(seed=RANDOM_SEED):
    """Set random seeds for reproducibility"""
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    torch.cuda.manual_seed_all(seed)
    torch.backends.cudnn.deterministic = True
    torch.backends.cudnn.benchmark = False


FF_TRAINING_THRESHOLD_SIGMA = 8.0
# mean + 8σ with 99.995th percentile floor.
FF_TRAINING_THRESHOLD_PERCENTILE = 99.995
# Same hold-out fraction as LSTM (last ~18% of train for threshold, not backprop).
# Last ~18% of each train series for threshold only (not backprop).
FF_VAL_FRACTION = 0.18
# Default window: 6 timesteps × (strain, temp) → 12-d vector.
FF_DEFAULT_SEQUENCE_LENGTH = 12
FF_STRIDE = 2
FF_LEARNING_RATE = 0.003
FF_BATCH_SIZE = 128


def ff_feature_dim(sequence_length: int) -> int:
    """Flattened [strain×N | temp×N] input size."""
    return 2 * int(sequence_length)


def compute_feedforward_training_threshold(mse: np.ndarray) -> float:
    """
    Baseline threshold from feedforward training reconstruction MSE.

    max(99.995th percentile, mean + 8*std)
    """
    if len(mse) == 0:
        return 0.0001
    mean_mse = float(np.mean(mse))
    std_mse = float(np.std(mse))
    threshold = max(
        float(np.percentile(mse, FF_TRAINING_THRESHOLD_PERCENTILE)),
        mean_mse + FF_TRAINING_THRESHOLD_SIGMA * std_mse,
    )
    if threshold <= 0:
        threshold = max(mean_mse, 0.0001)
    return float(threshold)


def ff_window_starts(n_points: int, sequence_length: int, stride: int = FF_STRIDE):
    """Start indices for complete windows with the given stride."""
    seq = int(sequence_length)
    step = max(1, int(stride))
    n = int(n_points)
    if n < seq:
        return []
    return list(range(0, n - seq + 1, step))


def ff_align_to_block_ends(series, sequence_length: int, num_blocks: int, stride: int = FF_STRIDE):
    """Pick series values at the end of each strided window."""
    seq = int(sequence_length)
    starts = ff_window_starts(len(series), seq, stride)
    n = min(int(num_blocks), len(starts))
    return [series[starts[i] + seq - 1] for i in range(n)]

def _tapered_layer_widths(input_dim, bottleneck_dim, num_layers, hidden_dim=None):
    """Build monotonic widths for num_layers linear maps (input -> bottleneck)."""
    num_layers = int(num_layers)
    if num_layers < 2:
        raise ValueError('num_layers must be >= 2')
    if hidden_dim is not None and num_layers == 2:
        return [int(input_dim), int(hidden_dim), int(bottleneck_dim)]

    widths = []
    for step in range(num_layers + 1):
        t = step / num_layers
        width = int(round(input_dim + (bottleneck_dim - input_dim) * t))
        widths.append(width)
    widths[0] = int(input_dim)
    widths[-1] = int(bottleneck_dim)
    for idx in range(1, len(widths)):
        if widths[idx] > widths[idx - 1]:
            widths[idx] = widths[idx - 1]
        widths[idx] = max(widths[idx], int(bottleneck_dim))
    return widths


def _build_mlp(widths, final_activation=None):
    layers = []
    for idx in range(len(widths) - 1):
        layers.append(nn.Linear(widths[idx], widths[idx + 1]))
        if idx < len(widths) - 2:
            layers.append(nn.ReLU())
    if final_activation is not None:
        layers.append(final_activation)
    return nn.Sequential(*layers)


class Autoencoder(nn.Module):
    def __init__(self, input_dim, bottleneck_dim=11, hidden_dim=158, num_layers=2):
        super(Autoencoder, self).__init__()
        self.input_dim = input_dim
        self.bottleneck_dim = int(bottleneck_dim)
        self.num_layers = int(num_layers)
        if self.num_layers < 2:
            raise ValueError('num_layers must be >= 2')
        if self.bottleneck_dim >= input_dim:
            raise ValueError(
                f'bottleneck_dim ({self.bottleneck_dim}) must be smaller than input_dim ({input_dim})'
            )
        if hidden_dim is None:
            hidden_dim = max(4, self.bottleneck_dim * 2, (input_dim + 1) // 2)
        self.hidden_dim = int(hidden_dim)
        if self.hidden_dim < self.bottleneck_dim:
            self.hidden_dim = self.bottleneck_dim * 2

        enc_widths = _tapered_layer_widths(
            input_dim, self.bottleneck_dim, self.num_layers, hidden_dim=self.hidden_dim
        )
        dec_widths = list(reversed(enc_widths))
        self.encoder = _build_mlp(enc_widths)
        self.decoder = _build_mlp(dec_widths, final_activation=None)

    def forward(self, x):
        x = self.encoder(x)
        x = self.decoder(x)
        return x


class _PerChannelWindowScaler:
    """sklearn-like adapter so existing .scaler.transform(window matrix) calls stay valid."""

    def __init__(self, parent: 'StrainAutoencoder'):
        self.parent = parent

    def transform(self, X):
        return self.parent.scale_windows(X)

    def inverse_transform(self, X):
        return self.parent.unscale_windows(X)

    def fit_transform(self, X):
        return self.transform(X)


class StrainAutoencoder:
    def __init__(
        self,
        input_dim=None,
        seed=RANDOM_SEED,
        bottleneck_dim= 4,
        hidden_dim= 2,
        num_layers=2,
    ):
        if input_dim is None:
            input_dim = ff_feature_dim(FF_DEFAULT_SEQUENCE_LENGTH)
        # Set random seed for reproducibility
        set_seed(seed)
        self.input_dim = input_dim
        self.bottleneck_dim = int(bottleneck_dim)
        self.hidden_dim = hidden_dim
        self.num_layers = int(num_layers)
        self.strain_scaler = MinMaxScaler()
        self.temp_scaler = MinMaxScaler()
        self.scaler = _PerChannelWindowScaler(self)
        self.threshold = None
        self.sequence_length = FF_DEFAULT_SEQUENCE_LENGTH
        self.stride = FF_STRIDE
        self.model = Autoencoder(
            input_dim,
            bottleneck_dim=self.bottleneck_dim,
            hidden_dim=self.hidden_dim,
            num_layers=self.num_layers,
        )
        self.device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
        self.model.to(self.device)

    def _seq_len_from_windows(self, sequences) -> int:
        arr = np.asarray(sequences)
        if arr.ndim != 2 or arr.shape[1] % 2 != 0:
            return int(self.sequence_length)
        return int(arr.shape[1] // 2)

    def fit_channel_scalers(self, strain_data, temperature_data):
        strain = np.asarray(strain_data, dtype=float).reshape(-1, 1)
        temp = np.asarray(temperature_data, dtype=float).reshape(-1, 1)
        self.strain_scaler.fit(strain)
        self.temp_scaler.fit(temp)

    def scale_windows(self, sequences) -> np.ndarray:
        """MinMax strain and temperature separately, then flatten each window."""
        arr = np.asarray(sequences, dtype=float)
        if arr.size == 0:
            return arr
        seq_len = self._seq_len_from_windows(arr)
        s = self.strain_scaler.transform(arr[:, :seq_len].reshape(-1, 1)).reshape(arr.shape[0], seq_len)
        t = self.temp_scaler.transform(arr[:, seq_len:].reshape(-1, 1)).reshape(arr.shape[0], seq_len)
        return np.concatenate([s, t], axis=1)

    def unscale_windows(self, sequences) -> np.ndarray:
        arr = np.asarray(sequences, dtype=float)
        if arr.size == 0:
            return arr
        seq_len = self._seq_len_from_windows(arr)
        s = self.strain_scaler.inverse_transform(arr[:, :seq_len].reshape(-1, 1)).reshape(arr.shape[0], seq_len)
        t = self.temp_scaler.inverse_transform(arr[:, seq_len:].reshape(-1, 1)).reshape(arr.shape[0], seq_len)
        return np.concatenate([s, t], axis=1)

    def prepare_sequences(self, strain_data, temperature_data=None, sequence_length=6, stride=None):
        """
        Strided windows of N timesteps, each flattened as
        [strain_1..strain_N, temp_1..temp_N] (default N=6 → 12-d, stride=2).
        """
        seq_len = int(sequence_length)
        step = int(self.stride if stride is None else stride)
        strain = list(strain_data)
        if temperature_data is None:
            temp = [0.0] * len(strain)
        else:
            temp = list(temperature_data)
        n = min(len(strain), len(temp))
        sequences = []
        for start in ff_window_starts(n, seq_len, step):
            end = start + seq_len
            sequences.append(strain[start:end] + temp[start:end])
        if not sequences:
            return np.zeros((0, seq_len * 2), dtype=float)
        return np.array(sequences, dtype=float)

    def _train_minibatches(self, sequences_tensor, epochs, batch_size, lr=FF_LEARNING_RATE):
        optimizer = optim.Adam(self.model.parameters(), lr=float(lr))
        criterion = nn.MSELoss()
        n = int(sequences_tensor.size(0))
        bs = max(1, int(batch_size))
        last_loss = 0.0
        self.model.train()
        for epoch in range(int(epochs)):
            epoch_loss = 0.0
            batches = 0
            for i in range(0, n, bs):
                batch = sequences_tensor[i:i + bs]
                optimizer.zero_grad()
                outputs = self.model(batch)
                loss = criterion(outputs, batch)
                loss.backward()
                optimizer.step()
                epoch_loss += float(loss.item())
                batches += 1
            last_loss = epoch_loss / max(batches, 1)
            if (epoch + 1) % 10 == 0:
                print(f'Epoch [{epoch+1}/{epochs}], Loss: {last_loss:.4f}')
        return last_loss

    def _window_mse(self, sequences_tensor):
        self.model.eval()
        with torch.no_grad():
            reconstructed = self.model(sequences_tensor)
            mse = torch.mean(torch.pow(sequences_tensor - reconstructed, 2), dim=1)
            return mse.cpu().numpy()

    def _calibrate_threshold_from_validation(
        self,
        val_strain,
        val_temp,
        sequence_length,
        train_mse_fallback=None,
    ):
        """Held-out calibration (same rule as LSTM: max(percentile, mean+8σ))."""
        min_points = max(int(sequence_length) + 1, 10)
        source = 'validation'
        if val_strain is None or val_temp is None or len(val_strain) < min_points:
            if train_mse_fallback is None or len(train_mse_fallback) == 0:
                raise ValueError('No validation or train MSE available for FF threshold')
            mse = train_mse_fallback
            source = 'train_fallback'
        else:
            val_sequences = self.prepare_sequences(val_strain, val_temp, sequence_length)
            if len(val_sequences) == 0:
                if train_mse_fallback is None or len(train_mse_fallback) == 0:
                    raise ValueError('No validation sequences for FF threshold')
                mse = train_mse_fallback
                source = 'train_fallback'
            else:
                reshaped = val_sequences.reshape(-1, self.input_dim)
                scaled = self.scaler.transform(reshaped).reshape(val_sequences.shape)
                tensor = torch.FloatTensor(scaled).to(self.device)
                mse = self._window_mse(tensor)

        mean_mse = float(np.mean(mse))
        std_mse = float(np.std(mse))
        max_mse = float(np.max(mse))
        self.threshold = compute_feedforward_training_threshold(mse)
        anomalies = int(np.sum(mse > self.threshold))
        rate = anomalies / len(mse) if len(mse) > 0 else 0.0
        print(
            f'FF threshold ({source}): mean={mean_mse:.6f}, std={std_mse:.6f}, '
            f'max={max_mse:.6f}, threshold={self.threshold:.6f} '
            f'(max(p{FF_TRAINING_THRESHOLD_PERCENTILE}, mean+{FF_TRAINING_THRESHOLD_SIGMA:.0f}*std)), '
            f'val_anomaly_rate={rate:.4f} ({anomalies}/{len(mse)} points)'
        )
        return {
            'threshold': float(self.threshold),
            'threshold_source': source,
            'mean_mse': mean_mse,
            'std_mse': std_mse,
            'val_points': int(len(mse)),
        }

    def fit(
        self,
        strain_data,
        temperature_data,
        epochs=80,
        batch_size=128,
        validation_split=0.1,
        sequence_length=6,
        val_strain=None,
        val_temp=None,
        val_fraction=FF_VAL_FRACTION,
    ):
        """
        Fit on flattened [strain×N | temp×N] windows (default N=6 → 12-d).

        Backprop uses the train slice only. Threshold is calibrated on held-out
        validation MSE (explicit val_* or last val_fraction), matching LSTM.
        """
        del validation_split
        from model.lstm_autoencoder import _chronological_train_val_split

        train_s, train_t, val_s, val_t, split_mode = _chronological_train_val_split(
            strain_data,
            temperature_data,
            sequence_length,
            val_strain=val_strain,
            val_temp=val_temp,
            val_fraction=val_fraction,
        )
        if (
            split_mode == 'explicit'
            and val_s is not None
            and len(train_s) > len(val_s)
            and list(train_s[-len(val_s):]) == list(val_s)
        ):
            train_s = train_s[:-len(val_s)]
            train_t = train_t[:-len(val_t)]

        self.sequence_length = int(sequence_length)
        sequences = self.prepare_sequences(train_s, train_t, sequence_length=sequence_length)
        if len(sequences) == 0:
            raise ValueError('No feedforward sequences generated from training data')
        if sequences.shape[1] != self.input_dim:
            raise ValueError(
                f'FF input_dim={self.input_dim} but windows have {sequences.shape[1]} features '
                f'(expected 2*sequence_length={2 * int(sequence_length)})'
            )

        self.fit_channel_scalers(train_s, train_t)
        sequences_scaled = self.scale_windows(sequences)
        sequences_tensor = torch.FloatTensor(sequences_scaled).to(self.device)
        last_loss = self._train_minibatches(
            sequences_tensor, epochs, batch_size or FF_BATCH_SIZE, lr=FF_LEARNING_RATE,
        )
        train_mse = self._window_mse(sequences_tensor)
        calib = self._calibrate_threshold_from_validation(
            val_s, val_t, sequence_length, train_mse_fallback=train_mse,
        )
        return {
            'loss': float(last_loss),
            'threshold': float(self.threshold),
            'split_mode': split_mode,
            **calib,
        }

    def continue_fit(
        self,
        strain_data,
        temperature_data,
        epochs=10,
        batch_size=128,
        sequence_length=6,
        refit_scaler=False,
        val_strain=None,
        val_temp=None,
        val_fraction=FF_VAL_FRACTION,
    ):
        """Fine-tune existing weights; recalibrate threshold on held-out validation MSE."""
        from model.lstm_autoencoder import _chronological_train_val_split

        train_s, train_t, val_s, val_t, split_mode = _chronological_train_val_split(
            strain_data,
            temperature_data,
            sequence_length,
            val_strain=val_strain,
            val_temp=val_temp,
            val_fraction=val_fraction,
        )
        if (
            split_mode == 'explicit'
            and val_s is not None
            and len(train_s) > len(val_s)
            and list(train_s[-len(val_s):]) == list(val_s)
        ):
            train_s = train_s[:-len(val_s)]
            train_t = train_t[:-len(val_t)]

        self.sequence_length = int(sequence_length)
        sequences = self.prepare_sequences(
            train_s, train_t, sequence_length=sequence_length,
        )
        if len(sequences) == 0:
            raise ValueError('No sequences for continue_fit')

        if refit_scaler:
            self.fit_channel_scalers(train_s, train_t)
        sequences_scaled = self.scale_windows(sequences)
        sequences_tensor = torch.FloatTensor(sequences_scaled).to(self.device)
        last_loss = self._train_minibatches(
            sequences_tensor, epochs, batch_size or FF_BATCH_SIZE, lr=FF_LEARNING_RATE,
        )
        train_mse = self._window_mse(sequences_tensor)
        calib = self._calibrate_threshold_from_validation(
            val_s, val_t, sequence_length, train_mse_fallback=train_mse,
        )
        return {
            'loss': float(last_loss),
            'threshold': float(self.threshold),
            'split_mode': split_mode,
            **calib,
        }

    def detect_anomalies(self, strain_data, temperature_data, timestamps=None, sequence_length=6):
        """
        Detect anomalies on flattened strain+temp windows.

        sequence_length is timesteps per window (default 6); input_dim must be 2*N.
        """
        # Prepare sequences with strain and temperature
        sequences = self.prepare_sequences(strain_data, temperature_data, sequence_length=sequence_length)
        
        # Scale the data
        sequences_reshaped = sequences.reshape(-1, self.input_dim)
        sequences_scaled = self.scaler.transform(sequences_reshaped)
        sequences_scaled = sequences_scaled.reshape(sequences.shape)
        
        # Convert to PyTorch tensor
        sequences_tensor = torch.FloatTensor(sequences_scaled).to(self.device)
        
        # Get reconstructions
        self.model.eval()
        with torch.no_grad():
            reconstructed = self.model(sequences_tensor)
            mse = torch.mean(torch.pow(sequences_tensor - reconstructed, 2), dim=1)
            mse = mse.cpu().numpy()
        
        # Detect anomalies
        anomalies = mse > self.threshold
        
        # Only return days with unusual patterns
        anomaly_dates = []
        if timestamps is not None:
            block_timestamps = ff_align_to_block_ends(
                timestamps, sequence_length, len(anomalies),
            )
            for i, is_anomaly in enumerate(anomalies):
                if is_anomaly and i < len(block_timestamps):
                    ts = block_timestamps[i]
                    if isinstance(ts, (int, float)):
                        ts = datetime.fromtimestamp(ts)
                    anomaly_dates.append(ts.strftime('%Y-%m-%d'))
        
        # Return only the days with unusual patterns
        return {
            'anomaly_dates': sorted(list(set(anomaly_dates))),
            'total_anomaly_days': len(set(anomaly_dates))
        } 