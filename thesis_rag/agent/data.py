"""Reads the CSVs Bridgebot answers from.

The U.S. Grant and Ironton-Russell B27 readings, the saved anomaly windows,
and the construction chart.
"""

from __future__ import annotations

import csv
import re
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from config import REPO_ROOT

GRANT_CSV = REPO_ROOT / "data" / "endpier1" / "dataaaa1.csv"
B27_CSV = REPO_ROOT / "data" / "endpier4" / "B27.csv"
WINDOWS_CSV = REPO_ROOT / "results" / "model_comparison_windows.csv"
CONSTRUCTION_CSV = REPO_ROOT / "results" / "construction_log.csv"

BRIDGE_GRANT = "us_grant"
BRIDGE_B27 = "ironton_b27"
VARIANTS = (
    "lstm_new_threshold",
    "lstm_old_threshold",
    "feedforward",
    "isolation_forest",
)
DEFAULT_VARIANT = "lstm_new_threshold"

# Deck positions T, W, DL, and DU are not confirmed against file columns.
# The one confirmed name is the thesis fault sensor. After 11 June 2007 only
# Grant Strain(5) dips and recovers (minimum 820.73 on 2007-06-19). Section
# 5.1.2's heading calls that sensor "Sensor DU"; the paragraph calls it "Sensor BU".
POSITION_NOTE = (
    "Thesis position labels T, W, DL, DU are not confirmed against file columns; "
    "the agent uses file channel names."
)
GRANT_ALIASES = {
    "Strain(5)": ["Sensor DU", "Sensor BU", "DU", "BU"],
}

_MUX = re.compile(r"^MUX([12])D\(\s*1\s*,\s*(\d+)\s*\)$", re.I)
_SENSOR = re.compile(r"^(Strain|TT)\((\d+)\)$", re.I)
_ARROW = re.compile(r"(\d{4}-\d{2}-\d{2})\s*[→\-]+\s*(\d{4}-\d{2}-\d{2})")


def _mux_name(header: str) -> Optional[str]:
    match = _MUX.match(re.sub(r"\s+", "", header.strip()))
    if not match:
        return None
    mux = int(match.group(1))
    index = int(match.group(2))
    if index < 1 or index > 32:
        return None
    offset = 0 if mux == 1 else 16
    if index <= 16:
        return f"Strain({index + offset})"
    return f"TT({index - 16 + offset})"


def _parse_time(value: str) -> Optional[datetime]:
    text = (value or "").strip()
    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
        "%m/%d/%y %I:%M %p",
        "%m/%d/%Y %I:%M %p",
        "%m/%d/%y %H:%M",
    ):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def parse_day(value: str) -> datetime:
    parsed = _parse_time(value)
    if parsed is None:
        raise ValueError(f"bad date: {value}")
    return parsed


def range_end(value: str) -> datetime:
    """A date with no time includes that whole day."""
    text = value.strip()
    parsed = parse_day(text)
    if len(text) <= 10:
        return parsed.replace(hour=23, minute=59, second=59)
    return parsed


def _float(value: str) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:
        return None
    return number


def _read_series(path: Path, rename_mux: bool) -> Dict[str, List[Tuple[datetime, float]]]:
    series: Dict[str, List[Tuple[datetime, float]]] = {}
    with path.open(newline="", encoding="utf-8", errors="replace") as handle:
        reader = csv.DictReader(handle)
        names = {}
        for column in reader.fieldnames or []:
            if column is None:
                continue
            if re.match(r"^(Strain|TT)\(\d+\)$", column):
                names[column] = column
            elif rename_mux:
                mapped = _mux_name(column)
                if mapped and mapped not in (reader.fieldnames or []):
                    names[column] = mapped
        for row in reader:
            stamp = _parse_time(row.get("TIMESTAMP") or "")
            if stamp is None:
                continue
            for source, name in names.items():
                number = _float(row.get(source) or "")
                if number is None:
                    continue
                series.setdefault(name, []).append((stamp, number))
    for name in series:
        series[name].sort(key=lambda item: item[0])
    return series


