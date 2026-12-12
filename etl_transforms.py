"""
AOS Data Studio - Talend style transformation components (batch 1).

    tFilterRow      filter rows (AND / OR conditions, optional advanced expression, reject file)
    tSortRow        sort by several columns (alpha / numeric / date, asc / desc)
    tAggregateRow   group by + count / sum / avg / min / max / first / last / list / distinct / std dev
    tReplace        replace values (exact / substring / regex / whole word / null)
    tConvertType    change column types (int, long, double, decimal, string, bool, date, datetime)
    tFilterColumns  keep / drop / re-order columns
    tMapExpr        tMap: Var table + output expressions (Talend routines) + output filter

Every component is a plain function  fn(df, settings, ctx, label) -> DataFrame.
A pipeline is a list of {id, component, name, settings, enabled}; see run_pipeline().
"""

import re
import time
from decimal import Decimal, InvalidOperation

import pandas as pd

import etl_expr


class TransformError(ValueError):
    """A component cannot run (bad settings, missing column, data that cannot be converted ...)."""


class PipelineContext:
    """Shared by all components of one job run."""

    def __init__(self, log=None, reject=None, context=None, fetch_input=None):
        self.fetch_input = fetch_input     # callable(source_node_id) -> DataFrame (extra inputs of tUnite / tFlowMerge)
        self.current = None                # the component being run
        self._log = log
        self._reject = reject
        self.context = context or {}
        self.global_map = {}
        self.sequences = {}          # Numeric.sequence state (survives between streaming batches)

    def log(self, msg, level='INFO'):
        if self._log:
            self._log(msg, level)

    def reject(self, df, kind):
        """Write rejected rows to the job's reject file. Returns the path (or None)."""
        if self._reject is None or df is None or len(df) == 0:
            return None
        return self._reject(df, kind)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _as_list(value):
    if value is None or value == '':
        return []
    if isinstance(value, str):
        return [v.strip() for v in value.split(',') if v.strip()]
    return [str(v).strip() for v in value if str(v).strip()]


def _settings(raw):
    if raw is None or raw == '':
        return {}
    if isinstance(raw, str):
        import json
        try:
            raw = json.loads(raw)
        except ValueError as exc:
            raise TransformError(f'Settings are not valid JSON: {exc}') from exc
    if not isinstance(raw, dict):
        raise TransformError('Settings must be an object')
    return raw


def _col(df, name, label):
    """Find a column (case-insensitive). Clear error listing what is available."""
    if name in df.columns:
        return name
    low = str(name).lower()
    for c in df.columns:
        if str(c).lower() == low:
            return c
    raise TransformError(f'{label}: column "{name}" not found. Available: '
                         + ', '.join(str(c) for c in list(df.columns)[:40]))


def _is_blank(s):
    return s.isna() | (s.astype(str).str.strip() == '')


def _is_text(s):
    return s.dtype == object or pd.api.types.is_string_dtype(s)


def _omap(s, fn):
    """Series.map that always returns an object Series and keeps None (pandas 3 would turn None into NaN)."""
    return pd.Series([fn(v) for v in s.tolist()], index=s.index, dtype=object)


def _as_str(s):
    """Series of python str (None for nulls), independent of the pandas version."""
    return _omap(s, lambda v: None if etl_expr.is_null(v) else etl_expr.to_jstr(v))


# ---------------------------------------------------------------------------
# tFilterRow
# ---------------------------------------------------------------------------
_OP_ALIASES = {
    '=': 'equals', '==': 'equals', 'eq': 'equals', 'equals': 'equals',
    '!=': 'not_equals', '<>': 'not_equals', 'ne': 'not_equals', 'not_equals': 'not_equals',
    '>': 'gt', 'gt': 'gt', 'greater_than': 'gt',
    '>=': 'gte', 'gte': 'gte', 'ge': 'gte', 'greater_or_equal': 'gte',
    '<': 'lt', 'lt': 'lt', 'less_than': 'lt',
    '<=': 'lte', 'lte': 'lte', 'le': 'lte', 'less_or_equal': 'lte',
    'contains': 'contains', 'not_contains': 'not_contains',
    'starts_with': 'starts_with', 'ends_with': 'ends_with',
    'in': 'in', 'not_in': 'not_in', 'between': 'between',
    'regex': 'regex', 'matches': 'regex', 'not_regex': 'not_regex',
    'is_null': 'is_null', 'not_null': 'not_null', 'is_empty': 'is_empty', 'not_empty': 'not_empty',
    'equals_ignore_case': 'equals_ignore_case',
}
FILTER_OPERATORS = sorted(set(_OP_ALIASES.values()))
_NO_VALUE_OPS = {'is_null', 'not_null', 'is_empty', 'not_empty'}


def _num_or_none(v):
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return None


def _typed(s, value):
    """Return (series, value) comparable with each other. Numbers compare as numbers, dates as dates, else text."""
    if pd.api.types.is_bool_dtype(s):
        return s, str(value).strip().lower() in ('true', '1', 'yes', 't', 'y')
    if pd.api.types.is_numeric_dtype(s):
        n = _num_or_none(value)
        if n is None:
            raise TransformError(f'"{value}" is not a number but the column is numeric')
        return s, n
    if pd.api.types.is_datetime64_any_dtype(s):
        try:
            return s, pd.to_datetime(value)
        except (ValueError, TypeError) as exc:
            raise TransformError(f'"{value}" is not a date but the column is a date') from exc
    n = _num_or_none(value)
    if n is not None and len(s):
        conv = pd.to_numeric(s, errors='coerce')
        if (conv.notna() | s.isna()).all():                 # object column holding numbers (e.g. Oracle NUMBER)
            return conv, n
    return _as_str(s), (None if value is None else str(value))


def condition_mask(df, cond, label='tFilterRow'):
    col = _col(df, cond.get('column', ''), label)
    op = _OP_ALIASES.get(str(cond.get('operator', 'equals')).strip().lower())
    if op is None:
        raise TransformError(f'{label}: unknown operator "{cond.get("operator")}". Use: ' + ', '.join(FILTER_OPERATORS))
    s = df[col]
    value, value2 = cond.get('value'), cond.get('value2')
    if op == 'is_null':
        return s.isna()
    if op == 'not_null':
        return s.notna()
    if op == 'is_empty':
        return _is_blank(s)
    if op == 'not_empty':
        return ~_is_blank(s)
    if value is None:
        raise TransformError(f'{label}: operator "{op}" on column "{col}" needs a value')

    if op in ('equals', 'not_equals', 'gt', 'gte', 'lt', 'lte'):
        t, v = _typed(s, value)
        if op in ('equals', 'not_equals'):
            m = (t == v).fillna(False).astype(bool)
            return m if op == 'equals' else ~m
        cmp = {'gt': t > v, 'gte': t >= v, 'lt': t < v, 'lte': t <= v}[op]
        return cmp.fillna(False).astype(bool)
    if op == 'between':
        if value2 is None:
            raise TransformError(f'{label}: "between" on column "{col}" needs two values')
        t, lo = _typed(s, value)
        _, hi = _typed(s, value2)
        return ((t >= lo) & (t <= hi)).fillna(False).astype(bool)
    if op in ('in', 'not_in'):
        items = value if isinstance(value, (list, tuple)) else [x.strip() for x in str(value).split(',')]
        t, _ = _typed(s, items[0] if items else '')
        if pd.api.types.is_numeric_dtype(t):
            vals = [float(x) for x in items if _num_or_none(x) is not None]
        else:
            vals = [str(x) for x in items]
        m = t.isin(vals).fillna(False).astype(bool)
        return m if op == 'in' else ~m
    # text operators
    txt = _as_str(s)
    isnull = txt.isna()
    if op == 'equals_ignore_case':
        m = txt.str.lower() == str(value).lower()
    elif op in ('contains', 'not_contains'):
        m = txt.str.contains(str(value), regex=False)
    elif op == 'starts_with':
        m = txt.str.startswith(str(value))
    elif op == 'ends_with':
        m = txt.str.endswith(str(value))
    else:
        try:
            m = txt.str.contains(re.compile(str(value)))
        except re.error as exc:
            raise TransformError(f'{label}: invalid regular expression "{value}": {exc}') from exc
    m = m.fillna(False).astype(bool) & ~isnull
    return ~m if op in ('not_contains', 'not_regex') else m


def _eval_rows(df, exprs, label, on_error='fail', variables=None):
    """Evaluate expressions per row. exprs = {name: Expression}. Returns ({name: [values]}, errors)."""
    cmap = etl_expr.build_cmap(df.columns)
    all_exprs = list(exprs.values()) + [e for _, e in (variables or [])]
    missing = sorted({c for e in all_exprs for c in e.missing_columns(df.columns)})
    if missing:
        raise TransformError(f'{label}: column(s) not found: {", ".join(missing)}. Available: '
                             + ', '.join(str(c) for c in list(df.columns)[:40]))
    return cmap


def _records(df):
    clean = df.astype(object).where(df.notna(), None)
    return clean.to_dict('records')


