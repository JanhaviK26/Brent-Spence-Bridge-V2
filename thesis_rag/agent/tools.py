"""Read-only tools. Arguments are validated. Results are compact JSON.

The anomaly tools read saved detector outputs. They do not run a model.
"""

from __future__ import annotations

from typing import Any, Dict

from config import RISK_HIGH, RISK_MEDIUM, RISK_WEIGHTS

from agent.data import (
    BRIDGE_B27,
    DEFAULT_VARIANT,
    POSITION_NOTE,
    VARIANTS,
    anomaly_windows,
    construction_events,
    list_sensor_records,
    readings,
    resolve_sensor,
    same_bridge_flags,
)

_RESAMPLE = {"1H", "6H", "1D"}


def _fail(message: str) -> Dict[str, Any]:
    return {"error": message}


def list_sensors() -> Dict[str, Any]:
    """Sensor ids in the Grant and B27 reading files."""
    records = [
        {
            "sensor_id": row["sensor_id"],
            "bridge": row["bridge"],
            "type": row["type"],
            "aliases": row["aliases"],
        }
        for row in list_sensor_records()
    ]
    return {"n": len(records), "note": POSITION_NOTE, "sensors": records}


def get_readings(sensor_id: str, start: str, end: str, resample: str = "1H") -> Dict[str, Any]:
    """Hourly (or coarser) means of stored readings. At most 48 points."""
    if resample not in _RESAMPLE:
        return _fail("resample must be 1H, 6H, or 1D")
    try:
        return readings(sensor_id, start, end, resample)
    except ValueError as exc:
        return _fail(str(exc))


def get_anomalies(
    sensor_id: str,
    start: str,
    end: str,
    variant: str = DEFAULT_VARIANT,
) -> Dict[str, Any]:
    """Flagged windows from the saved comparison table.

    Grant has readings but no saved windows.
    """
    if variant not in VARIANTS:
        return _fail(f"variant must be one of {', '.join(VARIANTS)}")
    try:
        return anomaly_windows(sensor_id, start, end, variant)
    except ValueError as exc:
        return _fail(str(exc))


def get_construction_events(start: str, end: str) -> Dict[str, Any]:
    """Chart activities overlapping the range. Always marked approximate."""
    try:
        return construction_events(start, end)
    except ValueError as exc:
        return _fail(str(exc))


def search_thesis(query: str, k: int = 5) -> Dict[str, Any]:
    """The thesis chunks that best match the query, with their headings."""
    text = (query or "").strip()
    if not text:
        return _fail("query is empty")
    from search import search

    return {"k": k, "passages": search(text, k)}


def risk_score(sensor_id: str, start: str, end: str, variant: str = DEFAULT_VARIANT) -> Dict[str, Any]:
    """Rule-based level from saved windows. Not a trained model.

    Combines error/threshold ratio, how many windows were flagged,
    how many other sensors on the same bridge were flagged, and whether
    a construction-chart event overlaps. Missing pieces are
    "insufficient data" and are left out of the average.
    """
    if variant not in VARIANTS:
        return _fail(f"variant must be one of {', '.join(VARIANTS)}")
    try:
        windows = anomaly_windows(sensor_id, start, end, variant)
        resolve_sensor(sensor_id)
    except ValueError as exc:
        return _fail(str(exc))
    if windows.get("note") and not windows.get("windows"):
        return {
            "sensor_id": windows.get("sensor_id"),
            "bridge": windows.get("bridge"),
            "variant": variant,
            "level": "insufficient data",
            "reason": windows["note"],
            "components": {
                "ratio": "insufficient data",
                "persistence": "insufficient data",
                "neighbors": "insufficient data",
                "construction": "insufficient data",
            },
        }
    flagged = [row for row in windows.get("windows") or [] if (row.get("anomaly_count") or 0) > 0]
    ratios = [row["error_threshold_ratio"] for row in flagged if isinstance(row.get("error_threshold_ratio"), (int, float))]
    if ratios:
        ratio_value = max(ratios)
        ratio_score = min(ratio_value, 3.0) / 3.0
    else:
        ratio_value = None
        ratio_score = None
    persistence_n = len(flagged)
    persistence_score = min(persistence_n, 4) / 4
    try:
        neighbors = same_bridge_flags(sensor_id, start, end, variant)
    except ValueError:
        neighbors = []
    neighbor_score = min(len(neighbors), 3) / 3
    construction_overlap = False
    construction_note = "approximate: read from a chart, not an official schedule"
    if windows.get("bridge") == BRIDGE_B27 and flagged:
        try:
            events = construction_events(start, end).get("events") or []
        except ValueError:
            events = []
        construction_overlap = bool(events)
        construction_score = 1.0 if construction_overlap else 0.0
    elif windows.get("bridge") != BRIDGE_B27:
        construction_score = None
    else:
        construction_score = 0.0
    parts = {
        "ratio": ratio_score,
        "persistence": persistence_score,
        "neighbors": neighbor_score,
        "construction": construction_score,
    }
    weighted = []
    weight_sum = 0.0
    for name, score in parts.items():
        if score is None:
            continue
        weight = RISK_WEIGHTS[name]
        weighted.append(score * weight)
        weight_sum += weight
    if weight_sum == 0:
        level = "insufficient data"
        score_value = None
    else:
        score_value = sum(weighted) / weight_sum
        if score_value >= RISK_HIGH:
            level = "high"
        elif score_value >= RISK_MEDIUM:
            level = "medium"
        else:
            level = "low"
    reason = _reason(level, persistence_n, ratio_value, neighbors, construction_overlap, construction_note)
    return {
        "sensor_id": windows.get("sensor_id"),
        "bridge": windows.get("bridge"),
        "variant": variant,
        "level": level,
        "score": None if score_value is None else round(score_value, 3),
        "components": {
            "ratio": "insufficient data" if ratio_value is None else round(ratio_value, 4),
            "persistence_windows": persistence_n,
            "neighbors": neighbors,
            "neighbor_count": len(neighbors),
            "construction_overlap": construction_overlap if construction_score is not None else "insufficient data",
        },
        "weights": RISK_WEIGHTS,
        "reason": reason,
        "construction_note": construction_note,
    }


def _reason(level, persistence_n, ratio_value, neighbors, overlap, note) -> str:
    bits = [f"Rule-based level is {level}."]
    bits.append(f"{persistence_n} flagged windows in range.")
    if ratio_value is None:
        bits.append("Error/threshold ratio is insufficient data.")
    else:
        bits.append(f"Peak error/threshold ratio is {ratio_value:.3f}.")
    bits.append(f"{len(neighbors)} other sensors on this bridge were flagged in the same range.")
    if overlap:
        bits.append(f"A construction event overlaps this range ({note}).")
    else:
        bits.append("No construction event overlaps this range.")
    return " ".join(bits)


TOOL_FNS = {
    "list_sensors": list_sensors,
    "get_readings": get_readings,
    "get_anomalies": get_anomalies,
    "get_construction_events": get_construction_events,
    "search_thesis": search_thesis,
    "risk_score": risk_score,
}


def call_tool(name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    fn = TOOL_FNS.get(name)
    if fn is None:
        return _fail(f"unknown tool: {name}")
    if not isinstance(arguments, dict):
        return _fail("arguments must be an object")
    try:
        return fn(**arguments)
    except TypeError as exc:
        return _fail(f"invalid arguments: {exc}")
    except Exception as exc:  # one bad tool call should not end the whole run
        return _fail(f"{name} failed: {type(exc).__name__}: {exc}")
