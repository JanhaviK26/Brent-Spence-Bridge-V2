"""
MUX multiplexer column mapping (ETL).

Raw logger exports use MUX1D / MUX2D matrix-style headers. This module renames
them to the canonical names used by the app and database:

  MUX1D (first multiplexer)
    MUX1D(1, 1)  .. MUX1D(1, 16)  -> Strain(1)  .. Strain(16)
    MUX1D(1, 17) .. MUX1D(1, 32)  -> TT(1)      .. TT(16)

  MUX2D (second multiplexer, same layout)
    MUX2D(1, 1)  .. MUX2D(1, 16)  -> Strain(17) .. Strain(32)
    MUX2D(1, 17) .. MUX2D(1, 32)  -> TT(17)     .. TT(32)

Spacing and casing in source headers are ignored when matching
(e.g. "MUX1D (1, 1)" and "mux1d(1,1)" both map correctly).
"""

import re
from typing import Dict, Optional

import pandas as pd

_MUX_PATTERN = re.compile(
    r'^MUX([12])D\s*\(\s*1\s*,\s*(\d+)\s*\)$',
    re.IGNORECASE,
)


def _normalize_header(name: str) -> str:
    return re.sub(r'\s+', '', str(name).strip())


def mux_index_to_standard(mux_num: int, col_index: int) -> Optional[str]:
    """Map MUX channel index to Strain(n) or TT(n). Returns None if out of range."""
    if col_index < 1 or col_index > 32:
        return None
    strain_offset = 0 if mux_num == 1 else 16
    if col_index <= 16:
        return f'Strain({col_index + strain_offset})'
    temp_index = col_index - 16
    temp_offset = 0 if mux_num == 1 else 16
    return f'TT({temp_index + temp_offset})'


def build_mux_rename_map(columns) -> Dict[str, str]:
    """
    Build {original_column_name: canonical_name} for every MUX column present.
    """
    rename: Dict[str, str] = {}
    for col in columns:
        normalized = _normalize_header(col)
        match = _MUX_PATTERN.match(normalized)
        if not match:
            continue
        mux_num = int(match.group(1))
        col_index = int(match.group(2))
        target = mux_index_to_standard(mux_num, col_index)
        if target:
            rename[col] = target
    return rename


def apply_mux_column_mapping(df: pd.DataFrame) -> pd.DataFrame:
    """
    Rename MUX1D/MUX2D columns to Strain(n) / TT(n). Non-MUX columns are unchanged.
  If a target name already exists, the MUX column is not renamed (avoids overwrite).
    """
    rename = build_mux_rename_map(df.columns)
    if not rename:
        return df

    existing = set(df.columns)
    safe_rename = {
        src: dst for src, dst in rename.items()
        if dst not in existing or src == dst
    }
    if not safe_rename:
        return df

    out = df.rename(columns=safe_rename)
    return out


def has_mux_columns(columns) -> bool:
    return bool(build_mux_rename_map(columns))


def _strip_column_name(name: str) -> str:
    return str(name).strip().lstrip('\ufeff')


def apply_record_no_alias(df: pd.DataFrame) -> pd.DataFrame:
    """Map RECORD / RECORD NO (legacy) to canonical Record no."""
    if 'Record no' in df.columns:
        return df
    for col in df.columns:
        normalized = re.sub(r'\s+', ' ', _strip_column_name(col)).upper()
        if normalized in ('RECORD', 'RECORD NO', 'RECORDNO'):
            return df.rename(columns={col: 'Record no'})
    return df


_VW_TEMP_PATTERN = re.compile(r'^VW_Temp\s*\(\s*(\d+)\s*\)$', re.IGNORECASE)


def apply_ironton_column_mapping(df: pd.DataFrame) -> pd.DataFrame:
    """
    Map IrontonNew_Pier2-style headers to Strain(n) / TT(n):
      KP*_raw (file order, excluding tilt/open) -> Strain(1)..
      VW_Temp(n) -> TT(n)
    """
    rename: Dict[str, str] = {}
    strain_i = 1
    for col in df.columns:
        name = str(col)
        if name in ('KPTTilt_raw', 'Open_raw_1') or name.endswith('Tilt_raw'):
            continue
        if name.endswith('_raw') and name.startswith('KP'):
            target = f'Strain({strain_i})'
            if target not in df.columns:
                rename[col] = target
            strain_i += 1
            continue
        match = _VW_TEMP_PATTERN.match(_normalize_header(name))
        if match:
            target = f'TT({int(match.group(1))})'
            if target not in df.columns:
                rename[col] = target
    if not rename:
        return df
    return df.rename(columns=rename)


def normalize_logger_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    """Strip column names; RECORD -> Record no; MUX or Ironton KP/VW -> Strain/TT."""
    out = df.copy()
    out.columns = [_strip_column_name(col) for col in out.columns]
    out = apply_record_no_alias(out)
    if has_mux_columns(out.columns):
        out = apply_mux_column_mapping(out)
    else:
        out = apply_ironton_column_mapping(out)
    return out
