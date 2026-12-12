"""
Job steps for AOS Studio: components that run *around* the main source -> target flow.

  * tProcedure : call a stored procedure / function (IN, OUT, IN OUT parameters)
  * tSQLExec   : run a SQL statement (truncate, delete, merge, analyze ...)

A step is a plain dict stored in the job config under "steps":

    {
      "id": "node_x", "type": "procedure" | "sql", "name": "Set job start",
      "when": "before" | "after_success" | "after_failure",
      "order": 1, "stop_on_error": true, "enabled": true,
      "connection_id": "<DBConnection id>"  (empty = the job's target connection),
      # procedure
      "kind": "procedure" | "function", "schema": "LDM_BORG", "procedure": "MY_PROC",
      "return_name": "RESULT", "return_type": "NUMBER",
      "params": [ {"name": "P_ID", "direction": "IN|OUT|INOUT",
                   "type": "STRING|NUMBER|DATE|TIMESTAMP|BOOLEAN", "value": "context.X | ${OTHER_OUT} | literal"} ],
      # sql
      "sql": "TRUNCATE TABLE ..."
    }

OUT values (and function results) are returned by name; the job stores them in its
context so later steps and the source query can use them as ``context.NAME`` / ``${NAME}``.
"""

import logging
import re
import time
from datetime import datetime

logger = logging.getLogger(__name__)

WHEN_VALUES = ('before', 'after_success', 'after_failure')
_TOKEN = re.compile(r'context\.(\w+)|\$\{(\w+)\}')


class StepError(Exception):
    pass


# --------------------------------------------------------------------------
# values
# --------------------------------------------------------------------------

def _lookup(name, ctx, runtime):
    for source in (runtime, ctx):
        if name in source:
            return source[name]
        for k, v in source.items():           # case-insensitive fallback
            if str(k).lower() == name.lower():
                return v
    raise StepError(f"Unknown variable '{name}' used in a step (define it in the job context or as an OUT parameter)")


def resolve_value(raw, ctx, runtime):
    """literal / context.NAME / ${NAME} / SYSDATE / NULL -> python value"""
    if raw is None:
        return None
    s = str(raw).strip()
    if s == '' or s.lower() == 'null':
        return None
    if s.lower() in ('sysdate', 'now', 'current_timestamp'):
        return datetime.now()
    m = _TOKEN.fullmatch(s)
    if m:                                       # a lone token keeps its native type
        return _lookup(m.group(1) or m.group(2), ctx, runtime)
    return _TOKEN.sub(lambda mm: str(_lookup(mm.group(1) or mm.group(2), ctx, runtime)), s)


def convert(value, type_name):
    if value is None:
        return None
    t = (type_name or 'STRING').upper()
    try:
        if t in ('NUMBER', 'INTEGER', 'INT', 'FLOAT', 'DECIMAL'):
            if isinstance(value, (int, float)):
                return value
            txt = str(value).strip()
            return int(txt) if re.fullmatch(r'-?\d+', txt) else float(txt)
        if t in ('DATE', 'TIMESTAMP', 'DATETIME'):
            if isinstance(value, datetime):
                return value
            txt = str(value).strip().replace('T', ' ')
            for fmt in ('%Y-%m-%d %H:%M:%S.%f', '%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%d'):
                try:
                    return datetime.strptime(txt, fmt)
                except ValueError:
                    continue
            raise ValueError(f"cannot read '{value}' as a date (use YYYY-MM-DD or YYYY-MM-DD HH:MM:SS)")
        if t in ('BOOLEAN', 'BOOL'):
            if isinstance(value, bool):
                return value
            return str(value).strip().lower() in ('1', 'true', 'yes', 'y')
        return str(value)
    except ValueError as e:
        raise StepError(f"Parameter value '{value}' is not a valid {t}: {e}")


def _qualified(step):
    name = (step.get('procedure') or '').strip()
    schema = (step.get('schema') or '').strip()
    if not name:
        raise StepError('No procedure/function name given')
    return f'{schema}.{name}' if schema and '.' not in name else name


def _params(step):
    out = []
    for p in step.get('params') or []:
        direction = (p.get('direction') or 'IN').upper().replace(' ', '')
        if direction not in ('IN', 'OUT', 'INOUT'):
            direction = 'IN'
        out.append({'name': (p.get('name') or '').strip() or f'P{len(out) + 1}', 'direction': direction,
                    'type': (p.get('type') or 'STRING').upper(), 'value': p.get('value')})
    return out


# --------------------------------------------------------------------------
# procedures per database
# --------------------------------------------------------------------------

def _call_oracle(conn, step, params, ctx, runtime):
    import oracledb
    db_types = {
        'NUMBER': oracledb.DB_TYPE_NUMBER, 'INTEGER': oracledb.DB_TYPE_NUMBER, 'INT': oracledb.DB_TYPE_NUMBER,
        'STRING': oracledb.DB_TYPE_VARCHAR, 'DATE': oracledb.DB_TYPE_DATE,
        'TIMESTAMP': oracledb.DB_TYPE_TIMESTAMP, 'BOOLEAN': oracledb.DB_TYPE_BOOLEAN,
    }
    cur = conn.cursor()
    name = _qualified(step)
    args, outs = [], []
    for p in params:
        t = db_types.get(p['type'], oracledb.DB_TYPE_VARCHAR)
        value = convert(resolve_value(p['value'], ctx, runtime), p['type']) if p['direction'] != 'OUT' else None
        if p['direction'] == 'IN':
            args.append(value)
        else:
            var = cur.var(t)
            if p['direction'] == 'INOUT' and value is not None:
                var.setvalue(0, value)
            args.append(var)
            outs.append((p['name'], var))
    result = {}
    if step.get('kind') == 'function':
        ret_t = db_types.get((step.get('return_type') or 'NUMBER').upper(), oracledb.DB_TYPE_NUMBER)
        result[step.get('return_name') or 'RESULT'] = cur.callfunc(name, ret_t, args)
    else:
        cur.callproc(name, args)
    for pname, var in outs:
        result[pname] = var.getvalue()
    conn.commit()
    cur.close()
    return result


