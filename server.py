"""
AOS Studio (Advanced Orchestration Studio) - Professional ETL Platform
Production-ready backend with PostgreSQL support (No-Auth Studio Mode)
"""

import sys
if __name__ == '__main__':
    sys.modules['server'] = sys.modules[__name__]

from flask import Flask, render_template, request, jsonify, send_file, send_from_directory
from flask_cors import CORS
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager, UserMixin, login_user, logout_user, login_required, current_user
from werkzeug.security import generate_password_hash, check_password_hash
import json
import os
import logging
import sqlite3
import zipfile
from datetime import datetime, timezone
import uuid
from dotenv import load_dotenv
import psycopg2
from psycopg2 import sql
import pymysql
import oracledb
import pandas as pd
from io import BytesIO
from urllib import request as urlrequest
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
import secrets
import string

# Initialize Oracle Instant Client if present to support older database versions (Thick mode)
try:
    base_dir = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__)))
    oracle_client_dir = os.path.join(base_dir, 'instantclient_19_24', 'instantclient_19_24')
    if os.path.isdir(oracle_client_dir):
        if hasattr(os, 'add_dll_directory'):
            try:
                os.add_dll_directory(oracle_client_dir)
            except Exception:
                pass
        if oracle_client_dir not in os.environ.get('PATH', ''):
            os.environ['PATH'] = oracle_client_dir + os.pathsep + os.environ.get('PATH', '')
        try:
            oracledb.init_oracle_client(lib_dir=oracle_client_dir)
            logging.info(f"Oracle Client initialized in Thick mode from {oracle_client_dir}")
        except Exception as client_err:
            logging.info(f"Oracle client init note: {client_err}")
except Exception as e:
    logging.warning(f"Failed to initialize Oracle Client: {e}")

load_dotenv()

# Initialize Flask app
# Serve index.html from root folder
APP_DIR = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__)))
# SECURITY: the app folder holds .env, source code and the SQLite DB, so it must never be
# served as static files. Only the "assets" sub-folder is exposed (see static_assets below).
app = Flask(__name__, template_folder=APP_DIR, static_folder=None)
ASSETS_DIR = os.path.join(APP_DIR, 'assets')


def _load_secret_key():
    """SECRET_KEY from the environment, or a random key generated once and kept in a local file.
    Placeholder / old hard-coded values are rejected (anyone could forge sessions with them)."""
    weak = {'', 'aos-etl-studio-secret-key-2024'}
    env_key = (os.getenv('SECRET_KEY') or '').strip()
    if env_key.lower() not in weak and not env_key.lower().startswith(('your', 'change')):
        return env_key
    if getattr(sys, 'frozen', False):
        key_dir = os.path.join(os.getenv('APPDATA') or os.path.expanduser('~'), 'AOS ETL Studio')
    else:
        key_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'instance')
    key_file = os.path.join(key_dir, '.secret_key')
    try:
        with open(key_file, 'r', encoding='utf-8') as fh:
            stored = fh.read().strip()
        if len(stored) >= 32:
            return stored
    except OSError:
        pass
    new_key = secrets.token_hex(32)
    try:
        os.makedirs(key_dir, exist_ok=True)
        with open(key_file, 'w', encoding='utf-8') as fh:
            fh.write(new_key)
    except OSError as err:
        logging.warning(f"Could not persist SECRET_KEY ({err}); sessions will reset on restart")
    return new_key


app.config['SECRET_KEY'] = _load_secret_key()
app.config['MAX_CONTENT_LENGTH'] = 256 * 1024 * 1024   # upload limit (imports)
_default_db = 'sqlite:///aos_etl.db'
if getattr(sys, 'frozen', False):
    # Desktop exe: keep data in %APPDATA% so it survives rebuilds/updates of the exe.
    _data_dir = os.path.join(os.getenv('APPDATA') or os.path.expanduser('~'), 'AOS ETL Studio')
    os.makedirs(_data_dir, exist_ok=True)
    _default_db = 'sqlite:///' + os.path.join(_data_dir, 'aos_etl.db').replace(chr(92), '/')
if getattr(sys, 'frozen', False):
    # A stray .env (found by load_dotenv in a parent folder) must not move the
    # desktop DB back inside the build folder, which every rebuild deletes.
    # Override explicitly with AOS_DATABASE_URL if really needed.
    app.config['SQLALCHEMY_DATABASE_URI'] = os.getenv('AOS_DATABASE_URL', _default_db)
else:
    app.config['SQLALCHEMY_DATABASE_URI'] = os.getenv('DATABASE_URL', _default_db)
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
    'pool_pre_ping': True,
}
if str(app.config['SQLALCHEMY_DATABASE_URI']).startswith('sqlite'):
    # parallel jobs write their progress at the same time: wait for the lock instead of failing
    app.config['SQLALCHEMY_ENGINE_OPTIONS']['connect_args'] = {'timeout': 30}

# Initialize extensions
db = SQLAlchemy(app)

# Configure CORS to allow credentials (cookies)
CORS(app, supports_credentials=True, origins=["http://localhost:5000", "http://127.0.0.1:5000", "http://localhost:8765"])

app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    PERMANENT_SESSION_LIFETIME=28800,  # 8 hours
)


@app.after_request
def add_security_headers(response):
    """Attach standard security headers to every HTTP response."""
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('X-Frame-Options', 'SAMEORIGIN')
    response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    response.headers.setdefault('X-XSS-Protection', '1; mode=block')
    return response

_CORS_ORIGINS = {"http://localhost:5000", "http://127.0.0.1:5000", "http://localhost:8765"}


@app.before_request
def reject_cross_site_writes():
    """CSRF defence: browsers always send Origin on cross-site POST/PUT/DELETE. A state-changing API call
    whose Origin is neither this server nor an allowed origin is refused (SameSite=Lax cookies add a 2nd layer)."""
    if request.method in ('POST', 'PUT', 'PATCH', 'DELETE') and request.path.startswith('/api/'):
        origin = request.headers.get('Origin')
        if origin:
            from urllib.parse import urlparse
            if urlparse(origin).netloc != request.host and origin not in _CORS_ORIGINS:
                return jsonify({'error': 'Cross-site request refused'}), 403


# Initialize Flask-Login
login_manager = LoginManager()
login_manager.init_app(app)

# Setup logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def fetch_postgres_tables(cursor, schema):
    """Return regular, partitioned, and foreign table names for a PostgreSQL schema."""
    cursor.execute(
        """
        SELECT c.relname
        FROM pg_catalog.pg_class c
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %s
          AND c.relkind IN ('r', 'p', 'f')
        ORDER BY c.relname
        """,
        (schema,)
    )
    return [row[0] for row in cursor.fetchall()]


SUPPORTED_SOURCE_TYPES = {
    'postgres': {'label': 'PostgreSQL', 'default_port': 5432, 'default_schema': 'public', 'kind': 'database'},
    'mysql': {'label': 'MySQL', 'default_port': 3306, 'default_schema': '', 'kind': 'database'},
    'mariadb': {'label': 'MariaDB', 'default_port': 3306, 'default_schema': '', 'kind': 'database'},
    'oracle': {'label': 'Oracle', 'default_port': 1521, 'default_schema': '', 'kind': 'database'},
    'sqlserver': {'label': 'SQL Server', 'default_port': 1433, 'default_schema': 'dbo', 'kind': 'database'},
    'sqlite': {'label': 'SQLite', 'default_port': 0, 'default_schema': 'main', 'kind': 'database'},
    'snowflake': {'label': 'Snowflake', 'default_port': 443, 'default_schema': 'PUBLIC', 'kind': 'database'},
    'rest_api': {'label': 'REST API', 'default_port': 443, 'default_schema': '', 'kind': 'api'},
    'graphql_api': {'label': 'GraphQL API', 'default_port': 443, 'default_schema': '', 'kind': 'api'},
}


def get_source_type(db_type):
    return SUPPORTED_SOURCE_TYPES.get(db_type)


