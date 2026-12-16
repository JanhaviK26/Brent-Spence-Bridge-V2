from flask import Flask, request, jsonify, make_response
from flask_cors import CORS
import os
import sys
import threading
from functools import wraps
import json
import urllib.error
import urllib.request
import pandas as pd

_BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
if _BACKEND_DIR not in sys.path:
    sys.path.insert(0, _BACKEND_DIR)

from etl.data_paths import (
    list_analysis_datasets,
    load_analysis_dataframe,
    resolve_record_column,
)
import logging
from etl.pier_data_paths import PIER_DATA_FILES, PIER_SOURCE_BRIDGE, resolve_pier_csv_path
from etl.pier_plot_loader import load_plot_data_from_csv
import torch
import numpy as np
from sklearn.preprocessing import MinMaxScaler
from model.autoencoder import StrainAutoencoder, ff_feature_dim, set_seed, ff_align_to_block_ends
from model.lstm_autoencoder import StrainLSTMAutoencoder, lstm_pick_window_end_values

# Set random seed for reproducibility
RANDOM_SEED = 42
set_seed(RANDOM_SEED)

app = Flask(__name__)
CORS(app)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Values treated as invalid sensor codes in training data.
INVALID_TRAINING_VALUES = {-9999.0, -99999.0}


# Data Analysis and Bridgebot are internal. They stay off unless the server is
# started with INTERNAL_PAGES=1, so a public deployment never shows or serves
# them. The browser's address is not used: a visitor can fake it.
INTERNAL_PAGES = os.environ.get('INTERNAL_PAGES', '').strip() == '1'
INTERNAL_ROUTES = ('/analysis-files', '/dataaaa-analysis', '/chatbot/')


@app.before_request
def block_internal_routes():
    if not INTERNAL_PAGES and request.path.startswith(INTERNAL_ROUTES):
        return jsonify({'error': 'Not found'}), 404
    return None


@app.route('/site-config', methods=['GET'])
def site_config():
    """Tells the page which menu items to show."""
    return jsonify({'internalPages': INTERNAL_PAGES})


@app.route('/health', methods=['GET'])
def health():
    """Lightweight health check for reverse proxies (Apache/nginx)."""
    datasets = []
    try:
        datasets = list_analysis_datasets(_BACKEND_DIR)
    except Exception as exc:
        logger.warning(f'Health check could not list datasets: {exc}')
    return jsonify({
        'status': 'ok',
        'service': 'brent-backend',
        'datasets_available': len(datasets),
    })


MAX_PLOT_POINTS = 12000


def _pier_from_request():
    """Pier id from the query string, or None when it is not a known pier."""
    return {str(pier): pier for pier in PIER_DATA_FILES}.get(request.args.get('pier', '1').strip())


def _downsample(payload, max_points):
    """Keep every n-th reading so large files still draw."""
    total = len(payload['timestamps'])
    if total <= max_points:
        return payload
    step = int(np.ceil(total / max_points))
    thin = {key: payload[key][::step] for key in ('timestamps', 'status', 'panel_temp')}
    for key in ('strains', 'temperatures'):
        thin[key] = {name: series[::step] for name, series in payload[key].items()}
    return {**thin, 'downsampled': True, 'downsample_step': step, 'original_points': total}


@app.route('/plot-data', methods=['GET'])
def plot_data():
    """Readings for one Monitor page, from its CSV."""
    pier = _pier_from_request()
    if pier is None:
        return jsonify({'error': 'Unknown pier.'}), 400
    path = resolve_pier_csv_path(pier)
    if not path:
        return jsonify({'error': 'No data file for this location.'}), 404
    wanted = request.args.get('max_points', default=MAX_PLOT_POINTS, type=int)
    try:
        payload = load_plot_data_from_csv(path, pier)
        thin = _downsample(payload, min(max(wanted, 1), MAX_PLOT_POINTS))
        return jsonify({**thin, 'source_bridge': PIER_SOURCE_BRIDGE.get(pier)})
    except Exception as exc:
        return _server_error(exc, 'Loading chart data')


