"""
Advanced Job Execution and Monitoring Module
Extended endpoints for comprehensive job management
"""

from flask import Blueprint, request, jsonify
from flask_login import login_required, current_user
from datetime import datetime, timedelta
import asyncio
import threading
from threading import Thread
import psycopg2
from psycopg2 import sql
import pandas as pd
import logging
import etl_features

logger = logging.getLogger(__name__)

# Create Blueprint
jobs_bp = Blueprint('jobs_extended', __name__, url_prefix='/api/jobs')

# log_id -> ETLJob for jobs running right now (lets Stop reach the real worker)
_ACTIVE_JOBS = {}


@jobs_bp.route('/<job_id>/execute', methods=['POST'])
@login_required
def execute_job_async(job_id):
    """Execute job asynchronously"""
    import sys
    server_mod = sys.modules.get('server') or sys.modules.get('__main__')
    db = server_mod.db
    Job = server_mod.Job
    JobLog = server_mod.JobLog
    DBConnection = server_mod.DBConnection
    Project = server_mod.Project
    
    job = Job.query.filter_by(id=job_id).first_or_404()
    
    # Verify user ownership through project
    project = Project.query.filter_by(id=job.project_id, user_id=current_user.id).first_or_404()
    
    req_data = request.get_json(silent=True) or {}
    runtime_context = req_data.get('context')

    # Create job log entry
    job_log = JobLog(
        job_id=job_id,
        status='RUNNING',
        message='Job execution started'
    )
    db.session.add(job_log)
    db.session.commit()
    
    # Execute in background thread
    thread = Thread(target=_execute_job_thread, args=(job_id, job_log.id, runtime_context))
    thread.daemon = True
    thread.start()
    
    return jsonify({
        'log_id': job_log.id,
        'status': 'RUNNING',
        'message': 'Job execution started'
    }), 202


def close_orphan_logs():
    """At startup nothing can really be running: close logs left RUNNING by a closed/crashed app."""
    import sys
    server_mod = sys.modules.get('server') or sys.modules.get('__main__')
    db, JobLog, Job = server_mod.db, server_mod.JobLog, server_mod.Job
    stale = JobLog.query.filter_by(status='RUNNING').all()
    for rl in stale:
        rl.status = 'FAILED'
        rl.message = (rl.message or '') + '\nInterrupted: the application was closed while this job was running.'
        rl.completed_at = datetime.utcnow()
        job = Job.query.filter_by(id=rl.job_id).first()
        if job and job.status == 'RUNNING':
            job.status = 'FAILED'
    if stale:
        db.session.commit()
    return len(stale)


def _execute_job_thread(job_id, log_id, runtime_context=None):
    """Background thread for job execution (waits in the run queue when the concurrency limit is reached)"""
    import sys, traceback
    server_mod = sys.modules.get('server') or sys.modules.get('__main__')
    app = server_mod.app

    with app.app_context():
        db = server_mod.db
        JobLog = server_mod.JobLog
        Job = server_mod.Job
        got_slot = False
        try:
            job = Job.query.filter_by(id=job_id).first()
            # Master jobs only orchestrate: they never take a slot, their children are limited by the master itself
            if job is not None and job.job_type != 'master':
                ticket = etl_features.QueueTicket(etl_features.RUN_QUEUE)
                _ACTIVE_JOBS[log_id] = ticket          # lets Stop cancel a job that is still waiting

                def on_wait(position, running, limit):
                    wl = JobLog.query.filter_by(id=log_id).first()
                    if wl is not None:
                        wl.message = (f'Queued: waiting for a free slot (position {position}, '
                                      f'{running} of {limit} jobs running)')
                        db.session.commit()

                try:
                    got_slot = etl_features.RUN_QUEUE.acquire(ticket, on_wait)
                finally:
                    _ACTIVE_JOBS.pop(log_id, None)
                if not got_slot:
                    wl = JobLog.query.filter_by(id=log_id).first()
                    if wl is not None:
                        wl.status = 'STOPPED'
                        wl.message = 'Stopped while waiting in the queue (the job never started).'
                        wl.completed_at = datetime.utcnow()
                        db.session.commit()
                    return

            result = execute_job_sync(job_id, log_id, runtime_context=runtime_context)
            logger.info(f"Job {job_id} execution completed: {result['status']}")

        except Exception as e:
            logger.error(f"Job execution error: {str(e)}")
            details = traceback.format_exc()
            log = JobLog.query.filter_by(id=log_id).first()
            job = Job.query.filter_by(id=job_id).first()
            path = etl_features.write_job_log_file(
                job.name if job else job_id, job_id, 'FAILED', 0, None, datetime.utcnow().isoformat(),
                [f'[{datetime.utcnow().isoformat()}] [ERROR] Execution error: {e}'],
                [{'message': f'Execution error: {e}', 'traceback': details}],
                (job.config if job else {}) or {}, log_id=log_id)
            if log:
                log.status = 'FAILED'
                log.message = f"Execution error: {str(e)}" + (f"\nLog file: {path}" if path else '')
                log.completed_at = datetime.utcnow()
            if job:
                job.status = 'FAILED'
            db.session.commit()
        finally:
            if got_slot:
                etl_features.RUN_QUEUE.release()