def connect_source(connection, timeout=5):
    db_type = connection.db_type

    if db_type == 'postgres':
        conn_kwargs = {
            'host': connection.host,
            'port': connection.port,
            'database': connection.database,
            'user': connection.username,
            'password': connection.password,
            'sslmode': 'require' if connection.ssl_enabled else 'prefer',
            'connect_timeout': timeout
        }
        if getattr(connection, 'schema', None):
            conn_kwargs['options'] = f"-c search_path={connection.schema}"
        return psycopg2.connect(**conn_kwargs)
    if db_type in ('mysql', 'mariadb'):
        return pymysql.connect(
            host=connection.host,
            port=connection.port,
            database=connection.database,
            user=connection.username,
            password=connection.password,
            connect_timeout=timeout,
            ssl={'check_hostname': False} if connection.ssl_enabled else None
        )
    if db_type == 'oracle':
        database = (connection.database or '').strip()
        if database.startswith('('):
            return oracledb.connect(user=connection.username, password=connection.password, dsn=database)
        try:
            dsn = oracledb.makedsn(connection.host, connection.port, service_name=database)
            return oracledb.connect(user=connection.username, password=connection.password, dsn=dsn)
        except oracledb.DatabaseError as ex:
            err_msg = str(ex)
            if 'ORA-12514' in err_msg or '12514' in err_msg:
                logger.info(f"Service name '{database}' not found in listener. Retrying with SID...")
                dsn_sid = oracledb.makedsn(connection.host, connection.port, sid=database)
                return oracledb.connect(user=connection.username, password=connection.password, dsn=dsn_sid)
            raise
    if db_type == 'sqlite':
        return sqlite3.connect(connection.database, timeout=timeout)
    if db_type == 'sqlserver':
        try:
            import pyodbc
        except ImportError as exc:
            raise RuntimeError('SQL Server requires pyodbc to be installed.') from exc
        conn_str = (
            f'DRIVER={{ODBC Driver 18 for SQL Server}};SERVER={connection.host},{connection.port};'
            f'DATABASE={connection.database};UID={connection.username};PWD={connection.password};'
            f'TrustServerCertificate=yes;Connection Timeout={timeout};'
        )
        return pyodbc.connect(conn_str)
    if db_type == 'snowflake':
        try:
            import snowflake.connector
        except ImportError as exc:
            raise RuntimeError('Snowflake requires snowflake-connector-python to be installed.') from exc
        return snowflake.connector.connect(
            account=connection.host,
            user=connection.username,
            password=connection.password,
            database=connection.database,
            schema=connection.schema or 'PUBLIC',
            login_timeout=timeout
        )

    raise ValueError(f'Unsupported source type: {db_type}')


def fetch_source_schemas(connection):
    if connection.db_type == 'postgres':
        conn = connect_source(connection)
        cursor = conn.cursor()
        cursor.execute("""
            SELECT schema_name FROM information_schema.schemata
            WHERE schema_name NOT IN ('pg_catalog', 'information_schema')
            ORDER BY schema_name
        """)
        schemas = [row[0] for row in cursor.fetchall()]
        cursor.close()
        conn.close()
        return schemas
    if connection.db_type in ('mysql', 'mariadb'):
        conn = connect_source(connection)
        cursor = conn.cursor()
        cursor.execute('SHOW DATABASES')
        schemas = [row[0] for row in cursor.fetchall()]
        cursor.close()
        conn.close()
        return schemas
    if connection.db_type == 'oracle':
        conn = connect_source(connection)
        cursor = conn.cursor()
        cursor.execute("SELECT username FROM all_users ORDER BY username")
        schemas = [row[0] for row in cursor.fetchall()]
        cursor.close()
        conn.close()
        return schemas
    if connection.db_type == 'sqlite':
        return ['main']
    if connection.db_type in ('rest_api', 'graphql_api'):
        return ['default']
    raise ValueError(f'Schema listing is not configured for {connection.db_type}.')


def fetch_source_tables(connection, schema):
    if connection.db_type == 'postgres':
        conn = connect_source(connection)
        cursor = conn.cursor()
        tables = fetch_postgres_tables(cursor, schema)
        cursor.close()
        conn.close()
        return tables
    if connection.db_type in ('mysql', 'mariadb'):
        conn = connect_source(connection)
        cursor = conn.cursor()
        cursor.execute('SHOW TABLES')
        tables = [row[0] for row in cursor.fetchall()]
        cursor.close()
        conn.close()
        return tables
    if connection.db_type == 'oracle':
        conn = connect_source(connection)
        cursor = conn.cursor()
        owner_name = (schema or connection.schema or connection.username or '').strip().upper()
        cursor.execute("""
            SELECT table_name FROM all_tables WHERE owner = :owner
            UNION
            SELECT view_name AS table_name FROM all_views WHERE owner = :owner
            ORDER BY table_name
        """, owner=owner_name)
        tables = [row[0] for row in cursor.fetchall()]
        cursor.close()
        conn.close()
        return tables
    if connection.db_type == 'sqlite':
        conn = connect_source(connection)
        cursor = conn.cursor()
        cursor.execute("""
            SELECT name FROM sqlite_master
            WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%'
            ORDER BY name
        """)
        tables = [row[0] for row in cursor.fetchall()]
        cursor.close()
        conn.close()
        return tables
    if connection.db_type in ('rest_api', 'graphql_api'):
        return [connection.database or '/']
    raise ValueError(f'Table listing is not configured for {connection.db_type}.')


def slugify_name(value):
    safe = ''.join(ch if ch.isalnum() else '_' for ch in value.strip())
    return '_'.join(part for part in safe.split('_') if part).lower() or 'aos_project'


def project_job_queue(project):
    jobs = list(project.jobs)
    def sort_key(job):
        config = job.config or {}
        return (config.get('queue_order', 9999), job.created_at or datetime.now(timezone.utc).replace(tzinfo=None), job.name)
    return sorted(jobs, key=sort_key)


def build_project_package(project):
    """Build a runnable package (package.json + .bat) for the whole project queue."""
    from project_tools import build_package
    return build_package(project)

# ========================
# Database Models
# ========================

def _key_dir():
    if getattr(sys, 'frozen', False):
        return os.path.join(os.getenv('APPDATA') or os.path.expanduser('~'), 'AOS ETL Studio')
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), 'instance')


_FERNET = None


def _fernet():
    """Fernet key from AOS_DB_KEY, or generated once into <data dir>/.db_key (never served by the web server)."""
    global _FERNET
    if _FERNET is None:
        from cryptography.fernet import Fernet
        key = (os.getenv('AOS_DB_KEY') or '').strip().encode()
        if not key:
            key_file = os.path.join(_key_dir(), '.db_key')
            try:
                with open(key_file, 'rb') as fh:
                    key = fh.read().strip()
            except OSError:
                key = Fernet.generate_key()
                os.makedirs(_key_dir(), exist_ok=True)
                with open(key_file, 'wb') as fh:
                    fh.write(key)
        _FERNET = Fernet(key)
    return _FERNET


ENC_PREFIX = 'enc1:'


def encrypt_secret(value):
    if value is None or value == '':
        return value
    return ENC_PREFIX + _fernet().encrypt(str(value).encode('utf-8')).decode('ascii')


def decrypt_secret(value):
    """Decrypt a stored secret. Values without the prefix are legacy plaintext and returned unchanged."""
    if not value or not str(value).startswith(ENC_PREFIX):
        return value
    from cryptography.fernet import InvalidToken
    try:
        return _fernet().decrypt(str(value)[len(ENC_PREFIX):].encode('ascii')).decode('utf-8')
    except InvalidToken:
        logger.error('Could not decrypt a stored connection password (wrong or missing key file .db_key / AOS_DB_KEY)')
        return ''


from sqlalchemy.types import String as _SAString, TypeDecorator as _SATypeDecorator


