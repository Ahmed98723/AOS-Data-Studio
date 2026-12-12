"""
AOS Data Studio - runtime features shared by the engine, the server and the CLI.

1. Keys (Talend tUniqRow style)  - duplicate detection on source and target keys
2. Job log files                 - one log file per job per day (runs are appended) in a common folder
3. Run queue                     - global limit of jobs running at the same time (rest wait in a FIFO queue)
4. Global runtime settings       - log folder, default log mode, max concurrent jobs
"""

import csv
import json
import logging
import os
import re
import sys
import threading
from datetime import datetime
from decimal import Decimal, InvalidOperation
from numbers import Number

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Global settings
# ---------------------------------------------------------------------------
def data_dir() -> str:
    """Folder for AOS data (settings, default log folder)."""
    if getattr(sys, 'frozen', False):
        base = os.path.join(os.getenv('APPDATA') or os.path.expanduser('~'), 'AOS ETL Studio')
    else:
        base = os.path.dirname(os.path.abspath(__file__))
    os.makedirs(base, exist_ok=True)
    return base


_SETTINGS_FILE = 'aos_settings.json'
_DEFAULTS = {
    'log_dir': '',                 # '' = <data dir>/job_logs  (env AOS_LOG_DIR also overrides the default)
    'file_log_enabled': True,      # write a log file for every run
    'file_log_mode': 'always',     # 'always' | 'on_error'
    'max_concurrent_jobs': 0,      # 0 = unlimited; N = at most N jobs at once, the rest wait in the queue
}
_settings_lock = threading.Lock()


def default_log_dir() -> str:
    return os.getenv('AOS_LOG_DIR') or os.path.join(data_dir(), 'job_logs')


def load_settings() -> dict:
    cfg = dict(_DEFAULTS)
    path = os.path.join(data_dir(), _SETTINGS_FILE)
    try:
        with open(path, 'r', encoding='utf-8') as fh:
            saved = json.load(fh)
        if isinstance(saved, dict):
            cfg.update({k: v for k, v in saved.items() if k in _DEFAULTS})
    except FileNotFoundError:
        pass
    except Exception as exc:                      # corrupt file must never stop a job
        logger.warning('Could not read %s: %s', path, exc)
    cfg['effective_log_dir'] = cfg['log_dir'].strip() or default_log_dir()
    return cfg


def save_settings(new_values: dict) -> dict:
    with _settings_lock:
        return _save_settings_locked(new_values)


def _save_settings_locked(new_values: dict) -> dict:
    cfg = load_settings()
    cfg.pop('effective_log_dir', None)
    if 'log_dir' in new_values:
        cfg['log_dir'] = str(new_values['log_dir'] or '').strip()
    if 'file_log_enabled' in new_values:
        cfg['file_log_enabled'] = bool(new_values['file_log_enabled'])
    if new_values.get('file_log_mode') in ('always', 'on_error'):
        cfg['file_log_mode'] = new_values['file_log_mode']
    if 'max_concurrent_jobs' in new_values:
        try:
            cfg['max_concurrent_jobs'] = max(0, int(new_values['max_concurrent_jobs'] or 0))
        except (TypeError, ValueError):
            raise ValueError('max_concurrent_jobs must be a whole number (0 = unlimited)')
    folder = cfg['log_dir'] or default_log_dir()
    os.makedirs(folder, exist_ok=True)            # fail early when the folder is not usable
    if not os.access(folder, os.W_OK):
        raise ValueError(f'Log folder is not writable: {folder}')
    target_path = os.path.join(data_dir(), _SETTINGS_FILE)
    tmp_path = target_path + '.tmp'
    with open(tmp_path, 'w', encoding='utf-8') as fh:       # write + replace: a reader never sees a half file
        json.dump(cfg, fh, indent=2)
    os.replace(tmp_path, target_path)
    RUN_QUEUE.wake()                              # a higher limit lets waiting jobs start now
    return load_settings()


# ---------------------------------------------------------------------------
# 2. Job log files
# ---------------------------------------------------------------------------
def _safe_name(value: str) -> str:
    return re.sub(r'[^A-Za-z0-9_.-]+', '_', str(value or 'job')).strip('_')[:80] or 'job'


