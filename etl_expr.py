"""
AOS Data Studio - Talend-style expression language (used by tMapExpr, tFilterRow advanced mode ...).

A small, safe, hand written parser/evaluator - nothing is ever passed to eval()/exec().

Supported syntax (Java flavoured, like Talend):
    row1.price * row1.qty            columns   (row1 / row / any alias, or just the bare column name,
                                               or row1["Column With Spaces"])
    Var.total                        tMap variables (evaluated before the outputs, in order)
    context.Full_Load                job context variables
    globalMap.get("key")             global map (globalMap.put("key", v) too)
    "text" + row1.name               string concatenation        (null is printed as "null", like Java)
    a > 1 && b == "x" || !c          boolean operators (and / or / not also accepted)
    cond ? a : b                     ternary
    row1.name.trim().toUpperCase()   Java style methods on values
    StringHandling.UPCASE(x)         Talend routines (StringHandling, TalendDate, Numeric, Relational,
                                     Mathematical, Math, Integer, Long, Double, Boolean, String, System)
    NVL(a, b) / COALESCE(a, b, ...)  convenience helpers
"""

import math
import random
import re
import time
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation


class ExprSyntaxError(ValueError):
    """The expression cannot be parsed."""


class ExprError(RuntimeError):
    """The expression failed while evaluating a row."""


# ---------------------------------------------------------------------------
# Value helpers
# ---------------------------------------------------------------------------
def is_null(v):
    if v is None:
        return True
    if isinstance(v, (str, int, bool)):
        return False
    if isinstance(v, float):
        return v != v
    try:
        import pandas as pd
        return bool(pd.isna(v)) if not isinstance(v, (list, tuple, dict, set)) else False
    except (TypeError, ValueError):
        return False


def to_jstr(v):
    """String conversion like Java's String.valueOf()."""
    if v is None:
        return 'null'
    if isinstance(v, bool):
        return 'true' if v else 'false'
    if isinstance(v, str):
        return v
    if isinstance(v, float):
        if v != v:
            return 'NaN'
        if v in (float('inf'), float('-inf')):
            return 'Infinity' if v > 0 else '-Infinity'
        if v == int(v) and abs(v) < 1e15:
            return f'{v:.1f}'
        return repr(v)
    if isinstance(v, Decimal):
        return format(v, 'f')
    if isinstance(v, datetime):
        return v.strftime('%Y-%m-%d %H:%M:%S')
    return str(v)


def _rep_count(n, limit=1_000_000):
    n = max(0, int(n))
    if n > limit:
        raise ExprError(f'repeat count {n} is too large (maximum {limit})')
    return n


def _s(v):
    return None if v is None else (v if isinstance(v, str) else to_jstr(v))


def _num(v, what='value'):
    if isinstance(v, bool):
        raise ExprError(f'{what}: a boolean cannot be used in arithmetic')
    if isinstance(v, (int, float, Decimal)):
        return v
    raise ExprError(f'{what}: cannot use {type(v).__name__} "{v}" in arithmetic (convert it first, e.g. Double.parseDouble(x))')


# --- Java date patterns ----------------------------------------------------
_PAT_RE = re.compile(r"'([^']*)'|([A-Za-z])\2*|([^A-Za-z']+)")
_MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August',
           'September', 'October', 'November', 'December']
_DAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']


def _pattern_tokens(pattern):
    out = []
    for m in _PAT_RE.finditer(pattern or ''):
        if m.group(1) is not None:
            out.append(('lit', m.group(1)))
        elif m.group(2):
            out.append(('fld', m.group(0)))
        else:
            out.append(('lit', m.group(3)))
    return out