class EncryptedString(_SATypeDecorator):
    """String column encrypted at rest; the rest of the code keeps reading and writing plain text."""
    impl = _SAString(1024)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return encrypt_secret(value)

    def process_result_value(self, value, dialect):
        return decrypt_secret(value)


def encrypt_legacy_passwords():
    """One-time upgrade: encrypt connection passwords still stored as plain text. Safe to call at every start."""
    from sqlalchemy import text
    rows = db.session.execute(text('SELECT id, password FROM db_connection')).fetchall()
    n = 0
    for cid, pw in rows:
        if pw and not str(pw).startswith(ENC_PREFIX):
            db.session.execute(text('UPDATE db_connection SET password = :p WHERE id = :i'),
                               {'p': encrypt_secret(pw), 'i': cid})
            n += 1
    if n:
        db.session.commit()
        logger.info(f'Encrypted {n} stored connection password(s)')
    return n


class User(db.Model, UserMixin):
    """User accounts for authentication"""
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(150), unique=True, nullable=False)
    email = db.Column(db.String(150), unique=True, nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)

    # Relationships
    connections = db.relationship('DBConnection', backref='user', lazy=True, cascade='all, delete-orphan')
    projects = db.relationship('Project', backref='user', lazy=True, cascade='all, delete-orphan')

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    def to_dict(self):
        return {
            'id': self.id,
            'username': self.username,
            'email': self.email
        }


@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))


class DBConnection(db.Model):
    """Database connection configuration"""
    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    name = db.Column(db.String(255), nullable=False)
    db_type = db.Column(db.String(50), nullable=False)  # postgres, mysql, oracle, etc.
    host = db.Column(db.String(255), nullable=False)
    port = db.Column(db.Integer, nullable=False)
    database = db.Column(db.String(255), nullable=False)
    username = db.Column(db.String(255), nullable=False)
    password = db.Column(EncryptedString, nullable=False)  # encrypted at rest (see EncryptedString)
    schema = db.Column(db.String(255), default='public')
    ssl_enabled = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    jobs = db.relationship('Job', backref='source_connection', foreign_keys='Job.source_connection_id')
    
    def to_dict(self):
        return {
            'id': self.id,
            'user_id': self.user_id,
            'name': self.name,
            'db_type': self.db_type,
            'host': self.host,
            'port': self.port,
            'database': self.database,
            'username': self.username,
            'has_password': bool(self.password),  # the password itself is never sent to the browser
            'schema': self.schema,
            'ssl_enabled': self.ssl_enabled,
            'created_at': self.created_at.isoformat()
        }


class Project(db.Model):
    """ETL Project"""
    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    name = db.Column(db.String(255), nullable=False)
    description = db.Column(db.Text, default='')
    version = db.Column(db.String(50), default='1.0.0')
    status = db.Column(db.String(50), default='active')  # active, archived, draft
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    jobs = db.relationship('Job', backref='project', lazy=True, cascade='all, delete-orphan')
    
    def to_dict(self):
        return {
            'id': self.id,
            'user_id': self.user_id,
            'name': self.name,
            'description': self.description,
            'version': self.version,
            'status': self.status,
            'job_count': len(self.jobs),
            'created_at': self.created_at.isoformat(),
            'updated_at': self.updated_at.isoformat()
        }


class Job(db.Model):
    """ETL Job within a project"""
    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    project_id = db.Column(db.String(36), db.ForeignKey('project.id'), nullable=False)
    source_connection_id = db.Column(db.String(36), db.ForeignKey('db_connection.id'))
    target_connection_id = db.Column(db.String(36), db.ForeignKey('db_connection.id'))
    
    name = db.Column(db.String(255), nullable=False)
    description = db.Column(db.Text, default='')
    job_type = db.Column(db.String(50))  # extract, transform, load, etl
    status = db.Column(db.String(50), default='draft')  # draft, ready, running, completed, failed
    
    config = db.Column(db.JSON, default=dict)  # Job configuration (tables, transformations, etc.)
    
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    logs = db.relationship('JobLog', backref='job', lazy=True, cascade='all, delete-orphan')
    
    target_connection = db.relationship('DBConnection', foreign_keys=[target_connection_id])
    
    def to_dict(self):
        return {
            'id': self.id,
            'project_id': self.project_id,
            'name': self.name,
            'description': self.description,
            'job_type': self.job_type,
            'status': self.status,
            'source_connection_id': self.source_connection_id,
            'target_connection_id': self.target_connection_id,
            'config': self.config,
            'created_at': self.created_at.isoformat(),
            'updated_at': self.updated_at.isoformat()
        }


class JobLog(db.Model):
    """Job execution logs"""
    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    job_id = db.Column(db.String(36), db.ForeignKey('job.id'), nullable=False)
    
    status = db.Column(db.String(50))  # running, success, failed, warning
    message = db.Column(db.Text)
    rows_processed = db.Column(db.Integer, default=0)
    duration_seconds = db.Column(db.Float, default=0)
    
    started_at = db.Column(db.DateTime, default=datetime.utcnow)
    completed_at = db.Column(db.DateTime)
    
    def to_dict(self):
        return {
            'id': self.id,
            'job_id': self.job_id,
            'status': self.status,
            'message': self.message,
            'rows_processed': self.rows_processed,
            'duration_seconds': self.duration_seconds,
            'started_at': self.started_at.isoformat(),
            'completed_at': self.completed_at.isoformat() if self.completed_at else None
        }


# ========================
# Authentication Routes
# ========================

import re as _re
import threading as _threading
import time as _time

_RATE_HITS = {}
_RATE_LOCK = _threading.Lock()


def rate_blocked(key, limit, window, record=True):
    """Tiny in-memory sliding-window limiter (per process). True when the key already made
    `limit` hits in the last `window` seconds. record=False only checks. Off while testing."""
    if app.config.get('TESTING'):
        return False
    now = _time.time()
    with _RATE_LOCK:
        hits = [t for t in _RATE_HITS.get(key, []) if now - t < window]
        blocked = len(hits) >= limit
        if record and not blocked:
            hits.append(now)
        _RATE_HITS[key] = hits
        if len(_RATE_HITS) > 5000:   # keep memory bounded
            for k in [k for k, v in _RATE_HITS.items() if not v or now - v[-1] >= window][:1000]:
                _RATE_HITS.pop(k, None)
    return blocked


def too_many():
    return jsonify({'error': 'Too many attempts. Please wait a few minutes and try again.'}), 429


@app.route('/api/auth/register', methods=['POST'])
def register():
    """Register a new user"""
    data = request.get_json(silent=True)
    data = data if isinstance(data, dict) else {}
    username = str(data.get('username') or '').strip()
    email = str(data.get('email') or '').strip()
    password = str(data.get('password') or '')

    if not username or not email or not password:
        return jsonify({'error': 'Missing required fields'}), 400
    if rate_blocked(f'register:{request.remote_addr}', 20, 3600):
        return too_many()
    if not _re.fullmatch(r'[A-Za-z0-9_.@-]{3,64}', username):
        return jsonify({'error': 'Username must be 3-64 characters: letters, digits and _ . @ -'}), 400
    if len(email) > 254 or not _re.fullmatch(r'[^@ ]+@[^@ ]+[.][^@ ]+', email):
        return jsonify({'error': 'Please enter a valid email address'}), 400
    if len(password) < 8:
        return jsonify({'error': 'Password must be at least 8 characters'}), 400

    if User.query.filter((User.username == username) | (User.email == email)).first():
        return jsonify({'error': 'Username or email already exists'}), 400

    user = User(username=username, email=email)
    user.set_password(password)
    db.session.add(user)
    try:
        db.session.commit()
    except Exception:   # two requests registered the same name at the same time
        db.session.rollback()
        return jsonify({'error': 'Username or email already exists'}), 400

    return jsonify({
        'message': 'User registered successfully',
        'user_id': user.id
    }), 201


