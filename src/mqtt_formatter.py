"""
mqtt_formatter.py – Convert Haas MNET data → Ladder99 MQTT JSON format

Ladder99 MQTT Message Structure:
{
  "observation": {
    "time": 1709467120097,          ← unix epoch milliseconds
    "machine": "haas-vf2",          ← machine id
    "name": "state",                ← topic name
    "marker": [{"type":"path","number":1}]
  },
  "state": {
    "time": 2973.9425,              ← machine uptime seconds
    "data": { ... }                 ← topic-specific data
  }
}

Topic grouping (matches Ladder99 Fanuc structure):
  haas/<machine_id>/state       → execution, mode, overrides, alarms, timers
  haas/<machine_id>/production  → program, part_count, timers
  haas/<machine_id>/sweep       → online/healthy status
"""
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional, Any

from src.data_parser import ParsedDataItem


# ── Topic names (Ladder99 compatible) ───────────────────────
TOPIC_STATE      = "state"
TOPIC_PRODUCTION = "production"
TOPIC_SWEEP      = "sweep"

# Maps mtc_id → which topic it belongs to
MTC_ID_TO_TOPIC: Dict[str, str] = {
    "execution":        TOPIC_STATE,
    "controller_mode":  TOPIC_STATE,
    "tool_number":      TOPIC_STATE,
    "execution_time":   TOPIC_STATE,
    "time_remaining":   TOPIC_STATE,

    "program":          TOPIC_PRODUCTION,
    "part_count":       TOPIC_PRODUCTION,
    "part_count_today": TOPIC_PRODUCTION,
}


