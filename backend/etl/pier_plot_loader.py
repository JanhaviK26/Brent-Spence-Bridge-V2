"""Build /plot-data response from a pier CSV (MUX or legacy)."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import pandas as pd

from etl.column_mapping import normalize_logger_dataframe
from etl.pier_data_paths import pier_strain_slot_count

INVALID_STRAIN_VALUES = {-9999.0, -99999.0}
INVALID_TEMP_VALUES = {-9999.0, -99999.0}


def _pick_status_column(columns) -> Optional[str]:
    # Hardware logger CSV headers (do not rename these source names)
    preferred = ['Master_Voltage', 'BattV_Min', 'AVW1_Voltage', 'BattV', 'Battery']
    col_list = list(columns)
    for name in preferred:
        if name in col_list:
            return name
    for col in col_list:
        lower = str(col).lower()
        if any(token in lower for token in ('batt', 'voltage', 'volt')):
            return col
    return None


def _pick_panel_temp_column(columns) -> Optional[str]:
    preferred = ['Panel_Temp', 'PanelTemp', 'Panel_Temperature', 'Panel Temperature']
    col_list = list(columns)
    for name in preferred:
        if name in col_list:
            return name
    for col in col_list:
        lower = str(col).lower().replace(' ', '_')
        if 'panel' in lower and 'temp' in lower:
            return col
    return None


def _series_by_slot(
    df: pd.DataFrame,
    prefix: str,
    slot_count: int,
    invalid: set,
) -> Dict[str, List[Optional[float]]]:
    """Build Strain(n) / TT(n) arrays aligned to df rows."""
    out: Dict[str, List[Optional[float]]] = {
        f'{prefix}({i})': [] for i in range(1, slot_count + 1)
    }
    columns = sorted(
        [c for c in df.columns if str(c).startswith(f'{prefix}(')],
        key=lambda name: int(str(name).replace(f'{prefix}(', '').replace(')', '')),
    )
    for col in columns:
        if col not in out:
            continue
        values = pd.to_numeric(df[col], errors='coerce')
        out[col] = [
            float(v) if pd.notna(v) and float(v) not in invalid else None
            for v in values
        ]
    return out


def load_plot_data_from_csv(csv_path: str, pier_num: int) -> Dict[str, Any]:
    """Load monitor plot payload from CSV (same shape as /plot-data)."""
    df = normalize_logger_dataframe(pd.read_csv(csv_path))
    if 'TIMESTAMP' not in df.columns:
        raise ValueError('TIMESTAMP column not found in pier CSV')

    ts = pd.to_datetime(df['TIMESTAMP'], errors='coerce')
    valid = ts.notna()
    df = df.loc[valid].copy()
    timestamps = [t.timestamp() for t in ts.loc[valid]]

    status_col = _pick_status_column(df.columns)
    status_values: List[float] = []
    if status_col is not None:
        status_values = pd.to_numeric(df[status_col], errors='coerce').fillna(0).astype(float).tolist()

    panel_col = _pick_panel_temp_column(df.columns)
    panel_temp: List[Optional[float]] = []
    if panel_col is not None:
        values = pd.to_numeric(df[panel_col], errors='coerce')
        panel_temp = [
            float(v) if pd.notna(v) and float(v) not in INVALID_TEMP_VALUES else None
            for v in values
        ]

    slot_count = pier_strain_slot_count(pier_num)
    strains = _series_by_slot(df, 'Strain', slot_count, INVALID_STRAIN_VALUES)
    temperatures = _series_by_slot(df, 'TT', slot_count, INVALID_TEMP_VALUES)

    if not timestamps:
        raise ValueError('No valid timestamps in pier CSV')

    if (
        not status_values
        and not panel_temp
        and not any(strains.values())
        and not any(temperatures.values())
    ):
        raise ValueError('No status, panel temp, strain, or temperature data found in pier CSV')

    return {
        'timestamps': timestamps,
        'status': status_values,
        'panel_temp': panel_temp,
        'strains': strains,
        'temperatures': temperatures,
    }
