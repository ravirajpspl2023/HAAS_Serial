# Haas MNET Serial Adapter
### Raspberry Pi 4 → Haas Machine (Old Controller, No NGC/Ethernet)

---

## System Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│  HAAS CNC Machine                                               │
│  (Old Controller – No NGC, No MT-Connect, No Ethernet)         │
│                                                                 │
│   DB25 Serial Port  ──── DB25 to DB9 Converter                 │
└─────────────────────────────────────────────────────────────────┘
                                  │
                            DB9 to USB Adapter
                                  │
┌─────────────────────────────────────────────────────────────────┐
│  Raspberry Pi 4 Model B  (/dev/ttyUSB0)                        │
│                                                                 │
│  ┌──────────────────┐    Q-commands (.Q100, .Q500 etc.)        │
│  │  MNETSerialReader│◄── pyserial ──────────────────────────── │
│  └────────┬─────────┘                                          │
│           │ ParsedDataItem                                      │
│           ▼                                                     │
│  ┌──────────────────┐    SHDR format                           │
│  │  shdr_formatter  │    2024-...|execution|ACTIVE             │
│  └────────┬─────────┘                                          │
│           │                                                     │
│    ┌──────┴──────────────┐                                     │
│    │                     │                                     │
│    ▼                     ▼                                     │
│  ┌──────────────┐  ┌────────────────┐                         │
│  │ Redis Stream │  │ SHDR TCP :7878 │◄── MTConnect Agent      │
│  │ (retention)  │  │ (Ladder99 fmt) │    (cppagent/Ladder99)  │
│  └──────────────┘  └────────────────┘                         │
└─────────────────────────────────────────────────────────────────┘
```

---

## Hardware Setup

```
Haas DB25  →  DB25-to-DB9 Converter  →  USB-Serial Adapter  →  RPi4 USB Port
```

**DB25 Pin Mapping (Haas RS-232):**
| DB25 Pin | Signal | DB9 Pin |
|----------|--------|---------|
| 2        | TXD    | 3       |
| 3        | RXD    | 2       |
| 7        | GND    | 5       |
| 4        | RTS    | 7       |
| 5        | CTS    | 8       |

---

## Quick Install (Raspberry Pi)

```bash
git clone <repo-url> haas-mnet-adapter
cd haas-mnet-adapter

# Find your USB serial port
ls /dev/ttyUSB*          # Should show /dev/ttyUSB0

# Edit config
nano config/config.yaml
# → Set serial.port, machine.id, redis settings

# Install everything
sudo bash scripts/install.sh
```

---

## Configuration (`config/config.yaml`)

```yaml
serial:
  port: "/dev/ttyUSB0"     # ← Change this
  baud_rate: 9600           # Haas default (try 19200 if no response)

redis:
  retention_ms: 3600000    # 1 hour  (86400000 = 24h, 604800000 = 7 days)
  max_stream_length: 50000

shdr:
  port: 7878               # MTConnect Agent connects here
```

---

## MTConnect Agent Config (`agent.cfg`)

```
Adapters {
    Adapter_1 {
        Device = haas_vf2
        Host   = <raspberry-pi-ip>
        Port   = 7878
    }
}
```

---

## SHDR Output Format (Ladder99 Compatible)

```
2024-06-01T10:23:45.123Z|haas_vf2:execution|ACTIVE
2024-06-01T10:23:45.124Z|haas_vf2:part_count|42
2024-06-01T10:23:45.125Z|haas_vf2:tool_number|5
2024-06-01T10:23:45.126Z|haas_vf2:program|O1234
2024-06-01T10:23:45.127Z|haas_vf2:controller_mode|AUTOMATIC
```

---

## Managing the Service

```bash
# Status
systemctl status haas-mnet-adapter

# Live logs
journalctl -u haas-mnet-adapter -f

# Restart
systemctl restart haas-mnet-adapter

# Stop
systemctl stop haas-mnet-adapter

# Disable auto-start
systemctl disable haas-mnet-adapter
```

---

## Q-Command Reference

| Command | MTConnect DataItem   | Example Response              |
|---------|---------------------|-------------------------------|
| Q100    | program             | PROGRAM, O1234, ;             |
| Q101    | execution           | EXECUTION, ACTIVE, ;          |
| Q104    | controller_mode     | MODE, AUTO, ;                 |
| Q200    | tool_number         | TOOL, 5, ;                    |
| Q300    | part_count          | PARTS, 42, ;                  |
| Q301    | part_count_today    | PARTS TODAY, 10, ;            |
| Q500    | execution+parts+tool| STATUS, ACTIVE, 42, T5 ;      |

---

## Troubleshooting

**Serial port not found:**
```bash
ls /dev/ttyUSB*          # Check USB adapter
dmesg | tail -20         # Check USB events
```

**Permission denied on serial port:**
```bash
sudo usermod -aG dialout haas
sudo usermod -aG dialout $USER
```

**No response from machine:**
- Check Baud Rate in Haas Settings → match `serial.baud_rate` in config
- Try `.Q500\r\n` manually with `minicom` or `screen /dev/ttyUSB0 9600`

**Redis connection failed:**
```bash
systemctl status redis-server
redis-cli ping   # Should return PONG
```
