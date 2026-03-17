"""
shdr_formatter.py – Format parsed data as SHDR strings
SHDR = Simple Hierarchical Data Representation (MTConnect wire format)

Output format:
  2024-01-01T12:00:00.000Z|dataItemId|value
  2024-01-01T12:00:00.000Z|HAAS-VF2:execution|ACTIVE

Ladder99 / TrakHound / cppagent all consume this format on TCP port 7878.
"""
from datetime import datetime, timezone
from typing import List
from src.data_parser import ParsedDataItem


def format_shdr(item: ParsedDataItem, device_prefix: str = "") -> str:
    """
    Produce a single SHDR line for one data item.
    e.g.  2024-06-01T10:23:45.123Z|execution|ACTIVE
    """
    ts      = _timestamp()
    item_id = f"{device_prefix}:{item.mtc_id}" if device_prefix else item.mtc_id
    return f"{ts}|{item_id}|{item.value}"


def format_shdr_list(items: List[ParsedDataItem], device_prefix: str = "") -> List[str]:
    """Format a list of items into SHDR lines."""
    return [format_shdr(i, device_prefix) for i in items]


def format_heartbeat() -> str:
    """SHDR heartbeat / ping line – sent to keep TCP connection alive."""
    return f"{_timestamp()}|PONG"


def format_unavailable_all(data_item_ids: List[str], device_prefix: str = "") -> List[str]:
    """
    Send UNAVAILABLE for all known data items.
    Called on startup or machine disconnect.
    """
    ts = _timestamp()
    lines = []
    for did in data_item_ids:
        full_id = f"{device_prefix}:{did}" if device_prefix else did
        lines.append(f"{ts}|{full_id}|UNAVAILABLE")
    return lines


def _timestamp() -> str:
    """ISO-8601 UTC timestamp with milliseconds."""
    now = datetime.now(timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


# ── All known DataItem IDs ───────────────────────────────────
ALL_DATA_ITEMS = [
    "program",
    "execution",
    "controller_mode",
    "tool_number",
    "part_count",
    "part_count_today",
    "time_remaining",
    "execution_time",
]
