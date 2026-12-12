#!/bin/bash

# AOS Data Studio - Deployment Script
# This script sets up the application for production deployment

set -e

echo "🚀 AOS Data Studio - Production Deployment Setup"
echo "================================================="
echo ""

# Color codes
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m' # No Color

# Check if running as root
if [ "$EUID" -eq 0 ]; then 
   echo -e "${RED}❌ Please do not run this script as root${NC}"
   exit 1
fi

# 1. System Updates
echo -e "${YELLOW}1. Updating system packages...${NC}"
sudo apt-get update -qq
sudo apt-get upgrade -y -qq
sudo apt-get install -y -qq build-essential libssl-dev libffi-dev python3-dev python3-pip python3-venv git curl wget

# 2. Create application directory
echo -e "${YELLOW}2. Setting up application directory...${NC}"
APP_DIR="/opt/aos-data-studio"
if [ ! -d "$APP_DIR" ]; then
    sudo mkdir -p "$APP_DIR"
fi
sudo chown $USER:$USER "$APP_DIR"

# 3. Clone/copy application
echo -e "${YELLOW}3. Setting up application files...${NC}"
# Assuming files are already in current directory
cp -r * "$APP_DIR/" 2>/dev/null || true

cd "$APP_DIR"

# 4. Create virtual environment
echo -e "${YELLOW}4. Creating Python virtual environment...${NC}"
python3 -m venv venv
source venv/bin/activate
pip install -q --upgrade pip setuptools wheel

# 5. Install dependencies
echo -e "${YELLOW}5. Installing dependencies...${NC}"
pip install -q -r requirements.txt
pip install -q gunicorn supervisor

# 6. Setup environment
echo -e "${YELLOW}6. Setting up environment configuration...${NC}"
if [ ! -f ".env" ]; then
    cp .env.example .env
    # Generate new secret key
    SECRET_KEY=$(python3 -c "import secrets; print(secrets.token_hex(32))")
    sed -i "s/SECRET_KEY=.*/SECRET_KEY=$SECRET_KEY/" .env
    echo -e "${GREEN}✓ .env file created. Please edit with your database credentials${NC}"
else
    echo -e "${GREEN}✓ .env file already exists${NC}"
fi

# 7. Create systemd service
echo -e "${YELLOW}7. Creating systemd service...${NC}"
sudo tee /etc/systemd/system/aos-data-studio.service > /dev/null <<EOF
[Unit]
Description=AOS Data Studio - ETL Platform
After=network.target

[Service]
User=$(whoami)
WorkingDirectory=$APP_DIR
ExecStart=$APP_DIR/venv/bin/gunicorn -w 4 -b 127.0.0.1:5000 server:app
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload

# 8. Setup Nginx
echo -e "${YELLOW}8. Configuring Nginx...${NC}"
sudo apt-get install -y -qq nginx

sudo cp nginx.conf /etc/nginx/sites-available/aos-data-studio
if [ ! -L /etc/nginx/sites-enabled/aos-data-studio ]; then
    sudo ln -s /etc/nginx/sites-available/aos-data-studio /etc/nginx/sites-enabled/
fi

# Remove default site
sudo rm -f /etc/nginx/sites-enabled/default

sudo nginx -t
sudo systemctl restart nginx

# 9. Setup SSL with Let's Encrypt (optional)
echo -e "${YELLOW}9. Setting up SSL (optional)...${NC}"
read -p "Do you want to setup SSL with Let's Encrypt? (y/n) " -n 1 -r
echo
if [[ $REPLY =~ ^[Yy]$ ]]; then
    sudo apt-get install -y -qq certbot python3-certbot-nginx
    read -p "Enter your domain name: " domain
    sudo certbot certonly --nginx -d $domain
fi

# 10. Create log directory
echo -e "${YELLOW}10. Setting up logging...${NC}"
mkdir -p logs
chmod 755 logs

# 11. Database initialization
echo -e "${YELLOW}11. Initializing database...${NC}"
python3 << 'PYEOF'
from server import app, db
with app.app_context():
    db.create_all()
    print("✓ Database tables created")
PYEOF

# 12. Setup cron for backups
echo -e "${YELLOW}12. Setting up automated backups...${NC}"
backup_script="$APP_DIR/backup.sh"
tee "$backup_script" > /dev/null <<'EOF'
#!/bin/bash
BACKUP_DIR="/backups/aos-data-studio"
mkdir -p "$BACKUP_DIR"
pg_dump -U aos_user aos_etl_db | gzip > "$BACKUP_DIR/backup-$(date +%Y%m%d-%H%M%S).sql.gz"
# Keep only last 7 days of backups
find "$BACKUP_DIR" -name "backup-*.sql.gz" -mtime +7 -delete
EOF
chmod +x "$backup_script"

# Add to crontab
cron_job="0 2 * * * $backup_script"
(crontab -l 2>/dev/null | grep -v "$backup_script"; echo "$cron_job") | crontab -

echo -e "${GREEN}✓ Backup script scheduled (daily at 2 AM)${NC}"

# 13. Start services
echo -e "${YELLOW}13. Starting services...${NC}"
sudo systemctl enable aos-data-studio
sudo systemctl start aos-data-studio
sudo systemctl restart nginx

# Final summary
echo ""
echo -e "${GREEN}================================================="
echo "✅ Deployment completed successfully!"
echo "=================================================${NC}"
echo ""
echo "📋 Next Steps:"
echo "1. Edit your configuration: nano $APP_DIR/.env"
echo "2. Check service status: sudo systemctl status aos-data-studio"
echo "3. View logs: journalctl -u aos-data-studio -f"
echo ""
echo "🌐 Access your application:"
echo "   - Local: http://127.0.0.1:5000"
echo "   - Via Nginx: http://your-domain.com"
echo ""
echo "📚 Documentation: See README.md for more details"
echo ""