def format_date(d, pattern):
    """Java SimpleDateFormat -> text."""
    if d is None:
        return None
    if not isinstance(d, datetime):
        d = _to_datetime(d)
    res = []
    for kind, tok in _pattern_tokens(pattern):
        if kind == 'lit':
            res.append(tok)
            continue
        c, n = tok[0], len(tok)
        if c == 'y':
            res.append(f'{d.year % 100:02d}' if n == 2 else f'{d.year:0{max(n, 4)}d}')
        elif c == 'M':
            res.append(_MONTHS[d.month - 1] if n >= 4 else _MONTHS[d.month - 1][:3] if n == 3 else f'{d.month:0{n}d}')
        elif c == 'd':
            res.append(f'{d.day:0{n}d}')
        elif c == 'H':
            res.append(f'{d.hour:0{n}d}')
        elif c == 'h':
            res.append(f'{(d.hour % 12) or 12:0{n}d}')
        elif c == 'm':
            res.append(f'{d.minute:0{n}d}')
        elif c == 's':
            res.append(f'{d.second:0{n}d}')
        elif c == 'S':
            res.append(f'{d.microsecond // 1000:03d}')
        elif c == 'a':
            res.append('AM' if d.hour < 12 else 'PM')
        elif c == 'E':
            res.append(_DAYS[d.weekday()] if n >= 4 else _DAYS[d.weekday()][:3])
        elif c == 'D':
            res.append(f'{d.timetuple().tm_yday:0{n}d}')
        else:
            res.append(tok)
    return ''.join(res)


def pattern_to_strptime(pattern):
    fmt = []
    for kind, tok in _pattern_tokens(pattern):
        if kind == 'lit':
            fmt.append(tok.replace('%', '%%'))
            continue
        c, n = tok[0], len(tok)
        fmt.append({'y': '%y' if n == 2 else '%Y',
                    'M': '%B' if n >= 4 else '%b' if n == 3 else '%m',
                    'd': '%d', 'H': '%H', 'h': '%I', 'm': '%M', 's': '%S', 'S': '%f', 'a': '%p',
                    'E': '%A' if n >= 4 else '%a', 'D': '%j'}.get(c, tok))
    return ''.join(fmt)


def parse_date(pattern, text):
    if text is None:
        return None
    try:
        return datetime.strptime(str(text).strip(), pattern_to_strptime(pattern))
    except ValueError as exc:
        raise ExprError(f'TalendDate.parseDate: "{text}" does not match pattern "{pattern}"') from exc


def _to_datetime(v):
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.to_pydatetime() if hasattr(v, 'to_pydatetime') else v
    if hasattr(v, 'year') and hasattr(v, 'month') and hasattr(v, 'day'):      # datetime.date
        return datetime(v.year, v.month, v.day)
    try:
        import pandas as pd
        ts = pd.to_datetime(v)
        return ts.to_pydatetime()
    except Exception as exc:
        raise ExprError(f'"{v}" is not a date') from exc


_UNIT = {'yyyy': 'years', 'MM': 'months', 'dd': 'days', 'HH': 'hours', 'mm': 'minutes', 'ss': 'seconds', 'SSS': 'milliseconds'}


def add_date(d, n, unit):
    if d is None or n is None:
        return None
    import pandas as pd
    d = _to_datetime(d)
    key = _UNIT.get(unit) or {'year': 'years', 'month': 'months', 'day': 'days', 'hour': 'hours',
                              'minute': 'minutes', 'second': 'seconds'}.get(str(unit).lower())
    if not key:
        raise ExprError(f'TalendDate.addDate: unknown unit "{unit}" (use yyyy, MM, dd, HH, mm, ss, SSS)')
    return (pd.Timestamp(d) + pd.DateOffset(**{key: int(n)})).to_pydatetime()


def diff_date(d1, d2, unit):
    if d1 is None or d2 is None:
        return None
    d1, d2 = _to_datetime(d1), _to_datetime(d2)
    if unit == 'yyyy':
        return d1.year - d2.year
    if unit == 'MM':
        return (d1.year - d2.year) * 12 + d1.month - d2.month
    sec = (d1 - d2).total_seconds()
    div = {'dd': 86400, 'HH': 3600, 'mm': 60, 'ss': 1, 'SSS': 0.001}.get(unit)
    if not div:
        raise ExprError(f'TalendDate.diffDate: unknown unit "{unit}" (use yyyy, MM, dd, HH, mm, ss, SSS)')
    return int(sec / div)