@app.route('/export-filtered-data', methods=['GET'])
def export_filtered_data():
    """The chosen series and dates as CSV text. The Monitor page saves it."""
    pier = _pier_from_request()
    if pier is None:
        return jsonify({'error': 'Unknown pier.'}), 400
    path = resolve_pier_csv_path(pier)
    if not path:
        return jsonify({'error': 'No data file for this location.'}), 404
    try:
        start, end = (pd.Timestamp(request.args[k]) if request.args.get(k) else None for k in ('startDate', 'endDate'))
        if any(t is not None and (pd.isna(t) or t.tzinfo) for t in (start, end)):
            raise ValueError('bad date')
    except ValueError:
        return jsonify({'error': 'Invalid date.'}), 400
    kind = request.args.get('plotType', 'status')
    try:
        payload = load_plot_data_from_csv(path, pier)
        if kind in ('strain', 'temperature'):
            group = payload['strains' if kind == 'strain' else 'temperatures']
            names = [n.strip() for n in request.args.get('selectedSensors', '').split(',') if n.strip()]
            if not names or any(n not in group for n in names):
                return jsonify({'error': 'Choose sensors from the list.'}), 400
            columns = {n: group[n] for n in names if group[n]}
        elif kind in ('status', 'panel_temp'):
            series = payload[kind]
            columns = {'Status' if kind == 'status' else 'Panel_Temp': series} if series else {}
        else:
            return jsonify({'error': 'Unknown plot type.'}), 400
        if not columns:
            return jsonify({'error': 'No readings for that choice.'}), 404
        table = pd.DataFrame(columns, index=pd.to_datetime(payload['timestamps'], unit='s').rename('TIMESTAMP'))
        if start is not None and end is not None:
            table = table[(table.index >= start) & (table.index <= end)]
        span = f'{start:%Y%m%d}_to_{end:%Y%m%d}' if start is not None and end is not None else 'all'
        return jsonify({'csv': table.to_csv(date_format='%Y-%m-%d %H:%M:%S'), 'filename': f'{kind}_location{pier}_{span}.csv'})
    except Exception as exc:
        return _server_error(exc, 'Export')


# Bridgebot runs as its own local service (thesis_rag/bridgebot_server.py).
BRIDGEBOT_URL = os.environ.get('BRIDGEBOT_URL', 'http://127.0.0.1:8770').rstrip('/')


