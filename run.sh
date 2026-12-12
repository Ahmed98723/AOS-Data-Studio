#!/bin/bash

# AOS Data Studio - Startup Script

set -e

echo "🚀 Starting AOS Data Studio..."
echo ""

# Check if virtual environment exists
if [ ! -d "venv" ]; then
    echo "📦 Creating virtual environment..."
    python3 -m venv venv
fi

# Activate virtual environment
echo "✓ Activating virtual environment..."
source venv/bin/activate

# Install/update dependencies
echo "📥 Installing dependencies..."
pip install -q -r requirements.txt

# Check if .env exists
if [ ! -f ".env" ]; then
    echo "⚙️  Creating .env file from template..."
    cp .env.example .env
    echo "   Please edit .env with your configuration"
fi

# Initialize database
echo "🗄️  Initializing database..."
python3 << 'EOF'
from server import app, db
with app.app_context():
    db.create_all()
    print("   ✓ Database ready")
EOF

echo ""
echo "✅ Setup complete!"
echo ""
echo "Starting server..."
echo "🌐 AOS Data Studio is running at http://localhost:5000"
echo ""
echo "Press Ctrl+C to stop the server"
echo ""

# Run the application
python3 server.py