def part_of_date(part, d):
    if d is None:
        return None
    d = _to_datetime(d)
    p = str(part).upper()
    if p == 'YEAR':
        return d.year
    if p == 'MONTH':
        return d.month - 1                      # Java Calendar: January = 0 (same as Talend)
    if p in ('DAY_OF_MONTH', 'DAY'):
        return d.day
    if p in ('HOUR', 'HOUR_OF_DAY'):
        return d.hour
    if p == 'MINUTE':
        return d.minute
    if p == 'SECOND':
        return d.second
    if p == 'DAY_OF_WEEK':
        return (d.weekday() + 1) % 7 + 1        # Sunday = 1
    if p == 'DAY_OF_YEAR':
        return d.timetuple().tm_yday
    if p == 'WEEK_OF_YEAR':
        return d.isocalendar()[1]
    raise ExprError(f'TalendDate.getPartOfDate: unknown part "{part}"')


def _first_day(d):
    d = _to_datetime(d)
    return None if d is None else d.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _last_day(d):
    d = _to_datetime(d)
    if d is None:
        return None
    nxt = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    return (nxt - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)


def _trunc_date(d, unit='dd'):
    d = _to_datetime(d)
    if d is None:
        return None
    if unit == 'dd':
        return d.replace(hour=0, minute=0, second=0, microsecond=0)
    if unit == 'MM':
        return _first_day(d)
    if unit == 'yyyy':
        return d.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
    if unit == 'HH':
        return d.replace(minute=0, second=0, microsecond=0)
    if unit == 'mm':
        return d.replace(second=0, microsecond=0)
    raise ExprError(f'TalendDate.truncateDate: unknown unit "{unit}"')


def _is_date(text, pattern):
    try:
        parse_date(pattern, text)
        return True
    except ExprError:
        return False


# --- string routines ---------------------------------------------------------
def _left(s, n):
    return None if s is None else _s(s)[:max(0, int(n))]


def _right(s, n):
    s = _s(s)
    return None if s is None else (s[-int(n):] if int(n) > 0 else '')


def _substr(s, start, length=None):
    s = _s(s)
    if s is None:
        return None
    start = max(0, int(start))
    return s[start:] if length is None else s[start:start + max(0, int(length))]


def _java_regex(p):
    return re.sub(r'\(\?<([A-Za-z_]\w*)>', r'(?P<\1>', p)


def _eregex(s, regex, repl):
    s = _s(s)
    if s is None:
        return None
    repl = re.sub(r'\$(\d+)', r'\\\1', str(repl))
    return re.sub(_java_regex(regex), repl, s)


def _parse_int(v, kind='int'):
    if v is None:
        return None
    try:
        return int(str(v).strip())
    except ValueError as exc:
        raise ExprError(f'{kind}: "{v}" is not a whole number') from exc


def _parse_float(v):
    if v is None:
        return None
    try:
        return float(str(v).strip())
    except ValueError as exc:
        raise ExprError(f'Double.parseDouble: "{v}" is not a number') from exc


def _parse_bool(v):
    return None if v is None else str(v).strip().lower() == 'true'


def _jround(x):
    return None if x is None else int(math.floor(float(x) + 0.5))


def _mod(a, b):
    if a is None or b is None:
        return None
    if b == 0:
        raise ExprError('Mathematical.MOD: division by zero')
    return math.fmod(a, b) if isinstance(a, float) or isinstance(b, float) else (abs(a) % abs(b)) * (1 if a >= 0 else -1)


# --- stateful routines (need the pipeline context) ---------------------------
def _sequence(env, name, start, step):
    seqs = env.ctx.sequences if env.ctx is not None else env.local_sequences
    key = str(name)
    seqs[key] = int(start) if key not in seqs else seqs[key] + int(step)
    return seqs[key]


def _nvl(a, b):
    return b if is_null(a) else a


def _coalesce(*args):
    for a in args:
        if not is_null(a):
            return a
    return None


def _random_date(a, b):
    lo, hi = _to_datetime(a), _to_datetime(b)
    if hi < lo:
        raise ExprError('Random.date: the end date is before the start date')
    return lo + timedelta(seconds=random.randint(0, int((hi - lo).total_seconds())))


# class -> {method: callable(*args)}.  A callable flagged `needs_env` receives env first.
def _env_fn(fn):
    fn.needs_env = True
    return fn


