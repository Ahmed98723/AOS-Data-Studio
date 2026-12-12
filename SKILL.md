---
name: aos-data-studio
description: Operate, build, and deploy AOS Data Studio — an enterprise ETL & Data Orchestration platform with visual job design, multi-database support, SCD Type 1/2, tJoin, REST/GraphQL APIs, Windows Desktop app, and Inno Setup installer.
---

# AOS Data Studio Skill

## Overview
AOS Data Studio is a full-stack ETL & Data Orchestration platform built with Flask, SQLAlchemy, Pandas, and PyWebView.

## Key Capabilities
- **Multi-Database Connectors**: PostgreSQL, MySQL, MariaDB, Oracle (Thick/Thin), SQLite, SQL Server, Snowflake, plus REST API and GraphQL API sources.
- **Job-Level Data Actions**: `insert`, `insert_or_update`, `update`, `update_or_insert`, `delete`, `scd_type_1`, `scd_type_2`.
- **Visual Designer & Joins**: Drag-and-drop ETL pipeline with `tJoin` support and column-type casting (`data_types`).
- **Project Lifecycle**: Import Talend projects (`.zip`/`.json`/`.item`), export full project backups (`.zip`), generate Windows `.bat` runners, and schedule daily runs via Windows Task Scheduler.
- **Security**:
  - `sanitize_sql_identifier()` in `etl_engine.py` prevents SQL injection on table/schema identifiers.
  - Login rate-limiting (`rate_blocked`), `HttpOnly` & `SameSite=Lax` session cookies, and HTTP security headers (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `X-XSS-Protection`).
- **UI**: Light Theme default with polished top tab bar.

## Common Commands
- **Run Web Server**: `venv\Scripts\python.exe server.py` (default port `5000`)
- **Build Desktop App**: `build_desktop.bat` -> outputs `dist\AOS Studio\AOS Studio.exe`
- **Build Windows Installer**: `build_installer.bat` -> outputs `installer_output\AOS-Studio-Setup-2.0.exe`
- **Docker Compose**: `docker-compose up -d` (uses `nginx:1.30.9-alpine` reverse proxy)
