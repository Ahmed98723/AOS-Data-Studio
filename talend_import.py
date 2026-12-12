"""
Talend project importer for AOS Data Studio.

Reads a Talend Studio project (the project folder zipped, or a Studio
"Export Items" archive) and converts every runnable DB-to-DB process
(`process/**/*.item`) into an AOS job specification:

    tXxxInput  ->  [tMap / tFilterRow / tUniqRow ...]  ->  tXxxOutput

The module is pure Python (no Flask / SQLAlchemy) so it can be unit-tested
and reused from the CLI.  `import_talend(path)` returns a plain dict:

    {
      'project_name': str,
      'connections': [ {key, name, db_type, host, port, database, username,
                        password, schema, needs_password} ],
      'jobs': [ {name, description, source_key, target_key, config, warnings} ],
      'masters': [ {name, description, children:[{job, continue_on_error}]} ],  # tRunJob orchestration
      'skipped': [ {name, reason} ],
      'warnings': [str],
    }
"""

import os
import re
import zipfile
import tempfile
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

# Talend component family -> AOS db_type / default port
FAMILIES = {
    'oracle': ('oracle', 1521),
    'postgresql': ('postgres', 5432),
    'postgresplus': ('postgres', 5432),
    'mysql': ('mysql', 3306),
    'mariadb': ('mariadb', 3306),
    'mssql': ('sqlserver', 1433),
    'snowflake': ('snowflake', 443),
    'sqlite': ('sqlite', 0),
}

# tDBInput / tDBOutput use a TYPE parameter instead of a family name
GENERIC_TYPE_MAP = {
    'oracle': 'oracle', 'postgresql': 'postgres', 'postgres': 'postgres',
    'mysql': 'mysql', 'mariadb': 'mariadb', 'mssql': 'sqlserver',
    'sqlserver': 'sqlserver', 'snowflake': 'snowflake', 'sqlite': 'sqlite',
}

# Repository metadata DatabaseType text -> AOS db_type
REPO_DB_TYPES = [
    ('oracle', 'oracle'), ('postgres', 'postgres'), ('mysql', 'mysql'),
    ('mariadb', 'mariadb'), ('microsoft sql', 'sqlserver'),
    ('mssql', 'sqlserver'), ('sql server', 'sqlserver'),
    ('snowflake', 'snowflake'), ('sqlite', 'sqlite'),
]

PASS_THROUGH = {
    'tmap', 'tfilterrow', 'tuniqrow', 'tconvertype', 'tconverttype',
    'treplicate', 'tlogrow', 'tunite', 'tsortrow', 'tfilter', 'tfilecolumns',
    'treplace', 'tnormalize', 'tdenormalize', 'tbufferoutput',
}
NOOP_COMPONENTS = {
    'tprejob', 'tpostjob', 'tlogcatcher', 'tstatcatcher', 'tflowmeter',
    'tflowmetercatcher', 'tchronometerstart', 'tchronometerstop', 'twarn',
    'tdie', 'tsleep', 'tsendmail', 'tjava', 'tjavarow', 'tjavaflex',
    'tsetglobalvar', 'tcontextload', 'trunjob', 'tfileexist', 'tfiledelete',
    'tfixedflowinput',
}


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def _local(tag):
    return tag.rsplit('}', 1)[-1] if isinstance(tag, str) else tag


def _children(el, name):
    return [c for c in el if _local(c.tag) == name]


def _params(node):
    """elementParameter name -> raw value for a node element."""
    out = {}
    for ep in _children(node, 'elementParameter'):
        nm = ep.get('name')
        if nm and nm not in out:
            out[nm] = ep.get('value', '')
    return out


_JAVA_STR = re.compile(r'"((?:[^"\\]|\\.)*)"')


def eval_java(expr, ctx):
    """
    Evaluate the small subset of Java Talend uses for connection params:
      "literal"                    -> literal
      context.NAME                 -> ctx[NAME]
      "a" + context.X + "b"        -> concatenation
    Returns (value, resolved_ok).
    """
    if expr is None:
        return '', True
    s = expr.strip()
    if not s:
        return '', True
    if s.lower() in ('true', 'false'):
        return s.lower(), True
    if re.fullmatch(r'-?\d+', s):
        return s, True

    ok = True
    parts, buf, in_str, i = [], '', False, 0
    while i < len(s):
        ch = s[i]
        if in_str:
            buf += ch
            if ch == '\\' and i + 1 < len(s):
                i += 1
                buf += s[i]
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
                buf += ch
            elif ch == '+':
                parts.append(buf.strip())
                buf = ''
            else:
                buf += ch
        i += 1
    parts.append(buf.strip())

    out = ''
    for p in parts:
        m = re.fullmatch(r'"((?:[^"\\]|\\.)*)"', p, re.S)
        if m:
            out += m.group(1).replace('\\"', '"').replace('\\\\', '\\')
            continue
        m = re.fullmatch(r'context\.(\w+)', p)
        if m:
            key = m.group(1)
            if key in ctx:
                out += str(ctx[key])
            else:
                ok = False
            continue
        if re.fullmatch(r'-?\d+', p):
            out += p
            continue
        ok = False
    return out, ok


def strip_java_sql(expr):
    """
    Return a Talend SQL expression in the form the AOS engine already
    understands: the Java string with surrounding quotes removed but
    `" + context.X + "` concatenations left in place.
    """
    s = (expr or '').strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        inner = s[1:-1]
        # keep embedded concatenations (engine resolves them); un-escape quotes
        inner = inner.replace('\\"', '"').replace('\\n', '\n').replace('\\t', '\t')
        return inner.strip()
    return s


