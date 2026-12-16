import numpy as np
import torch
import torch.nn as nn
import torch.optim as optim
from sklearn.preprocessing import MinMaxScaler
from model.autoencoder import set_seed, RANDOM_SEED

LSTM_TRAINING_THRESHOLD_SIGMA = 8.0
# mean + 8σ with 99.99th percentile floor.
LSTM_TRAINING_THRESHOLD_PERCENTILE = 99.99
# Shared timesteps between consecutive LSTM windows (stride = sequence_length - overlap).
LSTM_SEQUENCE_OVERLAP = 2


def pearson_r_strain_windows(true_seq: np.ndarray, recon_seq: np.ndarray) -> np.ndarray:
    """Pearson r between true and reconstructed strain for each sliding window.

    Accepts ``(N, seq_len, 2)`` tensors (strain = channel 0) or ``(N, seq_len)``.
    Min-max scaling of a single channel is affine, so scaled and raw strain give
    the same r. Constant windows yield NaN.
    """
    true_seq = np.asarray(true_seq, dtype=float)
    recon_seq = np.asarray(recon_seq, dtype=float)
    if true_seq.ndim == 3:
        true_seq = true_seq[:, :, 0]
        recon_seq = recon_seq[:, :, 0]
    true_c = true_seq - true_seq.mean(axis=1, keepdims=True)
    recon_c = recon_seq - recon_seq.mean(axis=1, keepdims=True)
    num = (true_c * recon_c).sum(axis=1)
    den = np.sqrt((true_c * true_c).sum(axis=1) * (recon_c * recon_c).sum(axis=1))
    with np.errstate(invalid='ignore', divide='ignore'):
        r = num / den
    r[~np.isfinite(r)] = np.nan
    return r
# Last ~18% of each train series for threshold only (not backprop).
LSTM_VAL_FRACTION = 0.18


def _chronological_train_val_split(
    strain_data,
    temperature_data,
    sequence_length: int,
    val_strain=None,
    val_temp=None,
    val_fraction: float = LSTM_VAL_FRACTION,
):
    """
    Resolve train (backprop) vs validation (threshold) slices.

    Prefers an explicit validation series when provided and long enough; otherwise
    holds out the last ``val_fraction`` of the chronological series.
    ``val_fraction <= 0`` skips the hold-out (train on the full series; caller
    calibrates threshold from train MSE).
    """
    strain = list(strain_data)
    temp = list(temperature_data)
    min_points = max(int(sequence_length) + 1, 10)

    if (
        val_strain is not None
        and val_temp is not None
        and len(val_strain) >= min_points
        and len(val_temp) >= min_points
    ):
        # Explicit val: train on points before the last len(val) of the series when
        # val is the trailing segment; otherwise train on the full provided train set
        # (caller should already exclude val from strain_data when needed).
        return strain, temp, list(val_strain), list(val_temp), 'explicit'

    n = len(strain)
    if n < min_points * 2 or len(temp) != n:
        return strain, temp, None, None, 'none'

    frac = float(val_fraction)
    if frac <= 0.0:
        return strain, temp, None, None, 'none'
    if frac >= 0.5:
        frac = 0.18
    val_n = max(min_points, int(round(n * frac)))
    val_n = min(val_n, n - min_points)
    if val_n <= 0:
        return strain, temp, None, None, 'none'
    return strain[:-val_n], temp[:-val_n], strain[-val_n:], temp[-val_n:], 'holdout'


def lstm_window_stride(sequence_length: int, overlap: int = LSTM_SEQUENCE_OVERLAP) -> int:
    """Step between consecutive LSTM windows."""
    seq = int(sequence_length)
    ov = int(overlap)
    if ov < 0 or ov >= seq:
        raise ValueError(f'overlap must be in [0, {seq - 1}]')
    return seq - ov