class _MasterControl:
    """Stop handle of a running master job (registered in _ACTIVE_JOBS like a normal worker)."""

    def __init__(self):
        self.stopped = False
        self.child_log_id = None          # sequential mode: the child running now
        self.child_log_ids = set()        # parallel mode: all children running now
        self._lock = threading.Lock()

    def add_child(self, log_id):
        with self._lock:
            self.child_log_ids.add(log_id)

    def remove_child(self, log_id):
        with self._lock:
            self.child_log_ids.discard(log_id)

    def request_stop(self):
        self.stopped = True
        with self._lock:
            ids = set(self.child_log_ids)
        ids.add(self.child_log_id)
        for lid in ids:
            child = _ACTIVE_JOBS.get(lid)
            if child is not None:
                child.request_stop()


def _run_children_parallel(job_id, job_name, project_id, children, runtime_context, stack, ctl,
                           max_parallel, lines, log, db):
    """
    Run the children at the same time, at most `max_parallel` at once; the others wait in a queue
    and start as soon as a running one finishes. Returns (total_rows, failed, stopped).
    Worker threads never touch the master's log object (it belongs to the master thread's DB session):
    they only append to `events`, and the master thread publishes them.
    """
    import sys
    from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
    server_mod = sys.modules.get('server') or sys.modules.get('__main__')
    app, Job, JobLog = server_mod.app, server_mod.Job, server_mod.JobLog

    n = len(children)
    lock = threading.Lock()
    events = []
    abort = threading.Event()          # a job without "continue on error" failed: cancel what is still queued

    def worker(i, ch):
        res = _work(i, ch)
        # cancel the queue from the worker itself: the pool would otherwise start the next job before the master notices
        if res.get('status') not in ('SUCCESS', 'STOPPED', 'CANCELLED') and not ch.get('continue_on_error'):
            abort.set()
        return res

    def _work(i, ch):
        tag = f'[{i}/{n}]'
        with app.app_context():
            if abort.is_set() or ctl.stopped:
                with lock:
                    events.append(f'{tag} CANCELLED (never started)')
                return {'status': 'CANCELLED', 'rows_processed': 0, 'name': '?'}
            child = Job.query.filter_by(id=ch.get('job_id'), project_id=project_id).first()
            if not child:
                with lock:
                    events.append(f'{tag} SKIP: job not found (deleted?)')
                return {'status': 'FAILED', 'rows_processed': 0, 'name': '?'}
            if child.id in stack or child.id == job_id:
                with lock:
                    events.append(f'{tag} FAILED {child.name}: circular master job reference')
                return {'status': 'FAILED', 'rows_processed': 0, 'name': child.name}
            name = child.name
            child_log = JobLog(job_id=child.id, status='RUNNING', message=f'Started by master job "{job_name}"')
            db.session.add(child_log)
            db.session.commit()
            child_log_id = child_log.id
            ctl.add_child(child_log_id)
            with lock:
                events.append(f'{tag} START {name}')
            try:
                res = execute_job_sync(child.id, child_log_id, runtime_context, _stack=stack)
            except Exception as e:
                res = {'status': 'FAILED', 'rows_processed': 0, 'logs': [str(e)]}
                child_log.status = 'FAILED'
                child_log.message = f'Execution error: {e}'
                child_log.completed_at = datetime.utcnow()
                child.status = 'FAILED'
                db.session.commit()
            finally:
                ctl.remove_child(child_log_id)
            with lock:
                events.append(f"{tag} END   {name} => {res.get('status')} ({res.get('rows_processed', 0)} rows)")
            out = dict(res)
            out['name'] = name
            return out

    def flush(total_rows):
        with lock:
            new, events[:] = list(events), []
        lines.extend(new)
        log.message = '\n'.join(lines)
        log.rows_processed = total_rows
        db.session.commit()

    lines.append(f'Parallel mode: up to {max_parallel} job(s) at the same time, the rest wait in the queue')
    total_rows, failed, announced = 0, 0, False
    pool = ThreadPoolExecutor(max_workers=max_parallel, thread_name_prefix='aos-master')
    futures = {pool.submit(worker, i, ch): (i, ch) for i, ch in enumerate(children, start=1)}
    pending = set(futures)
    try:
        flush(0)
        while pending:
            done, pending = wait(pending, timeout=1.0, return_when=FIRST_COMPLETED)
            for fut in done:
                i, ch = futures[fut]
                try:
                    res = fut.result()
                except Exception as e:                       # worker crashed outside execute_job_sync
                    res = {'status': 'FAILED', 'rows_processed': 0, 'name': '?'}
                    with lock:
                        events.append(f'[{i}/{n}] FAILED: {e}')
                total_rows += int(res.get('rows_processed') or 0)
                status = res.get('status')
                if status in ('CANCELLED', 'STOPPED'):
                    continue
                if status != 'SUCCESS':
                    failed += 1
                    if not ch.get('continue_on_error') and not announced:
                        announced = True
                        abort.set()
                        with lock:
                            events.append(f'Stopping: job "{res.get("name")}" failed - jobs still waiting are cancelled.')
            flush(total_rows)
    finally:
        pool.shutdown(wait=True)
        flush(total_rows)
    return total_rows, failed, ctl.stopped


