"""
Project tools for AOS Data Studio:

  * Import   - Talend project (zip of the project folder / Export Items archive)
               or an AOS backup (single project or whole workspace)
  * Export   - project backup zip (project + connections + jobs), or all projects
  * Build    - Talend-style runnable package (package.json + .bat) for one job
               or a whole project queue, runnable from Windows Task Scheduler
  * Schedule - create / delete the Windows scheduled task for a build
"""

import io
import json
import os
import re
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from flask import Blueprint, request, jsonify, send_file
from flask_login import login_required, current_user

tools_bp = Blueprint('project_tools', __name__)

BACKUP_FORMAT = 'aos-project-backup'
WORKSPACE_FORMAT = 'aos-workspace-backup'
BACKUP_VERSION = 2


def _srv():
    return sys.modules.get('server') or sys.modules.get('__main__')


def _slug(value):
    s = re.sub(r'[^A-Za-z0-9]+', '_', (value or '').strip()).strip('_').lower()
    return s or 'aos'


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


def _bat_safe(text):
    """Text that is safe inside a .bat comment line: no line breaks and no cmd metacharacters
    (a project/job name with a newline would otherwise start a new, executable batch line)."""
    return re.sub(r'[\x00-\x1f\x7f&|<>^%"]+', ' ', str(text or '')).strip()


def _app_home():
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def _builds_dir():
    # Installed exe: Program Files may be read-only and is wiped on update, so
    # write packages next to the app data (%APPDATA%\AOS ETL Studio\builds).
    if getattr(sys, 'frozen', False):
        base = os.path.join(os.getenv('APPDATA') or os.path.expanduser('~'), 'AOS ETL Studio')
    else:
        base = _app_home()
    d = os.path.join(base, 'builds')
    os.makedirs(d, exist_ok=True)
    return d


# ======================================================================
# Connections: matching / creation
# ======================================================================

def _find_connection(spec):
    srv = _srv()
    q = srv.DBConnection.query.filter_by(
        user_id=current_user.id, db_type=spec['db_type'], host=spec.get('host') or '',
        port=int(spec.get('port') or 0), database=spec.get('database') or '',
        username=spec.get('username') or '')
    schema = spec.get('schema') or ''
    for c in q.all():
        if (c.schema or '') == schema:
            return c
    return None


def _get_or_create_connection(spec, stats):
    """Reuse an identical connection of the current user, else create one."""
    srv = _srv()
    existing = _find_connection(spec)
    if existing:
        if not existing.password and spec.get('password'):
            existing.password = spec['password']
        stats['reused'].append(existing.name)
        if existing.password:
            stats['warnings'].append(f'Imported jobs now use your saved connection "{existing.name}" '
                                     f'(with its stored password). Review their SQL before running them.')
        return existing
    base = spec.get('name') or f"{spec['db_type']}_{spec.get('host')}"
    name, n = base, 2
    taken = {c.name for c in srv.DBConnection.query.filter_by(user_id=current_user.id).all()}
    while name in taken:
        name = f'{base}_{n}'
        n += 1
    conn = srv.DBConnection(
        user_id=current_user.id, name=name, db_type=spec['db_type'],
        host=spec.get('host') or '', port=int(spec.get('port') or 0),
        database=spec.get('database') or '', username=spec.get('username') or '',
        password=spec.get('password') or '', schema=spec.get('schema') or '',
        ssl_enabled=bool(spec.get('ssl_enabled', False)))
    srv.db.session.add(conn)
    srv.db.session.flush()
    stats['created'].append(conn.name)
    if not conn.password:
        stats['needs_password'].append(conn.name)
    return conn


def _unique_project_name(name):
    srv = _srv()
    taken = {p.name for p in srv.Project.query.filter_by(user_id=current_user.id).all()}
    if name not in taken:
        return name
    n = 2
    while f'{name} ({n})' in taken:
        n += 1
    return f'{name} ({n})'


# ======================================================================
# Import
# ======================================================================

def _read_aos_backup(z):
    """Return {'project':..., 'connections': [...], 'jobs': [...]} from a backup zip."""
    names = z.namelist()
    # tolerate a single top-level folder
    prefix = ''
    if 'project.json' not in names:
        cand = [n for n in names if n.endswith('/project.json') and n.count('/') == 1]
        if cand:
            prefix = cand[0][:-len('project.json')]
    project = json.loads(z.read(prefix + 'project.json').decode('utf-8'))
    connections = []
    if prefix + 'connections.json' in names:
        connections = json.loads(z.read(prefix + 'connections.json').decode('utf-8'))
    jobs = []
    for n in sorted(names):
        if n.startswith(prefix + 'jobs/') and n.endswith('.json'):
            jobs.append(json.loads(z.read(n).decode('utf-8')))
    return {'project': project, 'connections': connections, 'jobs': jobs}


def _extra_connection_ids(config):
    """Connection ids a job config refers to besides source/target: join sources and steps."""
    cfg = config or {}
    ids = set()
    for n in ((cfg.get('visual_layout') or {}).get('nodes') or []):
        cid = (n.get('config') or {}).get('connection_id')
        if cid:
            ids.add(cid)
    for st in (cfg.get('steps') or []):
        if st.get('connection_id'):
            ids.add(st['connection_id'])
    return ids