CLASSES = {
    'StringHandling': {
        'UPCASE': lambda s: None if s is None else _s(s).upper(),
        'DOWNCASE': lambda s: None if s is None else _s(s).lower(),
        'TRIM': lambda s: None if s is None else _s(s).strip(),
        'LTRIM': lambda s: None if s is None else _s(s).lstrip(),
        'RTRIM': lambda s: None if s is None else _s(s).rstrip(),
        'LEN': lambda s: 0 if s is None else len(_s(s)),
        'LEFT': _left, 'RIGHT': _right, 'SUBSTR': _substr,
        'INDEX': lambda s, sub: -1 if s is None else _s(s).find(_s(sub)),
        'CHANGE': lambda s, old, new: None if s is None else _s(s).replace(_s(old), _s(new)),
        'EREPLACE': _eregex,
        'COUNT': lambda s, sub: 0 if s is None or not sub else _s(s).count(_s(sub)),
        'CAPITALIZE': lambda s: None if s is None else (_s(s)[:1].upper() + _s(s)[1:]),
        'SPACE': lambda n: ' ' * _rep_count(n),
        'STR': lambda c, n: _s(c) * _rep_count(n),
        'IS_ALPHA': lambda s: s is not None and _s(s).isalpha(),
        'ALPHA': lambda s: s is not None and _s(s).isalpha(),
        'DQUOTE': lambda: '"', 'SQUOTE': lambda: "'",
        'CHECK': lambda s: not is_null(s),
    },
    'TalendDate': {
        'getCurrentDate': lambda: datetime.now(),
        'getDate': lambda pattern: format_date(datetime.now(), pattern),
        'formatDate': lambda pattern, d: format_date(d, pattern),
        'parseDate': parse_date,
        'addDate': add_date,
        'diffDate': diff_date,
        'getPartOfDate': part_of_date,
        'getFirstDayOfMonth': _first_day,
        'getLastDayOfMonth': _last_day,
        'truncateDate': _trunc_date,
        'isDate': _is_date,
        'compareDate': lambda a, b: None if a is None or b is None else (
            (_to_datetime(a) > _to_datetime(b)) - (_to_datetime(a) < _to_datetime(b))),
    },
    'Numeric': {
        'sequence': _env_fn(_sequence),
        'random': lambda lo, hi: random.randint(int(lo), int(hi)),
    },
    'Relational': {
        'ISNULL': is_null,
        'NOT': lambda b: not b,
    },
    'Mathematical': {
        'ABS': lambda x: None if x is None else abs(x),
        'INT': lambda x: None if x is None else int(x),
        'MOD': _mod,
        'NEG': lambda x: None if x is None else -x,
        'SGN': lambda x: None if x is None else (x > 0) - (x < 0),
        'SQRT': lambda x: None if x is None else math.sqrt(x),
    },
    'Math': {
        'abs': lambda x: None if x is None else abs(x),
        'round': _jround,
        'floor': lambda x: None if x is None else math.floor(x),
        'ceil': lambda x: None if x is None else math.ceil(x),
        'sqrt': lambda x: None if x is None else math.sqrt(x),
        'pow': lambda a, b: None if a is None or b is None else math.pow(a, b),
        'max': lambda a, b: None if a is None or b is None else max(a, b),
        'min': lambda a, b: None if a is None or b is None else min(a, b),
        'log': lambda x: None if x is None else math.log(x),
        'log10': lambda x: None if x is None else math.log10(x),
        'exp': lambda x: None if x is None else math.exp(x),
        'random': lambda: random.random(),
    },
    'Integer': {'parseInt': lambda v: _parse_int(v, 'Integer.parseInt'), 'valueOf': lambda v: _parse_int(v, 'Integer.valueOf'),
                'toString': to_jstr},
    'Long': {'parseLong': lambda v: _parse_int(v, 'Long.parseLong'), 'valueOf': lambda v: _parse_int(v, 'Long.valueOf'),
             'toString': to_jstr},
    'Double': {'parseDouble': _parse_float, 'valueOf': _parse_float, 'toString': to_jstr},
    'Float': {'parseFloat': _parse_float, 'valueOf': _parse_float},
    'Boolean': {'parseBoolean': _parse_bool, 'valueOf': _parse_bool},
    'String': {'valueOf': to_jstr, 'format': lambda f, *a: str(f) % tuple(a)},
    'System': {'currentTimeMillis': lambda: int(time.time() * 1000)},
    'Random': {
        'int': lambda lo, hi: random.randint(int(lo), int(hi)),
        'float': lambda: random.random(),
        'bool': lambda: random.random() < 0.5,
        'choice': lambda *items: random.choice(items) if items else None,
        'string': lambda n, chars='abcdefghijklmnopqrstuvwxyz': ''.join(random.choice(chars) for _ in range(int(n))),
        'uuid': lambda: __import__('uuid').uuid4().hex,
        'date': lambda a, b: _random_date(a, b),
    },
}