@app.route('/api/auth/login', methods=['POST'])
def login():
    """Login a user"""
    data = request.get_json(silent=True)
    data = data if isinstance(data, dict) else {}
    username = data.get('username')
    password = data.get('password')

    if not username or not password:
        return jsonify({'error': 'Missing username or password'}), 400

    login_key = f'login:{request.remote_addr}:{str(username).lower()}'
    if rate_blocked(login_key, 10, 300, record=False):
        return too_many()

    user = User.query.filter_by(username=username).first()
    if not user or not user.check_password(password):
        rate_blocked(login_key, 10, 300)   # count failed attempts only
        return jsonify({'error': 'Invalid username or password'}), 401

    login_user(user)
    return jsonify({
        'message': 'Logged in successfully',
        'user_id': user.id
    }), 200


@app.route('/api/auth/logout', methods=['POST'])
@login_required
def logout():
    """Logout the current user"""
    logout_user()
    return jsonify({'message': 'Logged out successfully'}), 200


@app.route('/api/auth/me', methods=['GET'])
def auth_me():
    """Get details of the current authenticated user"""
    if current_user.is_authenticated:
        return jsonify(current_user.to_dict()), 200
    return jsonify({'error': 'Unauthenticated'}), 401


RESET_TOKEN_MAX_AGE = 30 * 60  # seconds


def _reset_serializer():
    from itsdangerous import URLSafeTimedSerializer
    return URLSafeTimedSerializer(app.config['SECRET_KEY'], salt='aos-password-reset')


def _pw_fingerprint(user):
    """Changes whenever the password changes, so a reset token works only once."""
    import hashlib
    return hashlib.sha256((user.password_hash or '').encode('utf-8')).hexdigest()[:16]


def make_reset_token(user):
    return _reset_serializer().dumps({'uid': user.id, 'ph': _pw_fingerprint(user)})


def smtp_configured():
    mail_username = os.getenv('MAIL_USERNAME')
    return bool(mail_username) and mail_username != 'your-email@gmail.com'


def send_recovery_email(recipient_email, reset_link):
    """Send a password-reset link via SMTP. Returns (ok, detail); detail is for the server log only."""
    mail_server = os.getenv('MAIL_SERVER', 'smtp.gmail.com')
    mail_port = int(os.getenv('MAIL_PORT', 587))
    mail_username = os.getenv('MAIL_USERNAME')
    mail_password = os.getenv('MAIL_PASSWORD')
    mail_use_tls = os.getenv('MAIL_USE_TLS', 'True').lower() in ('true', '1', 'yes')

    if not smtp_configured():
        return False, 'SMTP not configured'

    try:
        msg = MIMEMultipart()
        msg['From'] = mail_username
        msg['To'] = recipient_email
        msg['Subject'] = 'AOS Studio - Password Reset'

        body = f"""Hello,

A password reset was requested for your AOS Studio account.

Open this link to choose a new password (valid for {RESET_TOKEN_MAX_AGE // 60} minutes, single use):
{reset_link}

If you did not request this, you can ignore this email: your password has not been changed.

Best regards,
AOS Studio Team
"""
        msg.attach(MIMEText(body, 'plain'))

        server = smtplib.SMTP(mail_server, mail_port, timeout=10)
        if mail_use_tls:
            server.starttls()
        if mail_username and mail_password and mail_password != 'your-app-password':
            server.login(mail_username, mail_password)
        server.send_message(msg)
        server.quit()
        return True, "sent"
    except Exception as e:
        logger.error(f"Failed to send recovery email: {e}")
        return False, str(e)


@app.route('/api/auth/forgot-password', methods=['POST'])
def forgot_password():
    """Request a password reset link. The answer never says whether the email has an account,
    and the password is NOT changed here: it changes only when the link is used."""
    data = request.get_json(silent=True) or {}
    email = str(data.get('email') or '').strip()
    if not email:
        return jsonify({'error': 'Email address is required'}), 400
    if rate_blocked(f'forgot:{request.remote_addr}', 5, 600):
        return too_many()

    user = User.query.filter_by(email=email).first()
    if user:
        base = (os.getenv('APP_BASE_URL') or request.host_url).rstrip('/')
        link = f"{base}/?reset_token={make_reset_token(user)}"
        ok, detail = send_recovery_email(email, link)
        if not ok:
            # No SMTP (typical for the desktop app): the link goes to the server log only.
            logger.warning(f"Password reset requested for {email} but email was not sent ({detail}). Reset link: {link}")

    response = {'message': 'If an account exists for that email, a password reset link has been sent.'}
    if not smtp_configured():
        response['smtp_notice'] = 'Email is not configured on this server (MAIL_USERNAME / MAIL_PASSWORD), so no email can be sent. The server administrator can find the reset link in the server log.'
    return jsonify(response), 200


@app.route('/api/auth/reset-password', methods=['POST'])
def reset_password():
    """Set a new password using the token from the reset link."""
    from itsdangerous import BadSignature, SignatureExpired
    data = request.get_json(silent=True) or {}
    token = str(data.get('token') or '')
    new_password = str(data.get('new_password') or '')
    if len(new_password) < 8:
        return jsonify({'error': 'Password must be at least 8 characters'}), 400
    try:
        payload = _reset_serializer().loads(token, max_age=RESET_TOKEN_MAX_AGE)
    except SignatureExpired:
        return jsonify({'error': 'This reset link has expired. Please request a new one.'}), 400
    except BadSignature:
        return jsonify({'error': 'This reset link is not valid.'}), 400

    user = db.session.get(User, payload.get('uid')) if isinstance(payload, dict) else None
    if not user or payload.get('ph') != _pw_fingerprint(user):
        return jsonify({'error': 'This reset link is not valid or was already used.'}), 400

    user.set_password(new_password)
    db.session.commit()
    return jsonify({'message': 'Password updated. You can now log in.'}), 200


@app.route('/api/auth/profile', methods=['PUT'])
@login_required
def update_profile():
    """Update profile: email and/or password"""
    data = request.get_json(silent=True)
    data = data if isinstance(data, dict) else {}
    email = str(data.get('email') or '').strip()
    current_password = str(data.get('current_password') or '')
    new_password = str(data.get('new_password') or '')

    # Changing the email (used for password recovery) needs the current password, like changing the password
    if email and email != current_user.email:
        if not current_password:
            return jsonify({'error': 'Current password is required to change your email'}), 400
        if not current_user.check_password(current_password):
            return jsonify({'error': 'Current password is incorrect'}), 400
        if len(email) > 254 or not _re.fullmatch(r'[^@ ]+@[^@ ]+[.][^@ ]+', email):
            return jsonify({'error': 'Please enter a valid email address'}), 400
        existing = User.query.filter(User.email == email, User.id != current_user.id).first()
        if existing:
            return jsonify({'error': 'Email address is already in use by another account'}), 400
        current_user.email = email

    if new_password:
        if not current_password:
            return jsonify({'error': 'Current password is required to set a new password'}), 400
        if not current_user.check_password(current_password):
            return jsonify({'error': 'Current password is incorrect'}), 400
        if len(new_password) < 8:
            return jsonify({'error': 'New password must be at least 8 characters'}), 400
        current_user.set_password(new_password)

    db.session.commit()
    return jsonify({
        'message': 'Profile updated successfully',
        'user': current_user.to_dict()
    }), 200


# ========================
# Database Connection Routes
# ========================

@app.route('/api/source-types', methods=['GET'])
@login_required
def get_source_types():
    """Return supported database and API source types for the connection UI"""
    return jsonify([
        {'id': key, **value}
        for key, value in SUPPORTED_SOURCE_TYPES.items()
    ]), 200


@app.route('/api/connections', methods=['GET'])
@login_required
def get_connections():
    """Get all database connections for the logged-in user"""
    connections = DBConnection.query.filter_by(user_id=current_user.id).all()
    return jsonify([conn.to_dict() for conn in connections]), 200