def _remap_config_connections(cfg, conn_map):
    """After a restore the connection ids are new: fix the ones stored inside the job config."""
    if not isinstance(cfg, dict):
        return cfg
    for n in ((cfg.get('visual_layout') or {}).get('nodes') or []):
        c = n.get('config') or {}
        if c.get('connection_id') in conn_map:
            c['connection_id'] = conn_map[c['connection_id']]
    for st in (cfg.get('steps') or []):
        if st.get('connection_id') in conn_map:
            st['connection_id'] = conn_map[st['connection_id']]
    return cfg


JOB_META_KEYS = ('id', 'name', 'description', 'job_type', 'created_at',
                 'source_connection_id', 'target_connection_id', 'status')


def _unique_job_name(project_id, name, taken):
    """Name not used by another job of the project (adds ' (2)', ' (3)'...)."""
    if name not in taken:
        taken.add(name)
        return name
    n = 2
    while f'{name} ({n})' in taken:
        n += 1
    taken.add(f'{name} ({n})')
    return f'{name} ({n})'


def _restore_backup(data, stats, target_project=None):
    """Restore a backup as a NEW project, or add its jobs to `target_project`."""
    srv = _srv()
    meta = data['project']
    conn_map = {}
    for c in data['connections']:
        try:
            conn_map[c.get('id')] = _get_or_create_connection(c, stats).id
        except Exception as e:
            stats['warnings'].append(f'connection "{c.get("name")}" skipped: {e}')

    if target_project is not None:
        project = target_project
        taken = {j.name for j in srv.Job.query.filter_by(project_id=project.id).all()}
    else:
        project = srv.Project(
            user_id=current_user.id,
            name=_unique_project_name(meta.get('name') or 'Imported Project'),
            description=meta.get('description', ''),
            version=meta.get('version', '1.0.0'))
        srv.db.session.add(project)
        srv.db.session.flush()
        taken = set()

    names = []
    created = []          # (old_id, new Job)
    for j in data['jobs']:
        if 'config' in j and isinstance(j['config'], dict):
            cfg = j['config']                      # v2 format
        else:                                      # legacy: flat config
            cfg = {k: v for k, v in j.items() if k not in JOB_META_KEYS}
        cfg = _remap_config_connections(cfg, conn_map)
        job = srv.Job(
            project_id=project.id, name=_unique_job_name(project.id, j.get('name', 'Imported job'), taken),
            description=j.get('description', ''), job_type=j.get('job_type', 'etl'),
            source_connection_id=conn_map.get(j.get('source_connection_id')),
            target_connection_id=conn_map.get(j.get('target_connection_id')),
            config=cfg)
        srv.db.session.add(job)
        names.append(job.name)
        created.append((j.get('id'), job))

    # master jobs: children point to the NEW job ids
    srv.db.session.flush()
    id_map = {old: job.id for old, job in created if old}
    for _, job in created:
        if job.job_type != 'master':
            continue
        cfg = dict(job.config or {})
        kept = []
        for ch in (cfg.get('children') or []):
            if ch.get('job_id') in id_map:
                kept.append({**ch, 'job_id': id_map[ch['job_id']]})
            else:
                stats['warnings'].append(f'master job "{job.name}": a child job was not in the export and was dropped')
        cfg['children'] = kept
        job.config = cfg
    return project, names


def _restore_talend(path, filename, forced_name, stats, target_project=None):
    import talend_import
    srv = _srv()
    result = talend_import.import_talend(path, project_name=forced_name)
    if not result['jobs']:
        detail = '; '.join(f"{s['name']}: {s['reason']}" for s in result['skipped'][:5])
        raise ValueError('No importable jobs were found. ' + (detail or 'Is this a Talend project?'))

    key_to_conn = {}
    for c in result['connections']:
        key_to_conn[c['key']] = _get_or_create_connection(c, stats)

    if target_project is not None:
        project = target_project
        taken = {x.name for x in srv.Job.query.filter_by(project_id=project.id).all()}
    else:
        project = srv.Project(
            user_id=current_user.id, name=_unique_project_name(result['project_name']),
            description='Imported from Talend')
        srv.db.session.add(project)
        srv.db.session.flush()
        taken = set()

    names = []
    new_jobs = []
    for j in result['jobs']:
        for st in (j['config'].get('steps') or []):
            ck = st.pop('connection_key', None)
            if ck in key_to_conn:
                st['connection_id'] = key_to_conn[ck].id
        job = srv.Job(
            project_id=project.id, name=_unique_job_name(project.id, j['name'], taken),
            description=j['description'],
            job_type='etl',
            source_connection_id=key_to_conn[j['source_key']].id,
            target_connection_id=key_to_conn[j['target_key']].id,
            config=j['config'])
        srv.db.session.add(job)
        new_jobs.append(job)
        names.append(job.name)
        for w in j['warnings']:
            stats['warnings'].append(f"[{j['name']}] {w}")
    srv.db.session.flush()

    # tRunJob orchestration -> master jobs. Normal jobs exist now; masters are created in
    # dependency order so a master that runs another master can point at its id.
    by_talend = {}
    for job in new_jobs:          # only the jobs of THIS import (the target project may hold others)
        tj = (job.config or {}).get('talend_job')
        if tj:
            by_talend.setdefault(tj, []).append(job)
    for lst in by_talend.values():
        lst.sort(key=lambda x: (x.config or {}).get('queue_order', 0))
    pending = {m['name']: m for m in result.get('masters', [])}
    created = {}      # master talend name -> Job
    while pending:
        progress = False
        for mname, m in list(pending.items()):
            deps = [c['job'] for c in m['children'] if c['job'] in pending and c['job'] != mname]
            if deps:
                continue
            children = []
            for c in m['children']:
                targets = by_talend.get(c['job']) or ([created[c['job']]] if c['job'] in created else [])
                if not targets:
                    stats['warnings'].append(
                        f"[{mname}] tRunJob child \"{c['job'] or '(dynamic job name)'}\" was not found in the project; skipped.")
                    continue
                for t in targets:
                    children.append({'job_id': t.id, 'enabled': True,
                                     'continue_on_error': bool(c['continue_on_error'])})
            del pending[mname]
            progress = True
            if not children:
                stats['skipped'].append({'name': mname, 'reason': 'master job has no resolvable child jobs'})
                continue
            mjob = srv.Job(
                project_id=project.id, name=_unique_job_name(project.id, mname, taken),
                description=m['description'], job_type='master',
                config={'children': children, 'execution': {'mode': 'sequential', 'max_parallel': 1},
                        'imported_from': 'talend', 'talend_job': mname})
            srv.db.session.add(mjob)
            srv.db.session.flush()
            created[mname] = mjob
            names.append(mjob.name)
        if not progress:     # circular tRunJob references
            for mname in pending:
                stats['skipped'].append({'name': mname, 'reason': 'circular tRunJob reference'})
            break

    stats['warnings'].extend(result['warnings'])
    stats['skipped'].extend(result['skipped'])
    return project, names