GLOBAL_FUNCS = {'NVL': _nvl, 'IFNULL': _nvl, 'COALESCE': _coalesce}


# ---------------------------------------------------------------------------
# Java style methods on values:  value.method(args)
# ---------------------------------------------------------------------------
def _method(recv, name, args):
    if recv is None:
        raise ExprError(f'NullPointerException: .{name}() was called on a null value '
                        f'(test it first, e.g. Relational.ISNULL(x) ? ... : x.{name}())')
    if name == 'equals':
        return recv == args[0] if not (isinstance(recv, str) and isinstance(args[0], str)) else recv == args[0]
    if name == 'toString':
        return to_jstr(recv)
    if isinstance(recv, str):
        a = args
        table = {
            'length': lambda: len(recv),
            'toUpperCase': lambda: recv.upper(),
            'toLowerCase': lambda: recv.lower(),
            'trim': lambda: recv.strip(),
            'isEmpty': lambda: len(recv) == 0,
            'substring': lambda: recv[int(a[0]):] if len(a) == 1 else recv[int(a[0]):int(a[1])],
            'contains': lambda: _s(a[0]) in recv,
            'startsWith': lambda: recv.startswith(_s(a[0])),
            'endsWith': lambda: recv.endswith(_s(a[0])),
            'indexOf': lambda: recv.find(_s(a[0])),
            'lastIndexOf': lambda: recv.rfind(_s(a[0])),
            'equalsIgnoreCase': lambda: a[0] is not None and recv.lower() == _s(a[0]).lower(),
            'replace': lambda: recv.replace(_s(a[0]), _s(a[1])),
            'replaceAll': lambda: _eregex(recv, a[0], a[1]),
            'matches': lambda: re.fullmatch(_java_regex(a[0]), recv) is not None,
            'charAt': lambda: recv[int(a[0])],
            'concat': lambda: recv + _s(a[0]),
            'compareTo': lambda: (recv > a[0]) - (recv < a[0]),
            'isBlank': lambda: len(recv.strip()) == 0,
            'strip': lambda: recv.strip(),
        }
        if name in table:
            try:
                return table[name]()
            except IndexError as exc:
                raise ExprError(f'.{name}(): index out of range for "{recv}"') from exc
    if isinstance(recv, (int, float, Decimal)) and not isinstance(recv, bool):
        table = {'intValue': lambda: int(recv), 'longValue': lambda: int(recv), 'doubleValue': lambda: float(recv),
                 'floatValue': lambda: float(recv), 'compareTo': lambda: (recv > args[0]) - (recv < args[0])}
        if name in table:
            return table[name]()
    if isinstance(recv, datetime):
        table = {'before': lambda: recv < _to_datetime(args[0]), 'after': lambda: recv > _to_datetime(args[0]),
                 'getTime': lambda: int(recv.timestamp() * 1000),
                 'compareTo': lambda: (recv > _to_datetime(args[0])) - (recv < _to_datetime(args[0]))}
        if name in table:
            return table[name]()
    raise ExprError(f'Unknown method .{name}() on a {type(recv).__name__} value')


# ---------------------------------------------------------------------------
# Tokenizer
# ---------------------------------------------------------------------------
_TOKEN = re.compile(r'''\s*(?:
    (?P<num>\d+\.\d+(?:[eE][+-]?\d+)?[dDfF]?|\d+[eE][+-]?\d+|\.\d+|\d+[lLdDfF]?)
  | (?P<str>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')
  | (?P<id>[A-Za-z_$][A-Za-z0-9_$]*)
  | (?P<op>&&|\|\||==|!=|<=|>=|[-+*/%<>!?:().,\[\]])
)''', re.X)
_ESC = {'n': '\n', 't': '\t', 'r': '\r', '"': '"', "'": "'", '\\': '\\', '0': '\0'}


