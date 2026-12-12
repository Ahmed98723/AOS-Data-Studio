"""
ETL Engine - Handles data extraction, transformation, and loading
Supports PostgreSQL, MySQL, Oracle, and other databases
"""

import psycopg2
import pymysql
import oracledb
import os
import sqlite3
import pandas as pd
import logging

# Initialize Oracle Instant Client if present to support older database versions (Thick mode)
try:
    base_dir = os.path.dirname(os.path.abspath(__file__))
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
from datetime import datetime, timezone
from typing import Dict, List, Any, Optional
import json
import time
import re
import threading
import sys
import traceback
import etl_features
import etl_transforms
from urllib import request as urlrequest
from urllib import parse as urlparse
from dataclasses import dataclass

logger = logging.getLogger(__name__)


def sanitize_sql_identifier(identifier: str) -> str:
    """Validate a SQL identifier (table, schema, or column name) to prevent SQL injection."""
    clean = (identifier or '').strip()
    if not clean or not re.match(r'^[A-Za-z_][A-Za-z0-9_$.]*$', clean):
        raise ValueError(f"Invalid SQL identifier: {identifier!r}")
    return clean


def _same_value(a, b) -> bool:
    """Equality for SCD change detection: Decimal 1.0 == float 1.0 == int 1, CHAR padding, tz-aware vs naive."""
    from decimal import Decimal, InvalidOperation
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, bool) or isinstance(b, bool):
        return bool(a) == bool(b)
    num = (int, float, Decimal)
    if isinstance(a, num) and isinstance(b, num):
        try:
            return Decimal(str(a)) == Decimal(str(b))
        except InvalidOperation:
            return a == b
    if isinstance(a, datetime) and isinstance(b, datetime):
        return a.replace(tzinfo=None) == b.replace(tzinfo=None)
    if isinstance(a, str) and isinstance(b, str):
        return a.rstrip() == b.rstrip()
    return a == b


def _pg_lenient_load() -> bool:
    """Opt-in legacy PostgreSQL load mode (AOS_PG_LENIENT_LOAD=1): ignore unique conflicts and FK/triggers."""
    return os.getenv('AOS_PG_LENIENT_LOAD', '').strip().lower() in ('1', 'true', 'yes')


def _pg_relax_checks(conn):
    """SET LOCAL lasts only for the current transaction (never leaks to the pooled connection).
    Runs in a savepoint so a non-superuser's permission error does not abort the load."""
    from sqlalchemy import text
    try:
        with conn.begin_nested():
            conn.execute(text("SET LOCAL session_replication_role = 'replica'"))
    except Exception as rep_err:
        logger.warning(f"Could not relax PostgreSQL FK/trigger checks (needs superuser): {rep_err}")

try:
    oracledb.defaults.arraysize = 10000
    oracledb.defaults.prefetchrows = 10001
except Exception:
    pass


def resolve_context_variables(query_str: str, context: Optional[Dict[str, Any]] = None) -> str:
    """
    Resolves Talend Java-style string concatenation and context variables in SQL queries.
    Example:
       `AND " + context.Full_Load +" = 2` with context={'Full_Load': 2}
       becomes `AND 2 = 2`
    """
    if not query_str or not isinstance(query_str, str):
        return query_str or ""

    resolved = query_str.strip()

    # If user pasted a full Java string literal wrapped in quotes: e.g. "SELECT ... "
    if len(resolved) >= 2:
        if (resolved.startswith('"') and resolved.endswith('"')) or (resolved.startswith("'") and resolved.endswith("'")):
            inner = resolved[1:-1].strip()
            if inner.upper().startswith('SELECT') or inner.upper().startswith('WITH') or '\n' in inner or ' FROM ' in inner.upper():
                resolved = inner

    if not context:
        context = {}

    resolved_context = dict(context)

    # Auto-detect referenced context variables
    found_vars = set(re.findall(r'context\.([A-Za-z0-9_]+)', resolved, re.IGNORECASE))
    
    # Auto-provide smart defaults for standard Talend context variables if not supplied
    for fvar in list(found_vars):
        fvar_lower = fvar.lower()
        if fvar_lower in ('time_zone', 'timezone'):
            matched_key = next((k for k in resolved_context if k.lower() in ('time_zone', 'timezone')), None)
            if not matched_key:
                resolved_context[fvar] = 3
        elif fvar_lower in ('full_load', 'fullload'):
            matched_key = next((k for k in resolved_context if k.lower() in ('full_load', 'fullload')), None)
            if not matched_key:
                resolved_context[fvar] = 2

    # Default Full_Load to 2 (incremental) if referenced in query but not explicitly defined
    if 'Full_Load' not in resolved_context and ('context.Full_Load' in resolved or 'Full_Load' in resolved):
        resolved_context['Full_Load'] = 2

    for var_name, var_value in resolved_context.items():
        val_str = str(var_value)

        # 1. Full Java concat: " + context.VarName + " or ' + context.VarName + '
        concat_pattern = re.compile(
            r'["\']\s*\+\s*context\.' + re.escape(var_name) + r'\s*\+\s*["\']',
            re.IGNORECASE
        )
        resolved = concat_pattern.sub(lambda _m, _v=val_str: _v, resolved)

        # 2. Concat with left quote: " + context.VarName
        concat_left = re.compile(
            r'["\']\s*\+\s*context\.' + re.escape(var_name),
            re.IGNORECASE
        )
        resolved = concat_left.sub(lambda _m, _v=val_str: _v, resolved)

        # 3. Concat with right quote: context.VarName + "
        concat_right = re.compile(
            r'context\.' + re.escape(var_name) + r'\s*\+\s*["\']',
            re.IGNORECASE
        )
        resolved = concat_right.sub(lambda _m, _v=val_str: _v, resolved)

        # 4. Template variables: {{context.VarName}}, {{VarName}}, ${context.VarName}, ${VarName}
        template_pattern = re.compile(
            r'(\{\{|\$\{)\s*(context\.)?' + re.escape(var_name) + r'\s*(\}\}|\})',
            re.IGNORECASE
        )
        resolved = template_pattern.sub(lambda _m, _v=val_str: _v, resolved)

        # 5. Direct `context.VarName`
        direct_pattern = re.compile(
            r'\bcontext\.' + re.escape(var_name) + r'\b',
            re.IGNORECASE
        )
        resolved = direct_pattern.sub(lambda _m, _v=val_str: _v, resolved)

    # Safety scrubber: Clean up any remaining unresolved Java string concatenations to prevent ORA-00904
    unresolved_concats = re.findall(r'["\']\s*\+\s*context\.([A-Za-z0-9_]+)\s*\+\s*["\']', resolved, re.IGNORECASE)
    for uvar in unresolved_concats:
        logger.warning(f"Unresolved context variable '{uvar}' found in query. Defaulting to 0 to prevent SQL syntax failure.")
        resolved = re.sub(r'["\']\s*\+\s*context\.' + re.escape(uvar) + r'\s*\+\s*["\']', '0', resolved, flags=re.IGNORECASE)

    # Scrubber for standalone remaining context.var
    remaining_contexts = re.findall(r'context\.([A-Za-z0-9_]+)', resolved, re.IGNORECASE)
    for rvar in remaining_contexts:
        logger.warning(f"Unresolved context variable 'context.{rvar}' in query. Defaulting to 0.")
        resolved = re.sub(r'\bcontext\.' + re.escape(rvar) + r'\b', '0', resolved, flags=re.IGNORECASE)

    return resolved


@dataclass
class ConnectionConfig:
    """Database connection configuration"""
    db_type: str
    host: str
    port: int
    database: str
    username: str
    password: str
    schema: str = 'public'
    ssl_enabled: bool = False