def _execute_master(job, log, runtime_context, stack):
    """
    Master job (Talend tRunJob style): run the child jobs one after another, or in parallel.
    config.children  = [{job_id, enabled, continue_on_error}]
    config.execution = {mode: 'sequential' | 'parallel', max_parallel: N}
    """
    import sys, time as _time
    server_mod = sys.modules.get('server') or sys.modules.get('__main__')
    db, Job, JobLog = server_mod.db, server_mod.Job, server_mod.JobLog

    children = [c for c in ((job.config or {}).get('children') or []) if c.get('enabled', True)]
    execution = (job.config or {}).get('execution') or {}
    parallel = execution.get('mode') == 'parallel' and len(children) > 1
    try:
        max_parallel = max(1, int(execution.get('max_parallel') or 3))
    except (TypeError, ValueError):
        max_parallel = 3
    job_id, job_name, project_id = job.id, job.name, job.project_id   # plain values: worker threads must not use the ORM object
    lines = [f'Master job "{job.name}" - {len(children)} job(s) ' + ('in parallel' if parallel else 'in order')]
    total_rows, failed, stopped = 0, 0, False
    started = _time.time()
    started_at = datetime.utcnow().isoformat()
    ctl = _MasterControl()
    _ACTIVE_JOBS[log.id] = ctl
    stack = tuple(stack) + (job.id,)

    def publish(extra=''):
        log.message = '\n'.join(lines) + (('\n' + extra) if extra else '')
        log.rows_processed = total_rows
        db.session.commit()

    publish()
    try:
        sequence = children
        if parallel:
            total_rows, failed, stopped = _run_children_parallel(
                job_id, job_name, project_id, children, runtime_context, stack, ctl,
                max_parallel, lines, log, db)
            sequence = []                      # nothing left for the one-after-another loop
        for i, ch in enumerate(sequence, start=1):
            if ctl.stopped:
                stopped = True
                break
            child = Job.query.filter_by(id=ch.get('job_id'), project_id=job.project_id).first()
            if not child:
                lines.append(f'[{i}/{len(children)}] SKIP: job not found (deleted?)')
                failed += 1
                if not ch.get('continue_on_error'):
                    lines.append('Stopping: a job of the master is missing.')
                    break
                continue
            if child.id in stack:
                lines.append(f'[{i}/{len(children)}] FAILED {child.name}: circular master job reference')
                failed += 1
                break

            lines.append(f'[{i}/{len(children)}] START {child.name}')
            child_log = JobLog(job_id=child.id, status='RUNNING',
                               message=f'Started by master job "{job.name}"')
            db.session.add(child_log)
            db.session.commit()
            ctl.child_log_id = child_log.id
            base = list(lines)

            def mirror(text, base=base):
                log.message = '\n'.join(base) + '\n' + (text or '')

            try:
                res = execute_job_sync(child.id, child_log.id, runtime_context, _stack=stack, _mirror=mirror)
            except Exception as e:
                res = {'status': 'FAILED', 'rows_processed': 0, 'logs': [str(e)]}
                child_log.status = 'FAILED'
                child_log.message = f'Execution error: {e}'
                child_log.completed_at = datetime.utcnow()
                child.status = 'FAILED'
            ctl.child_log_id = None
            total_rows += int(res.get('rows_processed') or 0)
            lines.append(f"[{i}/{len(children)}] END   {child.name} => {res.get('status')} "
                         f"({res.get('rows_processed', 0)} rows)")
            publish()
            if res.get('status') == 'STOPPED' or ctl.stopped:
                stopped = True
                break
            if res.get('status') != 'SUCCESS':
                failed += 1
                if not ch.get('continue_on_error'):
                    lines.append(f'Stopping: job "{child.name}" failed.')
                    break
    finally:
        _ACTIVE_JOBS.pop(log.id, None)

    status = 'STOPPED' if stopped else ('FAILED' if failed else 'SUCCESS')
    lines.append(f'Master job finished: {status}')
    duration = _time.time() - started
    log_path = etl_features.write_job_log_file(
        job_name, job_id, status, total_rows, started_at, datetime.utcnow().isoformat(),
        [f"[{started_at}] [{'ERROR' if ('FAILED' in l or 'Stopping' in l or 'SKIP' in l) else 'INFO'}] {l}" for l in lines],
        [], job.config or {}, log_id=log.id)
    if log_path:
        lines.append(f'Log file: {log_path}')
    log.status = status
    log.rows_processed = total_rows
    log.duration_seconds = duration
    log.completed_at = datetime.utcnow()
    log.message = '\n'.join(lines)
    job.status = 'COMPLETED' if status == 'SUCCESS' else ('STOPPED' if status == 'STOPPED' else 'FAILED')
    db.session.commit()
    return {'status': status, 'rows_processed': total_rows, 'duration_seconds': duration, 'logs': lines}