@tools_bp.route('/api/projects/import', methods=['POST'])
@login_required
def import_project():
    """Import a Talend project or an AOS backup (project / workspace)."""
    import tempfile
    import talend_import
    from werkzeug.utils import secure_filename

    folder_files = request.files.getlist('files')
    folder_paths = request.form.getlist('paths')
    upload = request.files.get('file')
    if not upload and not folder_files:
        return jsonify({'error': 'No file uploaded'}), 400
    if folder_files:
        if len(folder_files) > 5000:
            return jsonify({'error': 'The folder has too many files.'}), 400
        filename = 'project'
    else:
        filename = secure_filename(upload.filename or 'import.zip') or 'import.zip'
    forced_name = (request.form.get('name') or '').strip() or None
    srv = _srv()
    # Optional: add the imported jobs to an existing project instead of creating a new one.
    target_project = None
    target_id = (request.form.get('project_id') or '').strip()
    if target_id:
        target_project = srv.Project.query.filter_by(id=target_id, user_id=current_user.id).first()
        if not target_project:
            return jsonify({'error': 'Target project not found'}), 404

    tmpdir = tempfile.mkdtemp(prefix='aos_import_')
    path = os.path.join(tmpdir, filename)
    if folder_files:
        # a whole Talend project folder: rebuild it on disk (relative paths only, no escaping the folder)
        base = Path(path)
        base.mkdir(parents=True, exist_ok=True)
        root_dir = base.resolve()
        for i, f in enumerate(folder_files):
            rel = (folder_paths[i] if i < len(folder_paths) else f.filename or '').replace('\\', '/')
            parts = [x for x in rel.split('/') if x not in ('', '.', '..')]
            if not parts:
                continue
            target = (root_dir / Path(*parts)).resolve()
            if not target.is_relative_to(root_dir):
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            f.save(str(target))
        if not talend_import.looks_like_talend(path):
            import shutil
            shutil.rmtree(tmpdir, ignore_errors=True)
            return jsonify({'error': 'No Talend jobs found in that folder (no process/*.item files). '
                                     'Choose the project folder that contains the "process" folder.'}), 400
    else:
        upload.save(path)
    stats = {'created': [], 'reused': [], 'needs_password': [], 'warnings': [], 'skipped': []}
    projects = []
    try:
        kind = 'talend'
        zf = zipfile.ZipFile(path) if zipfile.is_zipfile(path) else None
        manifest = None
        if zf:
            _check_zip(zf)
            names = zf.namelist()
            if 'manifest.json' in names:
                try:
                    manifest = json.loads(zf.read('manifest.json').decode('utf-8'))
                except Exception:
                    manifest = None
            if manifest and manifest.get('format') == WORKSPACE_FORMAT:
                kind = 'aos-workspace'
            elif 'project.json' in names or any(n.endswith('/project.json') and n.count('/') == 1 for n in names):
                if not any(n.lower().endswith('.item') for n in names):
                    kind = 'aos'
        elif filename.lower().endswith('.json'):
            kind = 'aos-json'

        if kind == 'aos-workspace':
            if target_project is not None:
                return jsonify({'error': 'A workspace backup holds several projects, so it cannot be added '
                                         'to the current project. Untick "Add the jobs to the current project".'}), 400
            for n in zf.namelist():
                if n.startswith('projects/') and n.endswith('.zip'):
                    with zipfile.ZipFile(io.BytesIO(zf.read(n))) as inner:
                        _check_zip(inner)
                        proj, names = _restore_backup(_read_aos_backup(inner), stats)
                        projects.append((proj, names))
        elif kind == 'aos':
            proj, names = _restore_backup(_read_aos_backup(zf), stats, target_project)
            projects.append((proj, names))
        elif kind == 'aos-json':
            data = json.loads(Path(path).read_text(encoding='utf-8'))
            if 'project' in data and 'jobs' in data:
                proj, names = _restore_backup({'project': data['project'],
                                               'connections': data.get('connections', []),
                                               'jobs': data['jobs']}, stats, target_project)
                projects.append((proj, names))
            else:
                return jsonify({'error': 'Unrecognised JSON file. Import a Talend project ZIP or an AOS backup.'}), 400
        else:
            if zf and not talend_import.looks_like_talend(path):
                return jsonify({'error': 'The archive is not a Talend project (no process/*.item files) '
                                         'and not an AOS backup. In Talend Studio use "Export Items" or zip the '
                                         'project folder.'}), 400
            proj, names = _restore_talend(path, filename, forced_name, stats, target_project)
            projects.append((proj, names))

        srv.db.session.commit()
    except Exception as e:
        srv.db.session.rollback()
        return jsonify({'error': f'Import failed: {e}'}), 500
    finally:
        import shutil
        shutil.rmtree(tmpdir, ignore_errors=True)

    first = projects[0][0]
    all_jobs = [n for _, names in projects for n in names]
    return jsonify({
        'source': kind,
        'project_id': first.id,
        'project_name': first.name,
        'projects': [{'id': p.id, 'name': p.name, 'job_count': len(n)} for p, n in projects],
        'imported_jobs': all_jobs,
        'job_count': len(all_jobs),
        'connections_created': stats['created'],
        'connections_reused': stats['reused'],
        'connections_need_password': stats['needs_password'],
        'skipped': stats['skipped'],
        'warnings': stats['warnings'],
    })