def _filter_row(df, st, ctx, label):
    conds = st.get('conditions') or []
    adv = (st.get('expression') or '').strip()
    logic = str(st.get('logic', 'AND')).upper()
    if logic not in ('AND', 'OR'):
        raise TransformError(f'{label}: logic must be AND or OR')
    if not conds and not adv:
        ctx.log(f'{label}: no condition defined - all rows pass', 'WARNING')
        return df
    if len(df) == 0:
        return df
    masks = [condition_mask(df, c, label) for c in conds]
    mask = None
    if masks:
        mask = masks[0]
        for m in masks[1:]:
            mask = (mask & m) if logic == 'AND' else (mask | m)
    if adv:
        expr = etl_expr.compile_expression(adv)
        cmap = _eval_rows(df, {'x': expr}, label)
        env = etl_expr.Env(cmap, ctx)
        res = []
        for i, row in enumerate(_records(df)):
            env.row, env.rowno = row, i + 1
            try:
                res.append(bool(expr.eval(env)))
            except etl_expr.ExprError as exc:
                raise TransformError(f'{label}: row {i + 1}: {exc}') from exc
        amask = pd.Series(res, index=df.index)
        mask = amask if mask is None else ((mask & amask) if logic == 'AND' else (mask | amask))
    kept, rejected = df[mask], df[~mask]
    if st.get('write_rejects') and len(rejected):
        path = ctx.reject(rejected, 'filterrow')
        ctx.log(f'{label}: {len(rejected)} row(s) rejected' + (f' -> {path}' if path else ''))
    return kept


# ---------------------------------------------------------------------------
# tSortRow
# ---------------------------------------------------------------------------
def _sort_row(df, st, ctx, label):
    keys = st.get('keys') or []
    if not keys:
        raise TransformError(f'{label}: add at least one sort key')
    if len(df) == 0:
        return df
    work, by, asc = df.copy(), [], []
    for i, k in enumerate(keys):
        col = _col(df, k.get('column', ''), label)
        kind = str(k.get('type', 'auto')).lower()
        tmp = f'__sort{i}'
        s = df[col]
        if kind in ('num', 'numeric', 'number'):
            work[tmp] = pd.to_numeric(s, errors='coerce')
        elif kind in ('date', 'datetime'):
            work[tmp] = pd.to_datetime(s, errors='coerce')
        elif kind in ('alpha', 'text', 'string'):
            work[tmp] = _as_str(s)
        else:
            work[tmp] = s if not s.map(lambda v: isinstance(v, Decimal)).any() else pd.to_numeric(s, errors='coerce')
        by.append(tmp)
        asc.append(str(k.get('order', 'asc')).lower() not in ('desc', 'descending', 'd'))
    try:
        work = work.sort_values(by=by, ascending=asc, kind='mergesort', na_position='last')
    except TypeError as exc:
        raise TransformError(f'{label}: a key mixes text and numbers - choose its type (alpha / numeric / date): {exc}') from exc
    return work[list(df.columns)]


# ---------------------------------------------------------------------------
# tAggregateRow
# ---------------------------------------------------------------------------
AGG_FUNCTIONS = ['count', 'count_distinct', 'sum', 'avg', 'min', 'max', 'first', 'last',
                 'list', 'list_distinct', 'std_dev', 'median']
_AGG_ALIASES = {'distinct_count': 'count_distinct', 'countdistinct': 'count_distinct', 'average': 'avg', 'mean': 'avg',
                'stddev': 'std_dev', 'std': 'std_dev', 'concat': 'list'}


def _agg_func(op):
    f = str(op.get('function', '')).strip().lower()
    f = _AGG_ALIASES.get(f, f)
    if f not in AGG_FUNCTIONS:
        raise TransformError(f'unknown aggregate function "{op.get("function")}". Use: ' + ', '.join(AGG_FUNCTIONS))
    return f


def _aggregate_row(df, st, ctx, label):
    group_by = _as_list(st.get('group_by'))
    ops = st.get('operations') or []
    if not group_by and not ops:
        raise TransformError(f'{label}: choose Group By columns and/or operations')
    gcols = [_col(df, g, label) for g in group_by]
    work = pd.DataFrame({g: df[g] for g in gcols}) if gcols else pd.DataFrame(index=df.index)
    if not gcols:
        work['__all__'] = 0
    keys = gcols or ['__all__']

    specs, names = [], set(str(g).lower() for g in gcols)
    for i, op in enumerate(ops):
        f = _agg_func(op)
        raw = str(op.get('column', '')).strip()
        col = _col(df, raw, label) if raw and raw != '*' else None
        if col is None and f != 'count':
            raise TransformError(f'{label}: function "{f}" needs an input column')
        out = (op.get('output') or '').strip() or f'{col or "rows"}_{f}'
        if out.lower() in names:
            raise TransformError(f'{label}: output column "{out}" is defined twice - give it another name')
        names.add(out.lower())
        tmp = f'__v{i}'
        if f in ('sum', 'avg', 'std_dev', 'median'):
            try:
                work[tmp] = pd.to_numeric(df[col], errors='raise')
            except (ValueError, TypeError) as exc:
                raise TransformError(f'{label}: "{f}" needs a numeric column but "{col}" has non-numeric values ({exc})') from exc
        elif col is not None:
            work[tmp] = df[col]
        else:
            work[tmp] = 1
        specs.append((tmp, f, out, op))

    g = work.groupby(keys, dropna=False, sort=False)
    parts = []
    for tmp, f, out, op in specs:
        ignore_null = op.get('ignore_null', True) not in (False, 'false', 0)
        delim = op.get('delimiter', ',')
        s = g[tmp]
        if f == 'count':
            r = s.count() if ignore_null else s.size()
        elif f == 'count_distinct':
            r = s.nunique(dropna=True)
        elif f == 'sum':
            r = s.sum(min_count=1)
        elif f == 'avg':
            r = s.mean()
        elif f == 'std_dev':
            r = s.std(ddof=0)
        elif f == 'median':
            r = s.median()
        elif f == 'min':
            r = s.min()
        elif f == 'max':
            r = s.max()
        elif f == 'first':
            r = s.first() if ignore_null else s.apply(lambda x: x.iloc[0])
        elif f == 'last':
            r = s.last() if ignore_null else s.apply(lambda x: x.iloc[-1])
        elif f == 'list':
            r = s.agg(lambda x: delim.join(etl_expr.to_jstr(v) for v in x if not etl_expr.is_null(v)))
        else:
            r = s.agg(lambda x: delim.join(dict.fromkeys(etl_expr.to_jstr(v) for v in x if not etl_expr.is_null(v))))
        parts.append(r.rename(out))
    if parts:
        res = pd.concat(parts, axis=1)
    else:
        res = g.size().to_frame('__n__').drop(columns='__n__')       # group by only = distinct combinations
    res = res.reset_index()
    if not gcols:
        res = res.drop(columns='__all__')
    return res


# ---------------------------------------------------------------------------
# tReplace
# ---------------------------------------------------------------------------
REPLACE_MODES = ['exact', 'substring', 'regex', 'whole_word', 'null']


def _replace(df, st, ctx, label):
    rules = st.get('rules') or []
    if not rules:
        raise TransformError(f'{label}: add at least one replace rule')
    df = df.copy()
    for n, rule in enumerate(rules, start=1):
        mode = str(rule.get('mode', 'substring')).lower()
        if mode not in REPLACE_MODES:
            raise TransformError(f'{label}: rule {n}: unknown mode "{mode}". Use: ' + ', '.join(REPLACE_MODES))
        raw_cols = str(rule.get('column', '')).strip()
        if raw_cols in ('', '*'):
            cols = [c for c in df.columns if _is_text(df[c])]
        else:
            cols = [_col(df, c, label) for c in _as_list(raw_cols)]
        search = rule.get('search')
        search = '' if search is None else str(search)
        repl = rule.get('replace')
        repl = '' if repl is None else str(repl)
        to_null = bool(rule.get('replace_with_null'))
        cs = rule.get('case_sensitive', True) not in (False, 'false', 0)
        flags = 0 if cs else re.IGNORECASE
        if mode != 'null' and search == '':
            raise TransformError(f'{label}: rule {n}: "search" is empty')
        for c in cols:
            s = df[c]
            if mode == 'null':                                       # fill NULLs with the replacement
                df[c] = s.astype(object).where(s.notna(), repl)
                continue
            txt = _as_str(s)
            if mode == 'exact':
                hit = (txt == search) if cs else (txt.str.lower() == search.lower())
                hit = hit.fillna(False).astype(bool)
                if hit.any():
                    out = s.astype(object).copy()
                    out[hit] = None if to_null else repl
                    df[c] = out
                continue
            if not _is_text(s):
                ctx.log(f'{label}: rule {n}: column "{c}" is not text - skipped (use mode "exact" or tConvertType first)', 'WARNING')
                continue
            pat = re.escape(search) if mode == 'substring' else (rf'\b{re.escape(search)}\b' if mode == 'whole_word' else search)
            try:
                rx = re.compile(pat, flags)
            except re.error as exc:
                raise TransformError(f'{label}: rule {n}: invalid regular expression "{search}": {exc}') from exc
            template = repl if mode in ('substring', 'whole_word') else re.sub(r'\$(\d+)', r'\\\1', repl)
            if mode in ('substring', 'whole_word'):
                template = template.replace('\\', '\\\\')
            if to_null:
                out = _omap(txt, lambda v: None if v is not None and rx.search(v) else v)
            else:
                out = _omap(txt, lambda v: v if v is None else rx.sub(template, v))
            df[c] = out
    return df