def _is_encrypted(pw):
    return bool(pw) and (pw.startswith('enc:') or pw.startswith('ENC:'))


# --------------------------------------------------------------------------
# archive handling
# --------------------------------------------------------------------------

def _check_zip(zf, max_total=500 * 1024 * 1024, max_member=200 * 1024 * 1024, max_files=5000):
    """Refuse zip bombs / absurd archives before anything is read or extracted."""
    infos = zf.infolist()
    if len(infos) > max_files:
        raise ValueError(f'The archive has too many files ({len(infos)}).')
    total = 0
    for i in infos:
        if i.file_size > max_member:
            raise ValueError(f'"{i.filename}" is too large inside the archive.')
        total += i.file_size
    if total > max_total:
        raise ValueError('The archive is too large when uncompressed.')


def _extract(path, workdir):
    p = Path(path)
    if p.is_dir():
        return p
    if p.suffix.lower() == '.zip' or zipfile.is_zipfile(str(p)):
        dest = Path(workdir) / 'x'
        dest.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(str(p)) as z:
            _check_zip(z)
            for member in z.infolist():
                target = (dest / member.filename).resolve()
                if not target.is_relative_to(dest.resolve()):
                    continue  # zip-slip protection
                z.extract(member, str(dest))
        return dest
    # single .item / .xml
    dest = Path(workdir) / 'x' / 'process'
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copy(str(p), str(dest / p.name))
    return dest.parent


def _read_xml(path):
    raw = Path(path).read_bytes()
    if len(raw) > 100 * 1024 * 1024:
        raise ValueError(f'{Path(path).name} is too large to import')
    # Talend files never need a DTD; refusing it blocks entity-expansion ("billion laughs") attacks.
    head = raw.upper()
    if b'<!DOCTYPE' in head or b'<!ENTITY' in head:
        raise ValueError(f'{Path(path).name}: DOCTYPE / ENTITY declarations are not allowed')
    try:
        return ET.fromstring(raw)
    except ET.ParseError:
        # Some exports contain a BOM / odd encodings
        data = raw.decode('utf-8', errors='ignore').lstrip('﻿')
        return ET.fromstring(data.encode('utf-8'))


def _property_name(item_path):
    """Job label from the sibling .properties file, else from file name."""
    prop = item_path.with_suffix('.properties')
    if prop.exists():
        try:
            root = _read_xml(prop)
            for el in root.iter():
                if _local(el.tag) == 'Property' and el.get('label'):
                    return el.get('label')
        except Exception:
            pass
    stem = item_path.stem
    return re.sub(r'_\d+\.\d+$', '', stem)


# --------------------------------------------------------------------------
# repository items: contexts and metadata connections
# --------------------------------------------------------------------------

def _load_repo_contexts(base):
    """repository context item id/name -> {param: value} (Default group)."""
    result = {}
    for item in base.rglob('*.item'):
        parts = [x.lower() for x in item.parts]
        if 'context' not in parts or 'process' in parts:
            continue
        try:
            root = _read_xml(item)
        except Exception:
            continue
        group = None
        for c in root.iter():
            if _local(c.tag) == 'contexts' and (c.get('name') == 'Default' or group is None):
                group = c
        if group is None:
            continue
        values = {}
        for cp in _children(group, 'contextParameter'):
            values[cp.get('name')] = cp.get('value', '')
        result[_property_name(item)] = values
        # Also index by Property id so repositoryContextId lookups work
        prop = item.with_suffix('.properties')
        if prop.exists():
            try:
                for el in _read_xml(prop).iter():
                    if _local(el.tag) == 'Property' and el.get('id'):
                        result[el.get('id')] = values
            except Exception:
                pass
    return result


def _load_repo_connections(base):
    """Property id -> connection dict from metadata/connections items."""
    result = {}
    for item in base.rglob('*.item'):
        parts = [x.lower() for x in item.parts]
        if 'metadata' not in parts or 'connections' not in parts:
            continue
        try:
            root = _read_xml(item)
        except Exception:
            continue
        conn = None
        for el in root.iter():
            if _local(el.tag) == 'connection' and el.get('DatabaseType') is not None:
                conn = el
                break
        if conn is None and _local(root.tag) == 'DatabaseConnection':
            conn = root
        if conn is None:
            for el in root.iter():
                if el.get('DatabaseType') is not None:
                    conn = el
                    break
        if conn is None:
            continue
        dbt = (conn.get('DatabaseType') or '').lower()
        db_type = next((v for k, v in REPO_DB_TYPES if k in dbt), None)
        info = {
            'name': _property_name(item),
            'db_type': db_type or 'oracle',
            'host': conn.get('ServerName') or '',
            'port': conn.get('Port') or '',
            'database': conn.get('SID') or conn.get('DatasourceName') or '',
            'username': conn.get('Username') or '',
            'password': conn.get('RawPassword') or conn.get('Password') or '',
            'schema': conn.get('UiSchema') or conn.get('Schema') or '',
            'url': conn.get('URL') or '',
        }
        result[_property_name(item)] = info
        prop = item.with_suffix('.properties')
        if prop.exists():
            try:
                for el in _read_xml(prop).iter():
                    if _local(el.tag) == 'Property' and el.get('id'):
                        result[el.get('id')] = info
            except Exception:
                pass
    return result