def execute_job_sync(job_id, log_id=None, runtime_context=None, _stack=(), _mirror=None):
    """Execute a single job synchronously and update its execution log."""
    import sys
    server_mod = sys.modules.get('server') or sys.modules.get('__main__')
    db = server_mod.db
    Job = server_mod.Job
    JobLog = server_mod.JobLog
    DBConnection = server_mod.DBConnection
    from etl_engine import ETLJob, ConnectionConfig

    job = Job.query.filter_by(id=job_id).first()
    if not job:
        raise ValueError(f"Job not found: {job_id}")

    if log_id:
        log = JobLog.query.filter_by(id=log_id).first()
    else:
        log = JobLog(job_id=job_id, status='RUNNING', message='Scheduled package execution started')
        db.session.add(log)
        db.session.commit()

    if not log:
        raise ValueError(f"Execution log not found: {log_id}")

    if job.job_type == 'master':
        return _execute_master(job, log, runtime_context, _stack)

    source_conn = job.source_connection
    target_conn = job.target_connection

    # Connections must belong to the owner of the job's project (never run with another user's credentials)
    owner_id = job.project.user_id if job.project is not None else None
    if source_conn is not None and source_conn.user_id != owner_id:
        source_conn = None
    if target_conn is not None and target_conn.user_id != owner_id:
        target_conn = None

    if not source_conn or not target_conn:
        log.status = 'FAILED'
        log.message = 'Missing source or target connection'
        log.completed_at = datetime.utcnow()
        job.status = 'FAILED'
        db.session.commit()
        return {'status': 'FAILED', 'rows_processed': 0, 'duration_seconds': 0, 'logs': [log.message]}

    merged_config = dict(job.config or {})
    existing_context = dict(merged_config.get('context') or {})
    if runtime_context:
        existing_context.update(runtime_context)
    if 'Time_Zone' not in existing_context and not any(k.lower() in ('time_zone', 'timezone') for k in existing_context):
        existing_context['Time_Zone'] = 3
    if 'Full_Load' not in existing_context and not any(k.lower() in ('full_load', 'fullload') for k in existing_context):
        existing_context['Full_Load'] = 2
    merged_config['context'] = existing_context
    merged_config['_job_name'] = job.name      # used for the log file names
    merged_config['_log_id'] = log.id

    # A visual tJoin may have extra source nodes. Resolve their connection IDs
    # at execution time so no connection credentials are written into job.config.
    additional_sources = []
    visual_nodes = ((merged_config.get('visual_layout') or {}).get('nodes') or [])
    primary_source_id = next((node.get('id') for node in visual_nodes if node.get('type') == 'source'), None)
    for node in visual_nodes:
        if node.get('type') != 'source' or node.get('id') == primary_source_id:
            continue
        node_config = node.get('config') or {}
        connection_id = node_config.get('connection_id')
        connection = DBConnection.query.filter_by(id=connection_id, user_id=owner_id).first() if connection_id else None
        if not connection:
            continue
        additional_sources.append({
            'node_id': node.get('id'),
            'table': node_config.get('table') or '',
            'query': node_config.get('query') or '',
            'connection': ConnectionConfig(
                db_type=connection.db_type, host=connection.host, port=connection.port,
                database=connection.database, username=connection.username,
                password=connection.password, schema=connection.schema,
                ssl_enabled=connection.ssl_enabled
            )
        })

    etl_job = ETLJob(
        job_id=job_id,
        source_config=ConnectionConfig(
            db_type=source_conn.db_type,
            host=source_conn.host,
            port=source_conn.port,
            database=source_conn.database,
            username=source_conn.username,
            password=source_conn.password,
            schema=source_conn.schema,
            ssl_enabled=source_conn.ssl_enabled
        ),
        target_config=ConnectionConfig(
            db_type=target_conn.db_type,
            host=target_conn.host,
            port=target_conn.port,
            database=target_conn.database,
            username=target_conn.username,
            password=target_conn.password,
            schema=target_conn.schema,
            ssl_enabled=target_conn.ssl_enabled
        ),
        config=merged_config,
        additional_sources=additional_sources
    )

    # Live progress: push log lines / row counts to the JobLog while the job runs
    import re as _re, time as _time
    _last = {'t': 0.0}

    def _live(job_obj, message):
        m = (_re.search(r'Committed (\d+)/\d+ rows', message)
             or _re.search(r'Rows extracted: (\d+)', message))
        now = _time.time()
        # push every line: a job writes only a few dozen, and a dropped line leaves the screen on an old step
        _last['t'] = now
        if m:
            log.rows_processed = int(m.group(1))
        log.message = '\n'.join(job_obj.logs)
        if _mirror:
            _mirror(log.message)   # show the child's live output in the master's log
        db.session.commit()

    # connections used by tProcedure / tSQLExec steps
    step_conns = {}
    for _step in (merged_config.get('steps') or []):
        _cid = _step.get('connection_id')
        if _cid and _cid not in step_conns:
            _c = DBConnection.query.filter_by(id=_cid, user_id=owner_id).first()
            if _c:
                step_conns[_cid] = ConnectionConfig(
                    db_type=_c.db_type, host=_c.host, port=_c.port, database=_c.database,
                    username=_c.username, password=_c.password, schema=_c.schema,
                    ssl_enabled=_c.ssl_enabled)
    etl_job.step_connections = step_conns

    etl_job.on_log = _live

    _rows_t = {'t': 0.0}

    def _live_rows(n):
        now = _time.time()
        if now - _rows_t['t'] < 1.0:
            return
        _rows_t['t'] = now
        log.rows_processed = n
        db.session.commit()

    etl_job.on_rows = _live_rows

    _ACTIVE_JOBS[log.id] = etl_job
    try:
        result = etl_job.run()
    finally:
        _ACTIVE_JOBS.pop(log.id, None)
    log.status = result['status']
    log.rows_processed = result['rows_processed']
    log.duration_seconds = result['duration_seconds']
    log.completed_at = datetime.utcnow()
    log.message = '\n'.join(result['logs'])
    job.status = 'COMPLETED' if result['status'] == 'SUCCESS' else ('STOPPED' if result['status'] == 'STOPPED' else 'FAILED')
    db.session.commit()
    return result