class DatabaseConnector:
    """Handles database connections for various database types"""

    def __init__(self, config: ConnectionConfig):
        self.config = config
        self.connection = None
        self.progress = None  # optional callback(done_rows, total_rows) after each committed batch

    def connect(self):
        """Establish database connection"""
        try:
            if self.config.db_type == 'postgres':
                conn_kwargs = {
                    'host': self.config.host,
                    'port': self.config.port,
                    'database': self.config.database,
                    'user': self.config.username,
                    'password': self.config.password,
                    'sslmode': 'require' if self.config.ssl_enabled else 'prefer'
                }
                if self.config.schema:
                    conn_kwargs['options'] = f"-c search_path={self.config.schema}"
                self.connection = psycopg2.connect(**conn_kwargs)
            elif self.config.db_type == 'mysql':
                self.connection = pymysql.connect(
                    host=self.config.host,
                    port=self.config.port,
                    database=self.config.database,
                    user=self.config.username,
                    password=self.config.password,
                    ssl_disabled=not self.config.ssl_enabled
                )
            elif self.config.db_type == 'mariadb':
                self.connection = pymysql.connect(
                    host=self.config.host,
                    port=self.config.port,
                    database=self.config.database,
                    user=self.config.username,
                    password=self.config.password,
                    ssl_disabled=not self.config.ssl_enabled
                )
            elif self.config.db_type == 'oracle':
                database = (self.config.database or '').strip()
                if database.startswith('('):
                    self.connection = oracledb.connect(
                        user=self.config.username,
                        password=self.config.password,
                        dsn=database
                    )
                else:
                    try:
                        dsn = oracledb.makedsn(self.config.host, self.config.port, service_name=database)
                        self.connection = oracledb.connect(
                            user=self.config.username,
                            password=self.config.password,
                            dsn=dsn
                        )
                    except oracledb.DatabaseError as ex:
                        err_msg = str(ex)
                        if 'ORA-12514' in err_msg or '12514' in err_msg:
                            logger.info(f"Service name '{database}' not found in listener. Retrying with SID...")
                            dsn_sid = oracledb.makedsn(self.config.host, self.config.port, sid=database)
                            self.connection = oracledb.connect(
                                user=self.config.username,
                                password=self.config.password,
                                dsn=dsn_sid
                            )
                        else:
                            raise
            elif self.config.db_type == 'sqlite':
                self.connection = sqlite3.connect(self.config.database)
            elif self.config.db_type in ('rest_api', 'graphql_api'):
                # API connections are stateless; requests are issued on demand.
                self.connection = True
            else:
                raise ValueError(f"Unsupported database type: {self.config.db_type}")

            logger.info(f"Connected to {self.config.db_type} database: {self.config.database}")
            return True
        except Exception as e:
            logger.error(f"Connection failed: {str(e)}")
            return False

    def disconnect(self):
        """Close database connection"""
        if self.connection:
            try:
                self.connection.close()
            except Exception:
                pass
            logger.info("Database connection closed")
        if getattr(self, '_sa_engine', None) is not None:
            try:
                self._sa_engine.dispose()
            except Exception:
                pass
            self._sa_engine = None

    def get_sqlalchemy_engine(self):
        """Create or return a cached SQLAlchemy engine for robust DataFrame loading"""
        if getattr(self, '_sa_engine', None) is not None:
            return self._sa_engine

        try:
            from sqlalchemy import create_engine
            import urllib.parse
            encoded_pass = urllib.parse.quote_plus(self.config.password or '')

            encoded_user = urllib.parse.quote_plus(self.config.username or '')
            if self.config.db_type == 'postgres':
                url = f"postgresql+psycopg2://{encoded_user}:{encoded_pass}@{self.config.host}:{self.config.port}/{self.config.database}"
                connect_args = {}
                if self.config.schema:
                    connect_args['options'] = f"-c search_path={self.config.schema}"
                if getattr(self.config, 'ssl_enabled', False):
                    connect_args['sslmode'] = 'require'
                self._sa_engine = create_engine(url, connect_args=connect_args)
            elif self.config.db_type in ('mysql', 'mariadb'):
                url = f"mysql+pymysql://{encoded_user}:{encoded_pass}@{self.config.host}:{self.config.port}/{self.config.database}"
                my_args = {'ssl': {'check_hostname': False}} if getattr(self.config, 'ssl_enabled', False) else {}
                self._sa_engine = create_engine(url, connect_args=my_args)
            elif self.config.db_type == 'oracle':
                url = f"oracle+oracledb://{encoded_user}:{encoded_pass}@{self.config.host}:{self.config.port}/?service_name={self.config.database}"
                self._sa_engine = create_engine(url)
            elif self.config.db_type == 'sqlite':
                url = f"sqlite:///{self.config.database}"
                self._sa_engine = create_engine(url)
            else:
                self._sa_engine = None
        except Exception as sa_err:
            logger.warning(f"Could not build SQLAlchemy engine: {sa_err}")
            self._sa_engine = None

        return self._sa_engine

    def execute_query(self, query: str, on_progress=None, chunksize: int = 20000) -> pd.DataFrame:
        """Execute SELECT query and return DataFrame (reads in chunks when on_progress is given)"""
        try:
            if on_progress and self.config.db_type in ('postgres', 'mysql', 'mariadb', 'oracle', 'sqlite'):
                frames, total = [], 0
                for chunk in pd.read_sql(query, self.connection, chunksize=chunksize):
                    frames.append(chunk)
                    total += len(chunk)
                    on_progress(total)
                df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
                logger.info(f"Query executed successfully. Rows: {len(df)}")
                return df
            if self.config.db_type == 'postgres':
                df = pd.read_sql(query, self.connection)
            elif self.config.db_type in ('mysql', 'mariadb', 'oracle', 'sqlite'):
                df = pd.read_sql(query, self.connection)
            else:
                raise ValueError(f"Unsupported database type: {self.config.db_type}")

            logger.info(f"Query executed successfully. Rows: {len(df)}")
            return df
        except Exception as e:
            logger.error(f"Query execution failed: {str(e)}")
            raise

    def fetch_api_data(self, endpoint: str = '', query: str = '') -> pd.DataFrame:
        """Fetch a REST or GraphQL response and normalize its JSON records."""
        if self.config.db_type not in ('rest_api', 'graphql_api'):
            raise ValueError('fetch_api_data is only available for API connections')

        base_url = (self.config.host or '').strip()
        if not base_url.startswith(('http://', 'https://')):
            base_url = f'https://{base_url}'
        path = (endpoint or self.config.database or '/').strip()
        url = path if path.startswith(('http://', 'https://')) else f"{base_url.rstrip('/')}/{path.lstrip('/')}"
        from urllib.parse import urlparse
        if urlparse(url).hostname != urlparse(base_url).hostname:
            raise ValueError('The endpoint must be on the same host as the API connection '
                             '(the access token is never sent to another host).')
        if (urlparse(url).hostname or '').startswith('169.254.') or urlparse(url).hostname == 'metadata.google.internal':
            raise ValueError('Cloud metadata addresses are not allowed')
        headers = {'Accept': 'application/json'}
        if self.config.username:
            headers['Authorization'] = f'Bearer {self.config.password or self.config.username}'

        if self.config.db_type == 'graphql_api':
            payload = json.dumps({'query': query or '{ __typename }'}).encode('utf-8')
            headers['Content-Type'] = 'application/json'
            req = urlrequest.Request(url, data=payload, headers=headers, method='POST')
        else:
            req = urlrequest.Request(url, headers=headers, method='GET')

        class _NoRedirect(urlrequest.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None

        max_bytes = 100 * 1024 * 1024
        with urlrequest.build_opener(_NoRedirect).open(req, timeout=30) as response:
            raw = response.read(max_bytes + 1)
            if len(raw) > max_bytes:
                raise ValueError('API response is larger than 100 MB')
            payload = json.loads(raw.decode('utf-8'))

        if isinstance(payload, dict) and isinstance(payload.get('data'), dict):
            payload = payload['data']
        if isinstance(payload, dict):
            for key in ('items', 'results', 'records', 'data'):
                if isinstance(payload.get(key), list):
                    payload = payload[key]
                    break
        if not isinstance(payload, list):
            payload = [payload]
        return pd.json_normalize(payload)

    def execute_command(self, command: str) -> bool:
        """Execute INSERT, UPDATE, DELETE, or CREATE command"""
        try:
            cursor = self.connection.cursor()
            cursor.execute(command)
            self.connection.commit()
            logger.info(f"Command executed successfully")
            return True
        except Exception as e:
            self.connection.rollback()
            logger.error(f"Command execution failed: {str(e)}")
            raise

    def get_tables(self) -> List[str]:
        """Get list of tables in database"""
        try:
            if self.config.db_type == 'postgres':
                query = f"""
                SELECT table_name FROM information_schema.tables
                WHERE table_schema = %s AND table_type = 'BASE TABLE'
                ORDER BY table_name
                """
                cursor = self.connection.cursor()
                cursor.execute(query, (self.config.schema,))
                tables = [row[0] for row in cursor.fetchall()]
            elif self.config.db_type == 'mysql':
                query = "SHOW TABLES"
                cursor = self.connection.cursor()
                cursor.execute(query)
                tables = [row[0] for row in cursor.fetchall()]
            elif self.config.db_type == 'mariadb':
                query = "SHOW TABLES"
                cursor = self.connection.cursor()
                cursor.execute(query)
                tables = [row[0] for row in cursor.fetchall()]
            elif self.config.db_type == 'oracle':
                query = """
                SELECT table_name FROM all_tables WHERE owner = :owner
                UNION
                SELECT view_name AS table_name FROM all_views WHERE owner = :owner
                ORDER BY table_name
                """
                cursor = self.connection.cursor()
                owner_name = (self.config.schema or self.config.username or '').strip().upper()
                cursor.execute(query, owner=owner_name)
                tables = [row[0] for row in cursor.fetchall()]
            elif self.config.db_type == 'sqlite':
                query = """
                SELECT name FROM sqlite_master
                WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%'
                ORDER BY name
                """
                cursor = self.connection.cursor()
                cursor.execute(query)
                tables = [row[0] for row in cursor.fetchall()]
            else:
                raise ValueError(f"Unsupported database type: {self.config.db_type}")

            return tables
        except Exception as e:
            logger.error(f"Failed to get tables: {str(e)}")
            return []

    def get_table_columns(self, table_name: str) -> List[Dict[str, str]]:
        """Get columns information for a table"""
        try:
            if self.config.db_type == 'postgres':
                query = """
                SELECT column_name, data_type, character_maximum_length, numeric_precision, numeric_scale, udt_name
                FROM information_schema.columns
                WHERE (table_schema = %s OR %s = '') AND (table_name = %s OR lower(table_name) = lower(%s))
                ORDER BY ordinal_position
                """
                cursor = self.connection.cursor()
                cursor.execute(query, (self.config.schema, self.config.schema, table_name, table_name))
                columns = []
                for row in cursor.fetchall():
                    dt = str(row[1]).lower()
                    if row[2] is not None:
                        t_str = f"varchar({row[2]})"
                    elif row[3] is not None and row[4] is not None and row[4] > 0:
                        t_str = f"numeric({row[3]},{row[4]})"
                    elif row[3] is not None and row[3] not in (32, 64):
                        t_str = f"numeric({row[3]})"
                    elif dt == 'user-defined' and row[5]:
                        t_str = str(row[5])
                    else:
                        t_str = dt
                    columns.append({'name': row[0], 'type': t_str})
            elif self.config.db_type == 'mysql':
                query = f"DESCRIBE `{table_name}`"
                cursor = self.connection.cursor()
                cursor.execute(query)
                columns = [
                    {'name': row[0], 'type': str(row[1]).upper()}
                    for row in cursor.fetchall()
                ]
            elif self.config.db_type == 'mariadb':
                query = f"DESCRIBE `{table_name}`"
                cursor = self.connection.cursor()
                cursor.execute(query)
                columns = [
                    {'name': row[0], 'type': str(row[1]).upper()}
                    for row in cursor.fetchall()
                ]
            elif self.config.db_type == 'oracle':
                query = """
                SELECT column_name, data_type, data_length, data_precision, data_scale, char_length
                FROM all_tab_columns
                WHERE owner = :owner AND table_name = :table_name
                ORDER BY column_id
                """
                cursor = self.connection.cursor()
                owner_name = (self.config.schema or self.config.username or '').strip().upper()
                cursor.execute(
                    query,
                    owner=owner_name,
                    table_name=table_name.upper()
                )
                rows = cursor.fetchall()
                if not rows:
                    cursor.execute("""
                        SELECT column_name, data_type, data_length, data_precision, data_scale, char_length
                        FROM all_tab_columns
                        WHERE table_name = :table_name
                        ORDER BY column_id
                    """, table_name=table_name.upper())
                    rows = cursor.fetchall()
                if not rows:
                    cursor.execute("""
                        SELECT column_name, data_type, data_length, data_precision, data_scale, char_length
                        FROM user_tab_columns
                        WHERE table_name = :table_name
                        ORDER BY column_id
                    """, table_name=table_name.upper())
                    rows = cursor.fetchall()

                columns = []
                for row in rows:
                    dt = str(row[1]).upper().strip()
                    if dt in ('VARCHAR2', 'NVARCHAR2', 'CHAR', 'NCHAR'):
                        len_val = row[5] or row[2] or 255
                        t_str = f"{dt}({len_val})"
                    elif dt in ('NUMBER', 'NUMERIC'):
                        if row[3] is not None and row[4] is not None:
                            t_str = f"NUMBER({row[3]})" if row[4] == 0 else f"NUMBER({row[3]},{row[4]})"
                        elif row[3] is not None:
                            t_str = f"NUMBER({row[3]})"
                        else:
                            t_str = "NUMBER"
                    else:
                        t_str = dt
                    columns.append({'name': row[0], 'type': t_str})
            elif self.config.db_type == 'sqlite':
                query = f"PRAGMA table_info({table_name})"
                cursor = self.connection.cursor()
                cursor.execute(query)
                columns = [
                    {'name': row[1], 'type': (row[2] or 'TEXT').upper()}
                    for row in cursor.fetchall()
                ]
            else:
                raise ValueError(f"Unsupported database type: {self.config.db_type}")

            return columns
        except Exception as e:
            logger.error(f"Failed to get table columns: {str(e)}")
            return []

    def _insert_part(self, engine, part: pd.DataFrame, kwargs: dict):
        """Insert one batch in its own transaction (same options as insert_dataframe)."""
        from sqlalchemy import text
        kw = dict(kwargs)
        with engine.begin() as conn:
            if self.config.db_type == 'postgres' and _pg_lenient_load():
                _pg_relax_checks(conn)
                from sqlalchemy.dialects.postgresql import insert as pg_insert

                def _pg_upsert_method(table, con_exec, keys, data_iter):
                    data = [dict(zip(keys, row)) for row in data_iter]
                    if data:
                        con_exec.execute(pg_insert(table.table).values(data).on_conflict_do_nothing())
                kw['method'] = _pg_upsert_method
            part.to_sql(con=conn, **kw)

    def insert_dataframe(self, df: pd.DataFrame, table_name: str, if_exists: str = 'append', batch_size: int = 0):
        """Insert DataFrame into table with target schema awareness and chunking"""
        clean_table = (table_name or '').strip()
        target_schema = self.config.schema if (self.config.db_type == 'postgres' and self.config.schema) else None
        if '.' in clean_table:
            parts = clean_table.split('.', 1)
            target_schema = parts[0]
            clean_table = parts[1]

        try:
            engine = self.get_sqlalchemy_engine()

            kwargs = {
                'name': clean_table,
                'if_exists': if_exists,
                'index': False,
                'chunksize': 1000
            }
            if target_schema:
                kwargs['schema'] = target_schema

            if engine is not None and batch_size and batch_size > 0 and len(df) > batch_size:
                # Batched load: every batch is its own transaction (commit every N rows)
                total = len(df)
                for start in range(0, total, batch_size):
                    part = df.iloc[start:start + batch_size]
                    self._insert_part(engine, part, kwargs)
                    logger.info(f"Committed {min(start + batch_size, total)}/{total} rows")
                    if self.progress:
                        self.progress(min(start + batch_size, total), total)
                logger.info(f"Inserted {total} rows into {target_schema + '.' if target_schema else ''}{clean_table} "
                            f"in batches of {batch_size}")
                return True

            if engine is not None:
                from sqlalchemy import text
                with engine.begin() as conn:
                    # Opt-in only (AOS_PG_LENIENT_LOAD=1): skip FK/trigger checks and silently ignore
                    # rows that hit a unique conflict. Off by default: a conflict fails the job
                    # instead of dropping rows while reporting success.
                    if self.config.db_type == 'postgres' and _pg_lenient_load():
                        _pg_relax_checks(conn)
                        from sqlalchemy.dialects.postgresql import insert as pg_insert
                        def _pg_upsert_method(table, con_exec, keys, data_iter):
                            data = [dict(zip(keys, row)) for row in data_iter]
                            if data:
                                stmt = pg_insert(table.table).values(data).on_conflict_do_nothing()
                                con_exec.execute(stmt)

                        kwargs['method'] = _pg_upsert_method

                    df.to_sql(con=conn, **kwargs)
            else:
                df.to_sql(con=self.connection, **kwargs)

            logger.info(f"Inserted {len(df)} rows into {target_schema + '.' if target_schema else ''}{clean_table}")
            return True
        except Exception as e:
            full_tbl = f"{target_schema}.{clean_table}" if target_schema else clean_table
            logger.error(f"Failed to insert data into {full_tbl}: {str(e)}")
            raise

    def find_existing_keys(self, table_name: str, key_cols: List[str], df: pd.DataFrame, chunk: int = 500) -> set:
        """Which of the key values in `df` already exist in the target table?

        Returns a set of normalized key tuples (see etl_features.norm_key). Rows with a NULL
        in a key column are never reported as existing. A table that does not exist yet = empty set.
        """
        from sqlalchemy import MetaData, Table, select, tuple_
        from sqlalchemy.exc import NoSuchTableError
        engine = self.get_sqlalchemy_engine()
        if engine is None:
            raise ValueError('Target keys need a SQLAlchemy-compatible target connection')

        clean_table = (table_name or '').strip()
        schema = self.config.schema if (self.config.db_type == 'postgres' and self.config.schema) else None
        if '.' in clean_table:
            schema, clean_table = clean_table.split('.', 1)
        try:
            target = Table(clean_table, MetaData(), schema=schema, autoload_with=engine)
        except NoSuchTableError:
            return set()
        tcols = etl_features.resolve_columns(list(target.c.keys()), key_cols)
        cols = [target.c[c] for c in tcols]

        def py(v):
            if isinstance(v, pd.Timestamp):
                return v.to_pydatetime()
            return v.item() if hasattr(v, 'item') else v

        values = list(zip(*[[py(v) for v in df[c].tolist()] for c in key_cols]))
        values = list({v for v in values if all(x is not None and not pd.isna(x) for x in v)})
        found = set()
        with engine.connect() as conn:
            for start in range(0, len(values), chunk):
                part = values[start:start + chunk]
                cond = cols[0].in_([v[0] for v in part]) if len(cols) == 1 else tuple_(*cols).in_(part)
                for row in conn.execute(select(*cols).where(cond)):
                    found.add(tuple(etl_features.norm_key(x) for x in row))
        return found

    def apply_dataframe_action(self, df: pd.DataFrame, table_name: str, action: str,
                               match_keys: Optional[List[str]] = None,
                               scd_config: Optional[Dict[str, Any]] = None,
                               batch_size: int = 0) -> int:
        """Apply an explicit job-level DML action without changing connection settings.

        Actions are intentionally row-aware so the behavior is consistent across the
        supported SQL targets: insert, update, insert_or_update, update_or_insert,
        delete, SCD type 1 and SCD type 2.
        """
        action = (action or 'insert').strip().lower()
        aliases = {
            'insert or update': 'insert_or_update',
            'update or insert': 'update_or_insert',
            'scd type 1': 'scd_type_1',
            'scd type 2': 'scd_type_2',
        }
        action = aliases.get(action, action)
        if action == 'insert':
            self.insert_dataframe(df, table_name, 'append', batch_size)
            return len(df)
        if action not in {'update', 'insert_or_update', 'update_or_insert', 'delete', 'scd_type_1', 'scd_type_2'}:
            raise ValueError(f'Unsupported data action: {action}')
        if not match_keys:
            raise ValueError(f'Match keys are required for the {action} data action')

        from sqlalchemy import MetaData, Table, and_, delete, insert, select, update
        engine = self.get_sqlalchemy_engine()
        if engine is None:
            raise ValueError(f'{action} requires a SQLAlchemy-compatible target connection')

        clean_table = (table_name or '').strip()
        schema = self.config.schema if self.config.db_type == 'postgres' else None
        if '.' in clean_table:
            schema, clean_table = clean_table.split('.', 1)
        metadata = MetaData()
        target = Table(clean_table, metadata, schema=schema, autoload_with=engine)
        missing = [key for key in match_keys if key not in target.c or key not in df.columns]
        if missing:
            raise ValueError(f'Match keys must exist in source data and target table: {", ".join(missing)}')

        def clean_record(row):
            return {key: (None if pd.isna(value) else value) for key, value in row.items() if key in target.c}

        records = [clean_record(row) for row in df.to_dict(orient='records')]
        # A NULL match key would compile to "key IS NULL" and hit every NULL-key row of the target
        # (delete/update would touch unrelated rows), so such source rows are skipped.
        valid_records = [r for r in records if all(r.get(k) is not None for k in match_keys)]
        if len(valid_records) != len(records):
            logger.warning(f'{len(records) - len(valid_records)} source row(s) skipped for {action}: '
                           f'NULL value in match key(s) {", ".join(match_keys)}')
        records = valid_records
        affected = 0
        scd_config = scd_config or {}
        type2_fields = scd_config.get('tracked_columns') or [key for key in df.columns if key not in match_keys]
        start_col = scd_config.get('start_date_column', 'effective_start_date')
        end_col = scd_config.get('end_date_column', 'effective_end_date')
        current_col = scd_config.get('current_flag_column', 'is_current')

        bs = int(batch_size or 0) or len(records) or 1
        for start in range(0, len(records), bs):
            chunk = records[start:start + bs]
            with engine.begin() as conn:
                for record in chunk:
                        criteria = and_(*[target.c[key] == record[key] for key in match_keys])
                        if action == 'scd_type_2' and current_col in target.c:
                            criteria = and_(criteria, target.c[current_col].is_(True))
                        existing = conn.execute(select(target).where(criteria).limit(1)).mappings().first()

                        if action == 'delete':
                            result = conn.execute(delete(target).where(criteria))
                            affected += result.rowcount or 0
                        elif action == 'update':
                            if existing:
                                values = {key: value for key, value in record.items() if key not in match_keys}
                                if values:
                                    result = conn.execute(update(target).where(criteria).values(**values))
                                    affected += result.rowcount or 0
                        elif action == 'scd_type_2':
                            changed = existing is None or any(not _same_value(existing.get(key), record.get(key)) for key in type2_fields if key in record and key in target.c)
                            if changed:
                                if existing:
                                    expiry = {current_col: False} if current_col in target.c else {}
                                    if end_col in target.c:
                                        expiry[end_col] = datetime.now(timezone.utc).replace(tzinfo=None)
                                    conn.execute(update(target).where(criteria).values(**expiry))
                                values = dict(record)
                                if start_col in target.c:
                                    values[start_col] = datetime.now(timezone.utc).replace(tzinfo=None)
                                if end_col in target.c:
                                    values[end_col] = None
                                if current_col in target.c:
                                    values[current_col] = True
                                conn.execute(insert(target).values(**values))
                                affected += 1
                        elif existing:
                            values = {key: value for key, value in record.items() if key not in match_keys}
                            if values:
                                result = conn.execute(update(target).where(criteria).values(**values))
                                affected += result.rowcount or 0
                        elif action in {'insert_or_update', 'update_or_insert', 'scd_type_1'}:
                            conn.execute(insert(target).values(**record))
                            affected += 1

            if bs < len(records):
                logger.info(f'Committed {min(start + bs, len(records))}/{len(records)} rows')
                if self.progress:
                    self.progress(min(start + bs, len(records)), len(records))
        logger.info(f'Applied {action} to {affected} rows in {table_name}')
        return affected


class JobStopped(Exception):
    """Raised inside a running job when the user pressed Stop."""


class ETLJob:
    """Represents an ETL job with Extract, Transform, Load capabilities"""

    def __init__(self, job_id: str, source_config: ConnectionConfig, 
                 target_config: ConnectionConfig, config: Dict[str, Any],
                 additional_sources: Optional[List[Dict[str, Any]]] = None):
        self.job_id = job_id
        self.source_config = source_config
        self.target_config = target_config
        self.config = config
        self.additional_sources = additional_sources or []
        self.stop_event = threading.Event()
        self._stream_mode = False
        self.runtime_vars = {}        # OUT values of procedure steps
        self.step_connections = {}    # connection_id -> ConnectionConfig for steps
        self.source_connector = None
        self.target_connector = None
        self.logs = []
        self.start_time = None
        self.end_time = None
        self.rows_processed = 0
        self.error_details = []       # [{message, traceback}] - stack traces for the log file
        self.run_stamp = etl_features.run_stamp()
        self.job_name = config.get('_job_name') or job_id
        self.log_id = config.get('_log_id')
        self.log_file = None
        # Talend style transformation components (tFilterRow, tSortRow, tAggregateRow ...), in flow order
        self.pipeline = [c for c in (config.get('transform_pipeline') or []) if isinstance(c, dict)]
        self._pipe_ctx = etl_transforms.PipelineContext(
            log=self.log, reject=self._reject_rows, context=config.get('context') or {},
            fetch_input=self._fetch_input)

    def _fetch_input(self, node_id):
        """Read an extra source node (second tDBInput) for tUnite / tFlowMerge."""
        source = next((x for x in self.additional_sources if x.get('node_id') == node_id), None)
        if source is None:
            raise etl_transforms.TransformError(
                f"Extra input '{node_id}' has no connection. Choose a connection and a table/query on that tDBInput node.")
        connector = DatabaseConnector(source['connection'])
        try:
            if not connector.connect():
                raise etl_transforms.TransformError('Could not connect to an extra input of tUnite / tFlowMerge')
            if source['connection'].db_type in ('rest_api', 'graphql_api'):
                df = connector.fetch_api_data(source.get('table', ''), source.get('query', ''))
            else:
                query = source.get('query') or f"SELECT * FROM {source.get('table')}"
                df = connector.execute_query(query)
            self.log(f"Extra input read: {len(df)} rows")
            return df
        finally:
            connector.disconnect()

    def _reject_rows(self, df, kind):
        path = etl_features.append_rejected_rows(df, kind, self.job_name, self.config, self.run_stamp)
        if path:
            self.log(f"Rejected rows ({kind}): {len(df)} -> {path}", "WARNING")
        return path

    def log(self, message: str, level: str = 'INFO'):
        """Log job messages"""
        timestamp = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
        log_entry = f"[{timestamp}] [{level}] {message}"
        self.logs.append(log_entry)
        if level in ('ERROR', 'CRITICAL'):
            etype, evalue, etb = sys.exc_info()      # logged from inside an except block -> keep the stack trace
            if etype is not None:
                self.error_details.append({
                    'message': message,
                    'traceback': ''.join(traceback.format_exception(etype, evalue, etb))})
        logger.log(getattr(logging, level), message)
        cb = getattr(self, 'on_log', None)
        if cb:
            try:
                cb(self, message)
            except Exception:
                pass  # live progress must never break the job

    # ---- Stop support -------------------------------------------------
    def _check_stop(self):
        if self.stop_event.is_set():
            raise JobStopped('Job stopped by user')

    def _fail_status(self) -> str:
        return 'STOPPED' if self.stop_event.is_set() else 'FAILED'

    def request_stop(self):
        """Ask the job to stop: set the flag and interrupt any running DB call."""
        self.stop_event.set()
        for connector in (self.source_connector, self.target_connector):
            conn = getattr(connector, 'connection', None) if connector else None
            if conn is None:
                continue
            for attr in ('cancel', 'interrupt'):      # oracledb / psycopg2 / sqlite3
                fn = getattr(conn, attr, None)
                if callable(fn):
                    try:
                        fn()
                    except Exception:
                        pass
                    break

    def initialize(self) -> bool:
        """Initialize database connections"""
        try:
            self.log("Initializing ETL job")
            self.source_connector = DatabaseConnector(self.source_config)
            self.target_connector = DatabaseConnector(self.target_config)

            if not self.source_connector.connect():
                self.log("Failed to connect to source database", "ERROR")
                return False

            if not self.target_connector.connect():
                self.log("Failed to connect to target database", "ERROR")
                return False

            self.log("Database connections established")
            return True
        except Exception as e:
            self.log(f"Initialization failed: {str(e)}", "ERROR")
            return False

    def extract(self) -> Optional[pd.DataFrame]:
        """Extract data from source database"""
        try:
            self.log("Starting data extraction")

            if self.source_config.db_type in ('rest_api', 'graphql_api'):
                endpoint = self.config.get('source_table') or self.source_config.database
                api_query = self.config.get('source_query') or ''
                self.log(f"Fetching data from {self.source_config.db_type} endpoint: {endpoint}")
                df = self.source_connector.fetch_api_data(endpoint, api_query)
                self.log(f"API extraction complete. Rows extracted: {len(df)}")
                return self._apply_joins(df)

            source_table = (self.config.get('source_table') or '').strip()
            query = (self.config.get('source_query') or '').strip()
            context = self.config.get('context') or {}

            # Detect if source_table is actually a custom SQL query
            is_query = bool(query)
            if not is_query and source_table:
                upper_table = source_table.upper()
                if (upper_table.startswith('SELECT') or 
                    upper_table.startswith('WITH') or 
                    upper_table.startswith('"SELECT') or
                    '\n' in source_table or 
                    ' UNION ' in upper_table or
                    ' FROM ' in upper_table):
                    query = source_table
                    source_table = ''
                    is_query = True

            if is_query and query:
                resolved_query = resolve_context_variables(query, context)

                # Auto-bridge ETL_JOBS_LOG from target database if referenced in source query
                # Skipped when tETLLog is enabled: the query then runs exactly as written,
                # against the database where the log procedures write ETL_JOBS_LOG.
                if 'ETL_JOBS_LOG' in resolved_query.upper() and self._etl_log_cfg():
                    self.log("tETLLog is enabled: ETL_JOBS_LOG in the query is used as written "
                             "(no lookup in the target database)")
                if 'ETL_JOBS_LOG' in resolved_query.upper() and not self._etl_log_cfg():
                    etl_log_pattern = re.compile(
                        r'\(SELECT\s+MAX\s*\(\s*START_DATE\s*\)\s+FROM\s+ETL_JOBS_LOG.*?\)',
                        re.IGNORECASE | re.DOTALL
                    )
                    match = etl_log_pattern.search(resolved_query)
                    if match:
                        replacement = "TO_DATE('1970-01-01', 'YYYY-MM-DD')"
                        try:
                            if self.target_connector and self.target_connector.connection:
                                tgt_cur = self.target_connector.connection.cursor()
                                tgt_schema = self.target_connector.config.schema or 'public'
                                job_name_m = re.search(r"JOB_NAME\s*=\s*'([^']+)'", match.group(0), re.IGNORECASE)
                                jname = job_name_m.group(1) if job_name_m else self.job_id

                                tbl_name = f'"{tgt_schema}"."etl_jobs_log"' if tgt_schema else 'etl_jobs_log'
                                tgt_cur.execute(f"SELECT MAX(start_date) FROM {tbl_name} WHERE job_name = %s AND status_flag = 1", (jname,))
                                row = tgt_cur.fetchone()
                                if row and row[0]:
                                    date_str = row[0].strftime('%Y-%m-%d %H:%M:%S')
                                    replacement = f"TO_DATE('{date_str}', 'YYYY-MM-DD HH24:MI:SS')"
                                    self.log(f"Auto-resolved incremental start_date from target {tbl_name}: {date_str}")
                                else:
                                    self.log(f"Target {tbl_name} has no previous runs. Using baseline timestamp (1970-01-01).")
                        except Exception as tgt_err:
                            self.log(f"Target ETL_JOBS_LOG auto-bridge notice: {tgt_err}. Using baseline date.", "WARN")

                        resolved_query = etl_log_pattern.sub(replacement, resolved_query)

                self.log(f"Executing custom query with context variables: {sorted(str(k) for k in (context or {}))}")
                if self._stream_mode:
                    return self._iter_query(resolved_query)
                _t0 = time.time()
                df = self.source_connector.execute_query(resolved_query, on_progress=self._on_fetch)
                self.log(f"Query + fetch took {time.time() - _t0:.1f}s")
            elif source_table:
                resolved_table = sanitize_sql_identifier(resolve_context_variables(source_table, context))
                self.log(f"Extracting table: {resolved_table}")
                exec_query = f"SELECT * FROM {resolved_table}"
                if self._stream_mode:
                    return self._iter_query(exec_query)
                df = self.source_connector.execute_query(exec_query, on_progress=self._on_fetch)
            else:
                self.log("No source table or query specified", "ERROR")
                return None

            self.log(f"Extraction complete. Rows extracted: {len(df)}")
            return self._apply_joins(df)
        except Exception as e:
            self.log(f"Extraction failed: {str(e)}", "ERROR")
            return None

    def _apply_joins(self, left_df: pd.DataFrame) -> pd.DataFrame:
        """Execute visual tJoin rules against additional configured source nodes."""
        join_rules = self.config.get('join_rules') or []
        if not join_rules or not self.additional_sources:
            return left_df

        source_by_node = {source.get('node_id'): source for source in self.additional_sources}
        result = left_df
        for index, rule in enumerate(join_rules):
            source = source_by_node.get(rule.get('right_source_id'))
            if source is None and index < len(self.additional_sources):
                source = self.additional_sources[index]
            if source is None:
                self.log('tJoin skipped: no secondary source is connected to this component', 'WARNING')
                continue
            connector = DatabaseConnector(source['connection'])
            try:
                if not connector.connect():
                    raise ValueError('Could not connect to tJoin secondary source')
                if source['connection'].db_type in ('rest_api', 'graphql_api'):
                    right_df = connector.fetch_api_data(source.get('table', ''), source.get('query', ''))
                else:
                    query = source.get('query') or f"SELECT * FROM {source.get('table')}"
                    right_df = connector.execute_query(query)
                left_on = rule.get('left_on')
                right_on = rule.get('right_on') or left_on
                if not left_on or not right_on:
                    raise ValueError('tJoin requires left_on and right_on column names')
                result = pd.merge(result, right_df, how=rule.get('how', 'inner'), left_on=left_on, right_on=right_on, suffixes=('', '_right'))
                self.log(f"tJoin applied ({rule.get('how', 'inner')}): {len(result)} rows")
            finally:
                connector.disconnect()
        return result

    def transform(self, df: pd.DataFrame, quiet: bool = False) -> pd.DataFrame:
        """Apply transformations to data: the classic tMap/filters first, then the Talend style components."""
        df = self._transform_basic(df, quiet)
        if self.pipeline:
            try:
                df = etl_transforms.run_pipeline(df, self.pipeline, self._pipe_ctx, quiet=quiet)
            except etl_transforms.TransformError as exc:
                self.log(f"Transformation failed: {exc}", "ERROR")
                raise
        return df

    def _transform_basic(self, df: pd.DataFrame, quiet: bool = False) -> pd.DataFrame:
        try:
            if not quiet:
                self.log("Starting data transformation")
            original_rows = len(df)

            # Apply column mapping if specified
            column_mapping = self.config.get('column_mapping', {})
            if column_mapping:
                df = df.rename(columns=column_mapping)
                mapped_target_cols = [c for c in column_mapping.values() if c in df.columns]
                if mapped_target_cols:
                    df = df[mapped_target_cols]
                quiet or self.log(f"Applied column mapping: retained {len(df.columns)} mapped target columns")

            # Apply filters if specified
            filters = self.config.get('filters', [])
            for filter_config in filters:
                column = filter_config.get('column')
                operator = filter_config.get('operator')
                value = filter_config.get('value')

                if operator == 'equals':
                    df = df[df[column] == value]
                elif operator == 'contains':
                    df = df[df[column].astype('string').str.contains(str(value), na=False, regex=False)]
                elif operator == 'greater_than':
                    df = df[df[column] > value]
                elif operator == 'less_than':
                    df = df[df[column] < value]

                quiet or self.log(f"Applied filter: {column} {operator} {value}")

            # Apply deduplication if specified
            if self.config.get('remove_duplicates', False):
                df = df.drop_duplicates()
                self.log(f"Removed duplicate rows")

            # Apply data type conversions if specified
            data_types = self.config.get('data_types', {})
            for column, dtype in data_types.items():
                if column in df.columns:
                    df[column] = df[column].astype(dtype)
                    quiet or self.log(f"Converted {column} to {dtype}")

            quiet or self.log(f"Transformation complete. Rows: {original_rows} -> {len(df)}")
            return df
        except Exception as e:
            # Never continue with a half-transformed frame: that would load unfiltered / unconverted
            # rows and report SUCCESS. Fail the job instead.
            self.log(f"Transformation failed: {str(e)}", "ERROR")
            raise

    # ---- Keys (Talend tUniqRow style): duplicates on source / target keys ----
    def _source_keys(self):
        keys = etl_features.parse_keys(self.config.get('source_keys'))
        mode = (self.config.get('source_dup_action') or 'keep_first').lower()
        return (keys, mode) if keys and mode != 'none' else ([], 'none')

    def _apply_source_keys(self, df: pd.DataFrame) -> pd.DataFrame:
        """Source keys: only one row per key goes on. Extra rows are written to the rejected-rows file."""
        keys, mode = self._source_keys()
        if not keys or df is None or len(df) == 0:
            return df
        uniq, dups = etl_features.split_duplicates(df, keys, 'keep_last' if mode == 'keep_last' else 'keep_first')
        label = ', '.join(keys)
        if len(dups) == 0:
            self.log(f"Source keys [{label}]: no duplicates in {len(df)} rows")
            return df
        if mode == 'fail':
            raise ValueError(f"Source keys [{label}]: {len(dups)} duplicate row(s) found. "
                             f"Examples: {etl_features.describe_duplicates(dups, keys)}")
        path = etl_features.append_rejected_rows(dups, 'source', self.job_name, self.config, self.run_stamp)
        self.log(f"Source keys [{label}]: {len(dups)} duplicate row(s) removed (kept the {'last' if mode == 'keep_last' else 'first'} row of each key); "
                 f"rejected rows file: {path}", 'WARNING')
        return uniq

    def _apply_target_keys(self, df: pd.DataFrame, target_table: str) -> pd.DataFrame:
        """Target keys: rows whose key already exists in the target (or repeats inside this load) are not inserted."""
        keys = etl_features.parse_keys(self.config.get('target_keys'))
        mode = (self.config.get('target_dup_action') or 'skip').lower()
        if not keys or mode == 'none' or df is None or len(df) == 0:
            return df
        cols = etl_features.resolve_columns(list(df.columns), keys)
        label = ', '.join(cols)
        tuples = pd.Series(etl_features.key_tuples(df, cols), index=df.index)
        repeated = tuples.duplicated(keep='first')                      # same key twice in this load
        existing = self.target_connector.find_existing_keys(target_table, cols, df[~repeated])
        in_target = tuples.map(lambda t: all(x is not None for x in t) and t in existing)
        rejected = repeated | in_target
        n = int(rejected.sum())
        if n == 0:
            self.log(f"Target keys [{label}]: all {len(df)} rows are new")
            return df
        if mode == 'fail':
            raise ValueError(f"Target keys [{label}]: {n} row(s) already exist in {target_table} or repeat in the source. "
                             f"Examples: {etl_features.describe_duplicates(df[rejected], cols)}")
        path = etl_features.append_rejected_rows(df[rejected], 'target', self.job_name, self.config, self.run_stamp)
        self.log(f"Target keys [{label}]: {n} duplicate row(s) skipped ({int(in_target.sum())} already in target); "
                 f"rejected rows file: {path}", 'WARNING')
        return df[~rejected]

    # ---- Streaming mode: read a chunk -> write it -> commit -> next chunk ----
    def _batch_size(self) -> int:
        try:
            return int(self.config.get('batch_size') or 0)
        except (TypeError, ValueError):
            return 0

    def _can_stream(self) -> bool:
        if self._batch_size() <= 0:
            return False
        if self.source_config.db_type in ('rest_api', 'graphql_api'):
            return False
        if self.config.get('join_rules') and self.additional_sources:
            return False          # joins need the whole data set
        if self.config.get('remove_duplicates'):
            return False          # de-duplication needs the whole data set
        if self._source_keys()[0]:
            return False          # source keys need the whole data set
        if not etl_transforms.can_stream(self.pipeline):
            self.log("Batch mode is off: tSortRow / tAggregateRow need the whole data set, so rows are loaded in one go", "WARNING")
            return False
        return self.source_config.db_type in ('postgres', 'mysql', 'mariadb', 'oracle', 'sqlite')

    def _iter_query(self, query):
        size = self._batch_size()
        for chunk in pd.read_sql(query, self.source_connector.connection, chunksize=size):
            yield chunk

    def _run_streaming(self) -> Dict[str, Any]:
        size = self._batch_size()
        self.log(f"Streaming mode: read {size} rows -> write -> commit, repeated until done")
        self._stream_mode = True
        chunks = self.extract()
        if chunks is None:
            return self._get_result(status=self._fail_status())

        target_table = self.config.get('target_table')
        if not target_table:
            self.log("No target table specified", "ERROR")
            return self._get_result(status='FAILED')
        action = self.config.get('data_action', 'insert')
        match_keys = self.config.get('match_keys') or []
        if isinstance(match_keys, str):
            match_keys = [k.strip() for k in match_keys.split(',') if k.strip()]
        scd_config = self.config.get('scd') or {}
        if scd_config.get('type') in (1, '1'):
            action = 'scd_type_1'
        elif scd_config.get('type') in (2, '2'):
            action = 'scd_type_2'

        total = 0
        t_prev = time.time()
        for chunk in chunks:
            self._check_stop()
            if len(chunk) == 0:
                continue
            chunk = self.transform(chunk, quiet=True)
            if len(chunk) == 0:
                continue
            if action == 'insert':
                chunk = self._apply_target_keys(chunk, target_table)
                if len(chunk) == 0:
                    continue
            total += self.target_connector.apply_dataframe_action(
                chunk, target_table, action, match_keys, scd_config, 0)
            self.rows_processed = total
            now = time.time()
            self.log(f"Committed {total} rows (last batch {now - t_prev:.1f}s)")
            t_prev = now
            cb = getattr(self, 'on_rows', None)
            if cb:
                try:
                    cb(total)
                except Exception:
                    pass
        self.log(f"Streaming load complete. Rows written: {total}")
        if not self._run_steps('after_success'):
            return self._get_result(status='FAILED')
        if not self.log_job_success():
            return self._get_result(status=self._fail_status())
        self.log("ETL Job completed successfully")
        return self._get_result(status='SUCCESS')

    def _on_fetch(self, total_rows):
        """Called after every fetched chunk: live row counter + stop check."""
        self.rows_processed = total_rows
        cb = getattr(self, 'on_rows', None)
        if cb:
            try:
                cb(total_rows)
            except Exception:
                pass
        if total_rows // 100000 != getattr(self, '_last_fetch_log', 0):
            self._last_fetch_log = total_rows // 100000
            self.log(f"Fetched {total_rows} rows so far...")
        self._check_stop()

    def _on_batch(self, done, total):
        now = time.time()
        took = now - getattr(self, '_batch_t', now)
        self._batch_t = now
        self.log(f"Committed {done}/{total} rows (last batch {took:.1f}s)")
        self._check_stop()

    def _check_target_columns(self) -> bool:
        """Pre-flight: every mapped target column must exist in the target table.

        Reports ALL missing columns at once instead of one per failed run. Never blocks the
        job because of a problem in the check itself."""
        try:
            mapping = self.config.get('column_mapping') or {}
            table = (self.config.get('target_table') or '').strip()
            if not mapping or not table or not hasattr(self.target_connector, 'get_table_columns'):
                return True
            if self.config.get('data_action', 'insert') in ('scd_type_1', 'scd_type_2'):
                return True
            cols = self.target_connector.get_table_columns(table.split('.')[-1])
            have = {str(c.get('name', '')).lower() for c in cols}
            if not have:                       # table not found / not readable: let the load decide
                return True
            missing = [t for t in dict.fromkeys(mapping.values()) if str(t).lower() not in have]
            if not missing:
                return True
            hints = []
            import difflib
            for m in missing:
                close = difflib.get_close_matches(str(m).lower(), sorted(have), n=1, cutoff=0.85)
                if close:
                    hints.append(f'{m} -> {close[0]}')
            msg = (f"Target table {table} has no column(s): {', '.join(missing)}. "
                   "Fix them in the job's column mapping (Design) or add them to the table."
                   + (f" Probable matches: {'; '.join(hints)}." if hints else ''))
            if self.pipeline:
                self.log(msg + " (a transformation step may still rename or drop them)", "WARNING")
                return True
            self.log(msg, "ERROR")
            return False
        except Exception as e:
            self.log(f"Target column check skipped: {e}", "WARNING")
            return True

    def _check_foreign_keys(self, df: pd.DataFrame, target_table: str) -> bool:
        """Pre-flight (PostgreSQL target): every foreign key value (single or composite) must
        exist in its parent table. Lists ALL problems at once instead of one failed run per
        table. Never blocks the load because of a problem in the check itself."""
        def norm(v):
            if v is None or (isinstance(v, float) and v != v):
                return None
            if hasattr(v, 'isoformat'):
                try:
                    return pd.Timestamp(v).strftime('%Y-%m-%d %H:%M:%S.%f')
                except Exception:
                    return str(v)
            if isinstance(v, float) and v.is_integer():
                v = int(v)
            return str(v).strip()

        try:
            tc = self.target_connector
            if getattr(tc.config, 'db_type', '') != 'postgres' or df is None or df.empty:
                return True
            schema = (getattr(tc.config, 'schema', '') or '').strip()
            qualified = f'{schema}.{target_table}' if schema and '.' not in target_table else target_table
            cur = tc.connection.cursor()
            cur.execute("""
                SELECT con.conname, con.confrelid::regclass::text,
                  (SELECT array_agg(att.attname::text ORDER BY k.ord)
                     FROM unnest(con.conkey) WITH ORDINALITY k(attnum, ord)
                     JOIN pg_attribute att ON att.attrelid = con.conrelid AND att.attnum = k.attnum),
                  (SELECT array_agg(att.attname::text ORDER BY k.ord)
                     FROM unnest(con.confkey) WITH ORDINALITY k(attnum, ord)
                     JOIN pg_attribute att ON att.attrelid = con.confrelid AND att.attnum = k.attnum)
                FROM pg_constraint con
                WHERE con.conrelid = to_regclass(%s) AND con.contype = 'f'
                  AND con.conparentid = 0""", (qualified,))   # skip the per-partition copies of the same FK
            fks = cur.fetchall()
            lower_cols = {str(c).lower(): c for c in df.columns}
            problems = []
            for conname, parent, cols, pcols in fks:
                dfcols = [lower_cols.get(str(c).lower()) for c in cols]
                if any(c is None for c in dfcols):
                    continue
                sub = df[dfcols].dropna()                       # a NULL part skips the check (MATCH SIMPLE)
                if sub.empty:
                    continue
                tuples = {tuple(norm(v) for v in row) for row in sub.itertuples(index=False, name=None)}
                first_vals = []
                for row in sub[dfcols[0]].dropna().unique().tolist():
                    if hasattr(row, 'to_pydatetime'):
                        row = row.to_pydatetime()
                    elif isinstance(row, float) and row.is_integer():
                        row = int(row)
                    first_vals.append(row.strip() if isinstance(row, str) else row)
                q = lambda n: '"' + str(n).replace('"', '""') + '"'
                sel = ', '.join(q(c) for c in pcols)
                cur.execute(f'SELECT DISTINCT {sel} FROM {parent} WHERE {q(pcols[0])} = ANY(%s)', (first_vals,))
                parent_rows = cur.fetchall()
                found = {tuple(norm(v) for v in r) for r in parent_rows}
                found_first = {norm(r[0]) for r in parent_rows}
                missing = sorted(t for t in tuples if t not in found)
                if not missing:
                    continue
                label = ', '.join(cols)
                sample = '; '.join(', '.join(str(x) for x in t) for t in missing[:5]) + (' ...' if len(missing) > 5 else '')
                msg = f'({label}) -> {parent}: {len(missing)} value(s) missing in the parent (e.g. {sample})'
                if len(cols) > 1:
                    same_first = sum(1 for t in missing if t[0] in found_first)
                    if same_first:
                        msg += (f'. For {same_first} of them the parent HAS the same {cols[0]} but a different '
                                f'{", ".join(cols[1:])} (check time zone / date shift between the two jobs)')
                        # show what the parent holds and the typical difference (hours) for date-like columns
                        by_first = {}
                        for r in parent_rows:
                            by_first.setdefault(norm(r[0]), []).append(tuple(norm(v) for v in r[1:]))
                        shown, diffs = [], {}
                        for t in missing:
                            alts = by_first.get(t[0])
                            if not alts:
                                continue
                            if len(shown) < 3:
                                shown.append(f'{t[0]}: job={", ".join(str(x)[:19] for x in t[1:])} | '
                                             f'parent={" / ".join(", ".join(str(x)[:19] for x in a) for a in alts[:3])}')
                            if len(cols) == 2 and len(alts) == 1:
                                try:
                                    d = (pd.Timestamp(t[1]) - pd.Timestamp(alts[0][0])).total_seconds() / 3600.0
                                    diffs[round(d, 2)] = diffs.get(round(d, 2), 0) + 1
                                except Exception:
                                    pass
                        if shown:
                            msg += '\n      e.g. ' + '\n           '.join(shown)
                        if diffs:
                            top = sorted(diffs.items(), key=lambda kv: -kv[1])[:4]
                            msg += ('\n      difference job - parent (hours): '
                                    + ', '.join(f'{h:+g}h x{n}' for h, n in top))
                problems.append(msg)
            tc.connection.rollback()
            if not problems:
                return True
            self.log('Foreign key check failed. Load these parent tables first (or fix the data), then run again:\n  - '
                     + '\n  - '.join(problems), 'ERROR')
            return False
        except Exception as e:
            try:
                self.target_connector.connection.rollback()
            except Exception:
                pass
            self.log(f"Foreign key check skipped: {e}", "WARNING")
            return True

    def load(self, df: pd.DataFrame) -> bool:
        """Load data into target database"""
        try:
            self.log("Starting data load")

            target_table = self.config.get('target_table')
            if not target_table:
                self.log("No target table specified", "ERROR")
                return False

            action = self.config.get('data_action', 'insert')
            match_keys = self.config.get('match_keys') or []
            if isinstance(match_keys, str):
                match_keys = [key.strip() for key in match_keys.split(',') if key.strip()]
            scd_config = self.config.get('scd') or {}
            if scd_config.get('type') in (1, '1'):
                action = 'scd_type_1'
            elif scd_config.get('type') in (2, '2'):
                action = 'scd_type_2'

            if etl_features.parse_keys(self.config.get('target_keys')):
                if action == 'insert':
                    df = self._apply_target_keys(df, target_table)
                    if len(df) == 0:
                        self.rows_processed = 0
                        self.log("Load complete. Nothing to insert: every row already exists in the target")
                        return True
                else:
                    self.log(f"Target keys ignored for '{action}': that action already matches rows by Match Keys")

            if action != 'delete' and not self._check_foreign_keys(df, target_table):
                return False

            self.log(f"Applying {action} to {len(df)} rows in {target_table}")
            try:
                batch_size = int(self.config.get('batch_size') or 0)
            except (TypeError, ValueError):
                batch_size = 0
            if batch_size > 0:
                self.log(f"Committing every {batch_size} rows")
                self._batch_t = time.time()
                self.target_connector.progress = self._on_batch
            self.rows_processed = self.target_connector.apply_dataframe_action(df, target_table, action, match_keys, scd_config, batch_size)
            self.log(f"Load complete. Rows affected: {self.rows_processed}")
            return True
        except Exception as e:
            self.log(f"Load failed: {str(e)}", "ERROR")
            return False

    # ---- ETL_JOBS_LOG tracking (tETLLog component) -------------------
    def _etl_log_cfg(self):
        cfg = self.config.get('etl_log') or {}
        return cfg if cfg.get('enabled') else None

    def _etl_log_proc(self, cfg, key, default):
        name = (cfg.get(key) or default).strip()
        schema = (cfg.get('schema') or '').strip()
        return f'{schema}.{name}' if schema and '.' not in name else name

    def _etl_log_connector(self, cfg):
        return self.source_connector if cfg.get('connection') == 'source' else self.target_connector

    def log_job_start(self) -> bool:
        """Call the INSERT procedure: writes a FAIL row and returns its ID."""
        cfg = self._etl_log_cfg()
        if not cfg:
            return True
        try:
            connector = self._etl_log_connector(cfg)
            job_name = cfg.get('job_name') or self.config.get('talend_job') or self.job_id
            proc = self._etl_log_proc(cfg, 'insert_proc', 'SET_ETL_JOB_INSRT_STATUS')
            conn = connector.connection
            cur = conn.cursor()
            if connector.config.db_type == 'oracle':
                out = cur.var(int)
                cur.callproc(proc, [job_name, out])
                self.etl_log_id = int(out.getvalue())
            elif connector.config.db_type == 'postgres':
                cur.execute(f'CALL {proc}(%s, NULL)', (job_name,))
                row = cur.fetchone()
                self.etl_log_id = int(row[0])
            else:
                raise ValueError(f'ETL log procedures are supported on Oracle/PostgreSQL, not {connector.config.db_type}')
            conn.commit()
            cur.close()
            self.log(f"ETL log started: {proc}('{job_name}') -> ID {self.etl_log_id} (FAIL until the job finishes)")
            return True
        except Exception as e:
            self.log(f"ETL log start failed: {e}", "ERROR")
            return False

    def log_job_success(self) -> bool:
        """Call the UPDATE procedure: flips the row to SUCCESS."""
        cfg = self._etl_log_cfg()
        if not cfg or getattr(self, 'etl_log_id', None) is None:
            return True
        try:
            connector = self._etl_log_connector(cfg)
            proc = self._etl_log_proc(cfg, 'update_proc', 'SET_ETL_JOB_UPDT_STATUS')
            conn = connector.connection
            cur = conn.cursor()
            if connector.config.db_type == 'oracle':
                cur.callproc(proc, [self.etl_log_id])
            else:
                cur.execute(f'CALL {proc}(%s)', (self.etl_log_id,))
            conn.commit()
            cur.close()
            self.log(f"ETL log finished: {proc}({self.etl_log_id}) -> SUCCESS")
            return True
        except Exception as e:
            self.log(f"ETL log update failed (row {self.etl_log_id} stays FAIL): {e}", "ERROR")
            return False

    def _validate_pipeline(self):
        """Static check of the Talend style components (settings and expressions) before any database is touched."""
        return etl_transforms.validate_pipeline(self.pipeline)

    def _validate_mapping(self):
        """Return an error message if the column mapping is unusable, else None."""
        mapping = self.config.get('column_mapping') or {}
        by_target = {}
        for src, tgt in mapping.items():
            by_target.setdefault(str(tgt).lower(), []).append(src)
        dupes = {t: srcs for t, srcs in by_target.items() if len(srcs) > 1}
        if dupes:
            detail = '; '.join(f"target '{t}' <- {', '.join(srcs)}" for t, srcs in dupes.items())
            return ("Column mapping error: several source columns are mapped to the same target column ("
                    + detail + "). Open the job's tMap, keep one mapping per target column and save.")
        return None

    # ---- Steps (tProcedure / tSQLExec) -----------------------------------
    def _validate_steps(self):
        import etl_steps
        return etl_steps.validate_steps(self.config.get('steps') or [])

    def _step_connection(self, step):
        cid = step.get('connection_id')
        if cid:
            cfg = self.step_connections.get(cid)
            if cfg is None:
                raise ValueError(f"the connection chosen for step '{step.get('name') or step.get('id')}' no longer exists")
            return cfg
        return self.source_config if step.get('use') == 'source' else self.target_config

    def _run_steps(self, when: str) -> bool:
        """Run the steps of one phase in order. False = a step with stop_on_error failed."""
        import etl_steps
        steps = [x for x in (self.config.get('steps') or [])
                 if x.get('enabled', True) and x.get('when', 'before') == when]
        steps.sort(key=lambda x: x.get('order', 0))
        for step in steps:
            self._check_stop()
            label = step.get('name') or step.get('id') or step.get('type')
            ctx = self.config.get('context') or {}
            try:
                self.log(f"Step [{when}] {label}: started")
                t0 = time.time()
                outs = etl_steps.run_step(step, self._step_connection(step), ctx, self.runtime_vars)
                visible = {k: v for k, v in (outs or {}).items() if not k.startswith('_')}
                self.runtime_vars.update(visible)
                if not isinstance(self.config.get('context'), dict):
                    self.config['context'] = {}
                self.config['context'].update(visible)
                extra = f" -> OUT: {', '.join(sorted(visible))}" if visible else ''
                if outs and outs.get('_rowcount', -1) not in (-1, None):
                    extra += f" ({outs['_rowcount']} rows affected)"
                self.log(f"Step [{when}] {label}: done in {time.time() - t0:.1f}s{extra}")
            except JobStopped:
                raise
            except Exception as e:
                stop = step.get('stop_on_error', True)
                self.log(f"Step [{when}] {label} failed: {e}", "ERROR" if stop else "WARNING")
                if stop:
                    return False
        return True

    def run(self) -> Dict[str, Any]:
        """Run the job; when it fails, also run the 'after failure' steps."""
        result = self._run_main()
        if result.get('status') == 'FAILED' and any(
                x.get('when') == 'after_failure' for x in (self.config.get('steps') or [])):
            try:
                self._run_steps('after_failure')
            except Exception as e:
                self.log(f"After-failure steps could not run: {e}", "WARNING")
        self._write_log_file(result)
        return result

    def _write_log_file(self, result: Dict[str, Any]):
        """One log file per run in the common log folder (full log + error details)."""
        path = etl_features.write_job_log_file(
            self.job_name, self.job_id, result.get('status'), result.get('rows_processed'),
            result.get('started_at') or (self.start_time.isoformat() if self.start_time else None),
            result.get('completed_at') or (self.end_time.isoformat() if self.end_time else None),
            self.logs, self.error_details,
            self.config, log_id=self.log_id, stamp=self.run_stamp)
        if path:
            self.log_file = path
            result['log_file'] = path
            self.log(f"Log file: {path}")

    def _run_main(self) -> Dict[str, Any]:
        """Execute the complete ETL job"""
        self.start_time = datetime.now(timezone.utc).replace(tzinfo=None)
        self.log(f"ETL Job started: {self.job_id}")

        try:
            # Validate the column mapping before touching any database
            problem = self._validate_mapping() or self._validate_pipeline() or self._validate_steps()
            if problem:
                self.log(problem, "ERROR")
                return self._get_result(status='FAILED')

            # Initialize
            if not self.initialize():
                return self._get_result(status=self._fail_status())
            self._check_stop()

            # Log start (row is FAIL until the job completes)
            if not self.log_job_start():
                return self._get_result(status=self._fail_status())
            self._check_stop()

            # Fail fast (before the slow extraction) if the mapping targets columns the table lacks
            if not self._check_target_columns():
                return self._get_result(status=self._fail_status())

            # Steps that run before the main flow
            if not self._run_steps('before'):
                return self._get_result(status=self._fail_status())

            # Streaming (batch_size set): read -> write -> commit per batch
            if self._can_stream():
                return self._run_streaming()

            # Extract
            df = self.extract()
            if df is None:
                return self._get_result(status=self._fail_status())
            self._check_stop()

            # Source keys (duplicates are removed before the transformation)
            df = self._apply_source_keys(df)

            # Transform
            df = self.transform(df)
            self._check_stop()

            # Load
            if not self.load(df):
                return self._get_result(status=self._fail_status())
            self._check_stop()

            if not self._run_steps('after_success'):
                return self._get_result(status='FAILED')

            if not self.log_job_success():
                return self._get_result(status=self._fail_status())

            self.log("ETL Job completed successfully")
            return self._get_result(status='SUCCESS')

        except JobStopped:
            self.log("Job stopped by user. The ETL_JOBS_LOG row (if enabled) stays FAIL.", "WARNING")
            return self._get_result(status='STOPPED')
        except Exception as e:
            self.log(f"Job execution failed: {str(e)}", "ERROR")
            return self._get_result(status=self._fail_status())
        finally:
            self.cleanup()

    def cleanup(self):
        """Clean up resources"""
        try:
            if self.source_connector:
                self.source_connector.disconnect()
            if self.target_connector:
                self.target_connector.disconnect()
            self.end_time = datetime.now(timezone.utc).replace(tzinfo=None)
            self.log("Job cleanup completed")
        except Exception as e:
            self.log(f"Cleanup error: {str(e)}", "ERROR")

    def _get_result(self, status: str) -> Dict[str, Any]:
        """Prepare job execution result"""
        duration = None
        if self.start_time and self.end_time:
            duration = (self.end_time - self.start_time).total_seconds()

        return {
            'job_id': self.job_id,
            'status': status,
            'rows_processed': self.rows_processed,
            'duration_seconds': duration,
            'started_at': self.start_time.isoformat() if self.start_time else None,
            'completed_at': self.end_time.isoformat() if self.end_time else None,
            'logs': self.logs
        }


class ETLScheduler:
    """Handles scheduling and execution of ETL jobs"""

    def __init__(self):
        self.jobs = {}
        self.execution_history = []

    def register_job(self, job_id: str, job: ETLJob):
        """Register an ETL job"""
        self.jobs[job_id] = job
        logger.info(f"Job registered: {job_id}")

    def execute_job(self, job_id: str) -> Dict[str, Any]:
        """Execute a registered job"""
        if job_id not in self.jobs:
            logger.error(f"Job not found: {job_id}")
            return {'error': 'Job not found'}

        job = self.jobs[job_id]
        result = job.run()
        self.execution_history.append({
            'job_id': job_id,
            'result': result,
            'timestamp': datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
        })

        return result

    def get_job_history(self, job_id: str) -> List[Dict[str, Any]]:
        """Get execution history for a job"""
        return [
            entry for entry in self.execution_history
            if entry['job_id'] == job_id
        ]


# Global scheduler instance
scheduler = ETLScheduler()


def get_scheduler() -> ETLScheduler:
    """Get the global ETL scheduler"""
    return scheduler