# --------------------------------------------------------------------------
# component classification
# --------------------------------------------------------------------------

def classify(component):
    """
    Return (role, family) where role in
    input|output|connection|commit|sp|passthrough|noop|other
    """
    c = component.lower()
    for fam in sorted(FAMILIES, key=len, reverse=True):
        if c == f't{fam}input':
            return 'input', fam
        if c in (f't{fam}output', f't{fam}outputbulkexec', f't{fam}bulkexec'):
            return 'output', fam
        if c == f't{fam}connection':
            return 'connection', fam
        if c in (f't{fam}commit', f't{fam}close', f't{fam}rollback'):
            return 'commit', fam
    if c == 'tdbsp':
        return 'sp', 'generic'
    for fam in sorted(FAMILIES, key=len, reverse=True):
        if c == f't{fam}sp':
            return 'sp', fam
    if c == 'tdbinput':
        return 'input', 'generic'
    if c == 'tdboutput':
        return 'output', 'generic'
    if c == 'tdbconnection':
        return 'connection', 'generic'
    if c in ('tdbcommit', 'tdbclose', 'tdbrollback'):
        return 'commit', 'generic'
    if c in PASS_THROUGH:
        return 'passthrough', None
    if c in NOOP_COMPONENTS:
        return 'noop', None
    return 'other', None


# --------------------------------------------------------------------------
# connection resolution
# --------------------------------------------------------------------------

class _ConnRegistry:
    def __init__(self):
        self.items = {}   # key -> conn dict
        self.order = []

    def add(self, c):
        key = '|'.join(str(c.get(k, '')).lower() for k in
                       ('db_type', 'host', 'port', 'database', 'username', 'schema'))
        if key not in self.items:
            c['key'] = key
            self.items[key] = c
            self.order.append(key)
        else:
            existing = self.items[key]
            if not existing.get('password') and c.get('password'):
                existing['password'] = c['password']
                existing['needs_password'] = c.get('needs_password', False)
        return key


def _conn_from_params(params, ctx, db_type, default_port, warnings, label):
    host, ok1 = eval_java(params.get('HOST'), ctx)
    port, ok2 = eval_java(params.get('PORT'), ctx)
    dbname, ok3 = eval_java(params.get('DBNAME'), ctx)
    user, ok4 = eval_java(params.get('USER'), ctx)
    raw_pw = params.get('PASS', '')
    pw, ok5 = eval_java(raw_pw, ctx)
    schema, _ = eval_java(params.get('SCHEMA_DB') or params.get('SCHEMA'), ctx)
    needs_password = False
    if _is_encrypted(raw_pw) or _is_encrypted(pw):
        pw = ''
        needs_password = True
    elif not pw:
        needs_password = True
    if not all((ok1, ok2, ok3, ok4)):
        warnings.append(f'{label}: some connection parameters reference context variables '
                        f'that have no default value; please verify the connection.')
    try:
        port_i = int(port) if str(port).strip() else default_port
    except ValueError:
        port_i = default_port
    return {
        'name': '', 'db_type': db_type, 'host': host, 'port': port_i,
        'database': dbname, 'username': user, 'password': pw,
        'schema': schema, 'needs_password': needs_password,
    }


def _name_conn(c):
    base = f"{c['db_type']}_{c['host'] or 'host'}_{c['database'] or 'db'}"
    if c.get('username'):
        base += f"_{c['username']}"
    return re.sub(r'[^A-Za-z0-9_.-]+', '_', base)


# --------------------------------------------------------------------------
# tMap parsing
# --------------------------------------------------------------------------

def _parse_tmap(node):
    """
    Return (column_mapping, filters_expr, complex_cols, join_inputs).
    column_mapping: {source_col: target_col} for plain `rowN.COL` expressions.
    """
    mapping, complex_cols, filters, inputs = {}, [], [], []
    for nd in _children(node, 'nodeData'):
        for it in _children(nd, 'inputTables'):
            inputs.append(it.get('name'))
        for ot in _children(nd, 'outputTables'):
            if ot.get('expressionFilter') and ot.get('activateExpressionFilter', 'false') == 'true':
                filters.append(ot.get('expressionFilter'))
            for entry in _children(ot, 'mapperTableEntries'):
                tgt = entry.get('name')
                expr = (entry.get('expression') or '').strip()
                if not tgt or not expr:
                    continue
                m = re.fullmatch(r'\w+\.(\w+)', expr)
                if m:
                    mapping[m.group(1)] = tgt
                else:
                    complex_cols.append((tgt, expr))
    return mapping, filters, complex_cols, inputs



# --------------------------------------------------------------------------
# tXxxSP (stored procedure calls) -> AOS procedure steps
# --------------------------------------------------------------------------

FLOW_KINDS = ('FLOW', 'MAIN', 'FILTER', 'UNIQUE', 'DUPLICATE')
TRIGGER_OK = ('SUBJOB_OK', 'COMPONENT_OK', 'RUN_IF')
TRIGGER_ERR = ('SUBJOB_ERROR', 'COMPONENT_ERROR')
_TYPE_MAP = {
    'id_string': 'STRING', 'id_character': 'STRING', 'id_bigdecimal': 'NUMBER',
    'id_integer': 'NUMBER', 'id_long': 'NUMBER', 'id_double': 'NUMBER',
    'id_float': 'NUMBER', 'id_short': 'NUMBER', 'id_date': 'DATE', 'id_boolean': 'BOOLEAN',
}