@lru_cache(maxsize=1)
def grant_series() -> Dict[str, List[Tuple[datetime, float]]]:
    return _read_series(GRANT_CSV, rename_mux=False)


@lru_cache(maxsize=1)
def b27_series() -> Dict[str, List[Tuple[datetime, float]]]:
    return _read_series(B27_CSV, rename_mux=True)


def list_sensor_records() -> List[Dict[str, Any]]:
    records = []
    for bridge, series, source in (
        (BRIDGE_GRANT, grant_series(), "data/endpier1/dataaaa1.csv"),
        (BRIDGE_B27, b27_series(), "data/endpier4/B27.csv"),
    ):
        for name in sorted(series, key=_sensor_sort):
            kind = "strain" if name.lower().startswith("strain") else "temp"
            aliases = GRANT_ALIASES.get(name, []) if bridge == BRIDGE_GRANT else []
            records.append(
                {
                    "sensor_id": name,
                    "bridge": bridge,
                    "type": kind,
                    "aliases": aliases,
                    "source": source,
                }
            )
    return records


def _sensor_sort(name: str) -> Tuple[int, int]:
    match = _SENSOR.match(name)
    if not match:
        return (2, 0)
    kind = 0 if match.group(1).lower() == "strain" else 1
    return (kind, int(match.group(2)))


def resolve_sensor(sensor_id: str, bridge: Optional[str] = None) -> Dict[str, Any]:
    text = (sensor_id or "").strip()
    # v2: accept the names people and models really write ("U.S. Grant Strain(1)").
    text = re.sub(r"^(u\.?\s?s\.?\s+)?grant(\s+bridge)?[\s:,-]+", "grant ", text, flags=re.I)
    text = re.sub(r"^(ironton[- ]russell|ironton|ironton_b27)(\s+bridge)?(\s+\(?b27\)?)?[\s:,-]+", "b27 ", text, flags=re.I)
    text = re.sub(r"^us_grant[\s:,-]+", "grant ", text, flags=re.I)
    lowered = text.lower()
    chosen = (bridge or "").strip().lower() or None
    if lowered.startswith("b27 "):
        chosen = BRIDGE_B27
        text = text[4:].strip()
        lowered = text.lower()
    elif lowered.startswith("grant "):
        chosen = BRIDGE_GRANT
        text = text[6:].strip()
        lowered = text.lower()
    alias_hits = []
    for name, aliases in GRANT_ALIASES.items():
        labels = {name.lower(), *(alias.lower() for alias in aliases)}
        if lowered in labels:
            alias_hits.append(name)
    if alias_hits and _SENSOR.match(text) is None:
        text = alias_hits[0]
        if chosen is None:
            chosen = BRIDGE_GRANT
    match = _SENSOR.match(text.replace(" ", ""))
    if not match:
        # "Strain (1)" or "strain(1)"
        loose = re.search(r"(strain|tt)\s*\(\s*(\d+)\s*\)", text, re.I)
        if not loose:
            raise ValueError(f"unknown sensor: {sensor_id}")
        text = f"{loose.group(1).title() if loose.group(1).lower() != 'tt' else 'TT'}({int(loose.group(2))})"
    else:
        kind = "TT" if match.group(1).lower() == "tt" else "Strain"
        text = f"{kind}({int(match.group(2))})"
    if chosen in {"b27", "ironton", "ironton-russell", "ironton_b27"}:
        chosen = BRIDGE_B27
    elif chosen in {"grant", "us_grant", "us grant"}:
        chosen = BRIDGE_GRANT
    series_map = {BRIDGE_GRANT: grant_series(), BRIDGE_B27: b27_series()}
    if chosen is None:
        found = [bridge for bridge, series in series_map.items() if text in series]
        if len(found) == 1:
            chosen = found[0]
        elif len(found) > 1:
            raise ValueError(f"{text} is on both bridges; write sensor_id as \"Grant {text}\" or \"B27 {text}\"")
        else:
            raise ValueError(f"{text} is not in the Grant or B27 files")
    if chosen not in series_map or text not in series_map[chosen]:
        raise ValueError(f"{text} is not in {chosen}")
    return {"sensor_id": text, "bridge": chosen, "points": series_map[chosen][text]}