class MQTTMessageBuilder:
    """
    Accumulates ParsedDataItems per poll cycle.
    Builds grouped Ladder99-format MQTT payloads.

    State topic groups:    execution + mode + tool + timers
    Production topic groups: program + parts + timers
    Sweep topic:           online/healthy (always published)
    """

    def __init__(self, machine_id: str, path_number: int = 1):
        self._machine_id   = machine_id
        self._path_number  = path_number
        self._start_time   = time.monotonic()

        # Accumulators – reset each cycle
        self._state_data:      Dict[str, Any] = {}
        self._production_data: Dict[str, Any] = {}

    # ── Public API ───────────────────────────────────────────
    def ingest(self, item: ParsedDataItem):
        """Feed one parsed data item into the builder."""
        topic = MTC_ID_TO_TOPIC.get(item.mtc_id)
        if topic == TOPIC_STATE:
            self._update_state(item)
        elif topic == TOPIC_PRODUCTION:
            self._update_production(item)

    def build_messages(self) -> List[Dict]:
        """
        Return list of MQTT messages ready to publish.
        Each dict: { "topic": str, "payload": dict, "retain": bool }
        """
        messages = []
        uptime = round(time.monotonic() - self._start_time, 4)
        ts_ms  = _now_ms()

        # ── state topic ──────────────────────────────────────
        if self._state_data:
            messages.append({
                "topic":   f"haas/{self._machine_id}/{TOPIC_STATE}",
                "payload": _wrap(ts_ms, self._machine_id, TOPIC_STATE,
                                 uptime, dict(self._state_data),
                                 self._path_number),
                "retain":  False,
            })

        # ── production topic ─────────────────────────────────
        if self._production_data:
            messages.append({
                "topic":   f"haas/{self._machine_id}/{TOPIC_PRODUCTION}",
                "payload": _wrap(ts_ms, self._machine_id, TOPIC_PRODUCTION,
                                 uptime, dict(self._production_data),
                                 self._path_number),
                "retain":  False,
            })

        # ── sweep topic (always) ─────────────────────────────
        messages.append({
            "topic":   f"haas/{self._machine_id}/{TOPIC_SWEEP}",
            "payload": _wrap(ts_ms, self._machine_id, TOPIC_SWEEP,
                             uptime,
                             {"online": True, "healthy": bool(self._state_data)},
                             None),   # sweep has no marker
            "retain":  True,
        })

        return messages

    def build_offline_sweep(self) -> Dict:
        """Published when machine goes offline / serial disconnected."""
        return {
            "topic":   f"haas/{self._machine_id}/{TOPIC_SWEEP}",
            "payload": _wrap(_now_ms(), self._machine_id, TOPIC_SWEEP,
                             round(time.monotonic() - self._start_time, 4),
                             {"online": False, "healthy": False},
                             None),
            "retain":  True,
        }

    def reset(self):
        """Clear accumulators for next poll cycle."""
        self._state_data.clear()
        self._production_data.clear()

    # ── Private builders ─────────────────────────────────────
    def _update_state(self, item: ParsedDataItem):
        """
        Map ParsedDataItem → Ladder99 state.data fields

        Ladder99 state.data shape (from mqtt_output.txt):
        {
          "aut": 3, "run": 0, "motion": 0, "emergency": 1, "alarm": 1,
          "timers": {"poweron_min":..., "operating_min":..., "cutting_min":...},
          "override": {"feed":185, "rapid":3, "spindle":100},
          "modal": {"m1":0, "m2":0, "m3":0, "t":0}
        }
        """
        mid = item.mtc_id

        if mid == "execution":
            # Map MTConnect execution → Ladder99 aut/run codes
            aut, run = _execution_to_codes(item.value)
            self._state_data["aut"] = aut
            self._state_data["run"] = run
            self._state_data["execution"] = item.value   # keep human-readable too

        elif mid == "controller_mode":
            self._state_data["mode"] = item.value

        elif mid == "tool_number":
            modal = self._state_data.setdefault("modal", {})
            try:
                modal["t"] = int(item.value)
            except ValueError:
                modal["t"] = 0

        elif mid == "execution_time":
            timers = self._state_data.setdefault("timers", {})
            timers["cycle_time_s"] = item.value

        elif mid == "time_remaining":
            timers = self._state_data.setdefault("timers", {})
            timers["remaining_s"] = item.value

    def _update_production(self, item: ParsedDataItem):
        """
        Ladder99 production.data shape:
        {
          "program": {"name":"O1112","number":1112},
          "pieces": {"produced":571,"produced_life":0,"remaining":0},
          "timers": {"cycle_time_ms":0}
        }
        """
        mid = item.mtc_id

        if mid == "program":
            prog = self._production_data.setdefault("program", {})
            prog["name"] = item.value
            # Extract numeric part e.g. "O1234" → 1234
            try:
                prog["number"] = int(item.value.lstrip("Oo"))
            except ValueError:
                prog["number"] = 0

        elif mid == "part_count":
            pieces = self._production_data.setdefault("pieces", {})
            try:
                pieces["produced_life"] = int(item.value)
            except ValueError:
                pass

        elif mid == "part_count_today":
            pieces = self._production_data.setdefault("pieces", {})
            try:
                pieces["produced"] = int(item.value)
            except ValueError:
                pass


# ── Helpers ──────────────────────────────────────────────────

def _wrap(
    ts_ms:       int,
    machine_id:  str,
    name:        str,
    uptime:      float,
    data:        dict,
    path_number: Optional[int],
) -> dict:
    """Build the Ladder99 observation envelope."""
    marker = [{"type": "path", "number": path_number}] if path_number else None
    return {
        "observation": {
            "time":    ts_ms,
            "machine": machine_id,
            "name":    name,
            "marker":  marker,
        },
        "state": {
            "time": uptime,
            "data": data,
        },
    }


def _now_ms() -> int:
    """Current UTC time in milliseconds."""
    return int(datetime.now(timezone.utc).timestamp() * 1000)


def _execution_to_codes(execution: str):
    """
    Map MTConnect execution value → Ladder99 aut/run codes
    (matches Fanuc FOCAS aut/run numeric codes for dashboard compatibility)
    """
    TABLE = {
        # execution     aut  run
        "ACTIVE":       (3,  1),
        "READY":        (3,  0),
        "INTERRUPTED":  (3,  2),
        "FEED_HOLD":    (3,  2),
        "STOPPED":      (1,  0),
        "PROGRAM_STOPPED": (1, 0),
        "PROGRAM_COMPLETED":(1, 0),
        "OPTIONAL_STOP":(1,  0),
    }
    return TABLE.get(execution.upper(), (0, 0))