def _java_to_aos_value(expr, warnings, label):
    """Talend Java value -> AOS step value (literal | context.X | ${VAR} | SYSDATE)."""
    s = (expr or '').strip()
    m = re.fullmatch(r'\(\(\w+\)(.*)\)', s, re.S)
    if m:
        s = m.group(1).strip()
    m = re.fullmatch(r'globalMap\.get\("(\w+)"\)', s)
    if m:
        return '${%s}' % m.group(1)
    if re.fullmatch(r'TalendDate\.getCurrentDate\(\)|new java\.util\.Date\(\)', s):
        return 'SYSDATE'
    if re.fullmatch(r'context\.\w+', s):
        return s
    val, ok = eval_java(s, {})
    if ok:
        return val
    warnings.append(f'{label}: value `{expr}` could not be converted; please check it.')
    return ''


def _extract_sp_steps(root, nodes, conn_for, warnings):
    """
    Convert tXxxSP components into AOS 'procedure' steps (run before / after the main flow).
    Input values are traced back through tMap / tFixedFlowInput; OUT parameters are exposed
    as ${NAME} (what tSetGlobalVar + globalMap.get("NAME") did in Talend).
    Returns a list of step dicts (with a temporary 'connection_key').
    """
    sps = [u for u, i in nodes.items() if classify(i['component'])[0] == 'sp']
    if not sps:
        return []

    edges = []   # (kind, connector, label, source, target)
    for c in _children(root, 'connection'):
        cn = c.get('connectorName') or ''
        if cn == 'REJECT':
            continue
        kind = ('flow' if cn in FLOW_KINDS or cn.startswith(('FLOW', 'MAIN'))
                else 'ok' if cn in TRIGGER_OK else 'err' if cn in TRIGGER_ERR else None)
        if kind and c.get('source') in nodes and c.get('target') in nodes:
            edges.append((kind, cn, c.get('label') or c.get('uniqueName') or '', c.get('source'), c.get('target')))

    # subjob = connected component over FLOW edges
    parent = {u: u for u in nodes}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for kind, _cn, _l, s_, t_ in edges:
        if kind == 'flow':
            parent[find(s_)] = find(t_)
    trig = [(kind, find(s_), find(t_)) for kind, _cn, _l, s_, t_ in edges if kind in ('ok', 'err')]

    main_in = next((u for u, i in nodes.items() if classify(i['component'])[0] == 'input'), None)
    main_sj = find(main_in) if main_in else None
    pre_sjs = {find(u) for u, i in nodes.items() if i['component'].lower() == 'tprejob'}
    post_sjs = {find(u) for u, i in nodes.items() if i['component'].lower() == 'tpostjob'}

    def bfs(start, forward):
        """subjob -> (distance, via_error)"""
        out, frontier = {}, [(start, 0, False)]
        while frontier:
            cur, d, e = frontier.pop(0)
            for kind, a, b in trig:
                src, dst = (a, b) if forward else (b, a)
                if src == cur and dst not in out and dst != start:
                    out[dst] = (d + 1, e or kind == 'err')
                    frontier.append((dst, d + 1, e or kind == 'err'))
        return out
    after = bfs(main_sj, True) if main_sj else {}
    before = bfs(main_sj, False) if main_sj else {}
    pre_reach = {k: v for p in pre_sjs for k, v in bfs(p, True).items()}
    post_reach = {k: v for p in post_sjs for k, v in bfs(p, True).items()}

    # ---- value tracing -------------------------------------------------
    def fixed_values(unique):
        out = {}
        for ep in _children(nodes[unique]['el'], 'elementParameter'):
            if ep.get('name') == 'VALUES':
                col = None
                for ev in _children(ep, 'elementValue'):
                    if ev.get('elementRef') == 'SCHEMA_COLUMN':
                        col = ev.get('value')
                    elif ev.get('elementRef') == 'VALUE' and col is not None:
                        out[col.lower()] = ev.get('value')
        return out

    def tmap_expr(unique, out_table, col):
        for nd in _children(nodes[unique]['el'], 'nodeData'):
            for ot in _children(nd, 'outputTables'):
                if ot.get('name') == out_table:
                    for ent in _children(ot, 'mapperTableEntries'):
                        if (ent.get('name') or '').lower() == col.lower():
                            return (ent.get('expression') or '').strip()
        return None

    def trace(edge, col, depth=0):
        if depth > 8:
            return None
        _k, _cn, label, src, _t = edge
        comp = nodes[src]['component'].lower()
        if comp == 'tfixedflowinput':
            return fixed_values(src).get(col.lower())
        if comp in ('tmap', 'ttmap'):
            expr = tmap_expr(src, label, col)
            if not expr:
                return None
            m = re.fullmatch(r'(\w+)\.(\w+)', expr)
            if m:
                for e2 in edges:
                    if e2[0] == 'flow' and e2[4] == src and e2[2] == m.group(1):
                        return trace(e2, m.group(2), depth + 1)
                return None
            return expr
        return None

    steps = []
    for order_hint, u in enumerate(sps):
        p = nodes[u]['params']
        label = u
        sj = find(u)
        unplaced = False
        if sj in before:
            when, rank = 'before', -before[sj][0]
        elif sj in after:
            when = 'after_failure' if after[sj][1] else 'after_success'
            rank = after[sj][0]
        elif sj in pre_reach:
            when, rank = 'before', -1
        elif sj in post_reach:
            when, rank = ('after_failure' if post_reach[sj][1] else 'after_success'), 1
        else:
            when, rank, unplaced = 'before', 0, True

        proc, ok = eval_java(p.get('SP_NAME'), {})
        proc = proc.strip().strip('"')
        if not proc:
            warnings.append(f'{label}: stored procedure name could not be read; skipped.')
            continue
        schema, _ = eval_java(p.get('SCHEMA_DB') or '', {})
        is_func = (p.get('IS_FUNCTION') or 'false').lower() == 'true'

        meta_types = {}
        for md in _children(nodes[u]['el'], 'metadata'):
            for col in _children(md, 'column'):
                meta_types[(col.get('name') or '').lower()] = _TYPE_MAP.get((col.get('type') or '').lower(), 'STRING')
            if meta_types:
                break

        # SP_ARGS: sequence of (COLUMN, TYPE, ...) groups
        args = []
        for ep in _children(nodes[u]['el'], 'elementParameter'):
            if ep.get('name') == 'SP_ARGS':
                for ev in _children(ep, 'elementValue'):
                    ref, val = ev.get('elementRef'), ev.get('value')
                    if ref == 'COLUMN':
                        args.append({'name': val, 'direction': 'IN'})
                    elif ref == 'TYPE' and args:
                        d = (val or 'IN').upper().replace(' ', '')
                        args[-1]['direction'] = {'IN': 'IN', 'OUT': 'OUT', 'INOUT': 'INOUT'}.get(d, 'IN')
                        if d not in ('IN', 'OUT', 'INOUT'):
                            warnings.append(f'{label}: parameter "{args[-1]["name"]}" has type {d}; treated as IN.')
        in_edges = [e for e in edges if e[0] == 'flow' and e[4] == u]
        params = []
        for a in args:
            prm = {'name': a['name'], 'direction': a['direction'],
                   'type': meta_types.get(a['name'].lower(), 'STRING'), 'value': ''}
            if a['direction'] in ('IN', 'INOUT'):
                raw = None
                for e in in_edges:
                    raw = trace(e, a['name'])
                    if raw is not None:
                        break
                if raw is None:
                    warnings.append(f'{label}: no value found for parameter "{a["name"]}" of {proc}; '
                                    'fill it in the step.')
                else:
                    prm['value'] = _java_to_aos_value(raw, warnings, f'{label}.{a["name"]}')
            params.append(prm)

        key, _conn = conn_for(u)
        step = {
            'id': f'talend_{u}', 'type': 'procedure', 'name': proc, 'when': when,
            '_rank': (rank, order_hint), '_unplaced': unplaced,
            'stop_on_error': (p.get('DIE_ON_ERROR', 'true') or 'true').lower() == 'true',
            'enabled': True, 'connection_key': key,
            'kind': 'function' if is_func else 'procedure', 'schema': schema, 'procedure': proc,
            'params': params,
        }
        if is_func:
            rn = (p.get('RETURN') or '').strip()
            step['return_name'] = rn
            step['return_type'] = meta_types.get(rn.lower(), 'STRING')
        steps.append(step)

    # tSetGlobalVar KEY <- SP output column: ${KEY} in later steps becomes ${OUT column}
    def trace_sp(edge, col, depth=0):
        if depth > 8:
            return None
        _k, _cn, label, src, _t = edge
        comp = nodes[src]['component'].lower()
        if classify(nodes[src]['component'])[0] == 'sp':
            return col
        if comp in ('tmap', 'ttmap'):
            expr = tmap_expr(src, label, col)
            m = re.fullmatch(r'(\w+)\.(\w+)', expr or '')
            if m:
                for e2 in edges:
                    if e2[0] == 'flow' and e2[4] == src and e2[2] == m.group(1):
                        return trace_sp(e2, m.group(2), depth + 1)
        return None

    alias, setvars = {}, []
    for u, i in nodes.items():
        if i['component'].lower() != 'tsetglobalvar':
            continue
        for ep in _children(i['el'], 'elementParameter'):
            if ep.get('name') != 'VARIABLES':
                continue
            key = None
            for ev in _children(ep, 'elementValue'):
                if ev.get('elementRef') == 'KEY':
                    key = (ev.get('value') or '').strip().strip('"')
                elif ev.get('elementRef') == 'VALUE' and key:
                    setvars.append((u, key))
                    m = re.fullmatch(r'\s*(\w+)\.(\w+)\s*', ev.get('value') or '')
                    if m:
                        for e in edges:
                            if e[0] == 'flow' and e[4] == u and e[2] == m.group(1):
                                col = trace_sp(e, m.group(2))
                                if col:
                                    alias[key.lower()] = col
                                break
                    key = None

    def apply_alias(v):
        return re.sub(r'\$\{(\w+)\}', lambda mm: '${%s}' % alias.get(mm.group(1).lower(), mm.group(1)), v)
    for st in steps:
        for prm in st['params']:
            if prm['value']:
                prm['value'] = apply_alias(prm['value'])

    # an untriggered procedure that needs another step's OUT value must run after that step
    outs_before = {x['name'].lower() for st in steps if st['when'] == 'before'
                   for x in st['params'] if x['direction'] != 'IN'}
    for st in steps:
        if not st['_unplaced']:
            continue
        needs = any(re.search(r'\$\{(\w+)\}', x['value'] or '') and
                    re.search(r'\$\{(\w+)\}', x['value']).group(1).lower() in outs_before
                    for x in st['params'])
        if needs:
            st['when'], st['_rank'] = 'after_success', (0, st['_rank'][1])
            warnings.append(f"{st['id'][7:]}: {st['procedure']} has no trigger link in the Talend job (it would "
                            'never run in order there); it uses a value produced by an earlier procedure, '
                            'so it was placed AFTER the main flow.')
        else:
            warnings.append(f"{st['id'][7:]}: could not tell if {st['procedure']} runs before or after the "
                            'main flow; it was placed before it.')

    # execution order inside each phase
    for when in ('before', 'after_success', 'after_failure'):
        grp = sorted((x for x in steps if x['when'] == when), key=lambda x: x['_rank'])
        for i, x in enumerate(grp, start=1):
            x['order'] = i
    for x in steps:
        x.pop('_rank', None)
        x.pop('_unplaced', None)

    # tSetGlobalVar keys that map to no procedure output would leave ${KEY} undefined
    outs = {x['name'].lower() for st in steps for x in st['params'] if x['direction'] != 'IN'}
    outs |= {st.get('return_name', '').lower() for st in steps if st.get('return_name')}
    for u, k in setvars:
        if k.lower() not in alias and k.lower() not in outs:
            warnings.append(f'{u}: global variable "{k}" is not an OUT parameter of any imported '
                            'procedure; ${%s} will be undefined.' % k)
    return steps