def _tokenize(text):
    pos, out = 0, []
    text = text.rstrip()
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m or m.end() == pos:
            snippet = text[pos:pos + 12].strip() or text[pos:]
            raise ExprSyntaxError(f'Unexpected "{snippet}" at position {pos + 1} in: {text}')
        pos = m.end()
        if m.group('num') is not None:
            raw = m.group('num')
            if re.fullmatch(r'\d+[lL]', raw):
                out.append(('lit', int(raw[:-1])))
            elif re.fullmatch(r'\d+', raw):
                out.append(('lit', int(raw)))
            else:
                out.append(('lit', float(raw.rstrip('dDfF'))))
        elif m.group('str') is not None:
            body = m.group('str')[1:-1]
            out.append(('lit', re.sub(r'\\(.)', lambda x: _ESC.get(x.group(1), x.group(1)), body)))
        elif m.group('id') is not None:
            out.append(('id', m.group('id')))
        else:
            out.append(('op', m.group('op')))
    return out


# ---------------------------------------------------------------------------
# Parser -> AST (tuples)
# ---------------------------------------------------------------------------
class _Parser:
    def __init__(self, text):
        self.text = text
        self.toks = _tokenize(text)
        self.i = 0

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else (None, None)

    def take(self):
        t = self.peek()
        self.i += 1
        return t

    def is_op(self, *ops):
        k, v = self.peek()
        return k == 'op' and v in ops

    def is_word(self, *words):
        k, v = self.peek()
        return k == 'id' and v in words

    def expect(self, op):
        k, v = self.take()
        if not (k == 'op' and v == op):
            raise ExprSyntaxError(f'Expected "{op}" but found {self._show(k, v)} in: {self.text}')

    @staticmethod
    def _show(k, v):
        return 'end of expression' if k is None else f'"{v}"'

    def parse(self):
        if not self.toks:
            raise ExprSyntaxError('The expression is empty')
        node = self.ternary()
        if self.i < len(self.toks):
            k, v = self.peek()
            raise ExprSyntaxError(f'Unexpected {self._show(k, v)} in: {self.text}')
        return node

    def ternary(self):
        cond = self.or_()
        if self.is_op('?'):
            self.take()
            a = self.ternary()
            self.expect(':')
            b = self.ternary()
            return ('?:', cond, a, b)
        return cond

    def or_(self):
        left = self.and_()
        while self.is_op('||') or self.is_word('or'):
            self.take()
            left = ('||', left, self.and_())
        return left

    def and_(self):
        left = self.eq()
        while self.is_op('&&') or self.is_word('and'):
            self.take()
            left = ('&&', left, self.eq())
        return left

    def eq(self):
        left = self.rel()
        while self.is_op('==', '!='):
            op = self.take()[1]
            left = ('cmp', op, left, self.rel())
        return left

    def rel(self):
        left = self.add()
        while self.is_op('<', '<=', '>', '>='):
            op = self.take()[1]
            left = ('cmp', op, left, self.add())
        return left

    def add(self):
        left = self.mul()
        while self.is_op('+', '-'):
            op = self.take()[1]
            left = ('arith', op, left, self.mul())
        return left

    def mul(self):
        left = self.unary()
        while self.is_op('*', '/', '%'):
            op = self.take()[1]
            left = ('arith', op, left, self.unary())
        return left

    def unary(self):
        if self.is_op('!') or self.is_word('not'):
            self.take()
            return ('!', self.unary())
        if self.is_op('-'):
            self.take()
            return ('neg', self.unary())
        if self.is_op('+'):
            self.take()
            return self.unary()
        return self.postfix()

    def args(self):
        self.expect('(')
        out = []
        if self.is_op(')'):
            self.take()
            return out
        while True:
            out.append(self.ternary())
            if self.is_op(','):
                self.take()
                continue
            self.expect(')')
            return out

    def postfix(self):
        node = self.primary()
        while True:
            if self.is_op('.'):
                self.take()
                k, name = self.take()
                if k != 'id':
                    raise ExprSyntaxError(f'A name must follow "." in: {self.text}')
                call = self.is_op('(')
                node = self._member(node, name, self.args() if call else None)
            elif self.is_op('[') and node[0] == 'name':
                self.take()
                idx = self.ternary()
                self.expect(']')
                if idx[0] != 'lit' or not isinstance(idx[1], str):
                    raise ExprSyntaxError(f'Use a quoted column name inside [ ], e.g. row1["My Column"] in: {self.text}')
                node = ('col', idx[1])
            else:
                return node

    def _member(self, base, name, args):
        if base[0] == 'name':
            owner = base[1]
            if owner in CLASSES:
                if args is None:
                    raise ExprSyntaxError(f'{owner}.{name} must be called with ( ) in: {self.text}')
                if name not in CLASSES[owner]:
                    raise ExprSyntaxError(f'Unknown routine {owner}.{name}(). Available: '
                                          + ', '.join(sorted(CLASSES[owner])))
                return ('static', owner, name, args)
            if owner == 'Var':
                return ('var', name)
            if owner == 'context':
                return ('ctx', name)
            if owner == 'globalMap':
                if name not in ('get', 'put', 'containsKey') or args is None:
                    raise ExprSyntaxError(f'Use globalMap.get("key") / globalMap.put("key", value) in: {self.text}')
                return ('gmap', name, args)
            if args is None:
                return ('col', name)                       # row1.column
            return ('method', ('col', owner), name, args)  # column.method()  (bare column then method)
        if args is None:
            raise ExprSyntaxError(f'Unknown field ".{name}" (did you mean .{name}() ?) in: {self.text}')
        return ('method', base, name, args)

    def primary(self):
        k, v = self.take()
        if k == 'lit':
            return ('lit', v)
        if k == 'op' and v == '(':
            node = self.ternary()
            self.expect(')')
            return node
        if k == 'id':
            low = v.lower()
            if low == 'true':
                return ('lit', True)
            if low == 'false':
                return ('lit', False)
            if low in ('null', 'none'):
                return ('lit', None)
            if self.is_op('(') and v in GLOBAL_FUNCS:
                return ('gfunc', v, self.args())
            if self.is_op('(') and v not in CLASSES:
                raise ExprSyntaxError(f'Unknown function {v}(). Use NVL/COALESCE or a routine like StringHandling.UPCASE(x)')
            return ('name', v)
        raise ExprSyntaxError(f'Unexpected {self._show(k, v)} in: {self.text}')


