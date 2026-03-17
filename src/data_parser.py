"""
data_parser.py – Parse raw Haas MNET Q-command responses
Maps raw text → structured dict → MTConnect DataItem names

Haas Q-command response format examples:
  Q100  → "PROGRAM, O1234, ;"
  Q101  → "EXECUTION, ACTIVE, ;"  or "EXECUTION, STOPPED, ;"
  Q104  → "MODE, AUTO, ;"
  Q200  → "TOOL, 5, ;"
  Q300  → "PARTS, 42, ;"
  Q301  → "PARTS TODAY, 10, ;"
  Q500  → "STATUS, ACTIVE, 42, T5 ;"   (combined)
"""
import re
from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple


# ── MTConnect DataItem ID mappings ───────────────────────────
# Maps (command, field_index) → (mtc_id, mtc_category)
# category: sample | event | condition
Q_MAP: Dict[str, Dict] = {
    "Q100": {
        "mtc_id":       "program",
        "mtc_category": "event",
        "parse":        "field_1",      # "O1234" → "O1234"
    },
    "Q101": {
        "mtc_id":       "execution",
        "mtc_category": "event",
        "parse":        "execution",    # maps HAAS → MTConnect vocab
    },
    "Q104": {
        "mtc_id":       "controller_mode",
        "mtc_category": "event",
        "parse":        "mode",
    },
    "Q200": {
        "mtc_id":       "tool_number",
        "mtc_category": "event",
        "parse":        "numeric",
    },
    "Q300": {
        "mtc_id":       "part_count",
        "mtc_category": "sample",
        "parse":        "numeric",
    },
    "Q301": {
        "mtc_id":       "part_count_today",
        "mtc_category": "sample",
        "parse":        "numeric",
    },
    "Q303": {
        "mtc_id":       "time_remaining",
        "mtc_category": "sample",
        "parse":        "time",
    },
    "Q304": {
        "mtc_id":       "execution_time",
        "mtc_category": "sample",
        "parse":        "time",
    },
    "Q500": {
        "multi": True,  # Returns multiple data items
    },
}

# Haas execution status → MTConnect execution values
EXECUTION_MAP = {
    "ACTIVE":     "ACTIVE",
    "INTERRUPTED": "INTERRUPTED",
    "READY":      "READY",
    "STOPPED":    "STOPPED",
    "FEED HOLD":  "FEED_HOLD",
    "M00":        "INTERRUPTED",
    "M01":        "OPTIONAL_STOP",
    "M02":        "PROGRAM_STOPPED",
    "M30":        "PROGRAM_COMPLETED",
    "ALARM":      "STOPPED",
}

# Haas mode → MTConnect controller_mode values
MODE_MAP = {
    "AUTO":   "AUTOMATIC",
    "MDI":    "MANUAL_DATA_INPUT",
    "JOG":    "MANUAL",
    "MEM":    "AUTOMATIC",
    "EDIT":   "EDIT",
    "HANDLE": "MANUAL",
    "ZERO RTN": "MANUAL",
}


@dataclass
class ParsedDataItem:
    command:      str
    mtc_id:       str
    mtc_category: str           # sample / event / condition
    value:        str
    raw:          str


def parse(command: str, raw_response: str) -> list[ParsedDataItem]:
    """
    Parse raw Haas Q-command response.
    Returns list of ParsedDataItem (Q500 returns multiple).
    """
    if not raw_response:
        return []

    items = []
    mapping = Q_MAP.get(command)
    if not mapping:
        return []

    # Clean response: remove prompt '>' and trailing ';'
    clean = raw_response.replace(">", "").replace(";", "").strip()

    if mapping.get("multi") and command == "Q500":
        items.extend(_parse_q500(clean))
    else:
        item = _parse_single(command, clean, mapping)
        if item:
            items.append(item)

    return items


def _parse_single(command: str, clean: str, mapping: dict) -> Optional[ParsedDataItem]:
    # Split by comma → ["PROGRAM", " O1234", " "]
    parts = [p.strip() for p in clean.split(",")]
    if len(parts) < 2:
        return None

    value_raw = parts[1].strip() if len(parts) > 1 else "UNAVAILABLE"
    parse_type = mapping.get("parse", "field_1")

    value = _apply_parse(parse_type, value_raw)
    if value is None:
        return None

    return ParsedDataItem(
        command      = command,
        mtc_id       = mapping["mtc_id"],
        mtc_category = mapping["mtc_category"],
        value        = value,
        raw          = clean,
    )


def _parse_q500(clean: str) -> list[ParsedDataItem]:
    """
    Q500 response: "STATUS, ACTIVE, 42, T5"
    → execution=ACTIVE, part_count=42, tool_number=5
    """
    items = []
    parts = [p.strip() for p in clean.split(",")]
    # parts[0] = "STATUS"
    if len(parts) >= 2:
        exec_val = _apply_parse("execution", parts[1])
        items.append(ParsedDataItem("Q500", "execution", "event", exec_val or "UNAVAILABLE", clean))
    if len(parts) >= 3:
        items.append(ParsedDataItem("Q500", "part_count", "sample", parts[2], clean))
    if len(parts) >= 4:
        # "T5" → "5"
        tool_raw = re.sub(r"[^0-9]", "", parts[3])
        items.append(ParsedDataItem("Q500", "tool_number", "event", tool_raw or "UNAVAILABLE", clean))
    return items


def _apply_parse(parse_type: str, value: str) -> Optional[str]:
    if parse_type == "execution":
        return EXECUTION_MAP.get(value.upper(), value)
    elif parse_type == "mode":
        return MODE_MAP.get(value.upper(), value)
    elif parse_type == "numeric":
        m = re.search(r"[\d.]+", value)
        return m.group(0) if m else "UNAVAILABLE"
    elif parse_type == "time":
        # e.g. "01:23:45" or just seconds
        return value.strip() or "UNAVAILABLE"
    else:  # field_1 / passthrough
        return value.strip() or "UNAVAILABLE"