# --------------------------------------------------------------------------
# process conversion
# --------------------------------------------------------------------------

def _convert_process(item_path, repo_ctx, repo_conns, registry, job_name):
    root = _read_xml(item_path)
    warnings = []

    # context defaults: repository contexts first, then job-level
    ctx = {}
    contexts = _children(root, 'context')
    chosen = next((c for c in contexts if c.get('name') == 'Default'), contexts[0] if contexts else None)
    if chosen is not None:
        for cp in _children(chosen, 'contextParameter'):
            rid = cp.get('repositoryContextId')
            if rid and rid in repo_ctx and cp.get('name') in repo_ctx[rid]:
                ctx[cp.get('name')] = repo_ctx[rid][cp.get('name')]
            ctx[cp.get('name')] = cp.get('value', ctx.get(cp.get('name'), ''))

    nodes = {}
    for n in _children(root, 'node'):
        p = _params(n)
        uname = p.get('UNIQUE_NAME')
        if uname:
            nodes[uname] = {'el': n, 'component': n.get('componentName', ''), 'params': p}

    flow_edges = []
    for c in _children(root, 'connection'):
        if c.get('connectorName') in ('FLOW', 'MAIN', 'REJECT', 'FILTER', 'UNIQUE', 'DUPLICATE') \
                or (c.get('connectorName') or '').startswith(('FLOW', 'MAIN')):
            if c.get('connectorName') == 'REJECT':
                continue
            flow_edges.append((c.get('source'), c.get('target')))

    # Resolve DB connections for each component
    def conn_for(unique):
        info = nodes[unique]
        p, comp = info['params'], info['component']
        role, fam = classify(comp)
        if fam == 'generic':
            tval = eval_java(p.get('TYPE') or p.get('DB_TYPE') or '', ctx)[0].lower()
            db_type = GENERIC_TYPE_MAP.get(tval.split()[0] if tval else '', None)
            default_port = FAMILIES.get(next((k for k, v in FAMILIES.items() if v[0] == db_type), ''), ('', 0))[1]
            if not db_type:
                warnings.append(f'{unique}: generic tDB component with unknown TYPE "{tval}"')
                db_type, default_port = 'oracle', 1521
        else:
            db_type, default_port = FAMILIES[fam]

        # shared connection component
        if p.get('USE_EXISTING_CONNECTION', 'false').lower() == 'true':
            ref = p.get('CONNECTION') or ''
            if ref in nodes:
                return conn_for_connection(ref)
            warnings.append(f'{unique}: references connection "{ref}" which was not found in the job')
        # repository connection
        if (p.get('PROPERTY_TYPE') or '').upper() == 'REPOSITORY':
            rid = p.get('REPOSITORY_PROPERTY_TYPE') or ''
            r = repo_conns.get(rid)
            if r:
                c = {
                    'name': r['name'], 'db_type': r['db_type'] or db_type,
                    'host': eval_java(r['host'], ctx)[0], 'port': 0, 'database': eval_java(r['database'], ctx)[0],
                    'username': eval_java(r['username'], ctx)[0],
                    'password': r['password'], 'schema': r['schema'], 'needs_password': False,
                }
                try:
                    c['port'] = int(eval_java(r['port'], ctx)[0] or default_port)
                except ValueError:
                    c['port'] = default_port
                if _is_encrypted(c['password']) or not c['password']:
                    c['password'] = ''
                    c['needs_password'] = True
                return registry.add(c), c
            warnings.append(f'{unique}: repository connection {rid} not found in the archive')
        c = _conn_from_params(p, ctx, db_type, default_port, warnings, unique)
        return registry.add(c), c

    def conn_for_connection(unique):
        info = nodes[unique]
        role, fam = classify(info['component'])
        if fam == 'generic':
            tval = eval_java(info['params'].get('TYPE') or '', ctx)[0].lower()
            db_type = GENERIC_TYPE_MAP.get(tval.split()[0] if tval else '', 'oracle')
            default_port = 1521
        else:
            db_type, default_port = FAMILIES[fam]
        c = _conn_from_params(info['params'], ctx, db_type, default_port, warnings, unique)
        return registry.add(c), c

    # Build the chains: each input -> ... -> each output
    successors = {}
    for s, t in flow_edges:
        successors.setdefault(s, []).append(t)

    inputs = [u for u, i in nodes.items() if classify(i['component'])[0] == 'input']
    outputs = [u for u, i in nodes.items() if classify(i['component'])[0] == 'output']
    unsupported = sorted({i['component'] for u, i in nodes.items()
                          if classify(i['component'])[0] == 'other'})
    for comp in unsupported:
        warnings.append(f'Component {comp} is not supported by the AOS importer and was ignored.')

    def walk(start):
        """Yield (path_nodes) from start to each output reachable."""
        results, stack = [], [[start]]
        while stack:
            path = stack.pop()
            last = path[-1]
            if last != start and last in outputs:
                results.append(path)
                continue
            for nxt in successors.get(last, []):
                if nxt in nodes and nxt not in path:
                    stack.append(path + [nxt])
        return results

    jobs = []
    for inp in inputs:
        for path in walk(inp):
            out = path[-1]
            mids = path[1:-1]
            ip, op = nodes[inp]['params'], nodes[out]['params']
            src_key, src_conn = conn_for(inp)
            tgt_key, tgt_conn = conn_for(out)

            job_warnings = []
            cfg = {
                'imported_from': 'talend',
                'talend_job': job_name,
                'talend_input': inp,
                'talend_output': out,
            }

            query_raw = ip.get('QUERY', '')
            table_raw = ip.get('TABLE', '')
            if query_raw.strip():
                cfg['source_query'] = strip_java_sql(query_raw)
            elif table_raw.strip():
                cfg['source_table'] = eval_java(table_raw, ctx)[0]
            else:
                job_warnings.append(f'{inp}: no QUERY or TABLE found on the input component')

            tgt_table, _ = eval_java(op.get('TABLE', ''), ctx)
            tgt_schema, _ = eval_java(op.get('SCHEMA_DB') or '', ctx)
            if tgt_table and tgt_schema and '.' not in tgt_table and tgt_conn['db_type'] == 'postgres':
                tgt_table = f'{tgt_schema}.{tgt_table}'
            cfg['target_table'] = tgt_table
            if not tgt_table:
                job_warnings.append(f'{out}: no target TABLE found on the output component')

            action = (op.get('DATA_ACTION') or 'INSERT').strip().strip('"').upper()
            action_map = {
                'INSERT': 'insert', 'UPDATE': 'update', 'DELETE': 'delete',
                'INSERT_OR_UPDATE': 'insert_or_update', 'UPDATE_OR_INSERT': 'update_or_insert',
            }
            cfg['data_action'] = action_map.get(action, 'insert')
            if action not in action_map:
                job_warnings.append(f'{out}: data action "{action}" mapped to insert')

            # key columns come from the output schema
            keys = []
            for md in _children(nodes[out]['el'], 'metadata'):
                for col in _children(md, 'column'):
                    if col.get('key') == 'true' and col.get('name'):
                        keys.append(col.get('name'))
                if keys:
                    break
            if keys:
                cfg['match_keys'] = keys
            elif cfg['data_action'] != 'insert':
                job_warnings.append(f'{out}: no key columns defined; "{cfg["data_action"]}" needs match_keys')

            # transforms on the path
            for mid in mids:
                comp = nodes[mid]['component']
                if comp.lower() == 'ttmap' or comp.lower() == 'tmap':
                    mapping, filt, complex_cols, ins = _parse_tmap(nodes[mid]['el'])
                    if len(ins) > 1:
                        job_warnings.append(f'{mid}: tMap has {len(ins)} inputs (lookup/join). '
                                            'Joins are not auto-converted; rebuild them with tJoin.')
                    if mapping:
                        cfg['column_mapping'] = mapping
                    for tgt, expr in complex_cols:
                        job_warnings.append(f'{mid}: output column "{tgt}" uses expression `{expr}` '
                                            '(not auto-converted)')
                    for f in filt:
                        job_warnings.append(f'{mid}: output filter `{f}` was not converted')
                elif comp.lower() == 'tuniqrow':
                    cfg['remove_duplicates'] = True

            # Talend table action
            ta = (op.get('TABLE_ACTION') or '').strip('"').upper()
            if ta in ('CLEAR', 'TRUNCATE'):
                job_warnings.append(f'{out}: TABLE_ACTION={ta} is not applied automatically '
                                    '(clear the table in a pre-step if needed)')

            if ctx:
                cfg['context'] = dict(ctx)

            name = job_name     # keep the Talend job name; duplicates get ' (2)', ' (3)' on import
            jobs.append({
                'name': name,
                'description': f'Imported from Talend job "{job_name}" ({inp} -> {out})',
                'source_key': src_key, 'target_key': tgt_key,
                'config': cfg, 'warnings': job_warnings,
            })

    if jobs:
        steps = _extract_sp_steps(root, nodes, conn_for, warnings)
        if steps:
            jobs[0]['config']['steps'] = steps
            if len(jobs) > 1:
                warnings.append(f'{len(jobs)} data flows in this process but only one set of stored '
                                f'procedure steps; they were attached to "{jobs[0]["name"]}" only.')

    if not jobs:
        reason = 'no DB input -> DB output flow found'
        if not inputs:
            reason = 'no supported DB input component (tOracleInput, tPostgresqlInput, tMysqlInput, tMSSqlInput, tDBInput ...)'
        elif not outputs:
            reason = 'no supported DB output component'
        return [], warnings, reason
    return jobs, warnings, None