def lstm_window_start_indices(
    n_points: int,
    sequence_length: int,
    overlap: int = LSTM_SEQUENCE_OVERLAP,
):
    """Start index of each LSTM window."""
    seq = int(sequence_length)
    if n_points < seq:
        return []
    stride = lstm_window_stride(seq, overlap)
    return list(range(0, n_points - seq + 1, stride))


def lstm_window_end_indices(
    n_points: int,
    sequence_length: int,
    overlap: int = LSTM_SEQUENCE_OVERLAP,
):
    """End index (inclusive) of each LSTM window — one score per window."""
    seq = int(sequence_length)
    return [start + seq - 1 for start in lstm_window_start_indices(n_points, seq, overlap)]


def lstm_pick_window_end_values(series, sequence_length: int, overlap: int = LSTM_SEQUENCE_OVERLAP):
    """Pick series values at the end of each strided LSTM window."""
    ends = lstm_window_end_indices(len(series), sequence_length, overlap)
    return [series[i] for i in ends]


def compute_lstm_training_threshold(mse: np.ndarray) -> float:
    """
    Baseline threshold from LSTM training reconstruction MSE (per-sequence).

    max(99.99th percentile, mean + 8*std)
    """
    if len(mse) == 0:
        return 0.0001
    mean_mse = float(np.mean(mse))
    std_mse = float(np.std(mse))
    threshold = max(
        float(np.percentile(mse, LSTM_TRAINING_THRESHOLD_PERCENTILE)),
        mean_mse + LSTM_TRAINING_THRESHOLD_SIGMA * std_mse,
    )
    if threshold <= 0:
        threshold = max(mean_mse, 0.0001)
    return float(threshold)

class LSTMAutoencoder(nn.Module):
    def __init__(self, input_dim=2, hidden_dim=24, num_layers=1):
        """
        LSTM Autoencoder for time series (balanced for speed and quality).

        Args:
            input_dim: Features per timestep (2 for strain + temperature)
            hidden_dim: Hidden dimension of LSTM (24)
            num_layers: Number of LSTM layers (1 for speed)
        """
        super(LSTMAutoencoder, self).__init__()
        self.input_dim = input_dim
        self.hidden_dim = hidden_dim
        self.num_layers = num_layers

        # Encoder: Single LSTM layer with better capacity
        self.encoder = nn.LSTM(
            input_size=input_dim,  # 2 features: strain and temperature per timestep
            hidden_size=hidden_dim,
            num_layers=1,  # Single layer for speed
            batch_first=True,
            dropout=0  # No dropout for single layer
        )

        # Decoder: context vector + 1 positional channel (which step of the window)
        self.decoder = nn.LSTM(
            input_size=hidden_dim + 1,
            hidden_size=hidden_dim,
            num_layers=1,  # Single layer for speed
            batch_first=True,
            dropout=0  # No dropout for single layer
        )

        # Output layer to reconstruct original input dimension (2 features)
        self.output_layer = nn.Linear(hidden_dim, input_dim)

    def forward(self, x):
        # x shape: (batch_size, sequence_length, input_dim)
        batch_size, seq_len, _ = x.size()

        # Encoder — keep full (h, c) for decoder initial state
        _, (hidden, cell) = self.encoder(x)
        last_hidden = hidden[-1]  # (batch_size, hidden_dim)

        # Context at every step + positional signal in [0, 1]
        # so the decoder knows which of the seq_len steps it is generating.
        context = last_hidden.unsqueeze(1).expand(-1, seq_len, -1)
        if seq_len == 1:
            positions = torch.zeros(batch_size, 1, 1, device=x.device, dtype=x.dtype)
        else:
            positions = torch.linspace(0, 1, seq_len, device=x.device, dtype=x.dtype)
            positions = positions.view(1, seq_len, 1).expand(batch_size, -1, -1)
        decoder_input = torch.cat([context, positions], dim=-1)

        # Do not discard encoder final state — seed the decoder with it
        decoded, _ = self.decoder(decoder_input, (hidden, cell))

        return self.output_layer(decoded)

