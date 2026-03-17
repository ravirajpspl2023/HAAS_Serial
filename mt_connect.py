"""
HAAS NGC Machine Data Collector
================================
HAAS NGC controller कडून real-time data वाचून custom JSON format मध्ये convert करतो.

Data Sources:
  - MTConnect (HTTP port 8082) → program name, part count
  - Q Commands (TCP port 5051) → cycle time, program size, comment

JSON Output Format:
{
  "observation": {
    "time": <timestamp_ms>,
    "machine": <machine_name>,
    "name": "production",
    "marker": [{"type": "path", "number": 1}]
  },
  "state": {
    "time": <cycle_time_seconds>,
    "data": {
      "program": {"name", "number", "size_b", "comment", "modified"},
      "pieces":  {"produced", "produced_life", "remaining"},
      "timers":  {"cycle_time_ms"}
    }
  }
}

Setup:
  pip install requests
"""

import requests
import socket
import time
import json
import xml.etree.ElementTree as ET
from datetime import datetime

# ─────────────────────────────────────────────
#  CONFIGURATION  →  इथे तुझे machine details टाक
# ─────────────────────────────────────────────
MACHINE_IP       = "192.168.0.2"   # ← तुझ्या HAAS चा IP Address
MACHINE_NAME     = "haas-vf2"        # ← तुला हवे ते machine label
MTCONNECT_PORT   = 8082              # MTConnect HTTP port (default)
MDC_PORT         = 5051              # Q Command TCP port (Setting 143)
POLL_INTERVAL_S  = 2                 # दर किती seconds ला data घ्यायचा
TARGET_PIECES    = 0                 # target piece count (0 = माहीत नाही)
# ─────────────────────────────────────────────


# ── MTConnect XML Namespaces ──────────────────
MTCONNECT_NS = [
    "urn:mtconnect.org:MTConnectStreams:1.7",
    "urn:mtconnect.org:MTConnectStreams:1.6",
    "urn:mtconnect.org:MTConnectStreams:1.5",
    "urn:mtconnect.org:MTConnectStreams:1.3",
]


def fetch_mtconnect_current() -> str | None:
    """MTConnect /current endpoint वरून XML data वाचतो."""
    url = f"http://{MACHINE_IP}:{MTCONNECT_PORT}/current"
    try:
        resp = requests.get(url, timeout=5)
        resp.raise_for_status()
        return resp.text
    except requests.RequestException as e:
        print(f"[MTConnect ERROR] {e}")
        return None


def parse_mtconnect_xml(xml_text: str) -> dict:
    """
    MTConnect XML parse करतो आणि relevant fields काढतो.

    HAAS NGC मधून मिळणारे data items:
      Program       → current program name (e.g. O1112)
      PartCountAct  → M30 counter #1 (session parts)
      Execution     → ACTIVE / FEED_HOLD / STOPPED / UNAVAILABLE
      ControllerMode→ AUTO / MDI / JOG
    """
    result = {
        "program_name": None,
        "part_count_session": 0,    # M30 counter #1 (current session)
        "part_count_life": 0,       # M30 counter #2 (lifetime)
        "execution": "UNAVAILABLE",
    }

    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        print(f"[XML Parse ERROR] {e}")
        return result

    # Namespace-agnostic search: tag name नुसार शोधतो
    for elem in root.iter():
        # tag मधून namespace remove करतो
        print(elem)
        local = elem.tag.split("}")[-1] if "}" in elem.tag else elem.tag

        if local == "Program" and elem.text and elem.text not in ("UNAVAILABLE", ""):
            result["program_name"] = elem.text.strip()

        elif local == "PartCountAct":
            name_attr = elem.get("name", "")
            try:
                val = int(float(elem.text or 0))
            except (ValueError, TypeError):
                val = 0
            # HAAS NGC: count1 = session, count2 = lifetime
            if "2" in name_attr or "life" in name_attr.lower():
                result["part_count_life"] = val
            else:
                result["part_count_session"] = val

        elif local == "Execution":
            result["execution"] = elem.text or "UNAVAILABLE"

    return result


def send_q_command(command: str, timeout: float = 3.0) -> str | None:
    """
    HAAS MDC (Setting 143) TCP server ला Q Command पाठवतो.
    Setting 143 = 5051 असणे आवश्यक आहे.
    """
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect((MACHINE_IP, MDC_PORT))
            s.sendall((command + "\r\n").encode("ascii"))
            data = b""
            while True:
                chunk = s.recv(1024)
                if not chunk:
                    break
                data += chunk
                if b"\n" in chunk:
                    break
            return data.decode("ascii", errors="ignore").strip()
    except (socket.timeout, ConnectionRefusedError, OSError) as e:
        print(f"[Q Command ERROR] {command}: {e}")
        return None