# ======================================================================
# Export / backup
# ======================================================================

def _conn_dict(c, include_credentials):
    return {
        'id': c.id, 'name': c.name, 'db_type': c.db_type, 'host': c.host, 'port': c.port,
        'database': c.database, 'username': c.username,
        'password': c.password if include_credentials else '',
        'schema': c.schema, 'ssl_enabled': bool(c.ssl_enabled),
    }


def _project_backup_zip(project, include_credentials, jobs=None):
    """Backup zip of a project, or of just `jobs` (a subset) of it."""
    srv = _srv()
    if jobs is None:
        jobs = srv.Job.query.filter_by(project_id=project.id).all()
    conn_ids = {j.source_connection_id for j in jobs} | {j.target_connection_id for j in jobs}
    # connections referenced by visual join nodes and by procedure/SQL steps
    for j in jobs:
        conn_ids.update(_extra_connection_ids(j.config))
    conn_ids.discard(None)
    conns = srv.DBConnection.query.filter(srv.DBConnection.id.in_(conn_ids), srv.DBConnection.user_id == project.user_id).all() if conn_ids else []

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('manifest.json', json.dumps({
            'format': BACKUP_FORMAT, 'version': BACKUP_VERSION,
            'created_at': datetime.now(timezone.utc).replace(tzinfo=None).isoformat(), 'includes_credentials': include_credentials,
            'job_count': len(jobs), 'connection_count': len(conns),
        }, indent=2))
        z.writestr('project.json', json.dumps({
            'id': project.id, 'name': project.name, 'description': project.description,
            'version': project.version, 'status': project.status,
            'created_at': project.created_at.isoformat() if project.created_at else None,
        }, indent=2, ensure_ascii=False))
        z.writestr('connections.json', json.dumps(
            [_conn_dict(c, include_credentials) for c in conns], indent=2, ensure_ascii=False))
        for i, j in enumerate(sorted(jobs, key=lambda x: (x.config or {}).get('queue_order', 9999)), 1):
            z.writestr(f'jobs/{i:03d}_{_slug(j.name)}.json', json.dumps({
                'id': j.id, 'name': j.name, 'description': j.description, 'job_type': j.job_type,
                'source_connection_id': j.source_connection_id,
                'target_connection_id': j.target_connection_id,
                'config': j.config or {},
                'created_at': j.created_at.isoformat() if j.created_at else None,
            }, indent=2, ensure_ascii=False))
    return buf.getvalue()


def _want_credentials():
    return request.args.get('include_credentials', '1').lower() not in ('0', 'false', 'no')


@tools_bp.route('/api/projects/<proj_id>/export', methods=['GET'])
@login_required
def export_project(proj_id):
    """Project-level backup (project + jobs + the connections they use)."""
    srv = _srv()
    project = srv.Project.query.filter_by(id=proj_id, user_id=current_user.id).first()
    if not project:
        return jsonify({'error': 'Project not found'}), 404
    data = _project_backup_zip(project, _want_credentials())
    ts = datetime.now(timezone.utc).replace(tzinfo=None).strftime('%Y%m%d_%H%M%S')
    return send_file(io.BytesIO(data), as_attachment=True, mimetype='application/zip',
                     download_name=f'{_slug(project.name)}_backup_{ts}.zip')


@tools_bp.route('/api/jobs/export', methods=['GET'])
@login_required
def export_jobs():
    """Export one or more jobs (?ids=a,b,c) with the connections they use, importable on another server."""
    ids = [i for i in (request.args.get('ids') or '').split(',') if i.strip()]
    if not ids:
        return jsonify({'error': 'No jobs selected'}), 400
    srv = _srv()
    jobs, project = [], None
    for jid in ids:
        job, proj = _owned_job(jid.strip())
        if not job:
            return jsonify({'error': f'Job not found: {jid}'}), 404
        if project is None:
            project = proj
        if proj.id != project.id:
            return jsonify({'error': 'Select jobs from a single project.'}), 400
        jobs.append(job)
    # a master job travels with all the jobs it runs (recursively)
    have = {j.id for j in jobs}
    todo = [j for j in jobs if j.job_type == 'master']
    while todo:
        m = todo.pop()
        for ch in ((m.config or {}).get('children') or []):
            cid = ch.get('job_id')
            if cid and cid not in have:
                child = srv.Job.query.filter_by(id=cid, project_id=project.id).first()
                if child:
                    have.add(cid)
                    jobs.append(child)
                    if child.job_type == 'master':
                        todo.append(child)
    data = _project_backup_zip(project, _want_credentials(), jobs=jobs)
    ts = datetime.now(timezone.utc).replace(tzinfo=None).strftime('%Y%m%d_%H%M%S')
    label = _slug(jobs[0].name) if len(jobs) == 1 else f'{_slug(project.name)}_{len(jobs)}_jobs'
    return send_file(io.BytesIO(data), as_attachment=True, mimetype='application/zip',
                     download_name=f'job_{label}_{ts}.zip' if len(jobs) == 1 else f'jobs_{label}_{ts}.zip')