# ---------------------------------------------------------------------------
# tConvertType  (also used for typed tMapExpr outputs)
# ---------------------------------------------------------------------------
TYPE_ALIASES = {
    'string': 'string', 'str': 'string', 'text': 'string', 'varchar': 'string',
    'int': 'int', 'integer': 'int', 'long': 'int', 'short': 'int', 'bigint': 'int',
    'float': 'double', 'double': 'double', 'number': 'double',
    'decimal': 'decimal', 'bigdecimal': 'decimal',
    'bool': 'bool', 'boolean': 'bool',
    'date': 'date', 'datetime': 'datetime', 'timestamp': 'datetime',
}
CONVERT_TYPES = ['string', 'int', 'long', 'double', 'decimal', 'bool', 'date', 'datetime']
_TRUE = {'true', 't', '1', 'yes', 'y'}
_FALSE = {'false', 'f', '0', 'no', 'n'}


def _to_bool(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float, Decimal)):
        return bool(v)
    t = str(v).strip().lower()
    if t in _TRUE:
        return True
    if t in _FALSE:
        return False
    raise ValueError(v)


def convert_series(s, type_name, fmt=None):
    """Convert a Series. Returns (converted, bad_mask) - bad_mask marks non-null values that could not be converted."""
    t = TYPE_ALIASES.get(str(type_name).strip().lower())
    if t is None:
        raise TransformError(f'unknown type "{type_name}". Use: ' + ', '.join(CONVERT_TYPES))
    present = s.notna()
    if t == 'string':
        if fmt and pd.api.types.is_datetime64_any_dtype(s):
            out = _omap(s, lambda v: None if etl_expr.is_null(v) else etl_expr.format_date(v, fmt))
        else:
            out = _as_str(s)
        return out, pd.Series(False, index=s.index)
    if t in ('int', 'double'):
        is_num = pd.api.types.is_numeric_dtype(s) and not pd.api.types.is_bool_dtype(s)
        if t == 'int' and not is_num:
            # Text -> int: digit strings are parsed exactly (no float round-trip that would corrupt ids
            # above 2**53); "3.0" is accepted, "3.7" / "abc" are reported as bad instead of being truncated.
            txt = _omap(_as_str(s), lambda v: v if v is None else v.strip())
            vals, badl = [], []
            for v in txt.tolist():
                if v is None or v is pd.NA or (isinstance(v, float) and v != v):
                    vals.append(pd.NA); badl.append(False); continue
                v = str(v)
                try:
                    if re.fullmatch(r'[+-]?\d+', v):
                        n = int(v)
                    else:
                        f = float(v)
                        if f != f or f in (float('inf'), float('-inf')) or f != int(f):
                            raise ValueError(v)
                        n = int(f)
                    if not -2**63 <= n < 2**63:
                        raise ValueError(v)
                    vals.append(n); badl.append(False)
                except (ValueError, OverflowError):
                    vals.append(pd.NA); badl.append(True)
            return (pd.Series(pd.array(vals, dtype='Int64'), index=s.index),
                    pd.Series(badl, index=s.index) & present)
        if is_num:
            num = s
        else:
            txt = _omap(_as_str(s), lambda v: v if v is None else v.strip())
            num = pd.to_numeric(txt, errors='coerce')
        bad = present & num.isna()
        if t == 'int':
            inf = pd.Series(False, index=s.index)
            if pd.api.types.is_float_dtype(num):
                inf = num.isin([float('inf'), float('-inf')])
                num = num.where(~inf)
                # numeric 1.7 -> 1 truncates on purpose (Java intValue(), like Talend's tConvertType)
                num = num.map(lambda v: v if pd.isna(v) else float(int(v)))
            bad = bad | (present & inf)
            return num.astype('Int64'), bad
        return num.astype('float64'), bad
    if t == 'decimal':
        def dec(v):
            if etl_expr.is_null(v):
                return None
            try:
                return Decimal(str(v).strip())
            except InvalidOperation:
                return 'BAD'
        out = _omap(s, dec)
        bad = pd.Series([isinstance(v, str) and v == 'BAD' for v in out.tolist()], index=out.index)
        return out.where(~bad, None), bad
    if t == 'bool':
        def b(v):
            if etl_expr.is_null(v):
                return None
            try:
                return _to_bool(v)
            except ValueError:
                return 'BAD'
        out = _omap(s, b)
        bad = pd.Series([isinstance(v, str) and v == 'BAD' for v in out.tolist()], index=out.index)
        return out.where(~bad, None), bad
    # date / datetime
    if pd.api.types.is_datetime64_any_dtype(s):
        dt = s
    elif fmt:
        pf = etl_expr.pattern_to_strptime(fmt)
        dt = pd.to_datetime(_omap(_as_str(s), lambda v: v if v is None else v.strip()), format=pf, errors='coerce')
    else:
        txt = _omap(_as_str(s), lambda v: v if v is None else v.strip())
        try:
            dt = pd.to_datetime(txt, errors='coerce', format='mixed')
        except (TypeError, ValueError):
            dt = pd.to_datetime(txt, errors='coerce')
    bad = present & dt.isna()
    if t == 'date':
        dt = dt.dt.normalize()
    return dt, bad


def _convert_type(df, st, ctx, label):
    convs = st.get('conversions') or []
    if not convs:
        raise TransformError(f'{label}: add at least one column conversion')
    df = df.copy()
    original = df.copy()          # rejected rows are written with their original values
    drop = pd.Series(False, index=df.index)
    for conv in convs:
        col = _col(df, conv.get('column', ''), label)
        new, bad = convert_series(df[col], conv.get('type', ''), conv.get('format'))
        policy = str(conv.get('on_error', 'fail')).lower()
        if bad.any():
            sample = ', '.join(repr(v) for v in df.loc[bad, col].head(5).tolist())
            msg = f'{label}: {int(bad.sum())} value(s) in "{col}" cannot be converted to {conv.get("type")}: {sample}'
            if policy == 'fail':
                raise TransformError(msg)
            ctx.log(msg + (' -> rows rejected' if policy == 'reject' else ' -> set to NULL'), 'WARNING')
            if policy == 'reject':
                drop = drop | bad
        df[col] = new
    if drop.any():
        path = ctx.reject(original[drop], 'converttype')
        ctx.log(f'{label}: {int(drop.sum())} row(s) rejected' + (f' -> {path}' if path else ''))
        df = df[~drop]
    return df


# ---------------------------------------------------------------------------
# tFilterColumns
# ---------------------------------------------------------------------------
def _filter_columns(df, st, ctx, label):
    cols = _as_list(st.get('columns'))
    if not cols:
        raise TransformError(f'{label}: list the columns')
    real = [_col(df, c, label) for c in cols]
    if str(st.get('mode', 'keep')).lower() == 'drop':
        return df.drop(columns=real)
    return df[real]


# ---------------------------------------------------------------------------
# tMapExpr  (tMap with expressions)
# ---------------------------------------------------------------------------
def _compile_named(items, kind, label):
    out = []
    for i, it in enumerate(items or [], start=1):
        name = str(it.get('name', '')).strip()
        text = str(it.get('expression', '')).strip()
        if not name:
            raise TransformError(f'{label}: {kind} #{i} has no name')
        if not text:
            raise TransformError(f'{label}: {kind} "{name}" has no expression')
        try:
            out.append((name, etl_expr.compile_expression(text), it))
        except etl_expr.ExprSyntaxError as exc:
            raise TransformError(f'{label}: {kind} "{name}": {exc}') from exc
    return out