def parse_q104(response: str) -> dict:
    """
    Q104 response parse करतो.
    Format: PROGRAM, O1112, AUTO   किंवा   PROGRAM, ?, MDI
    """
    info = {"name": None, "comment": "()", "size_b": 0}
    if not response:
        return info
    parts = [p.strip() for p in response.split(",")]
    # Index 1 = program name
    if len(parts) >= 2 and parts[1] not in ("?", ""):
        info["name"] = parts[1]
    return info


def parse_q500(response: str) -> dict:
    """
    Q500 response parse करतो.
    Format: STATUS, IDLE, 0, 0.0000, 0, 0.0000, 0.0000, 0, 0
    Fields: STATUS, mode, feed_override, spindle_override,
            rapid_override, axis_loads(multiple), e_stop
    """
    info = {"cycle_time_s": 0.0}
    if not response:
        return info
    # Q500 मध्ये direct cycle time नसतो; Q600 किंवा macro variables वापरतो
    return info


def get_cycle_time_via_macro() -> float:
    """
    HAAS macro variable #3001 (cycle timer in ms) वाचतो.
    Command: Q600 3001   (macro variable read)
    Returns: cycle time in seconds
    """
    response = send_q_command("Q600 3001")
    if not response:
        return 0.0
    # Format: MACRO, 3001, 4150641.6
    parts = [p.strip() for p in response.split(",")]
    if len(parts) >= 3:
        try:
            return float(parts[2]) / 1000.0  # ms → seconds
        except ValueError:
            pass
    return 0.0


def extract_program_number(program_name: str) -> int:
    """'O1112' → 1112 असे convert करतो."""
    if not program_name:
        return 0
    cleaned = program_name.upper().lstrip("O").strip()
    try:
        return int(cleaned)
    except ValueError:
        return 0


def build_output_json(mtc: dict, cycle_time_s: float, q104: dict) -> dict:
    """
    HAAS कडून मिळालेला data custom JSON format मध्ये assemble करतो.
    """
    now_ms = int(time.time() * 1000)

    # Program info: MTConnect किंवा Q104 मधून घेतो
    prog_name = mtc.get("program_name") or q104.get("name") or "O0000"
    prog_number = extract_program_number(prog_name)
    prog_comment = q104.get("comment", "()")
    prog_size = q104.get("size_b", 0)

    # Pieces
    produced = mtc.get("part_count_session", 0)
    produced_life = mtc.get("part_count_life", 0) or produced
    remaining = max(0, TARGET_PIECES - produced) if TARGET_PIECES > 0 else 0

    # Timers
    cycle_time_ms = int(cycle_time_s * 1000)

    return {
        "observation": {
            "time": now_ms,
            "machine": MACHINE_NAME,
            "name": "production",
            "marker": [
                {"type": "path", "number": 1}
            ]
        },
        "state": {
            "time": round(cycle_time_s, 4),
            "data": {
                "program": {
                    "name": prog_name,
                    "number": prog_number,
                    "size_b": prog_size,
                    "comment": prog_comment,
                    "modified": now_ms       # ← HAAS file timestamp उपलब्ध नाही, current time वापरतो
                },
                "pieces": {
                    "produced": produced,
                    "produced_life": produced_life,
                    "remaining": remaining
                },
                "timers": {
                    "cycle_time_ms": cycle_time_ms
                }
            }
        }
    }


# ─────────────────────────────────────────────
#  MAIN LOOP
# ─────────────────────────────────────────────
def main():
    print(f"🔌 HAAS NGC Data Collector सुरू झाला")
    print(f"   Machine IP  : {MACHINE_IP}")
    print(f"   Machine Name: {MACHINE_NAME}")
    print(f"   MTConnect   : port {MTCONNECT_PORT}")
    print(f"   Q Commands  : port {MDC_PORT}")
    print(f"   Poll Rate   : {POLL_INTERVAL_S}s\n")
    print("─" * 60)

    while True:
        try:
            # ── Step 1: MTConnect वरून data वाचतो ──
            xml_text = fetch_mtconnect_current()
            mtc_data = parse_mtconnect_xml(xml_text) if xml_text else {}

            # ── Step 2: Q Commands वरून extra data ──
            q104_raw = send_q_command("Q104")
            q104_data = parse_q104(q104_raw) if q104_raw else {}

            # ── Step 3: Cycle time macro variable मधून ──
            cycle_time = get_cycle_time_via_macro()

            # ── Step 4: JSON build करतो ──
            output = build_output_json(mtc_data, cycle_time, q104_data)

            # ── Output ──
            print(json.dumps(output, indent=2))
            print("─" * 60)

        except KeyboardInterrupt:
            print("\n⛔ Stopped by user.")
            break
        except Exception as e:
            print(f"[ERROR] Unexpected: {e}")

        time.sleep(POLL_INTERVAL_S)


if __name__ == "__main__":
    main()