@tools_bp.route('/api/projects/export-all', methods=['GET'])
@login_required
def export_all_projects():
    """Workspace backup: one nested project backup per project."""
    srv = _srv()
    include = _want_credentials()
    projects = srv.Project.query.filter_by(user_id=current_user.id).all()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('manifest.json', json.dumps({
            'format': WORKSPACE_FORMAT, 'version': BACKUP_VERSION,
            'created_at': datetime.now(timezone.utc).replace(tzinfo=None).isoformat(), 'includes_credentials': include,
            'projects': [p.name for p in projects],
        }, indent=2, ensure_ascii=False))
        used = set()
        for p in projects:
            slug, n = _slug(p.name), 2
            while slug in used:
                slug = f'{_slug(p.name)}_{n}'
                n += 1
            used.add(slug)
            z.writestr(f'projects/{slug}.zip', _project_backup_zip(p, include))
    ts = datetime.now(timezone.utc).replace(tzinfo=None).strftime('%Y%m%d_%H%M%S')
    return send_file(io.BytesIO(buf.getvalue()), as_attachment=True, mimetype='application/zip',
                     download_name=f'aos_workspace_backup_{ts}.zip')


# ======================================================================
# Project connections: review / update after an import
# ======================================================================
# Jobs reference a connection by id (source, target, join nodes, steps), so editing the
# connection record updates every job that uses it at once. These endpoints list the
# connections a project uses and edit them, optionally for this project only.

def _job_connection_ids(job):
    ids = {job.source_connection_id, job.target_connection_id} | _extra_connection_ids(job.config)
    ids.discard(None)
    return ids


def _repoint_job(job, old_id, new_id):
    """Replace connection `old_id` by `new_id` everywhere a job refers to it."""
    if job.source_connection_id == old_id:
        job.source_connection_id = new_id
    if job.target_connection_id == old_id:
        job.target_connection_id = new_id
    cfg = json.loads(json.dumps(job.config or {}))      # deep copy so the JSON column sees a change
    job.config = _remap_config_connections(cfg, {old_id: new_id})


def _project_for_user(proj_id):
    srv = _srv()
    return srv.Project.query.filter_by(id=proj_id, user_id=current_user.id).first()


@tools_bp.route('/api/projects/<proj_id>/connections', methods=['GET'])
@login_required
def project_connections(proj_id):
    """Connections used by the jobs of a project, with how many jobs use each one."""
    srv = _srv()
    project = _project_for_user(proj_id)
    if not project:
        return jsonify({'error': 'Project not found'}), 404
    jobs = srv.Job.query.filter_by(project_id=project.id).all()
    usage = {}                                   # connection id -> [job names]
    for j in jobs:
        for cid in _job_connection_ids(j):
            usage.setdefault(cid, []).append(j.name)
    conns = srv.DBConnection.query.filter(
        srv.DBConnection.id.in_(list(usage)), srv.DBConnection.user_id == current_user.id).all() if usage else []

    # jobs of OTHER projects that share these connections
    other = {}
    if conns:
        for j in srv.Job.query.join(srv.Project, srv.Job.project_id == srv.Project.id).filter(
                srv.Project.user_id == current_user.id, srv.Job.project_id != project.id).all():
            for cid in _job_connection_ids(j):
                if cid in usage:
                    other[cid] = other.get(cid, 0) + 1

    out = []
    for c in sorted(conns, key=lambda x: x.name.lower()):
        d = c.to_dict()
        d.update({'jobs': sorted(usage.get(c.id, [])), 'job_count': len(usage.get(c.id, [])),
                  'other_jobs': other.get(c.id, 0)})
        out.append(d)
    return jsonify({'project': {'id': project.id, 'name': project.name}, 'connections': out})