def resolve_file_log(job_cfg: dict) -> dict:
    """Merge the global defaults with the job's own `file_log` option.

    job_cfg['file_log'] = {enabled: bool, mode: 'always'|'on_error', dir: '<folder>'}  (all optional)
    """
    g = load_settings()
    own = (job_cfg or {}).get('file_log') or {}
    mode = own.get('mode') if own.get('mode') in ('always', 'on_error') else g['file_log_mode']
    return {
        'enabled': bool(own['enabled']) if 'enabled' in own else bool(g['file_log_enabled']),
        'mode': mode,
        'dir': (own.get('dir') or '').strip() or g['effective_log_dir'],
    }


_log_file_lock = threading.Lock()


def run_stamp() -> str:
    return datetime.now().strftime('%Y%m%d_%H%M%S')


def write_job_log_file(job_name, job_id, status, rows, started, ended, logs, error_details,
                       job_cfg, log_id=None, stamp=None):
    """Append the run log (full log + error details) to the job's log file for today. Returns the file path or None."""
    opts = resolve_file_log(job_cfg)
    if not opts['enabled']:
        return None
    if opts['mode'] == 'on_error' and status == 'SUCCESS':
        return None
    try:
        os.makedirs(opts['dir'], exist_ok=True)
        stamp = stamp or run_stamp()
        # One file per job per day: every run of the day is appended to the same file.
        day = stamp[:8] if re.match(r'^\d{8}', str(stamp)) else datetime.now().strftime('%Y%m%d')
        path = os.path.join(opts['dir'], f"{_safe_name(job_name)}_{day}.log")
        errors = [l for l in (logs or []) if '] [ERROR]' in l or '] [CRITICAL]' in l]
        lines = [
            '=' * 78,
            f'Job      : {job_name}',
            f'Job ID   : {job_id}',
            f'Run ID   : {log_id or "-"}',
            f'Status   : {status}',
            f'Started  : {started or "-"}',
            f'Finished : {ended or "-"}',
            f'Rows     : {rows if rows is not None else 0}',
            '=' * 78, '', '--- LOG ---',
        ]
        lines += list(logs or [])
        if errors or error_details:
            lines += ['', '--- ERRORS (%d) ---' % len(errors)]
            lines += errors
        if error_details:
            lines += ['', '--- ERROR DETAILS (stack traces) ---']
            for i, det in enumerate(error_details, start=1):
                lines += [f'#{i} {det.get("message", "")}', det.get('traceback', '').rstrip(), '']
        with _log_file_lock:
            has_content = os.path.exists(path) and os.path.getsize(path) > 0
            with open(path, 'a', encoding='utf-8', newline='\n') as fh:
                if has_content:
                    fh.write('\n\n')              # blank gap between runs of the same day
                fh.write('\n'.join(lines) + '\n')
        return path
    except Exception as exc:                      # logging problems must never fail the job
        logger.warning('Could not write job log file: %s', exc)
        return None


def append_rejected_rows(df, kind, job_name, job_cfg, stamp):
    """Append rejected/duplicate rows to <log folder>/<job>_<day>_rejected_<kind>.csv. Returns the path."""
    try:
        opts = resolve_file_log(job_cfg)
        os.makedirs(opts['dir'], exist_ok=True)
        path = os.path.join(opts['dir'], f"{_safe_name(job_name)}_{str(stamp)[:8]}_rejected_{_safe_name(kind)}.csv")
        with _log_file_lock:
            if os.path.exists(path):
                try:
                    import pandas as _pd
                    old_cols = _pd.read_csv(path, nrows=0, encoding='utf-8-sig').columns.tolist()
                except Exception:
                    old_cols = None
                if old_cols is not None and old_cols != [str(c) for c in df.columns]:
                    # same day, same kind, other columns: never append under a wrong header
                    path = path[:-4] + f"_{len(df.columns)}cols.csv"
            new_file = not os.path.exists(path)
            df.to_csv(path, mode='a', header=new_file, index=False, encoding='utf-8-sig')
        return path
    except Exception as exc:
        logger.warning('Could not write rejected rows file: %s', exc)
        return None