def _owned_job(job_id):
    """The job, or 404 unless its project belongs to the current user."""
    from server import Job, Project
    job = Job.query.filter_by(id=job_id).first_or_404()
    Project.query.filter_by(id=job.project_id, user_id=current_user.id).first_or_404()
    return job


@jobs_bp.route('/logs/<log_id>', methods=['GET'])
@login_required
def get_log_by_id(log_id):
    """Get single log status and message by log_id"""
    import sys
    server_mod = sys.modules.get('server') or sys.modules.get('__main__')
    JobLog = server_mod.JobLog
    log = JobLog.query.filter_by(id=log_id).first_or_404()
    _owned_job(log.job_id)
    return jsonify(log.to_dict()), 200


@jobs_bp.route('/<job_id>/latest-log', methods=['GET'])
@login_required
def get_job_latest_log(job_id):
    """Get latest log for a job"""
    import sys
    server_mod = sys.modules.get('server') or sys.modules.get('__main__')
    JobLog = server_mod.JobLog
    _owned_job(job_id)
    log = JobLog.query.filter_by(job_id=job_id).order_by(JobLog.started_at.desc()).first()
    if not log:
        return jsonify({'error': 'No execution logs found for this job'}), 404
    return jsonify(log.to_dict()), 200


@jobs_bp.route('/<job_id>/stop', methods=['POST'])
@login_required
def stop_job(job_id):
    """Stop a running job"""
    from server import db, Job, JobLog
    
    job = Job.query.filter_by(id=job_id).first_or_404()
    from server import Project
    project = Project.query.filter_by(id=job.project_id, user_id=current_user.id).first_or_404()
    
    # Every RUNNING log of this job (newest first): stop real workers, close orphans
    running_logs = JobLog.query.filter_by(
        job_id=job_id,
        status='RUNNING'
    ).order_by(JobLog.started_at.desc()).all()

    requested = None
    for rl in running_logs:
        worker = _ACTIVE_JOBS.get(rl.id)
        if worker is not None:
            # Real stop: the worker thread interrupts its DB call and sets STOPPED itself
            worker.request_stop()
            requested = requested or rl.id
        else:
            # Orphan RUNNING log (the app was closed mid-run): just close it
            rl.status = 'STOPPED'
            rl.message = (rl.message or '') + '\nJob stopped (no active worker)'
            rl.completed_at = datetime.utcnow()
    if running_logs:
        db.session.commit()
        if requested:
            return jsonify({'message': 'Stop requested', 'log_id': requested}), 202
        return jsonify({'message': 'Job stopped'}), 200

    return jsonify({'error': 'No running job found'}), 404