@app.route('/api/connections', methods=['POST'])
@login_required
def create_connection():
    """Create a new database connection for the logged-in user"""
    data = request.get_json() or {}
    source_type = get_source_type(data.get('db_type'))
    if not source_type:
        return jsonify({'error': 'Unsupported source type'}), 400
    
    connection = DBConnection(
        user_id=current_user.id,
        name=data['name'],
        db_type=data['db_type'],
        host=data['host'],
        port=data['port'],
        database=data['database'],
        username=data['username'],
        password=data['password'],
        schema=data.get('schema', 'public'),
        ssl_enabled=data.get('ssl_enabled', False)
    )
    
    # Test connection
    if not app.config.get('TESTING'):
        success, err_msg = test_connection(connection)
        if not success:
            return jsonify({'error': f'Failed to connect to database: {err_msg}'}), 400
    
    db.session.add(connection)
    db.session.commit()
    
    logger.info(f"Connection created: {connection.name} for user {current_user.username}")
    return jsonify(connection.to_dict()), 201


@app.route('/api/connections/<connection_id>', methods=['GET'])
@login_required
def get_connection(connection_id):
    """Get a specific database connection for the logged-in user"""
    connection = DBConnection.query.filter_by(id=connection_id, user_id=current_user.id).first_or_404()
    return jsonify(connection.to_dict()), 200


@app.route('/api/connections/<connection_id>', methods=['PUT'])
@login_required
def update_connection(connection_id):
    """Update a database connection"""
    connection = DBConnection.query.filter_by(id=connection_id, user_id=current_user.id).first_or_404()
    
    data = request.get_json() or {}
    connection.name = data.get('name', connection.name)
    connection.db_type = data.get('db_type', connection.db_type)
    connection.host = data.get('host', connection.host)
    connection.port = data.get('port', connection.port)
    connection.database = data.get('database', connection.database)
    connection.username = data.get('username', connection.username)
    if data.get('password'):
        connection.password = data['password']
    connection.schema = data.get('schema', connection.schema)
    connection.ssl_enabled = data.get('ssl_enabled', connection.ssl_enabled)
    
    if not app.config.get('TESTING'):
        success, err_msg = test_connection(connection)
        if not success:
            return jsonify({'error': f'Failed to connect to database: {err_msg}'}), 400
    
    db.session.commit()
    return jsonify(connection.to_dict()), 200


@app.route('/api/connections/<connection_id>/test', methods=['POST'])
@login_required
def test_db_connection(connection_id):
    """Test a database connection"""
    connection = DBConnection.query.filter_by(id=connection_id, user_id=current_user.id).first_or_404()
    
    if app.config.get('TESTING'):
        return jsonify({'message': 'Connection successful'}), 200
    
    success, err_msg = test_connection(connection)
    if success:
        return jsonify({'message': 'Connection successful'}), 200
    return jsonify({'error': f'Connection failed: {err_msg}'}), 400


@app.route('/api/connections/<connection_id>', methods=['DELETE'])
@login_required
def delete_connection(connection_id):
    """Delete a database connection"""
    connection = DBConnection.query.filter_by(id=connection_id, user_id=current_user.id).first_or_404()

    try:
        # Detach jobs that reference this connection (source or target) so the
        # delete never trips a foreign-key constraint.
        detached = 0
        for col in ('source_connection_id', 'target_connection_id'):
            detached += Job.query.filter(getattr(Job, col) == connection.id).update(
                {col: None}, synchronize_session=False)
        db.session.delete(connection)
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': f'Could not delete connection: {e}'}), 500
    return jsonify({'message': 'Connection deleted', 'jobs_detached': detached}), 200


@app.route('/api/connections/<connection_id>/schemas', methods=['GET'])
@login_required
def get_schemas(connection_id):
    """Get schemas from a database or API source"""
    connection = DBConnection.query.filter_by(id=connection_id, user_id=current_user.id).first_or_404()
    
    try:
        schemas = fetch_source_schemas(connection)
        return jsonify({'schemas': schemas}), 200
    except Exception as e:
        logger.error(f"Error fetching schemas: {str(e)}")
        return jsonify({'error': str(e)}), 500


@app.route('/api/connections/<connection_id>/tables', methods=['GET'])
@login_required
def get_tables(connection_id):
    """Get tables from a database"""
    connection = DBConnection.query.filter_by(id=connection_id, user_id=current_user.id).first_or_404()
    schema = request.args.get('schema') or connection.schema or 'public'
    
    try:
        tables = fetch_source_tables(connection, schema)
        return jsonify({'tables': tables}), 200
    except Exception as e:
        logger.error(f"Error fetching tables: {str(e)}")
        return jsonify({'error': str(e)}), 500


def format_oracle_data_type(data_type, data_length=None, data_precision=None, data_scale=None, char_length=None):
    dt = str(data_type).upper().strip()
    if dt in ('VARCHAR2', 'NVARCHAR2', 'CHAR', 'NCHAR'):
        len_val = char_length or data_length or 255
        return f"{dt}({len_val})"
    elif dt in ('NUMBER', 'NUMERIC'):
        if data_precision is not None and data_scale is not None:
            if data_scale == 0:
                return f"NUMBER({data_precision})"
            return f"NUMBER({data_precision},{data_scale})"
        elif data_precision is not None:
            return f"NUMBER({data_precision})"
        return "NUMBER"
    elif dt in ('FLOAT', 'BINARY_FLOAT', 'BINARY_DOUBLE'):
        return dt
    elif dt in ('DATE', 'TIMESTAMP', 'TIMESTAMP(6)', 'CLOB', 'BLOB', 'RAW'):
        return dt
    return dt


def format_postgres_data_type(data_type, char_len=None, num_prec=None, num_scale=None, udt_name=None):
    dt = str(data_type).lower().strip()
    if char_len is not None:
        return f"varchar({char_len})"
    elif num_prec is not None:
        if num_scale is not None and num_scale > 0:
            return f"numeric({num_prec},{num_scale})"
        elif num_prec not in (32, 64):
            return f"numeric({num_prec})"
        else:
            return dt
    elif dt == 'user-defined' and udt_name:
        return str(udt_name)
    return dt


def format_dbapi_column_type(col_desc, db_type):
    if len(col_desc) < 2 or col_desc[1] is None:
        return 'VARCHAR'
    
    type_obj = col_desc[1]
    t_raw = getattr(type_obj, 'name', str(type_obj))
    t_clean = t_raw.replace('DB_TYPE_', '').replace('<DbType ', '').replace('<cx_Oracle.DbType ', '').replace('>', '').strip().upper()
    
    if db_type == 'oracle':
        if t_clean in ('NUMBER', 'NUMERIC'):
            prec = col_desc[4] if len(col_desc) > 4 else None
            scale = col_desc[5] if len(col_desc) > 5 else None
            if prec is not None and scale is not None:
                return f"NUMBER({prec})" if scale == 0 else f"NUMBER({prec},{scale})"
            elif prec is not None:
                return f"NUMBER({prec})"
            return "NUMBER"
        elif any(v in t_clean for v in ('VARCHAR', 'STRING', 'CHAR')):
            sz = col_desc[2] or (col_desc[3] if len(col_desc) > 3 else None)
            if sz and 0 < sz < 4000:
                return f"VARCHAR2({sz})"
            return "VARCHAR2(255)"
        elif 'DATE' in t_clean:
            return "DATE"
        elif 'TIMESTAMP' in t_clean:
            return "TIMESTAMP"
        elif 'CLOB' in t_clean or 'TEXT' in t_clean:
            return "CLOB"
        elif 'BLOB' in t_clean:
            return "BLOB"
        return t_clean
    elif db_type == 'postgres':
        PG_OIDS = {
            16: 'boolean', 20: 'bigint', 21: 'smallint', 23: 'integer',
            25: 'text', 700: 'real', 701: 'double precision', 1042: 'char',
            1043: 'varchar', 1082: 'date', 1083: 'time', 1114: 'timestamp',
            1184: 'timestamptz', 1700: 'numeric', 2950: 'uuid', 3802: 'jsonb'
        }
        if isinstance(type_obj, int) and type_obj in PG_OIDS:
            base_type = PG_OIDS[type_obj]
            if base_type == 'varchar' and len(col_desc) > 2 and col_desc[2]:
                return f"varchar({col_desc[2]})"
            return base_type
        return t_clean.lower()
    else:
        return t_clean


