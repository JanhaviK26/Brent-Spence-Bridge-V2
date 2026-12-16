"""Made-up readings for the tests. The real sensor files are never needed."""
import csv
import math
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / 'backend'), str(ROOT / 'thesis_rag')]

START = datetime(2016, 4, 1)
ROWS = 240  # hourly, so 1 to 10 April 2016
SPIKE = range(215, 225)  # rows where Strain(1) jumps
MISSING_ROW = 5  # this row holds the logger's error code
WINDOW_COLUMNS = ['sensor', 'window_index', 'test_label', 'variant', 'anomaly_count', 'threshold', 'anomaly_dates', 'peak_test_mse']


def strain(row):
    """The made-up Strain(1) reading at one row."""
    if row == MISSING_ROW:
        return -9999
    return round(1000 + 10 * math.sin(row * math.pi / 12) + (500 if row in SPIKE else 0), 3)


def _write(path, header, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', newline='', encoding='utf-8') as handle:
        csv.writer(handle).writerows([header, *rows])


@pytest.fixture(scope='session')
def sample(tmp_path_factory):
    """A folder laid out like the project, with small made-up CSVs."""
    root = tmp_path_factory.mktemp('project')
    readings = [
        [(START + timedelta(hours=i)).strftime('%Y-%m-%d %H:%M:%S'), i, 12.5, strain(i), round(20 + 5 * math.sin(i * math.pi / 12), 3)]
        for i in range(ROWS)
    ]
    # B27 uses the logger's own column names; Grant already has the plain ones.
    _write(root / 'data/endpier4/B27.csv', ['TIMESTAMP', 'RECORD', 'BattV_Min', 'MUX1D(1, 1)', 'MUX1D(1, 17)'], readings)
    _write(root / 'data/endpier1/dataaaa1.csv', ['TIMESTAMP', 'RECORD', 'BattV_Min', 'Strain(1)', 'TT(1)'], readings)
    _write(root / 'results/model_comparison_windows.csv', WINDOW_COLUMNS, [
        ['Strain(1)', 0, '2016-04-01→2016-04-05', 'lstm_new_threshold', 0, 0.5, '', 0.1],
        ['Strain(1)', 1, '2016-04-06→2016-04-10', 'lstm_new_threshold', 2, 0.5, '2016-04-09,2016-04-10', 1.25],
        ['Strain(2)', 1, '2016-04-06→2016-04-10', 'lstm_new_threshold', 1, 0.5, '2016-04-09', 0.75],
    ])
    _write(root / 'results/construction_log.csv', ['date_start', 'date_end', 'event', 'side', 'channels_affected', 'confidence'],
           [['2016-04-08', '2016-04-20', 'Falsework Removal', 'both', '1-16', 'approximate']])
    return root
