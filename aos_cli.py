"""
AOS Data Studio - headless job runner.

Runs the jobs of a *built package* (package.json produced by the "Build Job" /
"Build Project" feature) without the web UI, without a login and without the
AOS database - exactly like a Talend built job.  Intended for Windows Task
Scheduler:

    python aos_cli.py --package C:\\path\\to\\package.json
    python aos_cli.py --package C:\\path\\to\\package_dir --job "Load_Customers"
    python aos_cli.py --package pkg --context Full_Load=1 --context Time_Zone=3

Exit codes: 0 = all jobs succeeded, 1 = a job failed, 2 = package/setup error,
3 = another run of the same package is still in progress.
"""

import argparse
import json
import logging
import os
import sys
import time
from datetime import datetime
from pathlib import Path

LOCK_STALE_SECONDS = 12 * 3600
KEEP_LOGS = 30


def _find_package(arg):
    p = Path(arg)
    if p.is_dir():
        p = p / 'package.json'
    if not p.is_file():
        raise FileNotFoundError(f'package.json not found: {arg}')
    return p


def _setup_logging(pkg_dir, name):
    log_dir = pkg_dir / 'logs'
    log_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime('%Y%m%d')          # one file per day, runs are appended
    log_file = log_dir / f'{name}_{stamp}.log'

    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
    fmt = logging.Formatter('%(asctime)s %(levelname)s %(message)s')
    fh = logging.FileHandler(str(log_file), mode='a', encoding='utf-8')
    fh.setFormatter(fmt)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    root.addHandler(fh)
    if sys.stdout is not None:  # windowed exe has no console
        root.addHandler(sh)
    root.setLevel(logging.INFO)

    # prune old logs
    logs = sorted(log_dir.glob(f'{name}_*.log'), key=lambda f: f.stat().st_mtime, reverse=True)
    for old in logs[KEEP_LOGS:]:
        try:
            old.unlink()
        except OSError:
            pass
    return log_file


class _Lock:
    """Simple lock file so a slow run is not overlapped by the next schedule."""

    def __init__(self, path):
        self.path = Path(path)
        self.held = False

    def acquire(self):
        if self.path.exists():
            age = time.time() - self.path.stat().st_mtime
            if age < LOCK_STALE_SECONDS:
                return False
        self.path.write_text(f'{os.getpid()} {datetime.now().isoformat()}')
        self.held = True
        return True

    def release(self):
        if self.held:
            try:
                self.path.unlink()
            except OSError:
                pass


def _parse_context(items):
    ctx = {}
    for item in items or []:
        if '=' not in item:
            raise ValueError(f'--context expects KEY=VALUE, got "{item}"')
        k, v = item.split('=', 1)
        ctx[k.strip()] = v.strip()
    return ctx


def _conn_cfg(ConnectionConfig, c):
    return ConnectionConfig(
        db_type=c['db_type'], host=c.get('host', ''), port=int(c.get('port') or 0),
        database=c.get('database', ''), username=c.get('username', ''),
        password=c.get('password', ''), schema=c.get('schema') or 'public',
        ssl_enabled=bool(c.get('ssl_enabled', False)),
    )