def _map_expr(df, st, ctx, label):
    variables = _compile_named(st.get('variables'), 'variable', label)
    outputs = _compile_named(st.get('outputs'), 'output', label)
    flt_text = (st.get('filter') or '').strip()
    flt = None
    if flt_text:
        try:
            flt = etl_expr.compile_expression(flt_text)
        except etl_expr.ExprSyntaxError as exc:
            raise TransformError(f'{label}: filter: {exc}') from exc
    if not outputs and not flt and not variables:
        raise TransformError(f'{label}: define at least one output expression or a filter')
    if len(df) == 0:
        for name, _, _ in outputs:
            df[name] = pd.Series(dtype=object)
        return df
    glob_on_error = str(st.get('on_error', 'fail')).lower()
    all_exprs = {f'v:{n}': e for n, e, _ in variables}
    all_exprs.update({f'o:{n}': e for n, e, _ in outputs})
    if flt:
        all_exprs['filter'] = flt
    cmap = _eval_rows(df, all_exprs, label)
    env = etl_expr.Env(cmap, ctx)
    rows = _records(df)
    out_vals = {n: [] for n, _, _ in outputs}
    keep = []
    first_err = {}
    for i, row in enumerate(rows):
        env.row, env.rowno, env.vars = row, i + 1, {}
        try:
            for vn, ve, _ in variables:
                env.vars[vn] = ve.eval(env)
            if flt is not None and not (flt.eval(env) is True):
                keep.append(False)
                continue
        except etl_expr.ExprError as exc:
            raise TransformError(f'{label}: row {i + 1}: {exc}') from exc
        keep.append(True)
        for on, oe, oc in outputs:
            try:
                out_vals[on].append(oe.eval(env))
            except etl_expr.ExprError as exc:
                if str(oc.get('on_error') or glob_on_error).lower() == 'null':
                    out_vals[on].append(None)
                    first_err.setdefault(on, (i + 1, str(exc)))
                else:
                    raise TransformError(f'{label}: output "{on}", row {i + 1}: {exc}') from exc
    for on, (rowno, msg) in first_err.items():
        ctx.log(f'{label}: output "{on}" evaluated to NULL on error (first at row {rowno}: {msg})', 'WARNING')
    mask = pd.Series(keep, index=df.index)
    base = df[mask]
    if st.get('write_rejects') and flt is not None and (~mask).any():
        path = ctx.reject(df[~mask], 'tmap')
        ctx.log(f'{label}: {int((~mask).sum())} row(s) rejected by the output filter' + (f' -> {path}' if path else ''))
    keep_input = st.get('keep_input', True) not in (False, 'false', 0)
    res = base.copy() if keep_input else pd.DataFrame(index=base.index)
    for on, _, oc in outputs:
        existing = next((c for c in res.columns if str(c).lower() == on.lower()), on)
        series = pd.Series(out_vals[on], index=base.index, dtype=object)
        typ = oc.get('type')
        if typ and str(typ).lower() not in ('', 'auto'):
            series, bad = convert_series(series, typ, oc.get('format'))
            if bad.any():
                sample = ', '.join(repr(v) for v in pd.Series(out_vals[on], index=base.index)[bad].head(5).tolist())
                raise TransformError(f'{label}: output "{on}": {int(bad.sum())} value(s) cannot be converted to {typ}: {sample}')
        else:
            series = series.infer_objects()
        res[existing] = series
    return res


# ---------------------------------------------------------------------------
# Batch 2 - shape of the data: tNormalize, tDenormalize, tPivot, tUnpivot, tSplitRow, tSampleRow,
#           tUnite, tFlowMerge
# ---------------------------------------------------------------------------
def _split_values(value, sep, regex, trim):
    if etl_expr.is_null(value):
        return None
    text = etl_expr.to_jstr(value)
    try:
        parts = re.split(sep, text) if regex else text.split(sep)
    except re.error as exc:
        raise TransformError(f'invalid separator regular expression "{sep}": {exc}') from exc
    return [p.strip() for p in parts] if trim else parts


def _normalize(df, st, ctx, label):
    col = _col(df, st.get('column', ''), label)
    sep = st.get('separator', ',')
    if sep in (None, ''):
        raise TransformError(f'{label}: the separator is empty')
    regex = bool(st.get('regex'))
    trim = st.get('trim', True) not in (False, 'false', 0)
    discard = st.get('discard_empty', True) not in (False, 'false', 0)
    distinct = bool(st.get('distinct'))
    keep_empty_rows = st.get('keep_rows_without_value', True) not in (False, 'false', 0)
    if len(df) == 0:
        return df
    lists = []
    for v in df[col].tolist():
        parts = _split_values(v, sep, regex, trim)
        if parts is None:
            parts = [None] if keep_empty_rows else []
        else:
            if discard:
                parts = [p for p in parts if p != '']
            if distinct:
                parts = list(dict.fromkeys(parts))
            if not parts:
                parts = [None] if keep_empty_rows else []
        lists.append(parts)
    out = df.copy()
    out[col] = pd.Series(lists, index=df.index, dtype=object)
    out = out[[len(x) > 0 for x in lists]].explode(col)
    return out.reset_index(drop=True)


def _denormalize(df, st, ctx, label):
    keys = [_col(df, k, label) for k in _as_list(st.get('group_by'))]
    items = st.get('columns') or []
    if not items:
        raise TransformError(f'{label}: choose at least one column to merge')
    merged = {}
    for it in items:
        c = _col(df, it.get('column', ''), label)
        if c in keys:
            raise TransformError(f'{label}: "{c}" is a group-by column, it cannot also be merged')
        merged[c] = it
    if len(df) == 0:
        return df
    work = df.copy()
    gk = keys or ['__all__']
    if not keys:
        work['__all__'] = 0
    g = work.groupby(gk, dropna=False, sort=False)
    parts = []
    for c in work.columns:
        if c in gk:
            continue
        if c in merged:
            it = merged[c]
            delim = it.get('delimiter', ',')
            distinct = bool(it.get('distinct'))
            skip_null = it.get('ignore_null', True) not in (False, 'false', 0)

            def join(x, delim=delim, distinct=distinct, skip_null=skip_null):
                vals = [etl_expr.to_jstr(v) for v in x if not (skip_null and etl_expr.is_null(v))]
                if distinct:
                    vals = list(dict.fromkeys(vals))
                return delim.join(vals)
            parts.append(g[c].agg(join).rename(c))
        else:
            parts.append(g[c].first().rename(c))
    res = pd.concat(parts, axis=1) if parts else g.size().to_frame('__n__').drop(columns='__n__')
    res = res.reset_index()
    if not keys:
        res = res.drop(columns='__all__')
    return res[[c for c in df.columns if c in res.columns]]


def _pivot(df, st, ctx, label):
    keys = [_col(df, k, label) for k in _as_list(st.get('group_by'))]
    pcol = _col(df, st.get('pivot_column', ''), label)
    vcol = _col(df, st.get('value_column', ''), label)
    func = str(st.get('function', 'first')).lower()
    func = _AGG_ALIASES.get(func, func)
    if func not in AGG_FUNCTIONS:
        raise TransformError(f'{label}: unknown function "{func}"')
    prefix = st.get('prefix', '') or ''
    fill = st.get('fill_value')
    if len(df) == 0:
        return df
    work = df[keys + [pcol, vcol]].copy()
    work[pcol] = _as_str(work[pcol])
    if work[pcol].nunique(dropna=False) > 2000:
        raise TransformError(f'{label}: "{pcol}" has more than 2000 distinct values: that would create 2000+ columns')
    if func in ('sum', 'avg', 'std_dev', 'median'):
        work[vcol] = pd.to_numeric(work[vcol], errors='raise')
    delim = st.get('delimiter', ',')
    gkeys = keys + [pcol]
    g = work.groupby(gkeys, dropna=False, sort=False)[vcol]
    if func == 'count':
        r = g.count()
    elif func == 'count_distinct':
        r = g.nunique()
    elif func == 'sum':
        r = g.sum(min_count=1)
    elif func == 'avg':
        r = g.mean()
    elif func == 'std_dev':
        r = g.std(ddof=0)
    elif func == 'median':
        r = g.median()
    elif func == 'min':
        r = g.min()
    elif func == 'max':
        r = g.max()
    elif func == 'first':
        r = g.first()
    elif func == 'last':
        r = g.last()
    else:
        r = g.agg(lambda x: delim.join(etl_expr.to_jstr(v) for v in x if not etl_expr.is_null(v)))
    if keys:
        wide = r.unstack(pcol).reset_index()
    else:
        wide = r.to_frame().T.reset_index(drop=True)
    wide.columns.name = None
    new_cols = [c for c in wide.columns if c not in keys]
    wide = wide.rename(columns={c: f'{prefix}{c}' for c in new_cols})
    clash = [c for c in wide.columns if list(wide.columns).count(c) > 1]
    if clash:
        raise TransformError(f'{label}: pivot column names clash with the group-by columns: {", ".join(sorted(set(map(str, clash))))} (set a prefix)')
    if fill not in (None, ''):
        pv = [f'{prefix}{c}' for c in new_cols]
        num = _num_or_none(fill)
        wide[pv] = wide[pv].fillna(num if num is not None else fill)
    return wide


def _unpivot(df, st, ctx, label):
    ids = [_col(df, k, label) for k in _as_list(st.get('id_columns'))]
    raw = _as_list(st.get('value_columns'))
    vals = [c for c in df.columns if c not in ids] if (not raw or raw == ['*']) else [_col(df, c, label) for c in raw]
    if not vals:
        raise TransformError(f'{label}: there is no column to unpivot')
    kn, vn = st.get('key_name') or 'KEY', st.get('value_name') or 'VALUE'
    out = df.melt(id_vars=ids, value_vars=vals, var_name=kn, value_name=vn)
    if st.get('drop_nulls'):
        out = out[out[vn].notna()]
    # keep the order of the original rows (row 1: all its keys, then row 2 ...)
    out['__i'] = out.groupby(kn, sort=False).cumcount()
    order = {c: n for n, c in enumerate(vals)}
    out['__k'] = out[kn].map(order)
    out = out.sort_values(['__i', '__k'], kind='mergesort').drop(columns=['__i', '__k'])
    return out.reset_index(drop=True)