def infer_query_column_type(expr, col_name):
    expr_upper = expr.upper()
    col_upper = col_name.upper()
    
    if any(k in expr_upper for k in ('TO_NUMBER', 'COUNT(', 'SUM(', 'AVG(', 'MONTHS_BETWEEN', 'MOD(', 'CALC_')):
        return 'NUMBER'
    if any(k in expr_upper for k in ('TO_CHAR', 'DECODE', 'NVL(', 'COALESCE', 'SUBSTR', '||', 'GET_ICD')):
        return 'VARCHAR2(255)'
    if any(k in expr_upper for k in ('SYSDATE', 'TO_DATE', 'ADD_MONTHS', 'TRUNC(SYSDATE')):
        return 'DATE'
        
    if any(col_upper.endswith(s) for s in ('_ID', 'ID', '_NO', 'NO', '_NUM', 'NUMBER', '_YEAR', '_MONTH', '_DAY', '_SEQ', '_PRICE', '_PERCENT', '_COUNT')) or col_upper.startswith('AGE_'):
        return 'NUMBER'
    if any(col_upper.endswith(s) for s in ('_DATE', 'DATE', 'DOB', '_TIME')):
        return 'DATE'
    if any(col_upper.startswith(s) for s in ('IS_', 'HAS_', 'CAN_')) or col_upper.endswith('_FLAG') or col_upper in ('ISCANCELED', 'ISCOMPLETED'):
        return 'NUMBER(1)'
    if any(col_upper.endswith(s) for s in ('_NAME', 'NAME', '_DESC', '_COMMENT', '_TEXT', '_CODE', 'SEX')):
        return 'VARCHAR2(255)'
        
    return 'VARCHAR2(100)'


_COLUMN_CACHE = {}
_COLUMN_CACHE_TTL = 600  # seconds; the Refresh Columns button bypasses it


@app.route('/api/connections/<connection_id>/columns', methods=['POST', 'GET'])
@login_required
def get_connection_columns(connection_id):
    """Fetch column names and accurate data types for a table or custom SQL query"""
    connection = DBConnection.query.filter_by(id=connection_id, user_id=current_user.id).first_or_404()
    
    if request.method == 'POST':
        data = request.get_json(silent=True) or {}
    else:
        data = request.args.to_dict()
        
    table_name = (data.get('table') or '').strip()
    query_str = (data.get('query') or '').strip()
    context = data.get('context') or {}
    schema = data.get('schema') or connection.schema or 'public'
    
    if not table_name and not query_str:
        return jsonify({'error': 'Please provide either a table name or a query'}), 400
        
    import hashlib, time as _time
    cache_key = (connection_id, schema, table_name,
                 hashlib.md5((query_str + json.dumps(context, sort_keys=True, default=str)).encode()).hexdigest())
    force = str(data.get('refresh', '')).lower() in ('1', 'true', 'yes')
    hit = _COLUMN_CACHE.get(cache_key)
    if hit and not force and _time.time() - hit[0] < _COLUMN_CACHE_TTL:
        return jsonify({'columns': hit[1], 'cached': True}), 200

    try:
        from etl_engine import resolve_context_variables
        conn = connect_source(connection)
        cursor = conn.cursor()
        columns = []
        
        if query_str:
            resolved_sql = resolve_context_variables(query_str, context)
            # WHERE 1=0: the DB only parses the statement and returns column
            # metadata - it never executes the (possibly heavy) query.
            if connection.db_type == 'oracle':
                test_sql = f"SELECT * FROM ({resolved_sql}) WHERE 1 = 0"
            else:
                test_sql = f"SELECT * FROM ({resolved_sql}) AS _tbl_sub WHERE 1 = 0"
            
            cursor.execute(test_sql)
            if cursor.description:
                for col in cursor.description:
                    col_name = str(col[0])
                    col_type = format_dbapi_column_type(col, connection.db_type)
                    columns.append({'name': col_name, 'type': col_type})
        else:
            # Query physical table columns with full precision and data types
            if connection.db_type == 'oracle':
                owner_name = (schema or connection.username or '').strip().upper()
                cursor.execute("""
                    SELECT column_name, data_type, data_length, data_precision, data_scale, char_length
                    FROM all_tab_columns
                    WHERE owner = :owner AND table_name = :tname
                    ORDER BY column_id
                """, owner=owner_name, tname=table_name.upper())
                rows = cursor.fetchall()
                if not rows:
                    cursor.execute("""
                        SELECT column_name, data_type, data_length, data_precision, data_scale, char_length
                        FROM all_tab_columns
                        WHERE table_name = :tname
                        ORDER BY column_id
                    """, tname=table_name.upper())
                    rows = cursor.fetchall()
                if not rows:
                    cursor.execute("""
                        SELECT column_name, data_type, data_length, data_precision, data_scale, char_length
                        FROM user_tab_columns
                        WHERE table_name = :tname
                        ORDER BY column_id
                    """, tname=table_name.upper())
                    rows = cursor.fetchall()

                columns = [
                    {
                        'name': row[0],
                        'type': format_oracle_data_type(row[1], row[2], row[3], row[4], row[5])
                    }
                    for row in rows
                ]

                if not columns:
                    if not re.match(r'^[A-Za-z0-9_$.]+$', table_name or ''):
                        return jsonify({'error': 'Invalid table name'}), 400
                    cursor.execute(f"SELECT * FROM {table_name} WHERE ROWNUM = 1")
                    if cursor.description:
                        columns = [{'name': str(c[0]), 'type': format_dbapi_column_type(c, 'oracle')} for c in cursor.description]
            elif connection.db_type == 'postgres':
                cursor.execute("""
                    SELECT column_name, data_type, character_maximum_length, numeric_precision, numeric_scale, udt_name
                    FROM information_schema.columns
                    WHERE (table_schema = %s OR %s = '') AND (table_name = %s OR lower(table_name) = lower(%s))
                    ORDER BY ordinal_position
                """, (schema, schema, table_name, table_name))
                rows = cursor.fetchall()
                columns = [
                    {
                        'name': row[0],
                        'type': format_postgres_data_type(row[1], row[2], row[3], row[4], row[5])
                    }
                    for row in rows
                ]
                if not columns:
                    if not re.match(r'^[A-Za-z0-9_$.]+$', table_name or '') or (schema and not re.match(r'^[A-Za-z0-9_$.]+$', schema)):
                        return jsonify({'error': 'Invalid schema or table name'}), 400
                    cursor.execute(f'SELECT * FROM "{schema}"."{table_name}" LIMIT 1')
                    if cursor.description:
                        columns = [{'name': str(c[0]), 'type': format_dbapi_column_type(c, 'postgres')} for c in cursor.description]
            elif connection.db_type in ('mysql', 'mariadb'):
                if not re.match(r'^[A-Za-z0-9_$.]+$', table_name or ''):
                    return jsonify({'error': 'Invalid table name'}), 400
                cursor.execute(f"DESCRIBE `{table_name}`")
                columns = [{'name': row[0], 'type': str(row[1]).upper()} for row in cursor.fetchall()]
            elif connection.db_type == 'sqlite':
                if not re.match(r'^[A-Za-z0-9_$.]+$', table_name or ''):
                    return jsonify({'error': 'Invalid table name'}), 400
                cursor.execute(f"PRAGMA table_info({table_name})")
                columns = [{'name': row[1], 'type': (row[2] or 'TEXT').upper()} for row in cursor.fetchall()]
            else:
                if not re.match(r'^[A-Za-z0-9_$.]+$', table_name or ''):
                    return jsonify({'error': 'Invalid table name'}), 400
                cursor.execute(f"SELECT * FROM {table_name} LIMIT 1")
                if cursor.description:
                    columns = [{'name': str(c[0]), 'type': format_dbapi_column_type(c, connection.db_type)} for c in cursor.description]
                    
        cursor.close()
        conn.close()
        if columns:
            _COLUMN_CACHE[cache_key] = (_time.time(), columns)
        return jsonify({'columns': columns}), 200
        
    except Exception as e:
        logger.error(f"Error fetching columns for connection {connection_id}: {str(e)}")
        # Offline / Fallback: If custom SQL query was provided, extract column aliases and infer data types
        if query_str:
            try:
                import re
                clean_q = re.sub(r'/\*.*?\*/', '', query_str, flags=re.DOTALL)
                clean_q = re.sub(r'--.*?$', '', clean_q, flags=re.MULTILINE)
                m = re.search(r'SELECT\s+(.*?)\s+FROM\s+', clean_q, flags=re.IGNORECASE | re.DOTALL)
                if m:
                    select_part = m.group(1).strip()
                    cols_raw = []
                    curr = []
                    depth = 0
                    for ch in select_part:
                        if ch == '(':
                            depth += 1
                        elif ch == ')':
                            depth = max(0, depth - 1)
                        elif ch == ',' and depth == 0:
                            cols_raw.append(''.join(curr).strip())
                            curr = []
                            continue
                        curr.append(ch)
                    if curr:
                        cols_raw.append(''.join(curr).strip())

                    parsed_cols = []
                    for c in cols_raw:
                        c_clean = c.strip()
                        alias_m = re.search(r'(?:AS\s+)?([A-Za-z0-9_#$]+)$', c_clean, flags=re.IGNORECASE)
                        if alias_m:
                            col_name = alias_m.group(1).upper()
                            if col_name not in [p['name'] for p in parsed_cols]:
                                inferred_type = infer_query_column_type(c_clean, col_name)
                                parsed_cols.append({'name': col_name, 'type': inferred_type})
                    if parsed_cols:
                        logger.info(f"Successfully extracted {len(parsed_cols)} columns with inferred types from query text fallback")
                        return jsonify({'columns': parsed_cols, 'warning': f'Extracted from query definition ({str(e)})'}), 200
            except Exception as parse_err:
                logger.error(f"Fallback parse failed: {parse_err}")

        return jsonify({'error': str(e)}), 500


