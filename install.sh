#!/bin/bash
# install.sh – Install Haas MNET Adapter on Raspberry Pi 4
# Run as root: sudo bash install.sh

set -e
INSTALL_DIR="/opt/haas-mnet-adapter"
SERVICE_USER="haas"
LOG_DIR="/var/log/haas-mnet-adapter"

echo "=========================================="
echo " Haas MNET Adapter – RPi4 Installer"
echo "=========================================="

# 1. System dependencies
echo "[1/7] Installing system packages …"
apt-get update -qq
apt-get install -y python3 python3-venv python3-pip redis-server git

# 2. Create service user
echo "[2/7] Creating user '$SERVICE_USER' …"
id -u $SERVICE_USER &>/dev/null || useradd -r -s /bin/false -m $SERVICE_USER
usermod -aG dialout $SERVICE_USER   # Serial port access (DB9/USB)

# 3. Copy project files
echo "[3/7] Installing project to $INSTALL_DIR …"
mkdir -p $INSTALL_DIR
cp -r . $INSTALL_DIR/
chown -R $SERVICE_USER:$SERVICE_USER $INSTALL_DIR

# 4. Python virtual environment
echo "[4/7] Creating Python venv …"
python3 -m venv $INSTALL_DIR/venv
$INSTALL_DIR/venv/bin/pip install --upgrade pip -q
$INSTALL_DIR/venv/bin/pip install -r $INSTALL_DIR/requirements.txt -q

# 5. Log directory
echo "[5/7] Setting up log directory …"
mkdir -p $LOG_DIR
chown -R $SERVICE_USER:$SERVICE_USER $LOG_DIR

# 6. Redis – enable and configure
echo "[6/7] Configuring Redis …"
systemctl enable redis-server
systemctl start redis-server

# 7. Systemd service
echo "[7/7] Installing systemd service …"
cp $INSTALL_DIR/systemd/haas-mnet-adapter.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable haas-mnet-adapter
systemctl start haas-mnet-adapter

echo ""
echo "✅ Installation complete!"
echo ""
echo "Useful commands:"
echo "  systemctl status haas-mnet-adapter     # Check status"
echo "  journalctl -u haas-mnet-adapter -f     # Live logs"
echo "  systemctl restart haas-mnet-adapter    # Restart"
echo ""
echo "Config file: $INSTALL_DIR/config/config.yaml"
echo "  → Set 'serial.port' to your USB serial device"
echo "  → Run: ls /dev/ttyUSB* to find correct port"
