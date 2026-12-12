# AOS Data Studio (v2.0)

Enterprise ETL & Data Orchestration Platform with Visual Job Design, Multi-Database & API Connectors, Windows Desktop App, and Automated Installer.

## Features
- **Database & API Connectors**: PostgreSQL, MySQL, MariaDB, Oracle, SQL Server, SQLite, Snowflake, REST API, GraphQL API.
- **Job-Level Data Actions**: `INSERT`, `INSERT_OR_UPDATE`, `UPDATE`, `UPDATE_OR_INSERT`, `DELETE`, `SCD Type 1`, `SCD Type 2`.
- **Data Type Mapping**: Per-column Pandas dtype casting (`int64`, `float64`, `datetime64[ns]`, `category`, etc.).
- **Talend Compatibility**: Context variable resolution (`context.Full_Load`, `context.Time_Zone`), project import (`.zip`/`.json`/`.item`), and `tJoin` visual component.
- **Project Backup & Automation**: Full project `.zip` export, one-click `.bat` runner generation, and Windows Task Scheduler integration.
- **Security**:
  - SQL identifier sanitization (`sanitize_sql_identifier`) to prevent SQL injection.
  - Brute-force login rate limiting, `HttpOnly` / `SameSite=Lax` cookies, and security headers (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `X-XSS-Protection`).
  - Nginx reverse proxy pinned to `nginx:1.30.9-alpine` in `docker-compose.yml`.
- **UI**: Clean Light Theme default with modern tab navigation.

## Quick Start
### 1. Web Mode
```powershell
.\venv\Scripts\python.exe server.py
```
Open `http://127.0.0.1:5000`.

### 2. Desktop App
Run `build_desktop.bat` to generate `dist\AOS Studio\AOS Studio.exe`.

### 3. Windows Installer
Run `build_installer.bat` to generate `installer_output\AOS-Studio-Setup-2.0.exe`.

### 4. Docker
```bash
docker-compose up -d
```
