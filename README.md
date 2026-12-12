<div align="center">
  <img src="assets/brand/svg/logo-light.svg" alt="AOS Data Studio Logo" width="260" />

  <h1>AOS Data Studio (v2.0)</h1>
  <p><strong>Enterprise ETL &amp; Data Orchestration Platform — Visual Job Design, Multi-Database &amp; API Connectors, Windows Desktop App &amp; Installer</strong></p>

  <p>
    <img src="https://img.shields.io/badge/Python-3.11+-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python" />
    <img src="https://img.shields.io/badge/Flask-3.0-000000?style=for-the-badge&logo=flask&logoColor=white" alt="Flask" />
    <img src="https://img.shields.io/badge/Pandas-ETL%20Engine-150458?style=for-the-badge&logo=pandas&logoColor=white" alt="Pandas" />
    <img src="https://img.shields.io/badge/Nginx-1.30.9--alpine-009639?style=for-the-badge&logo=nginx&logoColor=white" alt="Nginx" />
    <img src="https://img.shields.io/badge/Windows-Desktop%20App-0078D6?style=for-the-badge&logo=windows&logoColor=white" alt="Windows Desktop" />
  </p>
</div>

---

## ✨ Key Features

- 🎨 **Visual ETL Designer**: Drag-and-drop pipeline builder with `tJoin` visual component and live execution logs.
- ⚡ **Job-Level Data Actions**: `INSERT`, `INSERT_OR_UPDATE` (Upsert), `UPDATE`, `UPDATE_OR_INSERT`, `DELETE`, `SCD Type 1`, and `SCD Type 2` without touching config files.
- 🔄 **Data Type Mapping**: Per-column Pandas dtype casting (`int64`, `float64`, `datetime64[ns]`, `category`, etc.).
- 🧩 **Talend Compatibility**: Context variable resolution (`context.Full_Load`, `context.Time_Zone`), project import (`.zip` / `.json` / `.item`), and SQL auto-bridging.
- 📦 **Project Lifecycle & Automation**: Full project `.zip` backup export, one-click `.bat` runner generation, and Windows Task Scheduler integration.
- 🖥️ **Desktop App & Installer**: Packaged as a native Windows Desktop app (`AOS Studio.exe`) and Inno Setup installer (`AOS-Studio-Setup-2.0.exe`).
- ☀️ **Light Theme UI**: Clean Light Theme default with polished top tab navigation.

---

## 🗄️ Supported Databases & APIs

| Category | Connector | Icon / Badge |
| :--- | :--- | :--- |
| **Relational DB** | **PostgreSQL** | ![PostgreSQL](https://img.shields.io/badge/PostgreSQL-316192?style=flat-square&logo=postgresql&logoColor=white) |
| **Relational DB** | **MySQL** | ![MySQL](https://img.shields.io/badge/MySQL-4479A1?style=flat-square&logo=mysql&logoColor=white) |
| **Relational DB** | **MariaDB** | ![MariaDB](https://img.shields.io/badge/MariaDB-003545?style=flat-square&logo=mariadb&logoColor=white) |
| **Enterprise DB** | **Oracle Database** (Thick & Thin) | ![Oracle](https://img.shields.io/badge/Oracle-F80000?style=flat-square&logo=oracle&logoColor=white) |
| **Enterprise DB** | **Microsoft SQL Server** | ![SQL Server](https://img.shields.io/badge/SQL%20Server-CC2927?style=flat-square&logo=microsoftsqlserver&logoColor=white) |
| **Cloud DWH** | **Snowflake** | ![Snowflake](https://img.shields.io/badge/Snowflake-29B5E8?style=flat-square&logo=snowflake&logoColor=white) |
| **Embedded DB** | **SQLite** | ![SQLite](https://img.shields.io/badge/SQLite-003B57?style=flat-square&logo=sqlite&logoColor=white) |
| **Web APIs** | **REST API** (JSON) | ![REST API](https://img.shields.io/badge/REST%20API-02569B?style=flat-square&logo=fastapi&logoColor=white) |
| **Web APIs** | **GraphQL API** | ![GraphQL](https://img.shields.io/badge/GraphQL-E10098?style=flat-square&logo=graphql&logoColor=white) |

---

## 🔒 Security Hardening

- 🛡️ **SQL Injection Protection**: `sanitize_sql_identifier()` validates all table, schema, and column identifiers before query execution.
- 🔐 **Authentication & Session Security**: Brute-force login rate limiting (`rate_blocked`), `HttpOnly` & `SameSite=Lax` session cookies, and 8-hour session lifetime.
- 🌐 **HTTP Security Headers**: `X-Content-Type-Options: nosniff`, `X-Frame-Options: SAMEORIGIN`, `Referrer-Policy: strict-origin-when-cross-origin`, and `X-XSS-Protection`.
- 🐳 **Hardened Reverse Proxy**: `docker-compose.yml` pinned to `nginx:1.30.9-alpine`.

---

## 🚀 Quick Start

### 1. Web Server
```powershell
.\venv\Scripts\python.exe server.py
```
Open `http://127.0.0.1:5000` in your browser.

### 2. Build Windows Desktop App
```powershell
.\build_desktop.bat
```
Generates `dist\AOS Studio\AOS Studio.exe`.

### 3. Build Windows Installer
```powershell
.\build_installer.bat
```
Generates `installer_output\AOS-Studio-Setup-2.0.exe`.

### 4. Docker Compose
```bash
docker-compose up -d
```
