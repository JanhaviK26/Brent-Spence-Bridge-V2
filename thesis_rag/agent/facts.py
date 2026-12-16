"""Plain sentences about saved data, written by code. No model touches these."""
from __future__ import annotations

import calendar
import re
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

BRIDGES = {"ironton_b27": "B27", "us_grant": "U.S. Grant"}
DETECTORS = {"lstm_new_threshold": "LSTM detector", "lstm_old_threshold": "LSTM detector with the old threshold",
             "feedforward": "feedforward detector", "isolation_forest": "isolation forest detector"}
_MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
_MONTHS.update({m.lower(): i for i, m in enumerate(calendar.month_abbr) if m})
_M = "(" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\.?"
_D = r"(\d{1,2})(?:st|nd|rd|th)?"
_SENSOR = re.compile(r"\b(strain|tt)\s*\(?\s*(\d{1,2})\s*\)?", re.I)


def _day(y: Any, m: Any, d: Any) -> Optional[str]:
    try:
        return date(int(y), int(m), int(d)).isoformat()
    except ValueError:
        return None


def dates_in(text: str) -> Optional[Tuple[str, str]]:
    """Start and end when the question states them plainly, else None."""
    t = text.lower()
    m = re.search(rf"\b{_D}\s*(?:to|and|-|–|until)\s*{_D}\s+{_M}\s+(\d{{4}})", t)
    if m:
        pair = _day(m[4], _MONTHS[m[3]], m[1]), _day(m[4], _MONTHS[m[3]], m[2])
        return pair if all(pair) else None  # type: ignore[return-value]
    days = [x for x in re.findall(r"\b\d{4}-\d{2}-\d{2}\b", t)]
    days += [x for x in (_day(g[2], _MONTHS[g[1]], g[0]) for g in re.findall(rf"\b{_D}\s+{_M}\s+(\d{{4}})", t)) if x]
    days += [x for x in (_day(g[2], _MONTHS[g[0]], g[1]) for g in re.findall(rf"\b{_M}\s+{_D},?\s+(\d{{4}})", t)) if x]
    if days:
        return min(days), max(days)
    named = re.findall(rf"\b{_M}\b", t)
    months = re.findall(rf"\b{_M},?\s+(\d{{4}})\b", t)
    partial = re.search(r"\b(first|last|early|late|mid|middle|half|week|weekend|since|before|after|until)\b", t)
    if len(months) == 1 and len(named) == 1 and not partial:
        y, m_ = int(months[0][1]), _MONTHS[months[0][0]]
        return f"{y}-{m_:02d}-01", f"{y}-{m_:02d}-{calendar.monthrange(y, m_)[1]:02d}"
    return None


def sensors_in(text: str) -> Tuple[List[str], bool]:
    """Sensors named in the question, and whether the bridge is clear."""
    found = sorted({(k.lower(), int(n)) for k, n in _SENSOR.findall(text)})
    names = [f"{'TT' if k == 'tt' else 'Strain'}({n})" for k, n in found]
    low = text.lower()
    grant, b27 = "grant" in low, "b27" in low or "ironton" in low
    if grant == b27:
        return names, False
    return [f"{'Grant' if grant else 'B27'} {n}" for n in names], True


def _period(a: Dict[str, Any]) -> str:
    return f"on {a['start']}" if a["start"] == a["end"] else f"from {a['start']} to {a['end']}"


def _who(r: Dict[str, Any]) -> str:
    return f"{BRIDGES.get(r.get('bridge'), '')} {r.get('sensor_id')}".strip()


def sentence(tool: str, args: Dict[str, Any], r: Dict[str, Any]) -> str:
    if r.get("error"):
        return f"I couldn't look that up: {r['error']}"
    if tool == "get_anomalies":
        who, det = _who(r), DETECTORS.get(r.get("variant"), "detector")
        if r.get("bridge") == "us_grant":
            return f"There are no saved detector results for {who}. They cover B27 only."
        if not r.get("windows"):
            return f"There are no saved {det} results for {who} {_period(args)}, so I can't say whether it was flagged."
        days = r["flagged_dates"]
        if not days:
            return f"{who} was not flagged {_period(args)} by the {det}, in the periods it scored."
        text = f"{who} was flagged on {len(days)} day{'s' if len(days) > 1 else ''} {_period(args)} by the {det}: {', '.join(days)}."
        peaks = [w["error_threshold_ratio"] for w in r["windows"] if w.get("error_threshold_ratio") and any(d in days for d in w.get("anomaly_dates") or [])]
        return text + (f" At its peak, the error was {max(peaks):.2f} times the threshold." if peaks else "")
    if tool == "get_construction_events":
        events = r.get("events") or []
        if not events:
            return f"The construction log has no construction events {_period(args)}."
        return (f"Construction {_period(args)}: " + "; ".join(f"{e['activity']} ({e['start']} to {e['end']})" for e in events)
                + ". These dates are approximate: they were read from a chart, not an official schedule.")
    if tool == "get_readings":
        s = r.get("summary") or {}
        if not s.get("count"):
            return f"There are no stored readings for {_who(r)} {_period(args)}."
        text = (f"{_who(r)} {_period(args)}: average {s['mean']}, lowest {s['lowest']['value']} at {s['lowest']['time'][:16]}, "
                f"highest {s['highest']['value']} at {s['highest']['time'][:16]}, from {s['count']} readings.")
        rows = r.get("readings") or []
        if r.get("resample") == "1D" and 1 < len(rows) <= 14:
            text += " Daily averages: " + ", ".join(f"{x['t'][:10]}: {x['v']}" for x in rows) + "."
        return text
    if tool == "risk_score":
        if r.get("score") is None:
            return f"There isn't enough saved data for a risk level for {_who(r)} {_period(args)}."
        return (f"The rule-based risk level for {_who(r)} {_period(args)} is {r['level']} (score {r['score']} out of 1). "
                f"This comes from saved detector results and is not an engineering assessment.")
    if tool == "list_sensors":
        parts = [f"{BRIDGES.get(b, b)}: {', '.join(n)}" for b, n in r["sensors_by_bridge"].items()]
        return "Sensors with stored readings. " + ". ".join(parts) + "."
    return ""