def _split_row(df, st, ctx, label):
    defs = st.get('rows') or []
    if not defs:
        raise TransformError(f'{label}: define at least one output row')
    compiled = []
    for n, d in enumerate(defs, start=1):
        cols = []
        for it in d.get('outputs') or []:
            name = str(it.get('name', '')).strip()
            text = str(it.get('expression', '')).strip()
            if not name or not text:
                raise TransformError(f'{label}: output row {n}: every column needs a name and an expression')
            try:
                cols.append((name, etl_expr.compile_expression(text)))
            except etl_expr.ExprSyntaxError as exc:
                raise TransformError(f'{label}: output row {n}, column "{name}": {exc}') from exc
        if not cols:
            raise TransformError(f'{label}: output row {n} has no column')
        cond = None
        if str(d.get('condition', '')).strip():
            try:
                cond = etl_expr.compile_expression(d['condition'])
            except etl_expr.ExprSyntaxError as exc:
                raise TransformError(f'{label}: output row {n} condition: {exc}') from exc
        compiled.append((cols, cond))
    order = list(dict.fromkeys(name for cols, _ in compiled for name, _ in cols))
    if len(df) == 0:
        return pd.DataFrame(columns=order)
    exprs = {f'{i}:{nm}': e for i, (cols, cond) in enumerate(compiled) for nm, e in cols}
    exprs.update({f'c{i}': cond for i, (_, cond) in enumerate(compiled) if cond is not None})
    cmap = _eval_rows(df, exprs, label)
    env = etl_expr.Env(cmap, ctx)
    out = []
    for i, row in enumerate(_records(df)):
        env.row, env.rowno, env.vars = row, i + 1, {}
        try:
            for cols, cond in compiled:
                if cond is not None and not (cond.eval(env) is True):
                    continue
                out.append({name: e.eval(env) for name, e in cols})
        except etl_expr.ExprError as exc:
            raise TransformError(f'{label}: row {i + 1}: {exc}') from exc
    return pd.DataFrame(out, columns=order).infer_objects()


def _parse_ranges(text, label):
    """'1, 3..5, 10..' -> [(1,1),(3,5),(10,None)]  (1-based, inclusive)"""
    out = []
    for part in str(text or '').split(','):
        part = part.strip()
        if not part:
            continue
        m = re.fullmatch(r'(\d+)\s*(?:\.\.\s*(\d*))?', part)
        if not m:
            raise TransformError(f'{label}: bad range "{part}". Use e.g. 1, 3..5, 10..')
        a = int(m.group(1))
        if m.group(2) is None:
            b = a
        else:
            b = int(m.group(2)) if m.group(2) else None
        if a < 1 or (b is not None and b < a):
            raise TransformError(f'{label}: bad range "{part}" (rows start at 1 and the end must be >= the start)')
        out.append((a, b))
    return out


def _sample_row(df, st, ctx, label):
    mode = str(st.get('mode', 'range')).lower()
    n = len(df)
    if mode == 'range':
        ranges = _parse_ranges(st.get('range'), label)
        if not ranges:
            raise TransformError(f'{label}: enter the rows to keep, e.g. 1, 5..10')
        keep = pd.Series(False, index=range(n))
        for a, b in ranges:
            keep.iloc[a - 1:(b if b is not None else n)] = True
        return df[keep.values]
    if mode == 'first':
        return df.head(max(int(st.get('count') or 0), 0))
    if mode == 'last':
        return df.tail(max(int(st.get('count') or 0), 0))
    if mode in ('random', 'percent'):
        seed = st.get('seed')
        seed = int(seed) if str(seed or '').strip() != '' else None
        if mode == 'random':
            k = min(max(int(st.get('count') or 0), 0), n)
            return df.sample(n=k, random_state=seed).sort_index()
        pct = float(st.get('count') or 0)
        if not 0 <= pct <= 100:
            raise TransformError(f'{label}: percent must be between 0 and 100')
        return df.sample(frac=pct / 100.0, random_state=seed).sort_index()
    raise TransformError(f'{label}: unknown mode "{mode}"')


def _unite(df, st, ctx, label, default_mode='strict'):
    comp = ctx.current or {}
    ids = [i for i in (comp.get('inputs') or []) if i]
    if not ids:
        raise TransformError(f'{label}: connect at least one more input (a second tDBInput) to this component')
    if ctx.fetch_input is None:
        raise TransformError(f'{label}: extra inputs are not available in this run')
    mode = str(st.get('mode', default_mode)).lower()
    if mode not in ('strict', 'union'):
        raise TransformError(f'{label}: mode must be strict or union')
    frames = [df] + [ctx.fetch_input(i) for i in ids]
    base = list(df.columns)
    base_low = {str(c).lower(): c for c in base}
    aligned = []
    for n, f in enumerate(frames):
        if n == 0:
            aligned.append(f)
            continue
        ren, extra = {}, []
        for c in f.columns:
            hit = base_low.get(str(c).lower())
            if hit is None:
                extra.append(c)
            elif hit != c:
                ren[c] = hit
        f = f.rename(columns=ren)
        missing = [c for c in base if c not in f.columns]
        if mode == 'strict' and (missing or extra):
            raise TransformError(f'{label}: input {n + 1} has different columns. Missing: {", ".join(map(str, missing)) or "-"}; '
                                 f'extra: {", ".join(map(str, extra)) or "-"}. Use mode "union" to fill the gaps with NULL.')
        for c in extra:
            base_low.setdefault(str(c).lower(), c)
            base.append(c)
        aligned.append(f)
    flow_col = (st.get('flow_column') or '').strip()
    if flow_col:
        aligned = [f.assign(**{flow_col: i + 1}) for i, f in enumerate(aligned)]
    out = pd.concat(aligned, ignore_index=True, sort=False)
    if st.get('remove_duplicates'):
        before = len(out)
        out = out.drop_duplicates(ignore_index=True, subset=[c for c in out.columns if c != flow_col] or None)
        ctx.log(f'{label}: {before - len(out)} duplicate row(s) removed')
    ctx.log(f'{label}: united {len(frames)} inputs -> {len(out)} rows (' + ' + '.join(str(len(f)) for f in frames) + ')')
    return out


def _flow_merge(df, st, ctx, label):
    return _unite(df, st, ctx, label, default_mode='union')


def _need(st, label, *keys):
    for k in keys:
        if not str(st.get(k, '')).strip():
            raise TransformError(f'{label}: "{k}" is required')


def _validate_b2(key, st, label):
    if key == 'tnormalize':
        _need(st, label, 'column')
    elif key == 'tdenormalize':
        if not st.get('columns'):
            raise TransformError(f'{label}: choose at least one column to merge')
        for it in st['columns']:
            if not str(it.get('column', '')).strip():
                raise TransformError(f'{label}: a merged column has no name')
    elif key == 'tpivot':
        _need(st, label, 'pivot_column', 'value_column')
    elif key == 'tunpivot':
        pass
    elif key == 'tsplitrow':
        if not st.get('rows'):
            raise TransformError(f'{label}: define at least one output row')
        for n, d in enumerate(st['rows'], start=1):
            if not d.get('outputs'):
                raise TransformError(f'{label}: output row {n} has no column')
            for it in d['outputs']:
                if not str(it.get('name', '')).strip() or not str(it.get('expression', '')).strip():
                    raise TransformError(f'{label}: output row {n}: every column needs a name and an expression')
                try:
                    etl_expr.compile_expression(it['expression'])
                except etl_expr.ExprSyntaxError as exc:
                    raise TransformError(f'{label}: output row {n}, "{it.get("name")}": {exc}') from exc
    elif key == 'tsamplerow':
        mode = str(st.get('mode', 'range')).lower()
        if mode == 'range':
            if not _parse_ranges(st.get('range'), label):
                raise TransformError(f'{label}: enter the rows to keep, e.g. 1, 5..10')
        elif mode in ('first', 'last', 'random', 'percent'):
            if str(st.get('count', '')).strip() == '':
                raise TransformError(f'{label}: enter the count / percent')
            try:
                if float(st.get('count')) < 0:
                    raise ValueError
            except (TypeError, ValueError):
                raise TransformError(f'{label}: count must be a number, 0 or more')
        else:
            raise TransformError(f'{label}: unknown mode "{mode}"')


# ---------------------------------------------------------------------------
# Batch 3 - text and quality: tExtractRegexFields, tExtractDelimitedFields, tSchemaComplianceCheck,
#           tFuzzyMatch, tAddCRCRow, tRowGenerator, tReplaceList
# ---------------------------------------------------------------------------
def _out_specs(raw):
    """outputs: 'a, b' | ['a', 'b'] | [{'name': 'a', 'type': 'int', 'format': '...'}] -> [(name, type, fmt)]"""
    out = []
    if isinstance(raw, str):
        raw = _as_list(raw)
    for it in raw or []:
        if isinstance(it, dict):
            name = str(it.get('name', '')).strip()
            if name:
                out.append((name, it.get('type') or '', it.get('format') or ''))
        elif str(it).strip():
            out.append((str(it).strip(), '', ''))
    return out