def run_job(job, connections, runtime_context, log):
    from etl_engine import ETLJob, ConnectionConfig

    src = connections.get(job.get('source_connection_id'))
    tgt = connections.get(job.get('target_connection_id'))
    if not src or not tgt:
        log.error('Job "%s": missing source or target connection in package', job['name'])
        return {'status': 'FAILED', 'rows_processed': 0, 'logs': ['missing connection']}

    cfg = dict(job.get('config') or {})
    ctx = dict(cfg.get('context') or {})
    ctx.update(runtime_context or {})
    lowered = {k.lower() for k in ctx}
    if not lowered & {'time_zone', 'timezone'}:
        ctx['Time_Zone'] = 3
    if not lowered & {'full_load', 'fullload'}:
        ctx['Full_Load'] = 2
    cfg['context'] = ctx
    cfg['_job_name'] = job.get('name') or job['id']     # name used for the log file

    # secondary sources of a visual tJoin
    additional = []
    nodes = ((cfg.get('visual_layout') or {}).get('nodes') or [])
    primary = next((n.get('id') for n in nodes if n.get('type') == 'source'), None)
    for n in nodes:
        if n.get('type') != 'source' or n.get('id') == primary:
            continue
        nc = n.get('config') or {}
        c = connections.get(nc.get('connection_id'))
        if c:
            additional.append({
                'node_id': n.get('id'), 'table': nc.get('table') or '',
                'query': nc.get('query') or '', 'connection': _conn_cfg(ConnectionConfig, c),
            })

    etl = ETLJob(job_id=job['id'], source_config=_conn_cfg(ConnectionConfig, src),
                 target_config=_conn_cfg(ConnectionConfig, tgt), config=cfg,
                 additional_sources=additional)
    etl.step_connections = {
        st['connection_id']: _conn_cfg(ConnectionConfig, connections[st['connection_id']])
        for st in (cfg.get('steps') or [])
        if st.get('connection_id') in connections
    }
    return etl.run()


def main(argv=None):
    ap = argparse.ArgumentParser(description='AOS Data Studio headless runner')
    ap.add_argument('--package', required=True, help='package.json or the package folder')
    ap.add_argument('--job', help='run only this job (name or id)')
    ap.add_argument('--context', action='append', help='override context variable KEY=VALUE (repeatable)')
    ap.add_argument('--continue-on-error', action='store_true',
                    help='keep running the queue when a job fails')
    ap.add_argument('--aos-cli', action='store_true', help=argparse.SUPPRESS)  # frozen-exe marker
    args = ap.parse_args(argv)

    try:
        pkg_path = _find_package(args.package)
        package = json.loads(pkg_path.read_text(encoding='utf-8'))
        runtime_ctx = _parse_context(args.context)
    except Exception as e:
        print(f'AOS: cannot load package: {e}', file=sys.stderr)
        return 2

    pkg_dir = pkg_path.parent
    name = (package.get('project') or {}).get('slug') or pkg_dir.name
    log_file = _setup_logging(pkg_dir, name)
    log = logging.getLogger('aos')

    lock = _Lock(pkg_dir / '.running.lock')
    if not lock.acquire():
        log.error('Another run of this package is still in progress (%s). Exiting.', lock.path)
        return 3

    try:
        connections = package.get('connections') or {}
        jobs = sorted(package.get('jobs') or [], key=lambda j: j.get('queue_order', 9999))
        if args.job:
            jobs = [j for j in jobs if args.job in (j.get('id'), j.get('name'))]
            if not jobs:
                log.error('Job "%s" not found in package', args.job)
                return 2
        stop_on_failure = package.get('stop_on_failure', True) and not args.continue_on_error

        proj = package.get('project') or {}
        log.info('AOS package "%s" v%s - %d job(s) - log: %s',
                 proj.get('name'), proj.get('version'), len(jobs), log_file)

        failed = 0
        for i, job in enumerate(jobs, start=1):
            log.info('[%d/%d] START %s', i, len(jobs), job['name'])
            t0 = time.time()
            try:
                result = run_job(job, connections, runtime_ctx, log)
            except Exception as e:  # never let one job crash the whole runner
                log.exception('Job "%s" crashed: %s', job['name'], e)
                result = {'status': 'FAILED', 'rows_processed': 0, 'logs': [str(e)]}
            log.info('[%d/%d] END   %s => %s (%s rows, %.1fs)', i, len(jobs), job['name'],
                     result.get('status'), result.get('rows_processed', 0), time.time() - t0)
            if result.get('status') != 'SUCCESS':
                failed += 1
                if stop_on_failure and not job.get('continue_on_error'):
                    log.error('Stopping: job "%s" failed.', job['name'])
                    break

        if failed:
            log.error('Finished with %d failed job(s).', failed)
            return 1
        log.info('Finished successfully.')
        return 0
    finally:
        lock.release()


if __name__ == '__main__':
    sys.exit(main())