@tools_bp.route('/api/projects/<proj_id>/connections/<conn_id>', methods=['PUT'])
@login_required
def update_project_connection(proj_id, conn_id):
    """Edit a connection used by this project.

    scope = "shared"  : edit the connection itself - every job that uses it, in every project,
                        follows at once.
    scope = "project" : if other projects also use it, give THIS project its own copy and move
                        only this project's jobs to it; otherwise the same as "shared".
    skip_test = true  : save without connecting to the database first.
    """
    srv = _srv()
    project = _project_for_user(proj_id)
    if not project:
        return jsonify({'error': 'Project not found'}), 404
    conn = srv.DBConnection.query.filter_by(id=conn_id, user_id=current_user.id).first()
    jobs = srv.Job.query.filter_by(project_id=project.id).all()
    mine = [j for j in jobs if conn_id in _job_connection_ids(j)]
    if not conn or not mine:
        return jsonify({'error': 'This connection is not used by the project'}), 404

    data = request.get_json(silent=True) or {}
    scope = data.get('scope') or 'shared'
    skip_test = bool(data.get('skip_test'))

    def pick(key, current):
        v = data.get(key)
        return current if v is None else v

    try:
        port = int(pick('port', conn.port))
        if not 0 < port < 65536:
            raise ValueError
    except (TypeError, ValueError):
        return jsonify({'error': 'Port must be a number between 1 and 65535'}), 400
    host = str(pick('host', conn.host)).strip()
    if not host:
        return jsonify({'error': 'Host is required'}), 400
    fields = dict(
        name=str(pick('name', conn.name)).strip() or conn.name,
        db_type=pick('db_type', conn.db_type), host=host, port=port,
        database=str(pick('database', conn.database)).strip(),
        username=str(pick('username', conn.username)).strip(),
        schema=pick('schema', conn.schema or ''),
        ssl_enabled=bool(pick('ssl_enabled', conn.ssl_enabled)))
    new_password = data.get('password') or None          # blank = keep the stored password

    others = [j for j in srv.Job.query.join(srv.Project, srv.Job.project_id == srv.Project.id).filter(
        srv.Project.user_id == current_user.id, srv.Job.project_id != project.id).all()
        if conn_id in _job_connection_ids(j)]
    clone = scope == 'project' and bool(others)

    try:
        if clone:
            taken = {c.name for c in srv.DBConnection.query.filter_by(user_id=current_user.id).all()}
            name, n = fields['name'], 2
            while name in taken:
                name = f"{fields['name']} ({n})"
                n += 1
            fields['name'] = name
            target = srv.DBConnection(user_id=current_user.id, password=new_password or conn.password, **fields)
            srv.db.session.add(target)
            srv.db.session.flush()
        else:
            target = conn
            for k, v in fields.items():
                setattr(target, k, v)
            if new_password:
                target.password = new_password

        if not skip_test and not srv.app.config.get('TESTING'):
            ok, err = srv.test_connection(target)
            if not ok:
                srv.db.session.rollback()
                return jsonify({'error': f'Could not connect: {err}', 'can_save_anyway': True}), 400

        if clone:
            for j in mine:
                _repoint_job(j, conn_id, target.id)
        # a cached column list belongs to the old connection settings
        cache = getattr(srv, '_COLUMN_CACHE', None)
        if cache is not None:
            for key in [k for k in cache if k and k[0] in (conn_id, target.id)]:
                cache.pop(key, None)
        srv.db.session.commit()
    except Exception as e:
        srv.db.session.rollback()
        return jsonify({'error': f'Update failed: {e}'}), 500

    jobs_updated = len(mine) if clone else len(mine) + len(others)
    d = target.to_dict()
    d.update({'jobs': sorted(j.name for j in mine), 'job_count': len(mine),
              'copied': clone, 'password_set': bool(target.password)})
    return jsonify({'connection': d, 'jobs_updated': jobs_updated, 'copied': clone})


@tools_bp.route('/api/projects/<proj_id>/connections', methods=['DELETE'])
@login_required
def delete_project_connections(proj_id):
    """Delete connections used by this project (body: {"ids": [...]}).

    Jobs of this project are detached from them. A connection that jobs of ANOTHER project
    also use is skipped (reported in "skipped")."""
    srv = _srv()
    project = _project_for_user(proj_id)
    if not project:
        return jsonify({'error': 'Project not found'}), 404
    ids = set((request.get_json(silent=True) or {}).get('ids') or [])
    if not ids:
        return jsonify({'error': 'No connections selected'}), 400
    in_project = set()
    for j in srv.Job.query.filter_by(project_id=project.id).all():
        in_project |= _job_connection_ids(j)
    used_elsewhere = set()
    for j in srv.Job.query.join(srv.Project, srv.Job.project_id == srv.Project.id).filter(
            srv.Project.user_id == current_user.id, srv.Job.project_id != project.id).all():
        used_elsewhere |= _job_connection_ids(j)
    deleted, skipped = 0, []
    try:
        for c in srv.DBConnection.query.filter(
                srv.DBConnection.id.in_(list(ids)), srv.DBConnection.user_id == current_user.id).all():
            if c.id not in in_project:
                continue
            if c.id in used_elsewhere:
                skipped.append(c.name)
                continue
            for col in ('source_connection_id', 'target_connection_id'):
                srv.Job.query.filter(getattr(srv.Job, col) == c.id).update({col: None}, synchronize_session=False)
            srv.db.session.delete(c)
            deleted += 1
        srv.db.session.commit()
    except Exception as e:
        srv.db.session.rollback()
        return jsonify({'error': f'Could not delete: {e}'}), 500
    return jsonify({'deleted': deleted, 'skipped': skipped})


# ======================================================================
# Build (runnable package)
# ======================================================================

def _launcher_lines():
    """Batch lines that locate the interpreter / exe for the headless runner."""
    home = _app_home()
    if getattr(sys, 'frozen', False):
        exe = sys.executable
        # The exe is a windowed (GUI) program: plain invocation from a .bat does not
        # wait for it nor return its exit code, so use "start /wait".
        return home, [
            f'set "AOS_HOME={home}"',
            'if not defined AOS_EXE set "AOS_EXE=' + exe + '"',
            'if not exist "%AOS_EXE%" set "AOS_EXE=%LOCALAPPDATA%\\Programs\\AOS Studio\\AOS Studio.exe"',
            'if not exist "%AOS_EXE%" set "AOS_EXE=%ProgramFiles%\\AOS Studio\\AOS Studio.exe"',
            'if not exist "%AOS_EXE%" ( echo AOS Studio.exe not found. Install AOS Studio or set AOS_EXE. & exit /b 2 )',
        ], 'start "AOS" /wait "%AOS_EXE%" --aos-cli'
    py = sys.executable
    if os.path.basename(py).lower() == 'pythonw.exe':
        py = os.path.join(os.path.dirname(py), 'python.exe')
    return home, [
        f'set "AOS_HOME={home}"',
        'if not defined AOS_PYTHON set "AOS_PYTHON=' + py + '"',
    ], '"%AOS_PYTHON%" "%AOS_HOME%\\aos_cli.py"'