def _put_columns(df, specs, rows, label, source_col=None, keep_source=True):
    """Add (or replace, ignoring case) the extracted columns. rows = one list of values per row of df."""
    df = df.copy()
    for j, (name, typ, fmt) in enumerate(specs):
        series = pd.Series([r[j] for r in rows], index=df.index, dtype=object)
        if typ and str(typ).lower() not in ('', 'auto'):
            series, bad = convert_series(series, typ, fmt)
            if bad.any():
                sample = ', '.join(repr(v) for v in pd.Series([r[j] for r in rows], index=df.index)[bad].head(5).tolist())
                raise TransformError(f'{label}: column "{name}": {int(bad.sum())} value(s) cannot be converted to {typ}: {sample}')
        else:
            series = series.infer_objects()
        existing = next((c for c in df.columns if str(c).lower() == name.lower()), name)
        df[existing] = series
    if not keep_source and source_col is not None and source_col in df.columns and source_col not in [s[0] for s in specs]:
        df = df.drop(columns=[source_col])
    return df


def _apply_nomatch(df, rows, nomatch_mask, policy, ctx, label, col, kind):
    if not nomatch_mask.any():
        return df, rows
    sample = ', '.join(repr(v) for v in df.loc[nomatch_mask, col].head(5).tolist())
    msg = f'{label}: {int(nomatch_mask.sum())} row(s) did not match in "{col}": {sample}'
    if policy == 'fail':
        raise TransformError(msg)
    if policy == 'reject':
        path = ctx.reject(df[nomatch_mask], kind)
        ctx.log(msg + f' -> rows rejected' + (f' ({path})' if path else ''), 'WARNING')
        keep = (~nomatch_mask).tolist()
        return df[~nomatch_mask], [r for r, k in zip(rows, keep) if k]
    ctx.log(msg + ' -> new columns set to NULL', 'WARNING')
    return df, rows


def _extract_regex(df, st, ctx, label):
    col = _col(df, st.get('column', ''), label)
    try:
        rx = re.compile(etl_expr._java_regex(str(st.get('regex', ''))))
    except re.error as exc:
        raise TransformError(f'{label}: invalid regular expression: {exc}') from exc
    specs = _out_specs(st.get('outputs'))
    if not specs and rx.groupindex:
        specs = [(n, '', '') for n, _ in sorted(rx.groupindex.items(), key=lambda kv: kv[1])]
    if not specs:
        raise TransformError(f'{label}: list the output columns (one per regex group)')
    if rx.groups < len(specs):
        raise TransformError(f'{label}: the regex has {rx.groups} group(s) but {len(specs)} output columns are defined')
    full = str(st.get('match', 'search')).lower() == 'full'
    rows, nomatch = [], []
    for v in df[col].tolist():
        text = None if etl_expr.is_null(v) else etl_expr.to_jstr(v)
        m = None if text is None else (rx.fullmatch(text) if full else rx.search(text))
        if m is None:
            rows.append([None] * len(specs))
            nomatch.append(text is not None)             # a NULL source is not a "no match"
        else:
            rows.append([m.group(i + 1) for i in range(len(specs))])
            nomatch.append(False)
    nm = pd.Series(nomatch, index=df.index)
    df, rows = _apply_nomatch(df, rows, nm, str(st.get('on_nomatch', 'null')).lower(), ctx, label, col, 'extractregex')
    return _put_columns(df, specs, rows, label, col, st.get('keep_source', True) not in (False, 'false', 0))


def _extract_delimited(df, st, ctx, label):
    col = _col(df, st.get('column', ''), label)
    sep = st.get('separator', ',')
    if sep in (None, ''):
        raise TransformError(f'{label}: the separator is empty')
    specs = _out_specs(st.get('outputs'))
    if not specs:
        raise TransformError(f'{label}: list the output columns')
    regex = bool(st.get('regex'))
    trim = st.get('trim', True) not in (False, 'false', 0)
    strict = str(st.get('on_mismatch', 'null')).lower()          # what to do when the number of pieces differs
    rows, bad = [], []
    for v in df[col].tolist():
        parts = _split_values(v, sep, regex, trim)
        if parts is None:
            rows.append([None] * len(specs))
            bad.append(False)
            continue
        bad.append(len(parts) != len(specs))
        parts = (parts + [None] * len(specs))[:len(specs)]
        rows.append([None if p == '' and st.get('empty_as_null', True) not in (False, 'false', 0) else p for p in parts])
    if strict in ('reject', 'fail'):
        df, rows = _apply_nomatch(df, rows, pd.Series(bad, index=df.index), strict, ctx, label, col, 'extractdelimited')
    return _put_columns(df, specs, rows, label, col, st.get('keep_source', True) not in (False, 'false', 0))


# --- tSchemaComplianceCheck ----------------------------------------------------
def _schema_check(df, st, ctx, label):
    rules = st.get('rules') or []
    if not rules:
        raise TransformError(f'{label}: add at least one column rule')
    n = len(df)
    if n == 0:
        return df
    msgs = [[] for _ in range(n)]

    def flag(mask, text):
        for i in range(n):
            if mask[i]:
                msgs[i].append(text)

    for r in rules:
        col = _col(df, r.get('column', ''), label)
        s = df[col]
        isnull = s.isna().to_numpy()
        blank = (_is_blank(s) if _is_text(s) else s.isna()).to_numpy()
        if r.get('nullable', True) in (False, 'false', 0):
            flag(blank if r.get('blank_is_null') else isnull, f'{col}: is null')
        present = ~(blank if r.get('blank_is_null', False) else isnull)
        typ = str(r.get('type', '')).strip().lower()
        if typ and typ != 'auto':
            _, badtype = convert_series(s, typ, r.get('format') or None)
            flag(badtype.to_numpy() & present, f'{col}: not a valid {typ}')
        txt = _as_str(s)
        lens = txt.map(lambda v: -1 if v is None else len(v)).to_numpy()
        if str(r.get('min_length', '')).strip() != '':
            flag(present & (lens < int(r['min_length'])), f'{col}: shorter than {int(r["min_length"])}')
        if str(r.get('max_length', '')).strip() != '':
            flag(present & (lens > int(r['max_length'])), f'{col}: longer than {int(r["max_length"])}')
        if str(r.get('pattern', '')).strip():
            try:
                rx = re.compile(etl_expr._java_regex(r['pattern']))
            except re.error as exc:
                raise TransformError(f'{label}: column "{col}": invalid pattern: {exc}') from exc
            ok = np_array([v is None or rx.fullmatch(v) is not None for v in txt.tolist()])
            flag(present & ~ok, f'{col}: does not match {r["pattern"]}')
        if str(r.get('allowed', '')).strip():
            allowed = set(_as_list(r['allowed']))
            ok = np_array([v is None or v.strip() in allowed for v in txt.tolist()])
            flag(present & ~ok, f'{col}: not one of {", ".join(sorted(allowed))}')
        for key, cmpf, word in (('min', lambda a, b: a < b, 'below'), ('max', lambda a, b: a > b, 'above')):
            if str(r.get(key, '')).strip() != '':
                num = pd.to_numeric(s, errors='coerce')
                lim = _num_or_none(r[key])
                if lim is None:
                    raise TransformError(f'{label}: column "{col}": {key} "{r[key]}" is not a number')
                flag(present & num.notna().to_numpy() & cmpf(num.to_numpy(dtype=float, na_value=float('nan')), lim), f'{col}: {word} {r[key]}')
    errors = [('; '.join(m) if m else None) for m in msgs]
    bad = np_array([e is not None for e in errors])
    mode = str(st.get('on_error', 'reject')).lower()
    if mode == 'flag':
        out = df.copy()
        out[st.get('error_column') or 'SCHEMA_ERRORS'] = pd.Series(errors, index=df.index, dtype=object)
        if bad.any():
            ctx.log(f'{label}: {int(bad.sum())} of {n} row(s) violate the schema (flagged in the error column)', 'WARNING')
        return out
    if not bad.any():
        return df
    sample = ' | '.join(f'row {i + 1}: {errors[i]}' for i in range(n) if errors[i])[:600]
    if mode == 'fail':
        raise TransformError(f'{label}: {int(bad.sum())} row(s) violate the schema: {sample}')
    rejected = df[bad].copy()
    rejected['ERROR_MESSAGE'] = [e for e in errors if e is not None]
    path = ctx.reject(rejected, 'schemacheck')
    ctx.log(f'{label}: {int(bad.sum())} of {n} row(s) rejected' + (f' -> {path}' if path else '') + f' ({sample[:200]})', 'WARNING')
    return df[~bad]


def np_array(values):
    import numpy as np
    return np.array(values, dtype=bool)