class StrainLSTMAutoencoder:
    def __init__(self, input_dim=2, hidden_dim=24, num_layers=1, seed=RANDOM_SEED):
        """
        LSTM Autoencoder for strain-temperature anomaly detection.
        
        Args:
            input_dim: Features per timestep (2 for strain + temperature)
            hidden_dim: Hidden dimension of LSTM
            num_layers: Number of LSTM layers
            seed: Random seed
        """
        set_seed(seed)
        self.input_dim = input_dim  # 2 features per timestep (strain, temp)
        self.hidden_dim = hidden_dim
        self.num_layers = num_layers
        self.scaler = MinMaxScaler()
        self.threshold = None
        self.window_overlap = int(LSTM_SEQUENCE_OVERLAP)
        self.model = LSTMAutoencoder(input_dim, hidden_dim, num_layers)
        self.device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
        self.model.to(self.device)
        
    def prepare_sequences(
        self,
        strain_data,
        temperature_data,
        sequence_length=12,
        overlap=None,
    ):
        """
        Prepare sequences with strain values and temperature.
        Each sequence: [Strain(t-seq_len+1), Temp(t-seq_len+1), ..., Strain(t), Temp(t)]
        Shape: (num_sequences, sequence_length, 2) - 2 features per timestep (strain, temp)

        Windows advance by (sequence_length - overlap) samples (default overlap=2 → stride 10).
        """
        overlap = self.window_overlap if overlap is None else int(overlap)
        stride = lstm_window_stride(sequence_length, overlap)
        sequences = []
        for i in range(0, len(strain_data) - sequence_length + 1, stride):
            strain_seq = strain_data[i:i + sequence_length]
            temp_seq = temperature_data[i:i + sequence_length]
            sequence = np.column_stack([strain_seq, temp_seq])
            sequences.append(sequence)
        return np.array(sequences)

    def _sequences_to_scaled_tensor(self, sequences, fit_scaler: bool):
        sequences_reshaped = sequences.reshape(-1, sequences.shape[-1])
        if fit_scaler:
            sequences_scaled = self.scaler.fit_transform(sequences_reshaped)
        else:
            sequences_scaled = self.scaler.transform(sequences_reshaped)
        sequences_scaled = sequences_scaled.reshape(sequences.shape)
        return torch.FloatTensor(sequences_scaled).to(self.device)

    def _per_sequence_mse(self, sequences_tensor):
        self.model.eval()
        with torch.no_grad():
            reconstructed = self.model(sequences_tensor)
            mse_per_sequence = torch.mean(
                torch.pow(sequences_tensor - reconstructed, 2), dim=(1, 2),
            )
            return mse_per_sequence.cpu().numpy()

    def _train_epochs(self, sequences_tensor, epochs, batch_size):
        optimizer = optim.Adam(self.model.parameters(), lr=0.003)
        criterion = nn.MSELoss()
        self.model.train()
        num_samples = sequences_tensor.size(0)
        last_loss = 0.0
        for epoch in range(epochs):
            epoch_loss = 0.0
            num_batches = 0
            for i in range(0, num_samples, batch_size):
                batch_end = min(i + batch_size, num_samples)
                batch_data = sequences_tensor[i:batch_end]
                optimizer.zero_grad()
                outputs = self.model(batch_data)
                loss = criterion(outputs, batch_data)
                loss.backward()
                optimizer.step()
                epoch_loss += loss.item()
                num_batches += 1
            last_loss = epoch_loss / num_batches if num_batches > 0 else epoch_loss
            if (epoch + 1) % 5 == 0:
                print(f'Epoch [{epoch + 1}/{epochs}], Loss: {last_loss:.6f}')
        return last_loss

    def _calibrate_threshold_from_validation(
        self,
        val_strain,
        val_temp,
        sequence_length,
        train_mse_fallback=None,
    ):
        """Score held-out validation sequences; fall back to train MSE if too short."""
        min_points = max(int(sequence_length) + 1, 10)
        source = 'validation'
        if val_strain is None or val_temp is None or len(val_strain) < min_points:
            if train_mse_fallback is None or len(train_mse_fallback) == 0:
                raise ValueError('No validation or train MSE available for threshold')
            mse = train_mse_fallback
            source = 'train_fallback'
        else:
            val_sequences = self.prepare_sequences(val_strain, val_temp, sequence_length)
            if len(val_sequences) == 0:
                if train_mse_fallback is None or len(train_mse_fallback) == 0:
                    raise ValueError('No validation sequences for threshold')
                mse = train_mse_fallback
                source = 'train_fallback'
            else:
                val_tensor = self._sequences_to_scaled_tensor(val_sequences, fit_scaler=False)
                mse = self._per_sequence_mse(val_tensor)

        mean_mse = float(np.mean(mse))
        std_mse = float(np.std(mse))
        max_mse = float(np.max(mse))
        self.threshold = compute_lstm_training_threshold(mse)
        anomalies = int(np.sum(mse > self.threshold))
        rate = anomalies / len(mse) if len(mse) > 0 else 0.0
        print(
            f'LSTM threshold ({source}): mean={mean_mse:.6f}, std={std_mse:.6f}, '
            f'max={max_mse:.6f}, threshold={self.threshold:.6f} '
            f'(max(p{LSTM_TRAINING_THRESHOLD_PERCENTILE}, mean+{LSTM_TRAINING_THRESHOLD_SIGMA:.0f}*std)), '
            f'val_anomaly_rate={rate:.4f} ({anomalies}/{len(mse)} points)'
        )
        return {
            'threshold': float(self.threshold),
            'threshold_source': source,
            'mean_mse': mean_mse,
            'std_mse': std_mse,
            'val_mse_mean': mean_mse,
            'val_mse_std': std_mse,
            'val_mse_max': max_mse,
            'val_points': int(len(mse)),
        }

    def fit(
        self,
        strain_data,
        temperature_data,
        epochs=40,
        batch_size=128,
        sequence_length=25,
        val_strain=None,
        val_temp=None,
        val_fraction=LSTM_VAL_FRACTION,
    ):
        """
        Fit LSTM autoencoder on strain and temperature data.

        Backprop uses only the train slice. Threshold is calibrated on held-out
        validation MSE (explicit val_* or last ``val_fraction`` of the series).
        """
        train_s, train_t, val_s, val_t, split_mode = _chronological_train_val_split(
            strain_data,
            temperature_data,
            sequence_length,
            val_strain=val_strain,
            val_temp=val_temp,
            val_fraction=val_fraction,
        )
        # When explicit val is the trailing segment of the same stream, keep it out of backprop.
        if (
            split_mode == 'explicit'
            and val_s is not None
            and len(train_s) > len(val_s)
            and list(train_s[-len(val_s):]) == list(val_s)
        ):
            train_s = train_s[:-len(val_s)]
            train_t = train_t[:-len(val_t)]

        sequences = self.prepare_sequences(train_s, train_t, sequence_length)
        if len(sequences) == 0:
            raise ValueError('No sequences generated from training data')

        sequences_tensor = self._sequences_to_scaled_tensor(sequences, fit_scaler=True)
        last_loss = self._train_epochs(sequences_tensor, epochs, batch_size)
        train_mse = self._per_sequence_mse(sequences_tensor)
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
        sequence_length=12,
        refit_scaler=False,
        val_strain=None,
        val_temp=None,
        val_fraction=LSTM_VAL_FRACTION,
    ):
        """Fine-tune existing LSTM weights; recalibrate threshold on held-out validation MSE."""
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

        sequences = self.prepare_sequences(train_s, train_t, sequence_length)
        if len(sequences) == 0:
            raise ValueError('No sequences for continue_fit')

        sequences_tensor = self._sequences_to_scaled_tensor(
            sequences, fit_scaler=bool(refit_scaler),
        )
        last_loss = self._train_epochs(sequences_tensor, epochs, batch_size)
        train_mse = self._per_sequence_mse(sequences_tensor)
        calib = self._calibrate_threshold_from_validation(
            val_s, val_t, sequence_length, train_mse_fallback=train_mse,
        )
        return {
            'loss': float(last_loss),
            'threshold': float(self.threshold),
            'split_mode': split_mode,
            **calib,
        }

    def detect_anomalies(self, strain_data, temperature_data, timestamps=None, sequence_length=12):
        """
        Detect anomalies using LSTM autoencoder.
        
        Args:
            strain_data: List/array of strain values
            temperature_data: List/array of temperature values
            timestamps: Optional timestamps for anomaly dates
            sequence_length: Length of sequences (must match training)
        """
        # Prepare sequences
        sequences = self.prepare_sequences(strain_data, temperature_data, sequence_length)
        
        if len(sequences) == 0:
            return {
                'anomaly_dates': [],
                'total_anomaly_days': 0
            }
        
        # Scale the data: sequences shape is (num_sequences, sequence_length, 2)
        sequences_reshaped = sequences.reshape(-1, sequences.shape[-1])
        sequences_scaled = self.scaler.transform(sequences_reshaped)
        sequences_scaled = sequences_scaled.reshape(sequences.shape)
        
        # Convert to PyTorch tensor
        sequences_tensor = torch.FloatTensor(sequences_scaled).to(self.device)
        
        # Get reconstructions
        self.model.eval()
        with torch.no_grad():
            reconstructed = self.model(sequences_tensor)
            # Calculate MSE per sequence (same as training: average across sequence length and features)
            mse_per_sequence = torch.mean(torch.pow(sequences_tensor - reconstructed, 2), dim=(1, 2))
            mse = mse_per_sequence.cpu().numpy()
            pearson_r = pearson_r_strain_windows(
                sequences_tensor.cpu().numpy(), reconstructed.cpu().numpy(),
            )
        
        # Debug: Print MSE statistics
        mean_test_mse = float(np.mean(mse))
        max_test_mse = float(np.max(mse))
        mean_test_pearson_r = float(np.nanmean(pearson_r)) if len(pearson_r) else float('nan')
        print(f'LSTM Test MSE stats: mean={mean_test_mse:.6f}, max={max_test_mse:.6f}, threshold={self.threshold:.6f}')
        print(f'LSTM Test Pearson r (strain): mean={mean_test_pearson_r:.4f} over {len(pearson_r)} windows')
        
        # Detect anomalies
        anomalies = mse > self.threshold
        
        # Debug: Print anomaly stats
        anomaly_count = int(np.sum(anomalies))
        anomaly_rate = anomaly_count / len(anomalies) if len(anomalies) > 0 else 0
        print(f'LSTM Anomaly detection: {anomaly_count}/{len(anomalies)} points flagged ({anomaly_rate*100:.2f}%)')
        
        # Map to timestamps (one per window end)
        anomaly_dates = []
        if timestamps is not None:
            end_indices = lstm_window_end_indices(
                len(strain_data), sequence_length, self.window_overlap,
            )
            for i, is_anomaly in enumerate(anomalies):
                if is_anomaly and i < len(end_indices):
                    ts = timestamps[end_indices[i]]
                    if isinstance(ts, (int, float)):
                        from datetime import datetime
                        ts = datetime.fromtimestamp(ts)
                    anomaly_dates.append(ts.strftime('%Y-%m-%d'))
        
        return {
            'anomaly_dates': sorted(list(set(anomaly_dates))),
            'total_anomaly_days': len(set(anomaly_dates)),
            'mean_test_mse': mean_test_mse,
            'max_test_mse': max_test_mse,
            'mean_test_pearson_r': mean_test_pearson_r,
            'pearson_r': [None if not np.isfinite(v) else float(v) for v in pearson_r],
            'anomaly_count': anomaly_count,
            'threshold': float(self.threshold) if self.threshold is not None else None,
        }
