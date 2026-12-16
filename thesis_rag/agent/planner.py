"""Bridgebot: plan once, run the tools in code, answer once.

The model first fills a fixed JSON plan naming every tool it needs, so there
are at most two model calls and no loop. Code reads plain dates and sensor names from
the question and writes every sentence about saved data (agent/facts.py). The
model writes only explanations of thesis passages.
"""
from __future__ import annotations

import json
import time
import urllib.request
from typing import Any, Dict, List, Optional

from config import AGENT_MODEL, AGENT_NUM_CTX, OLLAMA_BASE_URL, WRITER_MODEL
from agent.data import parse_day, range_end, resolve_sensor
from agent.tools import call_tool
from agent.facts import dates_in, sensors_in, sentence

TOOLS = ["search_thesis", "get_anomalies", "get_readings", "risk_score", "get_construction_events", "list_sensors"]
VARIANTS = ["lstm_new_threshold", "lstm_old_threshold", "feedforward", "isolation_forest"]
PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "in_scope": {"type": "boolean"},
        "tools": {"type": "array", "items": {"type": "string", "enum": TOOLS}},
        "sensor_id": {"type": "string"},
        "start": {"type": "string"},
        "end": {"type": "string"},
        "variant": {"type": "string", "enum": VARIANTS},
        "thesis_query": {"type": "string"},
    },
    "required": ["in_scope", "tools", "sensor_id", "start", "end", "variant", "thesis_query"],
}
PLAN_PROMPT = """You plan lookups for a bridge-monitoring assistant. Return JSON only. Do not answer the question.

in_scope: false when the question is not about this thesis, its sensors, its hardware, its methods, or these two bridges.
tools: every lookup the question needs. Many questions have two parts and need two tools.
- search_thesis: methods, models, hardware, definitions, reasons, conclusions, "what does the thesis say".
- get_anomalies: was a sensor flagged, which dates, anomalies, saved detector windows, error ratio.
- get_readings: measured strain or temperature values, averages, highest or lowest.
- risk_score: risk level of a sensor.
- get_construction_events: building work, segments, falsework, site activity.
- list_sensors: which sensors exist.
sensor_id: "B27 Strain(4)" or "Grant TT(2)". Empty when no sensor is named.
start, end: YYYY-MM-DD. A month means its first to last day. Empty when no date is given.
variant: lstm_new_threshold unless the question names another detector.
thesis_query: short search words when search_thesis is used, else empty.

Example: "Was B27 Strain(4) flagged in April 2016, and what work was under way?"
{"in_scope": true, "tools": ["get_anomalies", "get_construction_events"], "sensor_id": "B27 Strain(4)", "start": "2016-04-01", "end": "2016-04-30", "variant": "lstm_new_threshold", "thesis_query": ""}
Example: "How does a thermistor work in these gauges?"
{"in_scope": true, "tools": ["search_thesis"], "sensor_id": "", "start": "", "end": "", "variant": "lstm_new_threshold", "thesis_query": "thermistor in strain gauge"}
Example: "Who won the tennis final?"
{"in_scope": false, "tools": [], "sensor_id": "", "start": "", "end": "", "variant": "lstm_new_threshold", "thesis_query": ""}"""
ANSWER_PROMPT = """You are Bridgebot. Answer using only the thesis passages below, in plain language.
Give the direct answer first, then the reasons, parts or steps the passages state for it.
Copy numbers exactly. Never calculate or invent one.
Answer only the part of the question that is about the thesis, methods or hardware. Do not say whether a sensor was flagged.
If the passages do not contain the answer, say "I don't know"."""
DECLINE = "I don't know. I can only answer questions about the bridge-monitoring thesis, its sensors, saved anomaly results, and the construction log."


def _chat(messages: List[Dict[str, str]], schema: Optional[dict] = None, model: Optional[str] = None) -> Dict[str, Any]:
    body: Dict[str, Any] = {
        "model": model or AGENT_MODEL, "stream": False, "messages": messages, "keep_alive": "30m",
        "options": {"temperature": 0, "seed": 0, "num_ctx": AGENT_NUM_CTX, "num_predict": 600},
    }
    if schema:
        body["format"] = schema
    request = urllib.request.Request(
        OLLAMA_BASE_URL.rstrip("/") + "/api/chat", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=180) as response:
        return json.loads(response.read().decode())


def _summary(sensor_id: str, start: str, end: str) -> Dict[str, Any]:
    """Averages and extremes come from code, never from the model."""
    resolved = resolve_sensor(sensor_id)
    first, last = parse_day(start), range_end(end)
    points = [(t, v) for t, v in resolved["points"] if first <= t <= last]
    if not points:
        return {"count": 0}
    low, high = min(points, key=lambda p: p[1]), max(points, key=lambda p: p[1])
    return {"count": len(points), "mean": round(sum(v for _, v in points) / len(points), 4),
            "lowest": {"time": str(low[0]), "value": round(low[1], 4)}, "highest": {"time": str(high[0]), "value": round(high[1], 4)}}