def readings(sensor_id: str, start: str, end: str, resample: str = "1H") -> Dict[str, Any]:
    resolved = resolve_sensor(sensor_id)
    start_t = parse_day(start)
    end_t = range_end(end)
    if end_t < start_t:
        raise ValueError("end is before start")
    points = [(stamp, value) for stamp, value in resolved["points"] if start_t <= stamp <= end_t]
    buckets = _resample(points, resample)
    return {
        "sensor_id": resolved["sensor_id"],
        "bridge": resolved["bridge"],
        "resample": resample,
        "n_raw": len(points),
        "n_returned": len(buckets),
        "downsampled": len(buckets) < len(_bucket(points, resample)),
        "readings": [{"t": stamp.strftime("%Y-%m-%d %H:%M:%S"), "v": round(value, 4)} for stamp, value in buckets],
    }


def _bucket(points: Sequence[Tuple[datetime, float]], rule: str) -> List[Tuple[datetime, float]]:
    if rule not in {"1H", "6H", "1D"}:
        raise ValueError("resample must be 1H, 6H, or 1D")
    hours = {"1H": 1, "6H": 6, "1D": 24}[rule]
    grouped: Dict[datetime, List[float]] = {}
    for stamp, value in points:
        if hours == 24:
            key = stamp.replace(hour=0, minute=0, second=0, microsecond=0)
        else:
            hour = (stamp.hour // hours) * hours
            key = stamp.replace(hour=hour, minute=0, second=0, microsecond=0)
        grouped.setdefault(key, []).append(value)
    return [(key, sum(values) / len(values)) for key, values in sorted(grouped.items())]


def _resample(points: Sequence[Tuple[datetime, float]], rule: str, cap: int = 48) -> List[Tuple[datetime, float]]:
    buckets = _bucket(points, rule)
    if len(buckets) <= cap:
        return buckets
    if cap <= 1:
        return buckets[:1]
    step = (len(buckets) - 1) / (cap - 1)
    picked = []
    for index in range(cap):
        picked.append(buckets[round(index * step)])
    return picked


@lru_cache(maxsize=1)
def window_rows() -> List[Dict[str, str]]:
    with WINDOWS_CSV.open(newline="", encoding="utf-8", errors="replace") as handle:
        rows = [row for row in csv.DictReader(handle) if (row.get("variant") or "") in VARIANTS]
    return rows


def _window_bounds(label: str) -> Tuple[Optional[datetime], Optional[datetime]]:
    match = _ARROW.search(label or "")
    if not match:
        return None, None
    return parse_day(match.group(1)), range_end(match.group(2))


def _overlaps(a_start: datetime, a_end: datetime, b_start: datetime, b_end: datetime) -> bool:
    return a_start <= b_end and b_start <= a_end


def anomaly_windows(
    sensor_id: str,
    start: str,
    end: str,
    variant: str = DEFAULT_VARIANT,
) -> Dict[str, Any]:
    if variant not in VARIANTS:
        raise ValueError(f"variant must be one of {', '.join(VARIANTS)}")
    resolved = resolve_sensor(sensor_id)
    start_t = parse_day(start)
    end_t = range_end(end)
    if resolved["bridge"] != BRIDGE_B27:
        return {
            "sensor_id": resolved["sensor_id"],
            "bridge": resolved["bridge"],
            "variant": variant,
            "windows": [],
            "note": "Saved detector windows cover Ironton-Russell B27 only.",
        }
    matched = []
    for row in window_rows():
        if row.get("sensor") != resolved["sensor_id"] or row.get("variant") != variant:
            continue
        w_start, w_end = _window_bounds(row.get("test_label") or "")
        if w_start is None or not _overlaps(start_t, end_t, w_start, w_end):
            continue
        dates = [part.strip() for part in (row.get("anomaly_dates") or "").split(",") if part.strip()]
        dates = [day for day in dates if start_t.date() <= parse_day(day).date() <= end_t.date()]
        count = int(float(row.get("anomaly_count") or 0))
        threshold = _float(row.get("threshold") or "")
        peak, ratio, peak_note = _peak_ratio(row, threshold)
        matched.append(
            {
                "id": f"{variant}:{resolved['sensor_id']}:w{row.get('window_index')}",
                "window_index": int(row.get("window_index") or 0),
                "test_start": w_start.strftime("%Y-%m-%d"),
                "test_end": w_end.strftime("%Y-%m-%d") if w_end else None,
                "threshold": threshold,
                "anomaly_count": count,
                "anomaly_dates": dates,
                "peak_test_mse": peak,
                "error_threshold_ratio": ratio,
                "peak_note": peak_note,
            }
        )
    matched.sort(key=lambda item: (item["anomaly_count"] == 0, item["test_start"]))
    truncated = len(matched) > 20
    return {
        "sensor_id": resolved["sensor_id"],
        "bridge": resolved["bridge"],
        "variant": variant,
        "windows": matched[:20],
        "truncated": truncated,
        "n_windows": len(matched),
    }


def _peak_ratio(row: Dict[str, str], threshold: Optional[float]) -> Tuple[Optional[float], Optional[float], Optional[str]]:
    """Highest test error in the window, and how many times the threshold it is."""
    peak = _float(row.get("peak_test_mse") or "")
    if peak is None:
        return None, None, "insufficient data"
    if threshold is None or abs(threshold) < 1e-12:
        return round(peak, 6), None, "insufficient data"
    return round(peak, 6), round(peak / threshold, 4), None


def construction_events(start: str, end: str) -> Dict[str, Any]:
    start_t = parse_day(start)
    end_t = range_end(end)
    events = []
    with CONSTRUCTION_CSV.open(newline="", encoding="utf-8", errors="replace") as handle:
        for index, row in enumerate(csv.DictReader(handle), start=1):
            ev_start = parse_day(row["date_start"])
            ev_end = range_end(row["date_end"])
            if not _overlaps(start_t, end_t, ev_start, ev_end):
                continue
            events.append(
                {
                    "id": f"construction-{index}",
                    "start": row["date_start"],
                    "end": row["date_end"],
                    "activity": row.get("event") or "",
                    "side": row.get("side") or "",
                    "channels": row.get("channels_affected") or "",
                    "confidence": row.get("confidence") or "",
                }
            )
    return {
        "events": events,
        "note": "approximate: read from a chart, not an official schedule",
    }


def same_bridge_flags(sensor_id: str, start: str, end: str, variant: str) -> List[str]:
    """Other sensors on the same bridge with a flagged window overlapping the range."""
    resolved = resolve_sensor(sensor_id)
    if resolved["bridge"] != BRIDGE_B27 or variant not in VARIANTS:
        return []
    start_t = parse_day(start)
    end_t = range_end(end)
    others = set()
    for row in window_rows():
        if row.get("variant") != variant or row.get("sensor") == resolved["sensor_id"]:
            continue
        if int(float(row.get("anomaly_count") or 0)) <= 0:
            continue
        w_start, w_end = _window_bounds(row.get("test_label") or "")
        if w_start and w_end and _overlaps(start_t, end_t, w_start, w_end):
            others.add(row["sensor"])
    return sorted(others, key=_sensor_sort)
