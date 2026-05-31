# GCP Deployment Guide — AntiGravity Option Selling Engine

## Prerequisites
- Google Cloud account with billing enabled
- `gcloud` CLI installed locally (`gcloud --version`)
- `git` installed locally

---

## Step 1 — Create & Configure the GCP VM

### 1a. Create the VM instance

```bash
gcloud compute instances create antigravity-trading \
  --zone=asia-south1-a \
  --machine-type=e2-medium \
  --image-family=ubuntu-2204-lts \
  --image-project=ubuntu-os-cloud \
  --boot-disk-size=30GB \
  --boot-disk-type=pd-ssd \
  --tags=trading-app \
  --scopes=default
```

> **Zone choice:** `asia-south1-a` (Mumbai) gives the lowest latency to
> Indian brokers. Adjust if needed.

### 1b. Reserve a Static External IP and attach it

```bash
# Reserve a static IP
gcloud compute addresses create antigravity-ip \
  --region=asia-south1

# Show the reserved address
gcloud compute addresses describe antigravity-ip --region=asia-south1

# Attach it to your VM
gcloud compute instances delete-access-config antigravity-trading \
  --access-config-name="External NAT" \
  --zone=asia-south1-a

gcloud compute instances add-access-config antigravity-trading \
  --zone=asia-south1-a \
  --address=$(gcloud compute addresses describe antigravity-ip \
              --region=asia-south1 --format='get(address)')
```

### 1c. Open the Streamlit port in the firewall

```bash
gcloud compute firewall-rules create allow-streamlit \
  --network=default \
  --action=ALLOW \
  --rules=tcp:8501 \
  --source-ranges=0.0.0.0/0 \
  --target-tags=trading-app \
  --description="Streamlit UI port for AntiGravity trading app"
```

> **Security tip:** Replace `0.0.0.0/0` with your home/office IP CIDR
> (e.g. `203.0.113.10/32`) to restrict access to your machine only.

---

## Step 2 — SSH into the VM

```bash
gcloud compute ssh antigravity-trading --zone=asia-south1-a
```

---

## Step 3 — Server Environment Setup

Run all commands inside the VM after SSH:

### 3a. Update system & install Python 3.11

```bash
sudo apt update && sudo apt upgrade -y
sudo apt install -y python3.11 python3.11-venv python3.11-dev \
                    python3-pip git build-essential libssl-dev \
                    libffi-dev
```

### 3b. Clone / upload the application

**Option A — Git (recommended):**
```bash
git clone https://github.com/YOUR_ORG/antigravity-trading.git /opt/antigravity
```

**Option B — SCP from local machine:**
```bash
# Run this on your LOCAL machine
gcloud compute scp --recurse ./OptionSelling \
  antigravity-trading:/opt/antigravity --zone=asia-south1-a
```

### 3c. Create virtual environment & install dependencies

```bash
cd /opt/antigravity
python3.11 -m venv venv
source venv/bin/activate

pip install --upgrade pip
pip install -r requirements.txt

# Install Shoonya API from GitHub
pip install git+https://github.com/Shoonya-Dev/ShoonyaApi-py.git
```

### 3d. Verify the installation

```bash
python -c "import streamlit, pyotp, cryptography, pandas, plotly; print('All OK')"
```

---

## Step 4 — Configure Streamlit for Headless Server

```bash
mkdir -p ~/.streamlit

cat > ~/.streamlit/config.toml << 'EOF'
[server]
headless       = true
port           = 8501
address        = "0.0.0.0"
enableCORS     = false
enableXsrfProtection = true

[browser]
gatherUsageStats = false

[theme]
base = "dark"
EOF
```

---

## Step 5 — Create a systemd Service (24/7 Auto-restart)

```bash
sudo nano /etc/systemd/system/antigravity.service
```

Paste the following (replace `YOUR_USER` with your Linux username):

```ini
[Unit]
Description=AntiGravity Option Selling Engine
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=YOUR_USER
WorkingDirectory=/opt/antigravity
Environment="PATH=/opt/antigravity/venv/bin"
ExecStart=/opt/antigravity/venv/bin/streamlit run app.py \
          --server.port 8501 \
          --server.headless true
Restart=on-failure
RestartSec=10
StandardOutput=journal
StandardError=journal
SyslogIdentifier=antigravity

[Install]
WantedBy=multi-user.target
```

```bash
# Enable and start the service
sudo systemctl daemon-reload
sudo systemctl enable antigravity
sudo systemctl start antigravity

# Check status
sudo systemctl status antigravity

# View live logs
sudo journalctl -u antigravity -f
```

---

## Step 6 — Access the UI

Open a browser and navigate to:

```
http://<YOUR_STATIC_IP>:8501
```

Replace `<YOUR_STATIC_IP>` with the address reserved in Step 1b.

---

## Step 7 — First-time App Setup

1. Open the **Connection** page.
2. Enter your Shoonya credentials (User ID, Password, Vendor Code,
   API Secret, TOTP Secret).
3. Click **Connect** → wait for the green "Connected" banner.
4. Navigate to **Live Dashboard**.
5. Click **▶ Start Engine** — the strategy will activate automatically
   after 09:16 AM on trading days.

---

## Step 8 — (Optional) HTTPS with Nginx + Let's Encrypt

For a domain-secured setup (strongly recommended for production):

```bash
sudo apt install -y nginx certbot python3-certbot-nginx

# Point your domain A-record to the static IP first, then:
sudo certbot --nginx -d yourdomain.com

# Configure Nginx reverse proxy
sudo nano /etc/nginx/sites-available/antigravity
```

```nginx
server {
    listen 443 ssl;
    server_name yourdomain.com;

    location / {
        proxy_pass http://127.0.0.1:8501;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_read_timeout 86400;
    }
}
```

```bash
sudo ln -s /etc/nginx/sites-available/antigravity \
           /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```

---

## Maintenance Commands

| Task | Command |
|------|---------|
| Restart app | `sudo systemctl restart antigravity` |
| View logs | `sudo journalctl -u antigravity -f` |
| Pull code update | `cd /opt/antigravity && git pull && sudo systemctl restart antigravity` |
| Check VM resources | `htop` |
| List firewall rules | `gcloud compute firewall-rules list` |
| Stop VM (save costs) | `gcloud compute instances stop antigravity-trading --zone=asia-south1-a` |

---

## Estimated GCP Cost

| Resource | Monthly Cost |
|----------|-------------|
| e2-medium VM (running 24/7) | ~$25–30 USD |
| 30 GB SSD disk | ~$5 USD |
| Static IP (attached) | Free |
| Egress data | ~$1–2 USD |
| **Total** | **~$30–37 USD/month** |

> Use **Committed Use Discounts** (1-year) for ~37% savings.