# ---------------------------------------------------------------------------
# 1. Keys / duplicates
# ---------------------------------------------------------------------------
def parse_keys(value):
    """'a, b' or ['a','b'] -> ['a','b']"""
    if not value:
        return []
    if isinstance(value, str):
        value = value.split(',')
    return [str(v).strip() for v in value if str(v).strip()]


def resolve_columns(columns, keys):
    """Match key names to real column names ignoring case. Raises ValueError for unknown keys."""
    by_lower = {str(c).lower(): c for c in columns}
    out, missing = [], []
    for k in keys:
        if k in columns:
            out.append(k)
        elif k.lower() in by_lower:
            out.append(by_lower[k.lower()])
        else:
            missing.append(k)
    if missing:
        raise ValueError('Key column(s) not found: ' + ', '.join(missing)
                         + '. Available: ' + ', '.join(str(c) for c in list(columns)[:30]))
    return out


def norm_key(value):
    """Make a key value comparable between source and target (1 == 1.0 == Decimal('1'), trailing spaces ignored)."""
    if value is None:
        return None
    try:
        import pandas as pd
        if pd.isna(value):
            return None
        if isinstance(value, pd.Timestamp):
            return value.isoformat()
    except (TypeError, ValueError):
        pass
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, Number):
        try:
            d = Decimal(str(value))
            return str(int(d)) if d == d.to_integral_value() else format(d.normalize(), 'f')
        except (InvalidOperation, ValueError):
            return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value).rstrip()


def key_tuples(df, cols):
    """List of normalized key tuples, one per row of df."""
    return list(zip(*[[norm_key(v) for v in df[c].tolist()] for c in cols])) if len(df) else []


def split_duplicates(df, keys, action):
    """Talend tUniqRow: returns (unique_df, duplicates_df).  action = keep_first | keep_last."""
    cols = resolve_columns(list(df.columns), keys)
    tuples = key_tuples(df, cols)
    import pandas as pd
    dup = pd.Series(tuples, index=df.index).duplicated(keep='last' if action == 'keep_last' else 'first')
    return df[~dup], df[dup]


def describe_duplicates(dups_df, keys, limit=5):
    cols = resolve_columns(list(dups_df.columns), keys)
    sample = [', '.join(f'{c}={v}' for c, v in zip(cols, t)) for t in key_tuples(dups_df.head(limit), cols)]
    return '; '.join(sample)


# ---------------------------------------------------------------------------
# 3. Run queue
# ---------------------------------------------------------------------------
class QueueTicket:
    """Handle of a job waiting for a free slot. Registered in the active-jobs map so Stop can cancel it."""

    def __init__(self, queue):
        self._queue = queue
        self.cancelled = False

    def request_stop(self):
        self.cancelled = True
        self._queue.wake()


class RunQueue:
    """FIFO queue + 'at most N running'. Limit comes from the settings (0 = unlimited, nobody waits)."""

    def __init__(self):
        self._cv = threading.Condition()
        self._running = 0
        self._waiting = []

    def wake(self):
        with self._cv:
            self._cv.notify_all()

    def snapshot(self):
        with self._cv:
            return {'running': self._running, 'waiting': len(self._waiting)}

    def acquire(self, ticket, on_wait=None) -> bool:
        """Block until a slot is free (True) or the ticket was cancelled while waiting (False)."""
        announced = False
        with self._cv:
            self._waiting.append(ticket)
            try:
                while True:
                    if ticket.cancelled:
                        return False
                    limit = int(load_settings().get('max_concurrent_jobs') or 0)
                    if limit <= 0 or (self._waiting[0] is ticket and self._running < limit):
                        self._running += 1
                        return True
                    if on_wait and not announced:
                        announced = True
                        position = self._waiting.index(ticket) + 1
                        try:
                            on_wait(position, self._running, limit)
                        except Exception:
                            pass
                    self._cv.wait(timeout=2)
            finally:
                if ticket in self._waiting:
                    self._waiting.remove(ticket)
                self._cv.notify_all()

    def release(self):
        with self._cv:
            self._running = max(0, self._running - 1)
            self._cv.notify_all()


RUN_QUEUE = RunQueue()