@jobs_bp.route('/<job_id>/logs', methods=['GET'])
@login_required
def get_job_logs(job_id):
    """Get detailed logs for a job"""
    from server import Job, JobLog
    
    job = Job.query.filter_by(id=job_id).first_or_404()
    from server import Project
    project = Project.query.filter_by(id=job.project_id, user_id=current_user.id).first_or_404()
    
    # Get pagination parameters
    page = request.args.get('page', 1, type=int)
    per_page = request.args.get('per_page', 20, type=int)
    status = request.args.get('status', None)
    
    query = JobLog.query.filter_by(job_id=job_id)
    
    if status:
        query = query.filter_by(status=status)
    
    logs = query.order_by(JobLog.started_at.desc()).paginate(
        page=page,
        per_page=per_page
    )
    
    return jsonify({
        'total': logs.total,
        'pages': logs.pages,
        'current_page': page,
        'logs': [log.to_dict() for log in logs.items]
    }), 200


@jobs_bp.route('/<job_id>/schedule', methods=['POST'])
@login_required
def schedule_job(job_id):
    """Schedule a job for recurring execution"""
    from server import db, Job
    from datetime import datetime
    
    job = Job.query.filter_by(id=job_id).first_or_404()
    from server import Project
    project = Project.query.filter_by(id=job.project_id, user_id=current_user.id).first_or_404()
    
    data = request.get_json(silent=True) or {}

    # Save schedule config (assign a NEW dict: in-place changes of a JSON column are not saved)
    cfg = dict(job.config or {})
    cfg['schedule'] = {
        'enabled': data.get('enabled', False),
        'frequency': data.get('frequency', 'daily'),  # daily, weekly, monthly, hourly
        'time': data.get('time', '00:00'),
        'timezone': data.get('timezone', 'UTC'),
        'days': data.get('days', []),  # for weekly
        'next_run': data.get('next_run')
    }
    job.config = cfg

    db.session.commit()

    return jsonify({
        'message': 'Schedule saved',
        'schedule': cfg['schedule']
    }), 200