_PG_TYPES = {'NUMBER': 'numeric', 'INTEGER': 'integer', 'INT': 'integer', 'STRING': 'text', 'DATE': 'date',
             'TIMESTAMP': 'timestamp', 'BOOLEAN': 'boolean'}


def _call_postgres(conn, step, params, ctx, runtime):
    cur = conn.cursor()
    name = _qualified(step)
    marks, values = [], []
    for p in params:
        if p['direction'] == 'OUT':
            marks.append(f"NULL::{_PG_TYPES.get(p['type'], 'text')}")
        else:
            marks.append('%s')
            values.append(convert(resolve_value(p['value'], ctx, runtime), p['type']))
    result = {}
    if step.get('kind') == 'function':
        cur.execute(f"SELECT {name}({', '.join(marks)})", values)
        row = cur.fetchone()
        result[step.get('return_name') or 'RESULT'] = row[0] if row else None
    else:
        cur.execute(f"CALL {name}({', '.join(marks)})", values)
        if cur.description:
            row = cur.fetchone()
            out_params = [p for p in params if p['direction'] in ('OUT', 'INOUT')]
            for p, v in zip(out_params, row or []):
                result[p['name']] = v
    conn.commit()
    cur.close()
    return result


def _call_mysql(conn, step, params, ctx, runtime):
    cur = conn.cursor()
    name = _qualified(step)
    marks, outs = [], []
    for i, p in enumerate(params):
        var = f'@aos_p{i}'
        if p['direction'] == 'OUT':
            marks.append(var)
            outs.append((p['name'], var))
        elif p['direction'] == 'INOUT':
            cur.execute(f'SET {var} = %s', (convert(resolve_value(p['value'], ctx, runtime), p['type']),))
            marks.append(var)
            outs.append((p['name'], var))
        else:
            marks.append('%s')
    in_values = [convert(resolve_value(p['value'], ctx, runtime), p['type']) for p in params if p['direction'] == 'IN']
    result = {}
    if step.get('kind') == 'function':
        cur.execute(f"SELECT {name}({', '.join(marks)})", in_values)
        row = cur.fetchone()
        result[step.get('return_name') or 'RESULT'] = row[0] if row else None
    else:
        cur.execute(f"CALL {name}({', '.join(marks)})", in_values)
        while cur.nextset():
            pass
    if outs:
        cur.execute('SELECT ' + ', '.join(v for _, v in outs))
        row = cur.fetchone() or []
        for (pname, _), v in zip(outs, row):
            result[pname] = v
    conn.commit()
    cur.close()
    return result


def run_procedure(connector, step, ctx, runtime):
    params = _params(step)
    db = connector.config.db_type
    if db == 'oracle':
        return _call_oracle(connector.connection, step, params, ctx, runtime)
    if db == 'postgres':
        return _call_postgres(connector.connection, step, params, ctx, runtime)
    if db in ('mysql', 'mariadb'):
        return _call_mysql(connector.connection, step, params, ctx, runtime)
    raise StepError(f"Stored procedures are supported on Oracle, PostgreSQL and MySQL/MariaDB, not on {db}")


# --------------------------------------------------------------------------
# SQL
# --------------------------------------------------------------------------

def run_sql(connector, step, ctx, runtime):
    sql = (step.get('sql') or '').strip()
    if not sql:
        raise StepError('No SQL statement given')
    sql = _TOKEN.sub(lambda m: str(_lookup(m.group(1) or m.group(2), ctx, runtime)), sql)
    if connector.config.db_type == 'oracle' and sql.endswith(';') \
            and not re.match(r'(?is)^\s*(begin|declare)\b', sql):
        sql = sql[:-1].rstrip()
    cur = connector.connection.cursor()
    cur.execute(sql)
    rows = getattr(cur, 'rowcount', -1)
    connector.connection.commit()
    cur.close()
    return {'_rowcount': rows}


# --------------------------------------------------------------------------
# entry point
# --------------------------------------------------------------------------

def validate_steps(steps):
    """Return an error message for the first unusable step, else None."""
    for i, s in enumerate(steps or [], start=1):
        label = s.get('name') or f'step {i}'
        if s.get('when', 'before') not in WHEN_VALUES:
            return f"Step '{label}': unknown 'when' value '{s.get('when')}'"
        if s.get('type') == 'procedure':
            if not (s.get('procedure') or '').strip():
                return f"Step '{label}': the procedure name is empty"
            names = [p.get('name') for p in s.get('params') or [] if p.get('direction', 'IN').upper() != 'IN']
            if len(names) != len({str(n).lower() for n in names}):
                return f"Step '{label}': two OUT parameters have the same name"
        elif s.get('type') == 'sql':
            if not (s.get('sql') or '').strip():
                return f"Step '{label}': the SQL statement is empty"
        else:
            return f"Step '{label}': unknown step type '{s.get('type')}'"
    return None


def run_step(step, conn_config, ctx, runtime):
    """Open its own connection, run the step, commit, close. Returns the OUT values dict."""
    from etl_engine import DatabaseConnector
    connector = DatabaseConnector(conn_config)
    if not connector.connect():
        raise StepError(f"Could not connect to {conn_config.db_type} database '{conn_config.database}'")
    try:
        if step.get('type') == 'procedure':
            return run_procedure(connector, step, ctx, runtime)
        return run_sql(connector, step, ctx, runtime)
    finally:
        connector.disconnect()