def _expand_master(job, srv, stack):
    """[(job, continue_on_error)] - a master job becomes its children in order (nested masters too)."""
    if job.job_type != 'master':
        return [(job, False)]
    if job.id in stack:
        raise ValueError(f'Circular master job reference: "{job.name}"')
    out = []
    for ch in ((job.config or {}).get('children') or []):
        if ch.get('enabled', True) is False:
            continue
        child = srv.Job.query.filter_by(id=ch.get('job_id'), project_id=job.project_id).first()
        if not child:
            raise ValueError(f'Master job "{job.name}" refers to a job that no longer exists.')
        items = _expand_master(child, srv, stack + (job.id,))
        if items and ch.get('continue_on_error'):
            items[-1] = (items[-1][0], True)
        out.extend(items)
    return out


def build_package(project, jobs=None, label=None):
    """
    Create builds/<slug>_<ts>/ with package.json + run_<slug>.bat +
    schedule_daily.bat + README.txt, and a .zip of it.  `jobs` defaults to the
    whole project queue.
    """
    srv = _srv()
    # Project-level queue ignores master jobs (their children are already in the queue);
    # a master job built/scheduled on its own is expanded into its children, in order.
    all_jobs = list(jobs) if jobs is not None else [j for j in project.jobs if j.job_type != 'master']

    def order(j):
        return ((j.config or {}).get('queue_order', 9999), j.created_at or datetime.now(timezone.utc).replace(tzinfo=None), j.name)

    queue = sorted(all_jobs, key=order)
    continue_flags = {}
    if any(j.job_type == 'master' for j in queue):
        flat = []
        for j in queue:
            flat.extend(_expand_master(j, srv, ()))
        queue = [j for j, _ in flat]
        continue_flags = {idx: flag for idx, (_, flag) in enumerate(flat)}

    conn_ids = set()
    for j in queue:
        conn_ids.update([j.source_connection_id, j.target_connection_id])
        conn_ids.update(_extra_connection_ids(j.config))
    conn_ids.discard(None)
    conns = srv.DBConnection.query.filter(srv.DBConnection.id.in_(conn_ids), srv.DBConnection.user_id == project.user_id).all() if conn_ids else []

    stamp = datetime.now(timezone.utc).replace(tzinfo=None).strftime('%Y%m%d_%H%M%S')
    slug = _slug(label or project.name)
    pkg_name = f'{slug}_{stamp}'
    pkg_dir = os.path.join(_builds_dir(), pkg_name)
    os.makedirs(pkg_dir, exist_ok=True)

    package = {
        'format': 'aos-package', 'version': 1,
        'built_at_utc': datetime.now(timezone.utc).replace(tzinfo=None).isoformat(),
        'project': {'id': project.id, 'name': project.name, 'version': project.version, 'slug': slug},
        'stop_on_failure': True,
        'connections': {c.id: _conn_dict(c, True) for c in conns},
        'jobs': [{
            'id': j.id, 'name': j.name, 'job_type': j.job_type,
            'source_connection_id': j.source_connection_id,
            'target_connection_id': j.target_connection_id,
            'queue_order': idx, 'config': j.config or {},
            'continue_on_error': bool(continue_flags.get(idx - 1, False)),
        } for idx, j in enumerate(queue, start=1)],
    }
    Path(pkg_dir, 'package.json').write_text(json.dumps(package, indent=2, ensure_ascii=False), encoding='utf-8')

    home, setup_lines, launch = _launcher_lines()
    run_bat = f'run_{slug}.bat'
    bat = '\r\n'.join([
        '@echo off',
        'REM ================================================================',
        f'REM  AOS Data Studio - built package: {_bat_safe(project.name)}',
        f'REM  Jobs: {", ".join(_bat_safe(j.name) for j in queue)}',
        f'REM  Built (UTC): {package["built_at_utc"]}',
        'REM  Run manually or from Windows Task Scheduler.',
        'REM  Extra args are passed through, e.g.:  run.bat --context Full_Load=1',
        'REM ================================================================',
        'setlocal',
        *setup_lines,
        'cd /d "%~dp0"',
        f'{launch} --package "%~dp0package.json" %*',
        'set "AOS_EXIT=%ERRORLEVEL%"',
        'echo AOS finished with exit code %AOS_EXIT%',
        'exit /b %AOS_EXIT%',
        '',
    ])
    Path(pkg_dir, run_bat).write_text(bat, encoding='utf-8')

    task_name = f'AOS_{slug}_{str(project.id)[:8]}'   # project id: two projects never share a task
    sched = '\r\n'.join([
        '@echo off',
        'REM Registers this package in Windows Task Scheduler (daily).',
        'REM Usage: schedule_daily.bat [HH:MM]      (default 02:00)',
        'setlocal',
        'set "RUN_AT=%~1"',
        'if "%RUN_AT%"=="" set "RUN_AT=02:00"',
        f'schtasks /Create /SC DAILY /TN "{task_name}" /TR "\\"%~dp0{run_bat}\\"" /ST %RUN_AT% /F',
        'if errorlevel 1 ( echo Failed - try running this file as Administrator. & exit /b 1 )',
        f'echo Task "{task_name}" created: daily at %RUN_AT%.',
        f'echo To remove: schtasks /Delete /TN "{task_name}" /F',
        '',
    ])
    Path(pkg_dir, 'schedule_daily.bat').write_text(sched, encoding='utf-8')

    readme = f"""AOS Data Studio - Built Package
================================
Project : {project.name} (v{project.version})
Jobs    : {len(queue)} (run in order, stop on first failure)
Built   : {package['built_at_utc']} UTC

Run now
  {run_bat}
  Optional overrides:   {run_bat} --context Full_Load=1 --context Time_Zone=3
  Single job:           {run_bat} --job "<job name>"
  Keep going on errors: {run_bat} --continue-on-error

Daily schedule (like a Talend scheduled job)
  schedule_daily.bat 02:00          <- creates Windows Task Scheduler task "{task_name}"
  or in Task Scheduler:  Program = {run_bat}   Start in = this folder

Logs   : logs\\ (last {30} runs kept).  Exit code: 0 ok, 1 job failed, 2 setup error, 3 already running.

Requirements: AOS Data Studio installed at
  {home}
(the .bat files call it; set AOS_EXE to override, e.g. on another machine).
Task Scheduler GUI: Action = Start a program -> Program/script = {run_bat}
  Start in = this folder.  Tip: choose 'Run whether user is logged on or not'.

SECURITY: package.json contains the database credentials of the connections
used by these jobs - keep this folder private.
"""
    Path(pkg_dir, 'README.txt').write_text(readme, encoding='utf-8')

    zip_path = os.path.join(_builds_dir(), f'{pkg_name}.zip')
    with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as z:
        for fn in ('package.json', run_bat, 'schedule_daily.bat', 'README.txt'):
            z.write(os.path.join(pkg_dir, fn), arcname=f'{pkg_name}/{fn}')

    return {
        'package_name': pkg_name, 'package_dir': pkg_dir, 'zip_path': zip_path,
        'run_bat': os.path.join(pkg_dir, run_bat), 'task_name': task_name,
        'manifest': {'jobs': [{'id': j['id'], 'name': j['name'], 'queue_order': j['queue_order']}
                              for j in package['jobs']]},
    }