@jobs_bp.route('/<job_id>/data-preview', methods=['POST'])
@login_required
def preview_job_data(job_id):
    """Preview data that will be processed"""
    from server import Job
    import psycopg2
    
    job = Job.query.filter_by(id=job_id).first_or_404()
    from server import Project
    project = Project.query.filter_by(id=job.project_id, user_id=current_user.id).first_or_404()
    
    try:
        source_conn = job.source_connection
        if not source_conn:
            return jsonify({'error': 'Source connection not configured'}), 400
        
        # Get preview size
        try:
            limit = max(1, min(int((request.get_json(silent=True) or {}).get('limit', 100)), 1000))
        except (TypeError, ValueError):
            return jsonify({'error': 'limit must be an integer'}), 400
        
        from server import connect_source
        from etl_engine import resolve_context_variables
        
        conn = connect_source(source_conn)
        source_table = job.config.get('source_table')
        query = job.config.get('source_query')
        context = job.config.get('context') or {}

        if query:
            base_sql = resolve_context_variables(query, context)
            if source_conn.db_type == 'oracle':
                sql_query = f"SELECT * FROM ({base_sql}) WHERE ROWNUM <= {limit}"
            elif source_conn.db_type in ('mysql', 'mariadb'):
                sql_query = f"SELECT * FROM ({base_sql}) AS preview LIMIT {limit}"
            else:
                sql_query = f"SELECT * FROM ({base_sql}) AS preview LIMIT {limit}"
        elif source_table:
            base_table = resolve_context_variables(source_table, context)
            if source_conn.db_type == 'oracle':
                sql_query = f"SELECT * FROM {base_table} WHERE ROWNUM <= {limit}"
            else:
                sql_query = f"SELECT * FROM {base_table} LIMIT {limit}"
        else:
            return jsonify({'error': 'No source table or query configured'}), 400

        df = pd.read_sql(sql_query, conn)
        conn.close()
        
        return jsonify({
            'data': df.to_dict(orient='records'),
            'columns': list(df.columns),
            'row_count': len(df),
            'total_columns': len(df.columns)
        }), 200
    
    except Exception as e:
        logger.error(f"Preview error: {str(e)}")
        return jsonify({'error': str(e)}), 500


