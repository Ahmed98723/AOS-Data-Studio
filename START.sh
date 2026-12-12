#!/bin/bash

echo "🚀 AOS Data Studio - Starting Application"
echo "=========================================="
echo ""

# Create virtual environment if it doesn't exist
if [ ! -d "venv" ]; then
    echo "📦 Creating virtual environment..."
    python3 -m venv venv
fi

# Activate virtual environment
echo "✓ Activating virtual environment..."
source venv/bin/activate

# Install dependencies
echo "📥 Installing dependencies..."
pip install -q --upgrade pip
pip install -q -r requirements.txt

# Initialize database
echo "🗄️  Initializing database..."
python3 << 'PYEOF'
from server import app, db
with app.app_context():
    db.create_all()
    print("   ✓ Database initialized")
PYEOF

# Display startup info
echo ""
echo "✅ Setup complete!"
echo ""
echo "=========================================="
echo "🌐 AOS Data Studio - ETL Platform"
echo "=========================================="
echo ""
echo "📍 Application URL: http://localhost:5000"
echo ""
echo "📝 First time? Create an account:"
echo "   - Username: your username"
echo "   - Email: your email"
echo "   - Password: your password"
echo ""
echo "Starting server on http://localhost:5000"
echo "Press Ctrl+C to stop"
echo ""
echo "=========================================="
echo ""

# Run the application
python3 server.py