# --------------------------------------------------------------------------
# tRunJob -> AOS master job
# --------------------------------------------------------------------------

RUNJOB_LINKS = ('SUBJOB_OK', 'SUBJOB_ERROR', 'COMPONENT_OK', 'COMPONENT_ERROR', 'RUN_IF')


def _extract_runjobs(item_path):
    """
    Ordered list of tRunJob children of a process, or [] if it has none.
    Each entry: {'job': <talend job name>, 'continue_on_error': bool, 'node': unique name}.
    Order follows the trigger links (OnSubjobOk / OnComponentOk / RunIf), falling back to
    the order the components appear in the file.
    """
    root = _read_xml(item_path)
    runs = {}
    for n in _children(root, 'node'):
        if n.get('componentName') != 'tRunJob':
            continue
        p = _params(n)
        uname = p.get('UNIQUE_NAME')
        child = (p.get('PROCESS') or '').strip().strip('"')
        if not uname:
            continue
        if p.get('USE_DYNAMIC_JOB', 'false').lower() == 'true' or not child:
            child = ''   # dynamic job name: cannot be resolved statically
        child = child.rsplit('/', 1)[-1]
        runs[uname] = {
            'job': child, 'node': uname,
            'continue_on_error': p.get('DIE_ON_CHILD_ERROR', 'true').lower() != 'true',
        }
    if not runs:
        return []
    nxt, has_prev = {}, set()
    for c in _children(root, 'connection'):
        if c.get('connectorName') in RUNJOB_LINKS and c.get('source') in runs and c.get('target') in runs:
            nxt.setdefault(c.get('source'), []).append(c.get('target'))
            has_prev.add(c.get('target'))
    ordered, seen = [], set()

    def visit(u):
        if u in seen:
            return
        seen.add(u)
        ordered.append(u)
        for t in nxt.get(u, []):
            visit(t)

    for u in runs:                       # file order for chain heads
        if u not in has_prev:
            visit(u)
    for u in runs:                       # anything left (cycles)
        visit(u)
    return [runs[u] for u in ordered]

