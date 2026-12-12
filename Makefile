.PHONY: help install run test clean docker-build docker-run deploy

# Variables
PYTHON := python3
VENV := venv
APP_NAME := aos-data-studio

help:
	@echo "AOS Data Studio - Development Commands"
	@echo "========================================"
	@echo ""
	@echo "Setup & Installation:"
	@echo "  make install         - Install dependencies"
	@echo "  make venv            - Create virtual environment"
	@echo ""
	@echo "Development:"
	@echo "  make run             - Run development server"
	@echo "  make run-prod        - Run production server (Gunicorn)"
	@echo "  make dev             - Run with auto-reload and debug"
	@echo ""
	@echo "Database:"
	@echo "  make db-init         - Initialize database"
	@echo "  make db-migrate      - Run database migrations"
	@echo "  make db-reset        - Reset database (WARNING: deletes data)"
	@echo ""
	@echo "Docker:"
	@echo "  make docker-build    - Build Docker image"
	@echo "  make docker-run      - Run Docker container"
	@echo "  make docker-compose  - Run with docker-compose"
	@echo ""
	@echo "Testing & Quality:"
	@echo "  make test            - Run tests"
	@echo "  make lint            - Run code linting"
	@echo "  make format          - Format code with black"
	@echo ""
	@echo "Deployment:"
	@echo "  make deploy          - Deploy to production"
	@echo "  make deploy-docker   - Deploy using Docker"
	@echo ""
	@echo "Utilities:"
	@echo "  make clean           - Clean up temporary files"
	@echo "  make logs            - View application logs"
	@echo ""

# Setup
venv:
	$(PYTHON) -m venv $(VENV)
	./$(VENV)/bin/pip install --upgrade pip setuptools wheel

install: venv
	./$(VENV)/bin/pip install -r requirements.txt

requirements:
	./$(VENV)/bin/pip freeze > requirements.txt

# Development
run:
	./$(VENV)/bin/python server.py

run-prod:
	./$(VENV)/bin/gunicorn -w 4 -b 127.0.0.1:5000 server:app

dev:
	FLASK_ENV=development FLASK_DEBUG=1 ./$(VENV)/bin/python server.py

# Database
db-init:
	./$(VENV)/bin/python << 'EOF'
from server import app, db
with app.app_context():
    db.create_all()
    print("✓ Database initialized")
EOF

db-reset:
	@echo "⚠️  WARNING: This will delete all data!"
	@read -p "Type 'yes' to confirm: " confirm && [ "$$confirm" = "yes" ] || exit 1
	./$(VENV)/bin/python << 'EOF'
from server import app, db
with app.app_context():
    db.drop_all()
    db.create_all()
    print("✓ Database reset complete")
EOF

# Docker
docker-build:
	docker build -t $(APP_NAME):latest .

docker-run: docker-build
	docker run -p 5000:5000 -e DATABASE_URL=sqlite:///aos_etl.db $(APP_NAME):latest

docker-compose:
	docker-compose up -d

docker-down:
	docker-compose down

# Testing & Quality
test:
	@echo "Running tests..."
	./$(VENV)/bin/pytest tests/ -v

lint:
	@echo "Running code linting..."
	./$(VENV)/bin/flake8 . --exclude=$(VENV) --max-line-length=100

format:
	@echo "Formatting code..."
	./$(VENV)/bin/black . --exclude=$(VENV)

# Deployment
deploy:
	@echo "🚀 Starting deployment..."
	chmod +x deploy.sh
	./deploy.sh

deploy-docker: docker-build
	docker run -d \
		--name $(APP_NAME) \
		-p 5000:5000 \
		-e DATABASE_URL=postgresql://user:pass@db:5432/aos_etl \
		-e SECRET_KEY=$$(python3 -c "import secrets; print(secrets.token_hex(32))") \
		$(APP_NAME):latest

# Utilities
clean:
	@echo "Cleaning up..."
	find . -type f -name '*.pyc' -delete
	find . -type d -name '__pycache__' -delete
	find . -type d -name '.pytest_cache' -delete
	find . -type d -name '.coverage' -delete
	rm -rf build/ dist/ *.egg-info/

logs:
	@if command -v systemctl &> /dev/null; then \
		sudo journalctl -u aos-data-studio -f; \
	else \
		tail -f logs/aos_etl.log 2>/dev/null || echo "No log file found"; \
	fi

status:
	@if command -v systemctl &> /dev/null; then \
		sudo systemctl status aos-data-studio; \
	else \
		echo "Not running as systemd service"; \
	fi

restart:
	@if command -v systemctl &> /dev/null; then \
		sudo systemctl restart aos-data-studio; \
		echo "✓ Service restarted"; \
	else \
		echo "systemd not available"; \
	fi

freeze:
	./$(VENV)/bin/pip freeze > requirements.txt
	@echo "✓ Requirements frozen"

setup: install db-init
	@echo "✓ Setup complete! Run 'make run' to start the server."

all: setup