def _owned_job(job_id):
    srv = _srv()
    job = srv.Job.query.filter_by(id=job_id).first()
    if not job:
        return None, None
    project = srv.Project.query.filter_by(id=job.project_id, user_id=current_user.id).first()
    return (job, project) if project else (None, None)


@tools_bp.route('/api/jobs/<job_id>/batch', methods=['POST'])
@login_required
def build_job_download(job_id):
    """Build a runnable package for ONE job and download it (zip with .bat)."""
    job, project = _owned_job(job_id)
    if not job:
        return jsonify({'error': 'Job not found'}), 404
    if job.job_type != 'master' and (not job.source_connection_id or not job.target_connection_id):
        return jsonify({'error': 'The job needs a source and a target connection before it can be built.'}), 400
    try:
        build = build_package(project, jobs=[job], label=job.name)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    return send_file(build['zip_path'], as_attachment=True, download_name=os.path.basename(build['zip_path']))


# ======================================================================
# Windows Task Scheduler
# ======================================================================

def _create_task(build, run_time, frequency='DAILY'):
    if os.name != 'nt':
        raise RuntimeError('Windows Task Scheduler is only available on Windows. '
                           'Download the package and use cron/systemd instead.')
    if not re.fullmatch(r'([01]\d|2[0-3]):[0-5]\d', run_time or ''):
        raise ValueError('Time must be HH:MM (24h)')
    cmd = ['schtasks', '/Create', '/SC', frequency, '/TN', build['task_name'],
           '/TR', f'"{build["run_bat"]}"', '/ST', run_time, '/F']
    out = subprocess.run(cmd, capture_output=True, text=True, errors='ignore')
    if out.returncode != 0:
        raise RuntimeError((out.stderr or out.stdout).strip() or 'schtasks failed')
    return out.stdout.strip()


@tools_bp.route('/api/jobs/<job_id>/scheduler-task', methods=['POST'])
@login_required
def schedule_job_task(job_id):
    """Build the job and register a daily Windows scheduled task for it."""
    job, project = _owned_job(job_id)
    if not job:
        return jsonify({'error': 'Job not found'}), 404
    run_time = (request.get_json(silent=True) or {}).get('time', '02:00')
    try:
        build = build_package(project, jobs=[job], label=job.name)
        detail = _create_task(build, run_time)
    except (ValueError, RuntimeError) as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({'status': 'scheduled', 'task_name': build['task_name'], 'run_time': run_time,
                    'batch_file': build['run_bat'], 'package_dir': build['package_dir'], 'detail': detail})


@tools_bp.route('/api/projects/<project_id>/scheduler-task', methods=['POST'])
@login_required
def schedule_project_task(project_id):
    srv = _srv()
    project = srv.Project.query.filter_by(id=project_id, user_id=current_user.id).first()
    if not project:
        return jsonify({'error': 'Project not found'}), 404
    if not project.jobs:
        return jsonify({'error': 'Project has no jobs'}), 400
    run_time = (request.get_json(silent=True) or {}).get('time', '02:00')
    try:
        build = build_package(project)
        detail = _create_task(build, run_time)
    except (ValueError, RuntimeError) as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({'status': 'scheduled', 'task_name': build['task_name'], 'run_time': run_time,
                    'batch_file': build['run_bat'], 'package_dir': build['package_dir'], 'detail': detail})
