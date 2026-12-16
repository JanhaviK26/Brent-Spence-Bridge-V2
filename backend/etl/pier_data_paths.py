"""CSV paths for monitor pier plot data (relative to project data/ root)."""

import os
from typing import Dict, List, Optional

# Each pier id tries candidates in order (subfolder first, then data/ root).
# Extra CR1000XESeries tables in data/ map onto Monitor pages that previously
# reused End Pier 1 (pier=1) and therefore never showed their own files.
PIER_DATA_FILES: Dict[int, List[str]] = {
    1: [
        os.path.join('endpier1', 'dataaaa1.csv'),
        os.path.join('endpier1', 'M16.csv'),
    ],
    2: [
        os.path.join('pier2', 'CR1000XESeries_TableL1 (1).csv'),
        'CR1000XESeries_TableL1 (1).csv',
    ],
    4: [os.path.join('endpier4', 'B27.csv')],
    5: ['CR1000XESeries_TableW1.csv'],
    6: ['CR1000XESeries_Table1.csv'],
    21: [
        'CR1000XESeries_TableR1.csv',
        'CR1000XESeries_TableR1_cleaned.csv',
    ],
    31: ['CR1000XESeries_TableC1.csv'],
    32: ['CR1000XESeries_TableD1.csv'],
}

# Locations whose readings come from another bridge. Monitor shows this name.
PIER_SOURCE_BRIDGE: Dict[int, str] = {
    1: 'U.S. Grant Bridge',
    4: 'Ironton-Russell Bridge (B27)',
}

# Strain gauge slots returned by /plot-data for each pier.
PIER_STRAIN_SLOT_COUNT: Dict[int, int] = {
    1: 12,
    2: 17,
    4: 30,
    5: 17,
    6: 17,
    21: 17,
    31: 17,
    32: 17,
}


def _data_root(data_dir: Optional[str] = None) -> str:
    if data_dir:
        return data_dir
    return os.environ.get('DATA_DIR') or os.path.abspath(
        os.path.join(os.path.dirname(__file__), '..', '..', 'data'),
    )


def resolve_pier_csv_path(pier_num: int, data_dir: Optional[str] = None) -> Optional[str]:
    """Absolute path to pier CSV if configured and present."""
    root = _data_root(data_dir)
    for rel in PIER_DATA_FILES.get(int(pier_num), []):
        path = os.path.join(root, rel)
        if os.path.exists(path):
            return path
        basename = os.path.basename(rel)
        if basename != rel:
            fallback = os.path.join(root, basename)
            if os.path.exists(fallback):
                return fallback
    return None


def pier_strain_slot_count(pier_num: int) -> int:
    return PIER_STRAIN_SLOT_COUNT.get(int(pier_num), 17)