# --------------------------------------------------------------------------
# public API
# --------------------------------------------------------------------------

def looks_like_talend(path):
    """Cheap check used by the server to pick the importer."""
    p = Path(path)
    try:
        if p.is_dir():
            return any(p.rglob('*.item'))
        if zipfile.is_zipfile(str(p)):
            with zipfile.ZipFile(str(p)) as z:
                return any(n.lower().endswith('.item') for n in z.namelist())
    except Exception:
        return False
    return p.suffix.lower() in ('.item',)


def import_talend(path, project_name=None):
    work = tempfile.mkdtemp(prefix='aos_talend_')
    try:
        base = _extract(path, work)

        # project name from talend.project if present
        pname = project_name
        if not pname:
            for tp in base.rglob('talend.project'):
                try:
                    for el in _read_xml(tp).iter():
                        if _local(el.tag) == 'Project' and el.get('label'):
                            pname = el.get('label')
                            break
                    if pname:
                        break
                except Exception:
                    pass
        pname = pname or Path(path).stem.replace('_', ' ')

        repo_ctx = _load_repo_contexts(base)
        repo_conns = _load_repo_connections(base)
        registry = _ConnRegistry()

        process_items = []
        for item in sorted(base.rglob('*.item')):
            parts = [x.lower() for x in item.parts]
            if 'process' in parts and 'joblets' not in parts and 'process_mr' not in parts \
                    and 'process_storm' not in parts:
                process_items.append(item)

        jobs, skipped, warnings, masters = [], [], [], []
        for item in process_items:
            jname = _property_name(item)
            try:
                result, w, reason = _convert_process(item, repo_ctx, repo_conns, registry, jname)
            except Exception as e:
                skipped.append({'name': jname, 'reason': f'could not be parsed: {e}'})
                continue
            if reason:
                try:
                    kids = _extract_runjobs(item)
                except Exception:
                    kids = []
                if kids:
                    masters.append({
                        'name': jname,
                        'description': f'Imported from Talend job "{jname}" (tRunJob orchestration)',
                        'children': [{'job': k['job'], 'continue_on_error': k['continue_on_error']} for k in kids],
                    })
                else:
                    skipped.append({'name': jname, 'reason': reason})
            elif _extract_runjobs(item):
                warnings.append(f'[{jname}] contains tRunJob calls next to a DB flow; the tRunJob calls '
                                'were not converted (rebuild them as a Master Job).')
            jobs.extend(result)
            for msg in w:
                warnings.append(f'[{jname}] {msg}')

        connections = []
        for key in registry.order:
            c = registry.items[key]
            c['name'] = _name_conn(c)
            connections.append(c)

        # run order: preserve discovery order; names are stable
        for idx, j in enumerate(jobs, start=1):
            j['config']['queue_order'] = idx

        return {
            'project_name': pname,
            'connections': connections,
            'jobs': jobs,
            'masters': masters,
            'skipped': skipped,
            'warnings': warnings,
        }
    finally:
        shutil.rmtree(work, ignore_errors=True)