# ---------------------------------------------------------------------------
# Compiler -> closures
# ---------------------------------------------------------------------------
def _arith(op, a, b):
    if op == '+' and (isinstance(a, str) or isinstance(b, str)):
        return to_jstr(a) + to_jstr(b)
    if a is None or b is None:
        return None
    if isinstance(a, datetime) or isinstance(b, datetime):
        raise ExprError('Date arithmetic is not supported with operators; use TalendDate.addDate / diffDate')
    a, b = _num(a, 'left operand'), _num(b, 'right operand')
    if isinstance(a, Decimal) and isinstance(b, float):
        a = float(a)
    elif isinstance(b, Decimal) and isinstance(a, float):
        b = float(b)
    if op == '+':
        return a + b
    if op == '-':
        return a - b
    if op == '*':
        return a * b
    if b == 0:
        raise ExprError('Division by zero')
    if op == '/':
        return a / b
    return _mod(a, b)


def _compare(op, a, b):
    if a is None or b is None:
        if op == '==':
            return a is None and b is None
        if op == '!=':
            return not (a is None and b is None)
        return False
    if isinstance(a, datetime) or isinstance(b, datetime):
        a, b = _to_datetime(a), _to_datetime(b)
    elif isinstance(a, bool) != isinstance(b, bool) and op in ('==', '!='):
        return op == '!='
    elif (isinstance(a, str) != isinstance(b, str)):
        if op in ('==', '!='):
            return op == '!='
        raise ExprError(f'Cannot compare text "{a}" with the number {b}')
    if op == '==':
        return a == b
    if op == '!=':
        return a != b
    if op == '<':
        return a < b
    if op == '<=':
        return a <= b
    if op == '>':
        return a > b
    return a >= b


def _truth(v):
    return False if v is None else bool(v)


class Env:
    """Per-row evaluation environment."""
    __slots__ = ('row', 'cmap', 'vars', 'ctx', 'rowno', 'local_sequences')

    def __init__(self, cmap, ctx=None):
        self.row = {}
        self.cmap = cmap
        self.vars = {}
        self.ctx = ctx
        self.rowno = 0
        self.local_sequences = {}