@jobs_bp.route('/statistics', methods=['GET'])
@login_required
def get_job_statistics():
    """Get job execution statistics for user"""
    from server import db, Job, JobLog, Project
    from sqlalchemy import func

    # Only the current user's jobs
    owned = db.session.query(Job.id).join(Project, Job.project_id == Project.id).filter(Project.user_id == current_user.id)
    mine = JobLog.job_id.in_(owned)

    total_jobs = owned.count()

    # Successful executions
    successful = JobLog.query.filter(mine, JobLog.status == 'SUCCESS').count()
    failed = JobLog.query.filter(mine, JobLog.status == 'FAILED').count()

    # Average execution time
    avg_time = db.session.query(func.avg(JobLog.duration_seconds)).filter(mine).scalar() or 0

    # Last 7 days stats
    seven_days_ago = datetime.utcnow() - timedelta(days=7)
    recent_logs = JobLog.query.filter(mine, JobLog.started_at >= seven_days_ago).all()
    
    return jsonify({
        'total_jobs': total_jobs,
        'successful_executions': successful,
        'failed_executions': failed,
        'average_duration': round(float(avg_time), 2),
        'last_7_days': {
            'executions': len(recent_logs),
            'success_rate': (
                sum(1 for l in recent_logs if l.status == 'SUCCESS') / len(recent_logs) * 100
                if recent_logs else 0
            )
        }
    }), 200


@jobs_bp.route('/<job_id>/export-logs', methods=['GET'])
@login_required
def export_job_logs(job_id):
    """Export job logs as CSV"""
    from server import Job, JobLog
    from io import StringIO
    
    job = Job.query.filter_by(id=job_id).first_or_404()
    from server import Project
    project = Project.query.filter_by(id=job.project_id, user_id=current_user.id).first_or_404()
    
    logs = JobLog.query.filter_by(job_id=job_id).all()
    
    # Create CSV
    import csv
    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(['ID', 'Status', 'Message', 'Rows Processed', 'Duration (s)', 'Started At', 'Completed At'])

    def _safe(v):
        v = '' if v is None else str(v)
        return "'" + v if v[:1] in ('=', '+', '-', '@') else v   # no spreadsheet formula injection

    for log in logs:
        writer.writerow([_safe(x) for x in (log.id, log.status, log.message, log.rows_processed,
                                            log.duration_seconds, log.started_at, log.completed_at)])

    from flask import send_file, make_response
    response = make_response(output.getvalue())
    response.headers['Content-Disposition'] = f'attachment; filename=job_{job_id}_logs.csv'
    response.headers['Content-Type'] = 'text/csv'
    
    return response


@jobs_bp.route('/<job_id>/validate', methods=['POST'])
@login_required
def validate_job_config(job_id):
    """Validate job configuration before execution"""
    from server import Job
    
    job = Job.query.filter_by(id=job_id).first_or_404()
    from server import Project
    project = Project.query.filter_by(id=job.project_id, user_id=current_user.id).first_or_404()
    
    errors = []
    warnings = []
    
    # Check connections
    if not job.source_connection:
        errors.append('Source connection not configured')
    else:
        if not _test_connection(job.source_connection):
            errors.append('Source connection test failed')
    
    if not job.target_connection:
        errors.append('Target connection not configured')
    else:
        if not _test_connection(job.target_connection):
            errors.append('Target connection test failed')
    
    # Check source table/query
    if not job.config.get('source_table') and not job.config.get('source_query'):
        errors.append('Source table or query not specified')
    
    # Check target table
    if not job.config.get('target_table'):
        errors.append('Target table not specified')
    
    # Warnings for performance
    if job.config.get('remove_duplicates'):
        warnings.append('Duplicate removal will increase execution time')
    
    if len(job.config.get('filters', [])) > 10:
        warnings.append('Large number of filters may impact performance')
    
    return jsonify({
        'valid': len(errors) == 0,
        'errors': errors,
        'warnings': warnings
    }), 200


def _test_connection(connection):
    """Test a database connection"""
    try:
        if connection.db_type == 'postgres':
            conn = psycopg2.connect(
                host=connection.host,
                port=connection.port,
                database=connection.database,
                user=connection.username,
                password=connection.password,
                sslmode='require' if connection.ssl_enabled else 'prefer',
                connect_timeout=5
            )
            conn.close()
        return True
    except:
        return False