# ========================
# Project Routes
# ========================

@app.route('/api/projects', methods=['GET'])
@login_required
def get_projects():
    """Get all projects for the logged-in user"""
    projects = Project.query.filter_by(user_id=current_user.id).all()
    return jsonify([p.to_dict() for p in projects]), 200


@app.route('/api/projects', methods=['POST'])
@login_required
def create_project():
    """Create a new project for the logged-in user"""
    data = request.get_json() or {}
    
    project = Project(
        user_id=current_user.id,
        name=data['name'],
        description=data.get('description', '')
    )
    
    db.session.add(project)
    db.session.commit()
    
    logger.info(f"Project created: {project.name} for user {current_user.username}")
    return jsonify(project.to_dict()), 201


@app.route('/api/projects/<project_id>', methods=['GET'])
@login_required
def get_project(project_id):
    """Get a specific project for the logged-in user"""
    project = Project.query.filter_by(id=project_id, user_id=current_user.id).first_or_404()
    
    project_data = project.to_dict()
    project_data['jobs'] = [j.to_dict() for j in project.jobs]
    return jsonify(project_data), 200


@app.route('/api/projects/<project_id>', methods=['PUT'])
@login_required
def update_project(project_id):
    """Update a project"""
    project = Project.query.filter_by(id=project_id, user_id=current_user.id).first_or_404()
    
    data = request.get_json() or {}
    project.name = data.get('name', project.name)
    project.description = data.get('description', project.description)
    project.version = data.get('version', project.version)
    project.status = data.get('status', project.status)
    
    db.session.commit()
    return jsonify(project.to_dict()), 200


@app.route('/api/projects/<project_id>', methods=['DELETE'])
@login_required
def delete_project(project_id):
    """Delete a project"""
    project = Project.query.filter_by(id=project_id, user_id=current_user.id).first_or_404()
    
    try:
        # Cascades to every job and job log under the project.
        job_count = len(project.jobs)
        db.session.delete(project)
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': f'Could not delete project: {e}'}), 500
    return jsonify({'message': 'Project deleted', 'jobs_deleted': job_count}), 200


@app.route('/api/projects/<project_id>/build', methods=['POST'])
@login_required
def build_project(project_id):
    """Build a runnable project package for Windows Task Scheduler."""
    project = Project.query.filter_by(id=project_id, user_id=current_user.id).first_or_404()
    if not project.jobs:
        return jsonify({'error': 'Project has no jobs to build'}), 400

    build = build_project_package(project)
    return jsonify({
        'message': 'Project build completed',
        'package_name': build['package_name'],
        'package_dir': build['package_dir'],
        'zip_path': build['zip_path'],
        'job_count': len(build['manifest']['jobs']),
        'jobs': build['manifest']['jobs']
    }), 201


@app.route('/api/projects/<project_id>/build/download', methods=['POST'])
@login_required
def build_project_download(project_id):
    """Build and download a runnable project package ZIP."""
    project = Project.query.filter_by(id=project_id, user_id=current_user.id).first_or_404()
    if not project.jobs:
        return jsonify({'error': 'Project has no jobs to build'}), 400

    build = build_project_package(project)
    return send_file(
        build['zip_path'],
        as_attachment=True,
        download_name=os.path.basename(build['zip_path'])
    )


# ========================
# Job Routes
# ========================

@app.route('/api/projects/<project_id>/jobs', methods=['GET'])
@login_required
def get_jobs(project_id):
    """Get all jobs in a project"""
    project = Project.query.filter_by(id=project_id, user_id=current_user.id).first_or_404()
    
    jobs = Job.query.filter_by(project_id=project_id).all()
    return jsonify([j.to_dict() for j in jobs]), 200


def validate_master_config(project_id, job_id, config):
    """Return an error string if a master job's children are invalid, else None."""
    children = (config or {}).get('children')
    if not isinstance(children, list) or not children:
        return 'A master job needs at least one job to run.'
    by_id = {j.id: j for j in Job.query.filter_by(project_id=project_id).all()}

    def reaches(start_id, target_id, seen):
        job = by_id.get(start_id)
        if not job or start_id in seen:
            return False
        seen.add(start_id)
        for ch in ((job.config or {}).get('children') or []) if job.job_type == 'master' else []:
            cid = ch.get('job_id')
            if cid == target_id or reaches(cid, target_id, seen):
                return True
        return False

    for ch in children:
        cid = ch.get('job_id')
        if cid not in by_id:
            return 'A selected job does not belong to this project.'
        if job_id and (cid == job_id or reaches(cid, job_id, set())):
            return 'A master job cannot contain itself (circular reference).'
    return None


def foreign_connection_ids(source_id, target_id, config):
    """Connection ids used by a job (source, target, join/step connections) that the current user does not own."""
    ids = {i for i in (source_id, target_id) if i}
    try:
        from project_tools import _extra_connection_ids
        ids |= set(_extra_connection_ids(config if isinstance(config, dict) else {}))
    except Exception:
        pass
    if not ids:
        return []
    owned = {c.id for c in DBConnection.query.filter(
        DBConnection.id.in_(list(ids)), DBConnection.user_id == current_user.id).all()}
    return sorted(ids - owned)


@app.route('/api/projects/<project_id>/jobs', methods=['POST'])
@login_required
def create_job(project_id):
    """Create a new job in a project"""
    project = Project.query.filter_by(id=project_id, user_id=current_user.id).first_or_404()

    data = request.get_json() or {}
    if data.get('job_type') == 'master':
        err = validate_master_config(project_id, None, data.get('config'))
        if err:
            return jsonify({'error': err}), 400

    if foreign_connection_ids(data.get('source_connection_id'), data.get('target_connection_id'), data.get('config')):
        return jsonify({'error': 'Connection not found'}), 404

    job = Job(
        project_id=project_id,
        name=data['name'],
        description=data.get('description', ''),
        job_type=data.get('job_type', 'etl'),
        source_connection_id=data.get('source_connection_id'),
        target_connection_id=data.get('target_connection_id'),
        config=data.get('config', {})
    )
    
    db.session.add(job)
    db.session.commit()
    
    logger.info(f"Job created: {job.name} in project {project.name}")
    return jsonify(job.to_dict()), 201