@app.route('/chatbot/ask', methods=['POST'])
def chatbot_ask():
    """Forward one question to Bridgebot and return its answer."""
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or not isinstance(body.get('question'), str) or not body['question'].strip():
        return jsonify({'error': 'Send a question.'}), 400
    forwarded = json.dumps({'question': body['question'], 'history': body.get('history')}).encode('utf-8')
    req = urllib.request.Request(f'{BRIDGEBOT_URL}/ask', data=forwarded, headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            return jsonify(json.loads(resp.read())), 200
    except urllib.error.HTTPError as exc:
        try:
            message = json.loads(exc.read()).get('error')
        except ValueError:
            message = None
        return jsonify({'error': message or 'Bridgebot could not answer that.'}), exc.code
    except (OSError, ValueError) as exc:
        logger.warning('Bridgebot is not reachable: %s', exc)
        return jsonify({'error': 'Bridgebot is offline right now.'}), 503


@app.route('/analysis-files', methods=['GET'])
def analysis_files():
    """List available analysis CSV sources (B27, dataaaa1, etc.)."""
    datasets = list_analysis_datasets(_BACKEND_DIR)
    return jsonify({
        'files': [
            {
                'id': ds['id'],
                'label': ds['label'],
                'filename': ds['filename'],
                'format': ds['format'],
            }
            for ds in datasets
        ],
        'default': datasets[0]['id'] if datasets else None,
    })


def _score_stats(scores):
    if not scores:
        return {'count': 0, 'mean': None, 'std': None, 'min': None, 'max': None}
    arr = np.array(scores, dtype=float)
    return {
        'count': int(arr.size),
        'mean': float(np.mean(arr)),
        'std': float(np.std(arr, ddof=1)) if arr.size > 1 else 0.0,
        'min': float(np.min(arr)),
        'max': float(np.max(arr)),
    }


def _rate_from_flags(flags):
    if not flags:
        return 0.0
    return float(sum(1 for flag in flags if flag) / len(flags))


def _lstm_reconstructed_strain_series(model, sequences_tensor, reconstructed_tensor, strain_scaler):
    """Last-timestep strain from LSTM reconstruction, inverse-transformed to raw units."""
    recon_np = reconstructed_tensor.cpu().numpy()
    flat = recon_np.reshape(-1, recon_np.shape[-1])
    unscaled_pairs = model.scaler.inverse_transform(flat).reshape(recon_np.shape)
    last_strain_scaled = unscaled_pairs[:, -1, 0]
    return strain_scaler.inverse_transform(
        np.array(last_strain_scaled, dtype=float).reshape(-1, 1)
    ).reshape(-1)


def _run_global_80_20_model(
    model_type,
    train_strain_scaled,
    train_temp_scaled,
    test_strain_scaled,
    test_temp_scaled,
    test_strain,
    test_temp,
    test_records,
    test_timestamps,
    record_numbers,
    timestamps,
    split_idx,
    train_strain,
    baseline,
    threshold_scale,
    sequence_length,
    strain_scaler,
    bottleneck_dim=2,
    hidden_dim=None,
    num_layers=2,
    lstm_hidden_dim=8,
):
    """Train/score feedforward or LSTM autoencoder on 80/20 global split; same response shape."""
    sequence_length = int(sequence_length)
    model_type = str(model_type).strip().lower()

    if model_type == 'lstm':
        set_seed(RANDOM_SEED)
        model = StrainLSTMAutoencoder(seed=RANDOM_SEED, hidden_dim=int(lstm_hidden_dim))
        training_result = model.fit(
            train_strain_scaled,
            train_temp_scaled,
            epochs=40,
            batch_size=128,
            sequence_length=sequence_length,
        )
        train_sequences = model.prepare_sequences(
            train_strain_scaled, train_temp_scaled, sequence_length=sequence_length
        )
        test_sequences = model.prepare_sequences(
            test_strain_scaled, test_temp_scaled, sequence_length=sequence_length
        )
        if len(test_sequences) == 0:
            raise ValueError('No test sequences generated for LSTM scoring')

        train_sequences_reshaped = train_sequences.reshape(-1, train_sequences.shape[-1])
        train_sequences_scaled = model.scaler.transform(train_sequences_reshaped)
        train_sequences_scaled = train_sequences_scaled.reshape(train_sequences.shape)
        train_sequences_tensor = torch.FloatTensor(train_sequences_scaled).to(model.device)

        test_sequences_reshaped = test_sequences.reshape(-1, test_sequences.shape[-1])
        test_sequences_scaled = model.scaler.transform(test_sequences_reshaped)
        test_sequences_scaled = test_sequences_scaled.reshape(test_sequences.shape)
        test_sequences_tensor = torch.FloatTensor(test_sequences_scaled).to(model.device)

        model.model.eval()
        with torch.no_grad():
            reconstructed_train = model.model(train_sequences_tensor)
            train_mse = torch.mean(
                torch.pow(train_sequences_tensor - reconstructed_train, 2), dim=(1, 2)
            )
            train_mse_scores = train_mse.cpu().numpy()
            reconstructed = model.model(test_sequences_tensor)
            mse = torch.mean(
                torch.pow(test_sequences_tensor - reconstructed, 2), dim=(1, 2)
            )
            mse_scores = mse.cpu().numpy()

        first_train_window_first_element_recon_error = None
        first_train_window_mean_mse = float(train_mse_scores[0]) if len(train_mse_scores) > 0 else None
        first_window_mean_mse = float(mse_scores[0]) if len(mse_scores) > 0 else None
        first_window_first_element_recon_error = None

        reconstructed_test_strain = _lstm_reconstructed_strain_series(
            model, test_sequences_tensor, reconstructed, strain_scaler
        )
        reconstructed_train_strain = _lstm_reconstructed_strain_series(
            model, train_sequences_tensor, reconstructed_train, strain_scaler
        )
    else:
        set_seed(RANDOM_SEED)
        model = StrainAutoencoder(
            input_dim=ff_feature_dim(sequence_length),
            bottleneck_dim=int(bottleneck_dim),
            hidden_dim=hidden_dim,
            num_layers=int(num_layers),
        )
        training_result = model.fit(
            train_strain_scaled,
            train_temp_scaled,
            epochs=150,
            batch_size=128,
            sequence_length=sequence_length,
        )
        train_sequences = model.prepare_sequences(
            train_strain_scaled, train_temp_scaled, sequence_length=sequence_length
        )
        train_sequences_reshaped = train_sequences.reshape(-1, model.input_dim)
        train_sequences_scaled = model.scaler.transform(train_sequences_reshaped)
        train_sequences_scaled = train_sequences_scaled.reshape(train_sequences.shape)
        train_sequences_tensor = torch.FloatTensor(train_sequences_scaled).to(model.device)

        test_sequences = model.prepare_sequences(
            test_strain_scaled, test_temp_scaled, sequence_length=sequence_length
        )
        if len(test_sequences) == 0:
            raise ValueError('No test sequences generated for autoencoder scoring')
        test_sequences_reshaped = test_sequences.reshape(-1, model.input_dim)
        test_sequences_scaled = model.scaler.transform(test_sequences_reshaped)
        test_sequences_scaled = test_sequences_scaled.reshape(test_sequences.shape)
        test_sequences_tensor = torch.FloatTensor(test_sequences_scaled).to(model.device)

        model.model.eval()
        with torch.no_grad():
            reconstructed_train = model.model(train_sequences_tensor)
            train_mse = torch.mean(
                torch.pow(train_sequences_tensor - reconstructed_train, 2), dim=1
            )
            train_mse_scores = train_mse.cpu().numpy()
            reconstructed = model.model(test_sequences_tensor)
            mse = torch.mean(
                torch.pow(test_sequences_tensor - reconstructed, 2), dim=1
            )
            mse_scores = mse.cpu().numpy()

        first_train_window_first_element_recon_error = None
        first_train_window_mean_mse = None
        if len(train_mse_scores) > 0:
            first_train_window_mean_mse = float(train_mse_scores[0])
            try:
                first_train_input = train_sequences_tensor[0, 0].item()
                first_train_recon = reconstructed_train[0, 0].item()
                first_train_window_first_element_recon_error = float(
                    (first_train_input - first_train_recon) ** 2
                )
            except Exception:
                first_train_window_first_element_recon_error = None

        first_window_first_element_recon_error = None
        first_window_mean_mse = None
        if len(mse_scores) > 0:
            first_window_mean_mse = float(mse_scores[0])
            try:
                first_input = test_sequences_tensor[0, 0].item()
                first_recon = reconstructed[0, 0].item()
                first_window_first_element_recon_error = float(
                    (first_input - first_recon) ** 2
                )
            except Exception:
                first_window_first_element_recon_error = None

        reconstructed_test_np = reconstructed.cpu().numpy()
        reconstructed_test_flat = reconstructed_test_np.reshape(-1, model.input_dim)
        reconstructed_test_unscaled = model.scaler.inverse_transform(
            reconstructed_test_flat
        ).reshape(reconstructed_test_np.shape)
        reconstructed_test_strain_scaled = reconstructed_test_unscaled[:, sequence_length - 1]
        reconstructed_test_strain = strain_scaler.inverse_transform(
            np.array(reconstructed_test_strain_scaled, dtype=float).reshape(-1, 1)
        ).reshape(-1)

        reconstructed_train_np = reconstructed_train.cpu().numpy()
        reconstructed_train_flat = reconstructed_train_np.reshape(-1, model.input_dim)
        reconstructed_train_unscaled = model.scaler.inverse_transform(
            reconstructed_train_flat
        ).reshape(reconstructed_train_np.shape)
        reconstructed_train_strain_scaled = reconstructed_train_unscaled[:, sequence_length - 1]
        reconstructed_train_strain = strain_scaler.inverse_transform(
            np.array(reconstructed_train_strain_scaled, dtype=float).reshape(-1, 1)
        ).reshape(-1)

    train_timestamps = timestamps[:split_idx]
    if model_type == 'lstm':
        aligned_test_records = lstm_pick_window_end_values(test_records, sequence_length)
        aligned_test_timestamps = lstm_pick_window_end_values(test_timestamps, sequence_length)
        aligned_test_strain_raw = lstm_pick_window_end_values(test_strain, sequence_length)
        aligned_test_temp = lstm_pick_window_end_values(test_temp, sequence_length)
        aligned_train_timestamps = lstm_pick_window_end_values(train_timestamps, sequence_length)
        aligned_train_strain_raw = lstm_pick_window_end_values(train_strain, sequence_length)
    else:
        aligned_test_records = ff_align_to_block_ends(
            test_records, sequence_length, len(mse_scores),
        )
        aligned_test_timestamps = ff_align_to_block_ends(
            test_timestamps, sequence_length, len(mse_scores),
        )
        aligned_test_strain_raw = ff_align_to_block_ends(
            test_strain, sequence_length, len(mse_scores),
        )
        aligned_test_temp = ff_align_to_block_ends(
            test_temp, sequence_length, len(mse_scores),
        )
        aligned_train_timestamps = ff_align_to_block_ends(
            train_timestamps, sequence_length, len(train_mse_scores),
        )
        aligned_train_strain_raw = ff_align_to_block_ends(
            train_strain, sequence_length, len(train_mse_scores),
        )

    # Fair Feedforward vs LSTM comparison: use each model's fit() threshold only.
    # (LSTM may apply its 2% train-rate fallback inside fit(); feedforward uses its own fit() rule.)
    base_threshold = float(model.threshold)
    scaled_threshold = base_threshold
    critical_threshold = base_threshold
    train_is_anomaly = [bool(score > base_threshold) for score in train_mse_scores]
    is_anomaly_raw = [bool(score > base_threshold) for score in mse_scores]
    is_alert_warning = list(is_anomaly_raw)
    is_alert_critical = list(is_anomaly_raw)
    persistence_n = 7
    persistence_k = 4
    is_anomaly_persistent = []
    for idx in range(len(is_alert_warning)):
        start_idx = max(0, idx - persistence_n + 1)
        recent_window = is_alert_warning[start_idx:idx + 1]
        is_anomaly_persistent.append(
            sum(1 for flag in recent_window if flag) >= persistence_k
        )
    is_anomaly = is_anomaly_raw
    anomaly_points = []
    anomaly_points_persistent = []
    for idx, score in enumerate(mse_scores):
        if not is_anomaly[idx]:
            continue
        raw_value = float(aligned_test_strain_raw[idx])
        anomaly_points.append({
            'timestamp': aligned_test_timestamps[idx],
            'record_no': float(aligned_test_records[idx]),
            'strain_value': raw_value,
            'zeroed_strain_value': float(raw_value - baseline),
            'temperature': float(aligned_test_temp[idx]),
            'mse_score': float(score),
            'threshold_used': float(base_threshold),
        })
        if is_anomaly_persistent[idx]:
            anomaly_points_persistent.append({
                'timestamp': aligned_test_timestamps[idx],
                'record_no': float(aligned_test_records[idx]),
                'strain_value': raw_value,
                'zeroed_strain_value': float(raw_value - baseline),
                'temperature': float(aligned_test_temp[idx]),
                'mse_score': float(score),
                'threshold_used': float(base_threshold),
            })

    exact_anomaly_points = []
    run_start = None
    for idx, flag in enumerate(is_anomaly):
        if flag and run_start is None:
            run_start = idx
        if (not flag or idx == len(is_anomaly) - 1) and run_start is not None:
            run_end = idx if flag and idx == len(is_anomaly) - 1 else idx - 1
            if run_end >= run_start:
                peak_idx = max(
                    range(run_start, run_end + 1),
                    key=lambda j: float(mse_scores[j]),
                )
                peak_raw = float(aligned_test_strain_raw[peak_idx])
                exact_anomaly_points.append({
                    'timestamp': aligned_test_timestamps[peak_idx],
                    'record_no': float(aligned_test_records[peak_idx]),
                    'strain_value': peak_raw,
                    'zeroed_strain_value': float(peak_raw - baseline),
                    'temperature': float(aligned_test_temp[peak_idx]),
                    'mse_score': float(mse_scores[peak_idx]),
                    'threshold_used': float(base_threshold),
                    'cause': 'max_mse_in_run',
                    'run_start_index': int(run_start),
                    'run_end_index': int(run_end),
                })
            run_start = None

    train_stats = _score_stats(train_mse_scores.tolist())
    test_stats = _score_stats(mse_scores.tolist())
    train_rate = _rate_from_flags(train_is_anomaly)
    test_rate = _rate_from_flags(is_anomaly)
    test_rate_persistent = _rate_from_flags(is_anomaly_persistent)
    warning_rate = _rate_from_flags(is_alert_warning)
    half = max(1, len(is_anomaly) // 2)
    first_half_rate = _rate_from_flags(is_anomaly[:half])
    second_half_rate = _rate_from_flags(is_anomaly[half:])
    top_anomalies = sorted(
        anomaly_points,
        key=lambda p: p['mse_score'],
        reverse=True,
    )[:10]

    return {
        'status': 'ok',
        'reason': None,
        'train_points': int(len(train_strain)),
        'test_points': int(len(test_strain)),
        'threshold': float(base_threshold),
        'base_threshold': float(base_threshold),
        'scaled_threshold': float(scaled_threshold),
        'critical_threshold': float(critical_threshold),
        'threshold_scale': float(threshold_scale),
        'anomaly_rule': 'model_training_threshold',
        'train_loss': float(training_result.get('loss', 0.0)),
        'train_scores': [float(v) for v in train_mse_scores.tolist()],
        'test_scores': [float(v) for v in mse_scores.tolist()],
        'first_train_window_first_element_recon_error': first_train_window_first_element_recon_error,
        'first_train_window_mean_mse': first_train_window_mean_mse,
        'first_window_first_element_recon_error': first_window_first_element_recon_error,
        'first_window_mean_mse': first_window_mean_mse,
        'adaptive_thresholds': [float(base_threshold) for _ in mse_scores.tolist()],
        'test_record_numbers': [float(v) for v in aligned_test_records],
        'test_timestamps': aligned_test_timestamps,
        'train_timestamps_aligned': aligned_train_timestamps,
        'test_reconstructed_strain': [float(v) for v in reconstructed_test_strain.tolist()],
        'test_original_strain_aligned': [float(v) for v in aligned_test_strain_raw],
        'train_reconstructed_strain': [float(v) for v in reconstructed_train_strain.tolist()],
        'train_original_strain_aligned': [float(v) for v in aligned_train_strain_raw],
        'is_anomaly': is_anomaly,
        'is_anomaly_raw': is_anomaly_raw,
        'is_anomaly_persistent': is_anomaly_persistent,
        'is_alert_warning': is_alert_warning,
        'is_alert_critical': is_alert_critical,
        'anomaly_points': anomaly_points,
        'anomaly_points_persistent': anomaly_points_persistent,
        'exact_anomaly_points': exact_anomaly_points,
        'top_anomalies': top_anomalies,
        'window_metrics': [],
        'evaluation': {
            'train_score_stats': train_stats,
            'test_score_stats': test_stats,
            'train_anomaly_rate': train_rate,
            'test_anomaly_rate': test_rate,
            'test_warning_rate': warning_rate,
            'test_anomaly_rate_persistent': test_rate_persistent,
            'test_anomaly_rate_first_half': first_half_rate,
            'test_anomaly_rate_second_half': second_half_rate,
            'test_anomaly_rate_delta': float(second_half_rate - first_half_rate),
            'persistence_n': int(persistence_n),
            'persistence_k': int(persistence_k),
            'separation_sigma': float(
                (test_stats['mean'] - train_stats['mean'])
                / max(train_stats['std'] or 0.0, 1e-12)
            )
            if train_stats['mean'] is not None and test_stats['mean'] is not None
            else None,
        },
        'split_index': int(split_idx),
        'mode': 'global',
        'model_type': model_type,
        'sequence_length': int(sequence_length),
        'bottleneck_dim': int(model.hidden_dim) if model_type == 'lstm' else int(model.bottleneck_dim),
        'hidden_dim': int(model.hidden_dim) if model_type == 'lstm' else int(model.model.hidden_dim),
        'num_layers': int(model.num_layers) if model_type != 'lstm' else None,
    }


# Model training runs inside the request. One job at a time keeps two visitors
# from fighting over the CPU; a waiting request gives up after this many seconds.
_TRAINING_SLOTS = threading.BoundedSemaphore(1)
_TRAINING_WAIT_S = 600
# Upper bounds on request parameters (the UI uses at most 48 / 8 / 4).
MAX_SEQUENCE_LENGTH = 96
MAX_BOTTLENECK_DIM = 64
MAX_HIDDEN_DIM = 256
MAX_NUM_LAYERS = 6


def one_training_at_a_time(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not _TRAINING_SLOTS.acquire(timeout=_TRAINING_WAIT_S):
            return jsonify({'error': 'The server is busy training another model. Try again in a few minutes.'}), 503
        try:
            return view(*args, **kwargs)
        finally:
            _TRAINING_SLOTS.release()
    return wrapper


@app.route('/dataaaa-analysis', methods=['GET'])
@one_training_at_a_time
def dataaaa_analysis():
    """Return strain/temperature series from a selected analysis CSV (B27 or legacy)."""
    try:
        base_dir = _BACKEND_DIR
        source_id = request.args.get('source') or request.args.get('file')

        df, csv_path, meta, load_error = load_analysis_dataframe(base_dir, source_id)
        if load_error:
            return jsonify({'error': load_error}), 404

        source_name = meta['filename'] if meta else os.path.basename(csv_path)
        source_id = meta['id'] if meta else source_id
        etl_format = meta.get('format', 'unknown') if meta else 'unknown'
        logger.info(f'Analysis source: {csv_path} (id={source_id}, format={etl_format})')

        record_col = resolve_record_column(df.columns) or ('Record no' if 'Record no' in df.columns else None)
        if record_col is None:
            return jsonify({
                'error': f'Record number column not found in {source_name}. Expected RECORD or Record no. Columns: {list(df.columns[:12])}'
            }), 400

        strain_cols = [col for col in df.columns if col.startswith('Strain(')]
        temp_cols = [col for col in df.columns if col.startswith('TT(')]

        if not strain_cols or not temp_cols:
            return jsonify({'error': f'Strain/Temperature columns not found in {source_name}'}), 400

        # Keep consistent ordering by sensor index.
        def sensor_idx(name):
            try:
                return int(name[name.find('(') + 1:name.find(')')])
            except Exception:
                return 9999

        strain_cols = sorted(strain_cols, key=sensor_idx)
        temp_cols = sorted(temp_cols, key=sensor_idx)
        temp_set = set(temp_cols)

        # Resolve timestamp column if present.
        timestamp_col = None
        for candidate in ['TIMESTAMP', 'Timestamp', 'timestamp', 'DateTime', 'datetime', 'Date', 'date']:
            if candidate in df.columns:
                timestamp_col = candidate
                break

        # Coerce numeric columns and parse timestamps.
        numeric_cols = [record_col] + strain_cols + temp_cols
        for col in numeric_cols:
            df[col] = pd.to_numeric(df[col], errors='coerce')
        df = df.dropna(subset=[record_col]).copy()

        if timestamp_col is not None:
            df[timestamp_col] = pd.to_datetime(df[timestamp_col], errors='coerce')
            df = df.dropna(subset=[timestamp_col]).sort_values(timestamp_col).reset_index(drop=True)
        else:
            # Synthetic timestamp fallback: map record number to seconds from Unix epoch.
            df = df.sort_values(record_col).reset_index(drop=True)
            df['__synthetic_timestamp__'] = pd.to_datetime(df[record_col], unit='s', origin='unix')
            timestamp_col = '__synthetic_timestamp__'

        cutoff_date_str = request.args.get('cutoff_date')
        cutoff_dt = None
        if cutoff_date_str:
            cutoff_dt = pd.to_datetime(cutoff_date_str, errors='coerce')
            if pd.isna(cutoff_dt):
                return jsonify({'error': 'Invalid cutoff_date. Use a parseable date, e.g. 2024-06-03.'}), 400

        try:
            threshold_scale = float(request.args.get('threshold_scale', 1.30))
        except ValueError:
            return jsonify({'error': 'threshold_scale must be numeric.'}), 400
        if threshold_scale <= 0:
            return jsonify({'error': 'threshold_scale must be > 0.'}), 400

        model_type = str(request.args.get('model_type', 'autoencoder')).strip().lower()
        if model_type not in ('autoencoder', 'lstm'):
            return jsonify({'error': 'Invalid model_type. Use "autoencoder" or "lstm".'}), 400
        try:
            requested_sequence_length = int(request.args.get('sequence_length', 5))
        except ValueError:
            return jsonify({'error': 'sequence_length must be an integer.'}), 400
        if requested_sequence_length < 3 or requested_sequence_length > MAX_SEQUENCE_LENGTH:
            return jsonify({'error': f'sequence_length must be from 3 to {MAX_SEQUENCE_LENGTH}.'}), 400

        bottleneck_dim = 2
        hidden_dim = None
        num_layers = 2
        lstm_hidden_dim = 8
        if model_type == 'lstm':
            try:
                lstm_hidden_dim = int(request.args.get('bottleneck_dim', 8))
            except (TypeError, ValueError):
                return jsonify({'error': 'bottleneck_dim must be an integer.'}), 400
            if lstm_hidden_dim < 2 or lstm_hidden_dim > MAX_BOTTLENECK_DIM:
                return jsonify({'error': f'bottleneck_dim (LSTM hidden) must be from 2 to {MAX_BOTTLENECK_DIM}.'}), 400
        elif model_type == 'autoencoder':
            try:
                bottleneck_dim = int(request.args.get('bottleneck_dim', 2))
            except (TypeError, ValueError):
                return jsonify({'error': 'bottleneck_dim must be an integer.'}), 400
            if bottleneck_dim < 2 or bottleneck_dim > MAX_BOTTLENECK_DIM:
                return jsonify({'error': f'bottleneck_dim must be from 2 to {MAX_BOTTLENECK_DIM}.'}), 400
            hidden_dim_raw = request.args.get('hidden_dim')
            if hidden_dim_raw not in (None, ''):
                try:
                    hidden_dim = int(hidden_dim_raw)
                except ValueError:
                    return jsonify({'error': 'hidden_dim must be an integer.'}), 400
                if hidden_dim < bottleneck_dim or hidden_dim > MAX_HIDDEN_DIM:
                    return jsonify({'error': f'hidden_dim must be from bottleneck_dim to {MAX_HIDDEN_DIM}.'}), 400
            input_dim = requested_sequence_length
            if bottleneck_dim >= input_dim:
                return jsonify({
                    'error': (
                        f'bottleneck_dim ({bottleneck_dim}) must be less than input size '
                        f'({input_dim} = sequence_length strain window). '
                        'Use a longer sequence or smaller bottleneck.'
                    )
                }), 400
            try:
                num_layers = int(request.args.get('num_layers', 2))
            except (TypeError, ValueError):
                return jsonify({'error': 'num_layers must be an integer.'}), 400
            if num_layers < 2 or num_layers > MAX_NUM_LAYERS:
                return jsonify({'error': f'num_layers must be from 2 to {MAX_NUM_LAYERS}.'}), 400

        sensors = []
        for strain_col in strain_cols:
            sensor = strain_col.replace('Strain(', '').replace(')', '')
            temp_col = f'TT({sensor})'
            if temp_col not in temp_set:
                continue

            sensor_df = df[[record_col, timestamp_col, strain_col, temp_col]].dropna(subset=[strain_col, temp_col, timestamp_col]).copy()
            if cutoff_dt is not None:
                sensor_df = sensor_df[sensor_df[timestamp_col] <= cutoff_dt].copy()
            if sensor_df.empty:
                continue

            raw_strain = sensor_df[strain_col].astype(float).tolist()
            raw_temp = sensor_df[temp_col].astype(float).tolist()
            record_numbers = sensor_df[record_col].astype(float).tolist()
            timestamps = sensor_df[timestamp_col].dt.strftime('%Y-%m-%d %H:%M:%S').tolist()
            baseline = float(raw_strain[0])
            zeroed_strain = [float(v - baseline) for v in raw_strain]

            # Feedforward autoencoder with 80/20 split on this sensor's data
            autoencoder_result = {
                'status': 'skipped',
                'reason': 'Insufficient data',
                'train_points': 0,
                'test_points': 0,
                'threshold': None,
                'test_scores': [],
                'adaptive_thresholds': [],
                'test_record_numbers': [],
                'test_timestamps': [],
                'train_timestamps_aligned': [],
                'test_reconstructed_strain': [],
                'test_original_strain_aligned': [],
                'train_reconstructed_strain': [],
                'train_original_strain_aligned': [],
                'is_anomaly': [],
                'is_anomaly_raw': [],
                'is_anomaly_persistent': [],
                'is_alert_warning': [],
                'is_alert_critical': [],
                'anomaly_points': [],
                'train_scores': [],
                'evaluation': {},
                'window_metrics': [],
                'top_anomalies': []
            }
            total_points = len(raw_strain)
            split_idx = int(total_points * 0.8)
            min_points = max(10, int(requested_sequence_length))

            try:
                if split_idx >= min_points and (total_points - split_idx) >= min_points:
                    train_strain = raw_strain[:split_idx]
                    train_temp = raw_temp[:split_idx]
                    test_strain = raw_strain[split_idx:]
                    test_temp = raw_temp[split_idx:]
                    test_records = record_numbers[split_idx:]
                    test_timestamps = timestamps[split_idx:]

                    # Training-only cleanup: remove sentinel error-code values.
                    filtered_train_pairs = [
                        (s, t) for s, t in zip(train_strain, train_temp)
                        if s not in INVALID_TRAINING_VALUES and t not in INVALID_TRAINING_VALUES
                    ]
                    train_strain = [pair[0] for pair in filtered_train_pairs]
                    train_temp = [pair[1] for pair in filtered_train_pairs]

                    if len(train_strain) < min_points:
                        autoencoder_result = {
                            'status': 'skipped',
                            'reason': 'Insufficient training data after filtering invalid values (-9999/-99999).',
                            'train_points': int(len(train_strain)),
                            'test_points': int(len(test_strain)),
                            'threshold': None,
                            'test_scores': [],
                            'adaptive_thresholds': [],
                            'test_record_numbers': [],
                            'test_timestamps': [],
                            'train_timestamps_aligned': [],
                            'test_reconstructed_strain': [],
                            'test_original_strain_aligned': [],
                            'train_reconstructed_strain': [],
                            'train_original_strain_aligned': [],
                            'is_anomaly': [],
                            'is_anomaly_raw': [],
                            'is_anomaly_persistent': [],
                            'is_alert_warning': [],
                            'is_alert_critical': [],
                            'anomaly_points': [],
                            'train_scores': [],
                            'evaluation': {},
                            'window_metrics': [],
                            'top_anomalies': [],
                            'mode': 'global'
                        }
                    else:
                        strain_scaler = MinMaxScaler()
                        temp_scaler = MinMaxScaler()
                        train_strain_arr = np.array(train_strain, dtype=float).reshape(-1, 1)
                        train_temp_arr = np.array(train_temp, dtype=float).reshape(-1, 1)
                        test_strain_arr = np.array(test_strain, dtype=float).reshape(-1, 1)
                        test_temp_arr = np.array(test_temp, dtype=float).reshape(-1, 1)

                        strain_scaler.fit(train_strain_arr)
                        temp_scaler.fit(train_temp_arr)

                        train_strain_scaled = strain_scaler.transform(train_strain_arr).reshape(-1).tolist()
                        train_temp_scaled = temp_scaler.transform(train_temp_arr).reshape(-1).tolist()
                        test_strain_scaled = strain_scaler.transform(test_strain_arr).reshape(-1).tolist()
                        test_temp_scaled = temp_scaler.transform(test_temp_arr).reshape(-1).tolist()

                        autoencoder_result = _run_global_80_20_model(
                            model_type,
                            train_strain_scaled,
                            train_temp_scaled,
                            test_strain_scaled,
                            test_temp_scaled,
                            test_strain,
                            test_temp,
                            test_records,
                            test_timestamps,
                            record_numbers,
                            timestamps,
                            split_idx,
                            train_strain,
                            baseline,
                            threshold_scale,
                            requested_sequence_length,
                            strain_scaler,
                            bottleneck_dim=bottleneck_dim,
                            hidden_dim=hidden_dim,
                            num_layers=num_layers,
                            lstm_hidden_dim=lstm_hidden_dim,
                        )
            except Exception as model_err:
                logger.error(f"Autoencoder failed for {strain_col}: {str(model_err)}")
                autoencoder_result = {
                    'status': 'error',
                    'reason': str(model_err),
                    'train_points': int(split_idx),
                    'test_points': int(total_points - split_idx),
                    'threshold': None,
                    'test_scores': [],
                    'adaptive_thresholds': [],
                    'test_record_numbers': [],
                    'test_timestamps': [],
                    'train_timestamps_aligned': [],
                    'test_reconstructed_strain': [],
                    'test_original_strain_aligned': [],
                    'train_reconstructed_strain': [],
                    'train_original_strain_aligned': [],
                    'is_anomaly': [],
                    'is_anomaly_raw': [],
                    'is_anomaly_persistent': [],
                    'is_alert_warning': [],
                    'is_alert_critical': [],
                    'anomaly_points': [],
                    'anomaly_points_persistent': [],
                    'exact_anomaly_points': [],
                    'train_scores': [],
                    'evaluation': {},
                    'window_metrics': [],
                    'top_anomalies': [],
                    'mode': 'global'
                }

            sensors.append({
                'sensor': f'Strain({sensor})',
                'temperature_sensor': temp_col,
                'record_numbers': record_numbers,
                'timestamps': timestamps,
                'strain_raw': raw_strain,
                'strain_zeroed': zeroed_strain,
                'temperature': raw_temp,
                'baseline': baseline,
                'autoencoder_80_20': autoencoder_result
            })

        if not sensors:
            return jsonify({'error': f'No valid strain/temperature sensor pairs found in {source_name}'}), 400

        response = make_response(jsonify({
            'file': source_name,
            'source': source_id,
            'source_label': meta.get('label') if meta else source_name,
            'etl_format': etl_format,
            'x_axis': 'timestamp',
            'analysis_mode': 'global',
            'model_type': model_type,
            'sequence_length': int(requested_sequence_length),
            'cutoff_date': cutoff_date_str,
            'total_rows': int(len(df)),
            'sensor_count': int(len(sensors)),
            'sensors': sensors
        }))
        response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
        response.headers['Pragma'] = 'no-cache'
        response.headers['Expires'] = '0'
        return response
    except Exception as e:
        logger.error(f"Error in dataaaa_analysis: {str(e)}")
        return _server_error(e)


def _server_error(exc, what='Request'):
    """Log the full error; send the browser a generic message only."""
    logger.exception('%s failed: %s', what, exc)
    return jsonify({'error': f'{what} failed. See the server log for details.'}), 500


if __name__ == '__main__':
    app.run(host=os.environ.get('FLASK_HOST', '0.0.0.0'), port=5001, threaded=True)