class Expression:
    """Compiled expression. Use .eval(env) once per row."""

    def __init__(self, text):
        self.text = str(text).strip()
        self.columns = []           # column names referenced (as typed)
        self.variables = []         # Var.xxx referenced
        self._fn = self._compile(_Parser(self.text).parse())

    # -- helpers
    def _compile(self, n):
        k = n[0]
        if k == 'lit':
            val = n[1]
            return lambda env: val
        if k in ('col', 'name'):
            name = n[1]
            if name not in self.columns:
                self.columns.append(name)
            low = name.lower()

            def col(env):
                actual = env.cmap.get(low)
                if actual is None:
                    raise ExprError(f'Column "{name}" does not exist. Available: {", ".join(list(env.cmap.values())[:30])}')
                return env.row.get(actual)          # rows are normalised to None for nulls by the caller
            return col
        if k == 'var':
            name = n[1]
            if name not in self.variables:
                self.variables.append(name)

            def var(env):
                if name not in env.vars:
                    raise ExprError(f'Var.{name} is not defined (variables are evaluated in order; define it above)')
                return env.vars[name]
            return var
        if k == 'ctx':
            name = n[1]

            def ctx(env):
                c = (env.ctx.context if env.ctx is not None else {}) or {}
                if name in c:
                    return c[name]
                for ck, cv in c.items():
                    if str(ck).lower() == name.lower():
                        return cv
                raise ExprError(f'context.{name} is not defined')
            return ctx
        if k == 'gmap':
            op, args = n[1], [self._compile(a) for a in n[2]]

            def gmap(env):
                g = env.ctx.global_map if env.ctx is not None else {}
                vals = [a(env) for a in args]
                if op == 'get':
                    return g.get(vals[0])
                if op == 'containsKey':
                    return vals[0] in g
                g[vals[0]] = vals[1]
                return vals[1]
            return gmap
        if k == 'gfunc':
            fn, args = GLOBAL_FUNCS[n[1]], [self._compile(a) for a in n[2]]
            return lambda env: fn(*[a(env) for a in args])
        if k == 'static':
            owner, name = n[1], n[2]
            fn = CLASSES[owner][name]
            args = [self._compile(a) for a in n[3]]
            needs_env = getattr(fn, 'needs_env', False)

            def static(env):
                vals = [a(env) for a in args]
                try:
                    return fn(env, *vals) if needs_env else fn(*vals)
                except ExprError:
                    raise
                except TypeError as exc:
                    raise ExprError(f'{owner}.{name}(): wrong arguments ({exc})') from exc
                except (ValueError, OverflowError) as exc:
                    raise ExprError(f'{owner}.{name}(): {exc}') from exc
            return static
        if k == 'method':
            base, name = self._compile(n[1]), n[2]
            args = [self._compile(a) for a in n[3]]
            return lambda env: _method(base(env), name, [a(env) for a in args])
        if k == '?:':
            c, a, b = self._compile(n[1]), self._compile(n[2]), self._compile(n[3])
            return lambda env: a(env) if _truth(c(env)) else b(env)
        if k == '||':
            a, b = self._compile(n[1]), self._compile(n[2])
            return lambda env: _truth(a(env)) or _truth(b(env))
        if k == '&&':
            a, b = self._compile(n[1]), self._compile(n[2])
            return lambda env: _truth(a(env)) and _truth(b(env))
        if k == '!':
            a = self._compile(n[1])
            return lambda env: not _truth(a(env))
        if k == 'neg':
            a = self._compile(n[1])

            def neg(env):
                v = a(env)
                return None if v is None else -_num(v)
            return neg
        if k == 'cmp':
            op, a, b = n[1], self._compile(n[2]), self._compile(n[3])
            return lambda env: _compare(op, a(env), b(env))
        if k == 'arith':
            op, a, b = n[1], self._compile(n[2]), self._compile(n[3])
            return lambda env: _arith(op, a(env), b(env))
        raise ExprSyntaxError(f'Unsupported expression element: {k}')

    def eval(self, env):
        return self._fn(env)

    def missing_columns(self, columns):
        have = {str(c).lower() for c in columns}
        return [c for c in self.columns if c.lower() not in have]


def compile_expression(text):
    return Expression(text)


def build_cmap(columns):
    """lower-case name -> real column name"""
    out = {}
    for c in columns:
        out.setdefault(str(c).lower(), c)
    return out