@app.route('/api/jobs/<job_id>', methods=['GET'])
@login_required
def get_job(job_id):
    """Get a specific job"""
    job = Job.query.filter_by(id=job_id).first_or_404()
    project = Project.query.filter_by(id=job.project_id, user_id=current_user.id).first_or_404()
    
    job_data = job.to_dict()
    job_data['logs'] = [log.to_dict() for log in job.logs]
    return jsonify(job_data), 200


@app.route('/api/jobs/<job_id>', methods=['PUT'])
@login_required
def update_job(job_id):
    """Update a job"""
    job = Job.query.filter_by(id=job_id).first_or_404()
    project = Project.query.filter_by(id=job.project_id, user_id=current_user.id).first_or_404()
    
    data = request.get_json() or {}
    if data.get('job_type', job.job_type) == 'master':
        err = validate_master_config(job.project_id, job.id, data.get('config', job.config))
        if err:
            return jsonify({'error': err}), 400
    if foreign_connection_ids(data.get('source_connection_id', job.source_connection_id),
                              data.get('target_connection_id', job.target_connection_id),
                              data.get('config', job.config)):
        return jsonify({'error': 'Connection not found'}), 404
    job.name = data.get('name', job.name)
    job.description = data.get('description', job.description)
    job.job_type = data.get('job_type', job.job_type)
    job.source_connection_id = data.get('source_connection_id', job.source_connection_id)
    job.target_connection_id = data.get('target_connection_id', job.target_connection_id)
    job.config = data.get('config', job.config)
    
    db.session.commit()
    return jsonify(job.to_dict()), 200


@app.route('/api/jobs/<job_id>', methods=['DELETE'])
@login_required
def delete_job(job_id):
    """Delete a job"""
    job = Job.query.filter_by(id=job_id).first_or_404()
    project = Project.query.filter_by(id=job.project_id, user_id=current_user.id).first_or_404()
    
    try:
        db.session.delete(job)
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': f'Could not delete job: {e}'}), 500
    return jsonify({'message': 'Job deleted'}), 200


from jobs_extended import jobs_bp
app.register_blueprint(jobs_bp)
from project_tools import tools_bp
app.register_blueprint(tools_bp)


# ========================
# Runtime settings: log folder, file-log mode, max concurrent jobs
# ========================
import etl_features


@app.route('/api/settings/runtime', methods=['GET'])
@login_required
def get_runtime_settings():
    settings = etl_features.load_settings()
    settings['default_log_dir'] = etl_features.default_log_dir()
    settings['queue'] = etl_features.RUN_QUEUE.snapshot()
    return jsonify(settings), 200


@app.route('/api/settings/runtime', methods=['PUT'])
@login_required
def update_runtime_settings():
    try:
        settings = etl_features.save_settings(request.get_json(silent=True) or {})
    except (ValueError, OSError) as exc:
        return jsonify({'error': str(exc)}), 400
    settings['default_log_dir'] = etl_features.default_log_dir()
    settings['queue'] = etl_features.RUN_QUEUE.snapshot()
    return jsonify(settings), 200

# ========================
# Helper Functions
# ========================

def test_connection(connection):
    """Test database connection"""
    try:
        if connection.db_type in ('rest_api', 'graphql_api'):
            base_url = connection.host
            if not base_url.startswith(('http://', 'https://')):
                base_url = f'https://{base_url}'
            endpoint = connection.database or '/'
            url = f"{base_url.rstrip('/')}/{endpoint.lstrip('/')}"
            req = urlrequest.Request(url, method='GET')
            with urlrequest.urlopen(req, timeout=5) as response:
                if 200 <= response.status < 500:
                    return True, ""
                return False, f"HTTP Status Code: {response.status}"

        if get_source_type(connection.db_type):
            conn = connect_source(connection, timeout=5)
            conn.close()
            return True, ""
        return False, f"Unsupported db_type: {connection.db_type}"
    except Exception as e:
        logger.error(f"Connection test failed: {str(e)}")
        return False, str(e)


# ========================
# Static Routes
# ========================

@app.route('/')
def index():
    """Serve the main application"""
    return render_template('index.html')


@app.route('/static/assets/<path:filename>')
def static_assets(filename):
    """Serve brand assets only (send_from_directory blocks path traversal)."""
    return send_from_directory(ASSETS_DIR, filename)


@app.route('/favicon.ico')
@app.route('/app.ico')
def favicon():
    """Serve application icon"""
    return send_from_directory(app.root_path, 'app.ico', mimetype='image/vnd.microsoft.icon')



DATA_ACTIONS = {'insert', 'update', 'insert_or_update', 'update_or_insert', 'delete', 'scd_type_1', 'scd_type_2'}


@app.route('/api/jobs/<job_id>/datatype', methods=['GET', 'POST'])
@login_required
def job_datatype(job_id):
    """GET or POST column_types / match_keys / data_action for a job (owner only)."""
    job = Job.query.filter_by(id=job_id).first_or_404()
    Project.query.filter_by(id=job.project_id, user_id=current_user.id).first_or_404()

    cfg = dict(job.config or {})
    if request.method == 'GET':
        return jsonify({
            'column_types': cfg.get('column_types', {}),
            'match_keys': cfg.get('match_keys', []),
            'data_action': cfg.get('data_action', 'insert'),
        })

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({'error': 'JSON object body required'}), 400
    if 'data_action' in payload:
        action = str(payload['data_action'] or '').strip().lower()
        if action not in DATA_ACTIONS:
            return jsonify({'error': f'Unsupported data_action. Allowed: {", ".join(sorted(DATA_ACTIONS))}'}), 400
        payload['data_action'] = action
    if 'column_types' in payload and not isinstance(payload['column_types'], dict):
        return jsonify({'error': 'column_types must be an object'}), 400
    if 'match_keys' in payload and not isinstance(payload['match_keys'], list):
        return jsonify({'error': 'match_keys must be a list'}), 400
    if 'column_types' in payload:
        cfg['column_types'] = payload['column_types']
    if 'match_keys' in payload:
        cfg['match_keys'] = payload['match_keys']
    if 'data_action' in payload:
        cfg['data_action'] = payload['data_action']
    job.config = cfg
    db.session.commit()
    return jsonify({'status': 'updated', 'config': cfg})


@app.route('/health')
def health():
    """Health check endpoint"""
    return jsonify({
        'status': 'healthy',
        'timestamp': datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
    }), 200


# Error handlers
@app.errorhandler(404)
def not_found(error):
    return jsonify({'error': 'Not found'}), 404


@app.errorhandler(500)
def server_error(error):
    return jsonify({'error': 'Internal server error'}), 500


if __name__ == '__main__':
    with app.app_context():
        db.create_all()
        try:
            encrypt_legacy_passwords()
        except Exception as enc_err:
            logger.error(f'Password encryption upgrade failed: {enc_err}')
        try:
            from jobs_extended import close_orphan_logs
            close_orphan_logs()
        except Exception:
            pass
    
    # Default: this computer only. Set HOST=0.0.0.0 to serve the network. The Werkzeug debugger
    # (remote code execution) is never enabled on a non-loopback address.
    _host = os.getenv('HOST', '127.0.0.1').strip() or '127.0.0.1'
    _debug = os.getenv('FLASK_ENV') == 'development' and _host in ('127.0.0.1', 'localhost', '::1')
    app.run(
        host=_host,
        port=int(os.getenv('PORT', 5000)),
        debug=_debug
    )