def _run(name: str, plan: Dict[str, Any], question: str) -> tuple:
    dates = {"start": plan["start"], "end": plan["end"] or plan["start"]}
    sensor = {"sensor_id": plan["sensor_id"], **dates}
    if name == "search_thesis":
        args: Dict[str, Any] = {"query": plan["thesis_query"] or question, "k": 5}
    elif name == "get_construction_events":
        args = dates
    elif name == "list_sensors":
        args = {}
    elif name == "get_readings":
        args = {**sensor, "resample": "1H"}
        try:
            if (range_end(args["end"]) - parse_day(args["start"])).days >= 2:
                args["resample"] = "1D"
        except ValueError:
            pass
    else:
        args = {**sensor, "variant": plan["variant"]}
    if name != "search_thesis" and "start" in args and not args["start"]:
        return args, {"error": "The question needs a date or a month."}
    if "sensor_id" in args and not args["sensor_id"]:
        return args, {"error": "The question needs a sensor, for example B27 Strain(3)."}
    result = call_tool(name, args)
    if name == "get_readings" and "error" not in result:
        result["summary"] = _summary(**{k: args[k] for k in ("sensor_id", "start", "end")})
    if name == "get_anomalies" and "windows" in result:
        # Windows overlap the period; keep only flagged days inside it.
        days = sorted({d for w in result["windows"] for d in (w.get("anomaly_dates") or []) if args["start"] <= d[:10] <= args["end"]})
        result = {"flagged_dates": days, **result}
    if name == "list_sensors" and "sensors" in result:
        names: Dict[str, List[str]] = {}
        for row in result["sensors"]:
            names.setdefault(row["bridge"], []).append(row["sensor_id"])
        result = {"sensors_by_bridge": names, "note": result.get("note")}
    return args, result


def run_planner(question: str, history: Optional[List[Dict[str, str]]] = None) -> Dict[str, Any]:
    started = time.perf_counter()
    question = (question or "").strip()
    trace: List[Dict[str, Any]] = []
    tokens = {"in": 0, "out": 0}
    sources: List[str] = []

    def finish(answer: str, error: Optional[str] = None) -> Dict[str, Any]:
        return {"question": question, "answer": answer, "error": error, "trace": trace, "sources": sources, "tokens": tokens,
                "steps": sum(t["kind"] == "model" for t in trace), "hit_max_steps": False,
                "latency_s": round(time.perf_counter() - started, 3), "model": AGENT_MODEL, "writer_model": WRITER_MODEL}

    def ask(step: str, messages, schema=None, model=None) -> str:
        t = time.perf_counter()
        payload = _chat(messages, schema, model)
        tokens["in"] += payload.get("prompt_eval_count") or 0
        tokens["out"] += payload.get("eval_count") or 0
        trace.append({"kind": "model", "step": step, "latency_s": round(time.perf_counter() - t, 3)})
        return (payload.get("message") or {}).get("content") or ""

    context = ""
    if history:
        context = "Earlier turns, only to resolve words like \"it\" or \"that month\":\n" + "\n".join(
            f"{turn['role']}: {turn['content'][:300]}" for turn in history[-4:]) + "\n\n"
    try:
        plan = json.loads(ask("plan", [{"role": "system", "content": PLAN_PROMPT}, {"role": "user", "content": f"{context}Question: {question}"}], PLAN_SCHEMA))
    except Exception as exc:
        return finish("", f"planning failed: {exc}")
    trace[-1]["plan"] = plan
    stated = dates_in(question)
    if stated:
        plan["start"], plan["end"] = stated
    chosen = set(plan.get("tools", []))
    needs_sensor = {"get_anomalies", "get_readings", "risk_score"}
    named, bridge_clear = sensors_in(question)
    if named and "risk" in question.lower():
        chosen.add("risk_score")
    if named and not bridge_clear and not history and chosen & needs_sensor:
        return finish(f"Which bridge do you mean for {', '.join(named)}: B27 (Ironton-Russell) or U.S. Grant? Both have sensors with these numbers.")
    sensors = named[:4] if named and bridge_clear else [plan.get("sensor_id") or ""]
    plan["sensor_id"] = sensors[0]
    if chosen & needs_sensor and not plan["sensor_id"] and not plan["start"]:
        # No sensor and no date: this is a question about the method, not the data.
        chosen = (chosen - needs_sensor) | {"search_thesis"}
    names = [n for n in TOOLS if n in chosen]
    if not plan.get("in_scope") or not names:
        return finish(DECLINE)
    results = {}
    for name in names:
        for sensor in sensors if name in needs_sensor else sensors[:1]:
            t = time.perf_counter()
            args, result = _run(name, {**plan, "sensor_id": sensor}, question)
            trace.append({"kind": "tool", "tool": name, "arguments": args, "result": result, "error": result.get("error"), "latency_s": round(time.perf_counter() - t, 3)})
            results[name] = result
            if name == "search_thesis":
                sources.extend(dict.fromkeys(p["heading"] for p in result.get("passages", []) if p.get("heading")))
    parts = [sentence(t["tool"], t["arguments"], t["result"]) for t in trace if t["kind"] == "tool" and t["tool"] != "search_thesis"]
    if "search_thesis" in results:
        passages = results["search_thesis"].get("passages")
        if not passages:
            parts.append("I couldn't search the thesis just now.")
        else:
            notes = "\n\n".join(f"[{p['heading']}]\n{p['text']}" for p in passages)
            try:
                text = ask("answer", [{"role": "system", "content": ANSWER_PROMPT},
                                      {"role": "user", "content": f"{context}Thesis passages:\n{notes}\n\nQuestion: {question}"}], model=WRITER_MODEL).strip()
                trace[-1]["text"] = text
            except Exception as exc:
                return finish("", f"answering failed: {exc}")
            parts.append(("From the thesis: " if parts else "") + (text or "I don't know."))
    return finish("\n\n".join(p for p in parts if p))
