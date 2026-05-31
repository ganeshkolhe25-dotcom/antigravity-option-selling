#!/bin/bash
# ============================================================
# setup_gcp.sh — One-shot GCP Ubuntu 22.04 setup script
# Run as: bash setup_gcp.sh
# ============================================================
set -e

APP_DIR="/opt/antigravity"
REPO_URL="https://github.com/ganeshkolhe25-dotcom/antigravity-option-selling.git"
SERVICE_NAME="antigravity"

echo "==> [1/7] System update"
sudo apt update && sudo apt upgrade -y
sudo apt install -y python3.11 python3.11-venv python3.11-dev \
                    python3-pip git build-essential libssl-dev libffi-dev curl

echo "==> [2/7] Clone repository"
sudo mkdir -p $APP_DIR
sudo chown ubuntu:ubuntu $APP_DIR
git clone $REPO_URL $APP_DIR
cd $APP_DIR

echo "==> [3/7] Python virtual environment"
python3.11 -m venv venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt

echo "==> [4/7] Streamlit credentials (suppress first-run prompt)"
mkdir -p ~/.streamlit
cat > ~/.streamlit/credentials.toml << 'EOF'
[general]
email = ""
EOF

echo "==> [5/7] Install systemd service"
sudo cp $APP_DIR/deploy/antigravity.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable $SERVICE_NAME
sudo systemctl start $SERVICE_NAME

echo "==> [6/7] Firewall — open port 8501"
sudo ufw allow 8501/tcp
sudo ufw --force enable

echo "==> [7/7] Status check"
sleep 3
sudo systemctl status $SERVICE_NAME --no-pager

EXTERNAL_IP=$(curl -s -H "Metadata-Flavor: Google" \
  http://metadata.google.internal/computeMetadata/v1/instance/network-interfaces/0/access-configs/0/external-ip)
echo ""
echo "============================================"
echo " Setup complete!"
echo " App URL: http://${EXTERNAL_IP}:8501"
echo "============================================"