# --- tFuzzyMatch ------------------------------------------------------------------
def levenshtein(a, b):
    if a == b:
        return 0
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        cur = [i]
        for j, cb in enumerate(b, start=1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def jaro_winkler(a, b, p=0.1):
    if a == b:
        return 1.0
    la, lb = len(a), len(b)
    if not la or not lb:
        return 0.0
    window = max(max(la, lb) // 2 - 1, 0)
    ma, mb = [False] * la, [False] * lb
    matches = 0
    for i, ca in enumerate(a):
        for j in range(max(0, i - window), min(lb, i + window + 1)):
            if not mb[j] and b[j] == ca:
                ma[i] = mb[j] = True
                matches += 1
                break
    if not matches:
        return 0.0
    k = trans = 0
    for i in range(la):
        if ma[i]:
            while not mb[k]:
                k += 1
            trans += a[i] != b[k]
            k += 1
    jaro = (matches / la + matches / lb + (matches - trans / 2) / matches) / 3
    prefix = 0
    for ca, cb in zip(a[:4], b[:4]):
        if ca != cb:
            break
        prefix += 1
    return jaro + prefix * p * (1 - jaro)


def soundex(s):
    s = re.sub(r'[^A-Za-z]', '', s or '').upper()
    if not s:
        return ''
    codes = {c: d for d, letters in {'1': 'BFPV', '2': 'CGJKQSXZ', '3': 'DT', '4': 'L', '5': 'MN', '6': 'R'}.items() for c in letters}
    out, last = s[0], codes.get(s[0], '')
    for ch in s[1:]:
        code = codes.get(ch, '')
        if code and code != last:
            out += code
        if ch not in 'HW':
            last = code
    return (out + '000')[:4]


FUZZY_ALGOS = ['levenshtein', 'jaro_winkler', 'soundex']


def _fuzzy_match(df, st, ctx, label):
    col = _col(df, st.get('column', ''), label)
    algo = str(st.get('algorithm', 'levenshtein')).lower()
    if algo not in FUZZY_ALGOS:
        raise TransformError(f'{label}: unknown algorithm "{algo}". Use: ' + ', '.join(FUZZY_ALGOS))
    refs = [x.strip() for x in re.split(r'[\r\n]+', str(st.get('reference') or '')) if x.strip()]
    comp = ctx.current or {}
    ids = [i for i in (comp.get('inputs') or []) if i]
    if ids and ctx.fetch_input is not None:
        rdf = ctx.fetch_input(ids[0])
        rc = _col(rdf, st.get('reference_column', ''), label) if str(st.get('reference_column', '')).strip() else rdf.columns[0]
        refs += [etl_expr.to_jstr(v) for v in rdf[rc].tolist() if not etl_expr.is_null(v)]
    refs = list(dict.fromkeys(refs))
    if not refs:
        raise TransformError(f'{label}: no reference values (type them in "Reference values" or connect a tDBInput with the reference column)')
    cs = st.get('case_sensitive', False) in (True, 'true', 1)
    default_thr = 2 if algo == 'levenshtein' else 0.85
    thr = _num_or_none(st.get('threshold'))
    thr = default_thr if thr is None else thr
    norm = (lambda x: x) if cs else (lambda x: x.lower())
    nrefs = [norm(r) for r in refs]
    cache = {}

    def best(text):
        if text in cache:
            return cache[text]
        t = norm(text)
        res = (None, None)
        if algo == 'levenshtein':
            sc = [levenshtein(t, r) for r in nrefs]
            i = min(range(len(sc)), key=lambda k: sc[k])
            if sc[i] <= thr:
                res = (refs[i], sc[i])
        elif algo == 'jaro_winkler':
            sc = [jaro_winkler(t, r) for r in nrefs]
            i = max(range(len(sc)), key=lambda k: sc[k])
            if sc[i] >= thr:
                res = (refs[i], round(sc[i], 4))
        else:
            sx = soundex(text)
            for r in refs:
                if sx and soundex(r) == sx:
                    res = (r, 1.0)
                    break
        cache[text] = res
        return res

    out_name = (st.get('output') or '').strip() or f'{col}_MATCH'
    matches = [None if etl_expr.is_null(v) else best(etl_expr.to_jstr(v)) for v in df[col].tolist()]
    out = df.copy()
    existing = next((c for c in out.columns if str(c).lower() == out_name.lower()), out_name)
    out[existing] = pd.Series([m[0] if m else None for m in matches], index=df.index, dtype=object)
    if st.get('score_column', True) not in (False, 'false', 0):
        out[f'{col}_SCORE' if not (st.get('output') or '').strip() else f'{out_name}_SCORE'] = pd.Series([m[1] if m else None for m in matches], index=df.index, dtype=object).infer_objects()
    hit = out[existing].notna()
    keep = str(st.get('keep', 'all')).lower()
    if keep == 'matched':
        out = out[hit]
    elif keep == 'unmatched':
        out = out[~hit]
    ctx.log(f'{label}: {int(hit.sum())} of {len(df)} row(s) matched ({algo}, threshold {thr}, {len(refs)} reference value(s))')
    return out


# --- tAddCRCRow ---------------------------------------------------------------------
def _add_crc(df, st, ctx, label):
    import hashlib
    import zlib
    cols = [_col(df, c, label) for c in _as_list(st.get('columns'))] or list(df.columns)
    algo = str(st.get('algorithm', 'crc32')).lower()
    if algo not in ('crc32', 'md5', 'sha1', 'sha256'):
        raise TransformError(f'{label}: unknown algorithm "{algo}". Use crc32, md5, sha1, sha256')
    sep = st.get('separator', '|')
    token = st.get('null_token', '')
    name = (st.get('output') or '').strip() or 'CRC'
    if len(df) == 0:
        out = df.copy()
        out[name] = pd.Series(dtype=object)
        return out
    parts = [[token if etl_expr.is_null(v) else etl_expr.to_jstr(v) for v in df[c].tolist()] for c in cols]
    vals = []
    for row in zip(*parts):
        data = sep.join(row).encode('utf-8')
        vals.append(zlib.crc32(data) if algo == 'crc32' else getattr(hashlib, algo)(data).hexdigest())
    out = df.copy()
    existing = next((c for c in out.columns if str(c).lower() == name.lower()), name)
    out[existing] = pd.Series(vals, index=df.index)
    return out


# --- tRowGenerator --------------------------------------------------------------------
def _row_generator(df, st, ctx, label):
    cols = _compile_named(st.get('columns'), 'column', label)
    if not cols:
        raise TransformError(f'{label}: define at least one column')
    try:
        n = int(float(st.get('rows') or 0))
    except (TypeError, ValueError) as exc:
        raise TransformError(f'{label}: "rows" must be a whole number') from exc
    if n < 0 or n > 5_000_000:
        raise TransformError(f'{label}: rows must be between 0 and 5,000,000')
    if str(st.get('seed', '')).strip() != '':
        import random
        random.seed(int(st['seed']))
    names = [c[0] for c in cols]
    env = etl_expr.Env(etl_expr.build_cmap(names), ctx)
    data = {nm: [] for nm in names}
    for i in range(n):
        env.row, env.rowno, env.vars = {nm: None for nm in names}, i + 1, {}
        for nm, expr, _ in cols:
            try:
                v = expr.eval(env)
            except etl_expr.ExprError as exc:
                raise TransformError(f'{label}: column "{nm}", row {i + 1}: {exc}') from exc
            env.row[nm] = v
            data[nm].append(v)
    gen = pd.DataFrame({nm: pd.Series(data[nm], dtype=object).infer_objects() for nm in names})
    for nm, _, item in cols:
        typ = item.get('type')
        if typ and str(typ).lower() not in ('', 'auto') and n:
            gen[nm], bad = convert_series(gen[nm], typ, item.get('format'))
            if bad.any():
                raise TransformError(f'{label}: column "{nm}": generated values cannot be converted to {typ}')
    if str(st.get('mode', 'replace')).lower() == 'append':
        return pd.concat([df, gen], ignore_index=True, sort=False)
    return gen


# --- tReplaceList -----------------------------------------------------------------------
def _pairs(st, label):
    out = []
    raw = st.get('pairs')
    if isinstance(raw, list):
        out = [(str(p.get('search', '')), '' if p.get('replace') is None else str(p.get('replace'))) for p in raw if str(p.get('search', '')) != '']
    for line in str(st.get('pairs_text') or '').splitlines():
        if '=' in line:
            a, b = line.split('=', 1)
            if a.strip():
                out.append((a.strip(), b.strip()))
    return out


def _replace_list(df, st, ctx, label):
    col = _col(df, st.get('column', ''), label)
    pairs = _pairs(st, label)
    if not pairs:
        raise TransformError(f'{label}: add at least one search -> replace pair')
    mode = str(st.get('mode', 'exact')).lower()
    if mode not in ('exact', 'substring', 'whole_word'):
        raise TransformError(f'{label}: mode must be exact, substring or whole_word')
    cs = st.get('case_sensitive', False) in (True, 'true', 1)
    flags = 0 if cs else re.IGNORECASE
    txt = _as_str(df[col])
    if mode == 'exact':
        lookup = {(a if cs else a.lower()): b for a, b in pairs}
        res = _omap(txt, lambda v: v if v is None else lookup.get(v if cs else v.lower(), v))
    else:
        rxs = [(re.compile(re.escape(a) if mode == 'substring' else rf'\b{re.escape(a)}\b', flags), b.replace('\\', '\\\\')) for a, b in pairs]

        def apply(v):
            if v is None:
                return v
            for rx, b in rxs:
                v = rx.sub(b, v)
            return v
        res = _omap(txt, apply)
    out = df.copy()
    target = (st.get('output') or '').strip() or col
    existing = next((c for c in out.columns if str(c).lower() == target.lower()), target)
    changed = sum(1 for a, b in zip(res.tolist(), txt.tolist()) if a != b)
    out[existing] = res
    ctx.log(f'{label}: {changed} value(s) replaced in "{existing}"')
    return out


def _validate_b3(key, st, label):
    if key in ('textractregex', 'textractdelimited'):
        _need(st, label, 'column')
        if key == 'textractregex':
            _need(st, label, 'regex')
            try:
                rx = re.compile(etl_expr._java_regex(str(st['regex'])))
            except re.error as exc:
                raise TransformError(f'{label}: invalid regular expression: {exc}') from exc
            specs = _out_specs(st.get('outputs'))
            if not specs and not rx.groupindex:
                raise TransformError(f'{label}: list the output columns (one per regex group)')
            if specs and rx.groups < len(specs):
                raise TransformError(f'{label}: the regex has {rx.groups} group(s) but {len(specs)} output columns are defined')
        else:
            _need(st, label, 'separator')
            if not _out_specs(st.get('outputs')):
                raise TransformError(f'{label}: list the output columns')
    elif key == 'tschemacheck':
        if not st.get('rules'):
            raise TransformError(f'{label}: add at least one column rule')
        for r in st['rules']:
            if not str(r.get('column', '')).strip():
                raise TransformError(f'{label}: a rule has no column')
            if str(r.get('type', '')).strip() and TYPE_ALIASES.get(str(r['type']).lower()) is None and str(r['type']).lower() != 'auto':
                raise TransformError(f'{label}: unknown type "{r["type"]}"')
            if str(r.get('pattern', '')).strip():
                try:
                    re.compile(etl_expr._java_regex(r['pattern']))
                except re.error as exc:
                    raise TransformError(f'{label}: invalid pattern "{r["pattern"]}": {exc}') from exc
    elif key == 'tfuzzymatch':
        _need(st, label, 'column')
        if str(st.get('algorithm', 'levenshtein')).lower() not in FUZZY_ALGOS:
            raise TransformError(f'{label}: unknown algorithm "{st.get("algorithm")}"')
    elif key == 'trowgenerator':
        _compile_named(st.get('columns'), 'column', label)
        if not st.get('columns'):
            raise TransformError(f'{label}: define at least one column')
    elif key == 'treplacelist':
        _need(st, label, 'column')
        if not _pairs(st, label):
            raise TransformError(f'{label}: add at least one search -> replace pair')


# ---------------------------------------------------------------------------
# Registry / validation / runner
# ---------------------------------------------------------------------------
# component -> (function, streamable)   streamable = safe to run on each batch separately
COMPONENTS = {
    'tfilterrow': (_filter_row, True),
    'tsortrow': (_sort_row, False),
    'taggregaterow': (_aggregate_row, False),
    'treplace': (_replace, True),
    'tconverttype': (_convert_type, True),
    'tfiltercolumns': (_filter_columns, True),
    'tmapexpr': (_map_expr, True),
    # batch 2
    'tnormalize': (_normalize, True),
    'tdenormalize': (_denormalize, False),
    'tpivot': (_pivot, False),
    'tunpivot': (_unpivot, True),
    'tsplitrow': (_split_row, True),
    'tsamplerow': (_sample_row, False),
    'tunite': (_unite, False),
    'tflowmerge': (_flow_merge, False),
    # batch 3
    'textractregex': (_extract_regex, True),
    'textractdelimited': (_extract_delimited, True),
    'tschemacheck': (_schema_check, True),
    'tfuzzymatch': (_fuzzy_match, False),
    'taddcrcrow': (_add_crc, True),
    'trowgenerator': (_row_generator, False),
    'treplacelist': (_replace_list, True),
}
LABELS = {'tfilterrow': 'tFilterRow', 'tsortrow': 'tSortRow', 'taggregaterow': 'tAggregateRow', 'treplace': 'tReplace',
          'tconverttype': 'tConvertType', 'tfiltercolumns': 'tFilterColumns', 'tmapexpr': 'tMapExpr',
          'tnormalize': 'tNormalize', 'tdenormalize': 'tDenormalize', 'tpivot': 'tPivot', 'tunpivot': 'tUnpivot',
          'tsplitrow': 'tSplitRow', 'tsamplerow': 'tSampleRow', 'tunite': 'tUnite', 'tflowmerge': 'tFlowMerge',
          'textractregex': 'tExtractRegexFields', 'textractdelimited': 'tExtractDelimitedFields',
          'tschemacheck': 'tSchemaComplianceCheck', 'tfuzzymatch': 'tFuzzyMatch', 'taddcrcrow': 'tAddCRCRow',
          'trowgenerator': 'tRowGenerator', 'treplacelist': 'tReplaceList'}


def is_pipeline_component(name):
    return str(name or '').lower() in COMPONENTS


def can_stream(components):
    return all(COMPONENTS[str(c.get('component', '')).lower()][1] for c in (components or [])
               if c.get('enabled', True) and str(c.get('component', '')).lower() in COMPONENTS)


def _label(comp):
    kind = LABELS.get(str(comp.get('component', '')).lower(), comp.get('component'))
    name = comp.get('name')
    return f'{kind} "{name}"' if name and name != kind else str(kind)


def validate_pipeline(components):
    """Static check before the job touches any database. Returns a problem text or None."""
    for comp in components or []:
        if not comp.get('enabled', True):
            continue
        key = str(comp.get('component', '')).lower()
        label = _label(comp)
        if key not in COMPONENTS:
            return f'{label}: unknown component "{comp.get("component")}"'
        try:
            st = _settings(comp.get('settings'))
            _validate_b2(key, st, label)
            _validate_b3(key, st, label)
            if key == 'tunite' or key == 'tflowmerge':
                if not [i for i in (comp.get('inputs') or []) if i]:
                    raise TransformError(f'{label}: connect at least one more input (a second tDBInput) to this component')
            if key == 'tfilterrow':
                for c in st.get('conditions') or []:
                    if not str(c.get('column', '')).strip():
                        raise TransformError(f'{label}: a condition has no column')
                    op = _OP_ALIASES.get(str(c.get('operator', 'equals')).strip().lower())
                    if op is None:
                        raise TransformError(f'{label}: unknown operator "{c.get("operator")}"')
                    if op not in _NO_VALUE_OPS and c.get('value') in (None, ''):
                        raise TransformError(f'{label}: condition on "{c.get("column")}" has no value')
                if (st.get('expression') or '').strip():
                    try:
                        etl_expr.compile_expression(st['expression'])
                    except etl_expr.ExprSyntaxError as exc:
                        raise TransformError(f'{label}: expression: {exc}') from exc
            elif key == 'tsortrow':
                if not st.get('keys'):
                    raise TransformError(f'{label}: add at least one sort key')
                if any(not str(k.get('column', '')).strip() for k in st['keys']):
                    raise TransformError(f'{label}: a sort key has no column')
            elif key == 'taggregaterow':
                if not _as_list(st.get('group_by')) and not st.get('operations'):
                    raise TransformError(f'{label}: choose Group By columns and/or operations')
                for op in st.get('operations') or []:
                    _agg_func(op)
            elif key == 'treplace':
                if not st.get('rules'):
                    raise TransformError(f'{label}: add at least one replace rule')
                for r in st['rules']:
                    if str(r.get('mode', 'substring')).lower() not in REPLACE_MODES:
                        raise TransformError(f'{label}: unknown mode "{r.get("mode")}"')
            elif key == 'tconverttype':
                if not st.get('conversions'):
                    raise TransformError(f'{label}: add at least one column conversion')
                for c in st['conversions']:
                    if not str(c.get('column', '')).strip():
                        raise TransformError(f'{label}: a conversion has no column')
                    if TYPE_ALIASES.get(str(c.get('type', '')).lower()) is None:
                        raise TransformError(f'{label}: unknown type "{c.get("type")}"')
            elif key == 'tfiltercolumns':
                if not _as_list(st.get('columns')):
                    raise TransformError(f'{label}: list the columns')
            elif key == 'tmapexpr':
                _compile_named(st.get('variables'), 'variable', label)
                _compile_named(st.get('outputs'), 'output', label)
                if (st.get('filter') or '').strip():
                    try:
                        etl_expr.compile_expression(st['filter'])
                    except etl_expr.ExprSyntaxError as exc:
                        raise TransformError(f'{label}: filter: {exc}') from exc
                if not (st.get('outputs') or st.get('variables') or (st.get('filter') or '').strip()):
                    raise TransformError(f'{label}: define at least one output expression or a filter')
        except TransformError as exc:
            return str(exc)
        except Exception as exc:     # wrong-shaped settings, absurd nesting ...
            return f'{label}: invalid settings ({type(exc).__name__}: {exc})'
    return None


def run_pipeline(df, components, ctx, quiet=False):
    """Run the components in order. Raises TransformError with a readable message."""
    for comp in components or []:
        if not comp.get('enabled', True):
            continue
        key = str(comp.get('component', '')).lower()
        fn = COMPONENTS[key][0]
        label = _label(comp)
        before, t0 = len(df), time.time()
        ctx.current = comp
        try:
            df = fn(df, _settings(comp.get('settings')), ctx, label)
        except TransformError:
            raise
        except etl_expr.ExprError as exc:
            raise TransformError(f'{label}: {exc}') from exc
        except Exception as exc:                                  # unexpected: keep the component name in the message
            raise TransformError(f'{label} failed: {type(exc).__name__}: {exc}') from exc
        if not quiet:
            ctx.log(f'{label}: {before} -> {len(df)} rows in {time.time() - t0:.1f}s')
    return df
