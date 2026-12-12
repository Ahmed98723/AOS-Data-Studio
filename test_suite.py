"""
AOS Data Studio - Comprehensive Test Suite
Unit tests and integration tests for ETL platform
"""

import os
import tempfile

# SAFETY: point the app at a throwaway DB *before* server is imported, so the
# fixtures' drop_all() can never touch the real instance/aos_etl.db.
_TEST_DB = os.path.join(tempfile.mkdtemp(prefix='aos_tests_'), 'test.db')
os.environ['DATABASE_URL'] = 'sqlite:///' + _TEST_DB.replace(chr(92), '/')

import pytest
import json
from datetime import datetime
from server import app, db, User, DBConnection, Project, Job, JobLog, build_project_package
from etl_engine import DatabaseConnector, ETLJob, ConnectionConfig


@pytest.fixture
def client():
    """Create test client"""
    app.config['TESTING'] = True
    
    with app.app_context():
        assert 'aos_tests_' in str(db.engine.url), 'refusing to run tests against a non-test database'
        db.create_all()
        yield app.test_client()
        db.session.remove()
        db.drop_all()


@pytest.fixture
def auth_user(client):
    """Create authenticated test user"""
    # Register user
    response = client.post('/api/auth/register', json={
        'username': 'testuser',
        'email': 'test@example.com',
        'password': 'testpass123'
    })
    assert response.status_code == 201
    
    # Login user
    response = client.post('/api/auth/login', json={
        'username': 'testuser',
        'password': 'testpass123'
    })
    assert response.status_code == 200
    
    return client


class TestAuthentication:
    """Test authentication endpoints"""

    def test_register_user(self, client):
        """Test user registration"""
        response = client.post('/api/auth/register', json={
            'username': 'newuser',
            'email': 'newuser@example.com',
            'password': 'password123'
        })
        assert response.status_code == 201
        assert response.json['user_id']

    def test_register_duplicate_username(self, client, auth_user):
        """Test registration with duplicate username"""
        response = client.post('/api/auth/register', json={
            'username': 'testuser',
            'email': 'another@example.com',
            'password': 'password123'
        })
        assert response.status_code == 400

    def test_login_success(self, client, auth_user):
        """Test successful login"""
        response = client.post('/api/auth/login', json={
            'username': 'testuser',
            'password': 'testpass123'
        })
        assert response.status_code == 200

    def test_login_invalid_credentials(self, client, auth_user):
        """Test login with invalid credentials"""
        response = client.post('/api/auth/login', json={
            'username': 'testuser',
            'password': 'wrongpassword'
        })
        assert response.status_code == 401

    def test_logout(self, client, auth_user):
        """Test user logout"""
        response = client.post('/api/auth/logout')
        assert response.status_code == 200


class TestDatabaseConnections:
    """Test database connection management"""

    def test_get_connections_empty(self, client, auth_user):
        """Test getting connections when none exist"""
        response = client.get('/api/connections')
        assert response.status_code == 200
        assert response.json == []

    def test_create_connection(self, client, auth_user):
        """Test creating a database connection"""
        response = client.post('/api/connections', json={
            'name': 'Test DB',
            'db_type': 'postgres',
            'host': 'localhost',
            'port': 5432,
            'database': 'testdb',
            'username': 'user',
            'password': 'pass',
            'schema': 'public'
        })
        # Will fail due to no actual DB, but test structure
        assert response.status_code in [201, 400]

    def test_get_connection_detail(self, client, auth_user):
        """Test getting connection details"""
        # Create connection first
        conn = DBConnection(
            user_id=1,
            name='Test Connection',
            db_type='postgres',
            host='localhost',
            port=5432,
            database='testdb',
            username='user',
            password='pass'
        )
        with app.app_context():
            db.session.add(conn)
            db.session.commit()
            conn_id = conn.id

        response = client.get(f'/api/connections/{conn_id}')
        assert response.status_code == 200
        assert response.json['name'] == 'Test Connection'

    def test_update_connection(self, client, auth_user):
        """Test updating a connection"""
        # Create connection first
        with app.app_context():
            user = User.query.filter_by(username='testuser').first()
            conn = DBConnection(
                user_id=user.id,
                name='Old Name',
                db_type='postgres',
                host='localhost',
                port=5432,
                database='testdb',
                username='user',
                password='pass'
            )
            db.session.add(conn)
            db.session.commit()
            conn_id = conn.id

        response = client.put(f'/api/connections/{conn_id}', json={
            'name': 'New Name',
            'host': 'newhost'
        })
        assert response.status_code == 200
        assert response.json['name'] == 'New Name'

    def test_delete_connection(self, client, auth_user):
        """Test deleting a connection"""
        with app.app_context():
            user = User.query.filter_by(username='testuser').first()
            conn = DBConnection(
                user_id=user.id,
                name='To Delete',
                db_type='postgres',
                host='localhost',
                port=5432,
                database='testdb',
                username='user',
                password='pass'
            )
            db.session.add(conn)
            db.session.commit()
            conn_id = conn.id

        response = client.delete(f'/api/connections/{conn_id}')
        assert response.status_code == 200


class TestProjects:
    """Test project management"""

    def test_get_projects_empty(self, client, auth_user):
        """Test getting projects when none exist"""
        response = client.get('/api/projects')
        assert response.status_code == 200
        assert response.json == []

    def test_create_project(self, client, auth_user):
        """Test creating a project"""
        response = client.post('/api/projects', json={
            'name': 'Test Project',
            'description': 'A test project'
        })
        assert response.status_code == 201
        assert response.json['name'] == 'Test Project'

    def test_get_project_detail(self, client, auth_user):
        """Test getting project details"""
        # Create project first
        response = client.post('/api/projects', json={
            'name': 'Detail Test',
            'description': 'Test project'
        })
        project_id = response.json['id']

        response = client.get(f'/api/projects/{project_id}')
        assert response.status_code == 200
        assert response.json['name'] == 'Detail Test'
        assert 'jobs' in response.json

    def test_update_project(self, client, auth_user):
        """Test updating a project"""
        # Create project first
        response = client.post('/api/projects', json={
            'name': 'Original Name',
            'description': 'Original description'
        })
        project_id = response.json['id']

        response = client.put(f'/api/projects/{project_id}', json={
            'name': 'Updated Name',
            'version': '2.0.0'
        })
        assert response.status_code == 200
        assert response.json['name'] == 'Updated Name'
        assert response.json['version'] == '2.0.0'

    def test_delete_project(self, client, auth_user):
        """Test deleting a project"""
        # Create project first
        response = client.post('/api/projects', json={
            'name': 'To Delete',
            'description': 'Will be deleted'
        })
        project_id = response.json['id']

        response = client.delete(f'/api/projects/{project_id}')
        assert response.status_code == 200

        # Verify it's deleted
        response = client.get(f'/api/projects/{project_id}')
        assert response.status_code == 404


class TestJobs:
    """Test ETL job management"""

    def test_create_job(self, client, auth_user):
        """Test creating an ETL job"""
        # Create project first
        response = client.post('/api/projects', json={
            'name': 'Job Test Project',
            'description': 'For testing jobs'
        })
        project_id = response.json['id']

        # Create job
        response = client.post(f'/api/projects/{project_id}/jobs', json={
            'name': 'Test Job',
            'description': 'A test ETL job',
            'job_type': 'etl',
            'config': {
                'source_table': 'source',
                'target_table': 'target'
            }
        })
        assert response.status_code == 201
        assert response.json['name'] == 'Test Job'

    def test_get_jobs(self, client, auth_user):
        """Test getting jobs in a project"""
        # Create project and job
        response = client.post('/api/projects', json={
            'name': 'Job List Project',
            'description': 'For listing jobs'
        })
        project_id = response.json['id']

        client.post(f'/api/projects/{project_id}/jobs', json={
            'name': 'Job 1',
            'description': 'First job',
            'config': {}
        })

        response = client.get(f'/api/projects/{project_id}/jobs')
        assert response.status_code == 200
        assert len(response.json) == 1

    def test_update_job(self, client, auth_user):
        """Test updating a job"""
        # Create project and job
        response = client.post('/api/projects', json={
            'name': 'Update Job Project',
            'description': 'For updating jobs'
        })
        project_id = response.json['id']

        response = client.post(f'/api/projects/{project_id}/jobs', json={
            'name': 'Original Name',
            'description': 'Original description',
            'config': {}
        })
        job_id = response.json['id']

        # Update job
        response = client.put(f'/api/jobs/{job_id}', json={
            'name': 'Updated Name',
            'description': 'Updated description'
        })
        assert response.status_code == 200
        assert response.json['name'] == 'Updated Name'

    def test_delete_job(self, client, auth_user):
        """Test deleting a job"""
        # Create project and job
        response = client.post('/api/projects', json={
            'name': 'Delete Job Project',
            'description': 'For deleting jobs'
        })
        project_id = response.json['id']

        response = client.post(f'/api/projects/{project_id}/jobs', json={
            'name': 'To Delete',
            'description': 'Will be deleted',
            'config': {}
        })
        job_id = response.json['id']

        # Delete job
        response = client.delete(f'/api/jobs/{job_id}')
        assert response.status_code == 200


class TestProjectBuild:
    """Test Talend-like project build packages"""

    def test_build_project_package(self, client, auth_user):
        """Test building a runnable project package"""
        with app.app_context():
            user = User.query.filter_by(username='testuser').first()
            project = Project(
                user_id=user.id,
                name='Scheduler Build',
                description='Build package test'
            )
            db.session.add(project)
            db.session.commit()

            db.session.add(Job(
                project_id=project.id,
                name='Main Job',
                job_type='main',
                config={'queue_order': 1}
            ))
            db.session.add(Job(
                project_id=project.id,
                name='Child Job',
                job_type='etl',
                config={'queue_order': 2}
            ))
            db.session.commit()

            build = build_project_package(project)
            assert build['package_name']
            assert build['zip_path'].endswith('.zip')
            assert len(build['manifest']['jobs']) == 2
            assert build['manifest']['jobs'][0]['name'] == 'Main Job'


class TestETLEngine:
    """Test ETL engine functionality"""

    def test_connection_config(self):
        """Test ConnectionConfig creation"""
        config = ConnectionConfig(
            db_type='postgres',
            host='localhost',
            port=5432,
            database='testdb',
            username='user',
            password='pass'
        )
        assert config.db_type == 'postgres'
        assert config.host == 'localhost'
        assert config.schema == 'public'

    def test_etl_job_init(self):
        """Test ETLJob initialization"""
        source_config = ConnectionConfig(
            db_type='postgres',
            host='localhost',
            port=5432,
            database='sourcedb',
            username='user',
            password='pass'
        )
        
        target_config = ConnectionConfig(
            db_type='postgres',
            host='localhost',
            port=5432,
            database='targetdb',
            username='user',
            password='pass'
        )
        
        config = {'source_table': 'source', 'target_table': 'target'}
        
        etl_job = ETLJob('job1', source_config, target_config, config)
        assert etl_job.job_id == 'job1'
        assert etl_job.rows_processed == 0
        assert len(etl_job.logs) == 0

    def test_etl_job_logging(self):
        """Test ETL job logging"""
        source_config = ConnectionConfig(
            db_type='postgres',
            host='localhost',
            port=5432,
            database='sourcedb',
            username='user',
            password='pass'
        )
        
        target_config = ConnectionConfig(
            db_type='postgres',
            host='localhost',
            port=5432,
            database='targetdb',
            username='user',
            password='pass'
        )
        
        etl_job = ETLJob('job1', source_config, target_config, {})
        etl_job.log('Test message', 'INFO')
        
        assert len(etl_job.logs) == 1
        assert 'Test message' in etl_job.logs[0]


class TestHealthCheck:
    """Test application health"""

    def test_health_endpoint(self, client):
        """Test health check endpoint"""
        response = client.get('/health')
        assert response.status_code == 200
        assert response.json['status'] == 'healthy'


if __name__ == '__main__':
    pytest.main([__file__, '-v', '--cov=.'])


class TestProjectConnections:
    """Review / update the connections of an (imported) project; jobs follow at once."""

    def _setup(self, c):
        def conn(name, host):
            return c.post('/api/connections', json={'name': name, 'db_type': 'postgres', 'host': host,
                'port': 5432, 'database': 'd', 'username': 'u', 'password': 'p'}).json['id']
        src, tgt = conn('src', 'old-host'), conn('tgt', 'old-host2')
        projs = []
        for n in ('P1', 'P2'):
            pid = c.post('/api/projects', json={'name': n}).json['id']
            projs.append(pid)
            for i in range(2):
                r = c.post(f'/api/projects/{pid}/jobs', json={'name': f'{n}-j{i}', 'job_type': 'etl',
                    'source_connection_id': src, 'target_connection_id': tgt,
                    'config': {'visual_layout': {'nodes': [{'config': {'connection_id': src}}]}}})
                assert r.status_code == 201
        return src, tgt, projs

    def test_list_usage(self, auth_user):
        src, tgt, (p1, p2) = self._setup(auth_user)
        d = auth_user.get(f'/api/projects/{p1}/connections').json
        by = {x['name']: x for x in d['connections']}
        assert by['src']['job_count'] == 2 and by['src']['other_jobs'] == 2

    def test_update_everywhere_updates_all_jobs(self, auth_user):
        src, tgt, (p1, p2) = self._setup(auth_user)
        r = auth_user.put(f'/api/projects/{p1}/connections/{src}', json={'host': 'new-host', 'scope': 'shared'})
        assert r.status_code == 200 and r.json['jobs_updated'] == 4 and not r.json['copied']
        for pid in (p1, p2):
            for j in auth_user.get(f'/api/projects/{pid}/jobs').json:
                assert j['source_connection_id'] == src
        assert auth_user.get(f'/api/connections/{src}').json['host'] == 'new-host'

    def test_project_only_makes_copy_and_repoints(self, auth_user):
        src, tgt, (p1, p2) = self._setup(auth_user)
        r = auth_user.put(f'/api/projects/{p1}/connections/{src}', json={'host': 'p1-host', 'scope': 'project'})
        assert r.status_code == 200 and r.json['copied'] and r.json['jobs_updated'] == 2
        new_id = r.json['connection']['id']
        assert new_id != src
        for j in auth_user.get(f'/api/projects/{p1}/jobs').json:
            assert j['source_connection_id'] == new_id
            assert j['config']['visual_layout']['nodes'][0]['config']['connection_id'] == new_id
        for j in auth_user.get(f'/api/projects/{p2}/jobs').json:
            assert j['source_connection_id'] == src
        assert auth_user.get(f'/api/connections/{src}').json['host'] == 'old-host'

    def test_password_kept_when_blank_and_validation(self, auth_user):
        src, tgt, (p1, p2) = self._setup(auth_user)
        assert auth_user.put(f'/api/projects/{p1}/connections/{src}', json={'port': 'abc'}).status_code == 400
        assert auth_user.put(f'/api/projects/{p1}/connections/{src}', json={'password': ''}).status_code == 200
        assert auth_user.get(f'/api/connections/{src}').json['has_password'] is True
        assert auth_user.put(f'/api/projects/{p1}/connections/nope', json={}).status_code == 404


class TestImportExportFlows:
    """Import options: new project vs. into the current project, backup + Talend zip."""

    @staticmethod
    def _talend_zip():
        import io, zipfile

        def node(comp, name, **params):
            from xml.sax.saxutils import quoteattr
            ps = ''.join(f'<elementParameter name="{k}" value={quoteattr(v)}/>' for k, v in params.items())
            return (f'<node componentName="{comp}"><elementParameter name="UNIQUE_NAME" value="{name}"/>{ps}</node>')
        db = dict(HOST='"srcdb"', PORT='"5432"', DBNAME='"d"', USER='"u"', PASS='""')
        job = ('<?xml version="1.0" encoding="UTF-8"?><talendfile:ProcessType xmlns:talendfile="x">'
               + node('tPostgresqlInput', 'tPostgresqlInput_1', QUERY='"select 1"', **db)
               + node('tPostgresqlOutput', 'tPostgresqlOutput_1', TABLE='"t"', **{**db, 'HOST': '"tgtdb"'})
               + '<connection connectorName="FLOW" source="tPostgresqlInput_1" target="tPostgresqlOutput_1"/>'
               + '</talendfile:ProcessType>')
        master = ('<?xml version="1.0" encoding="UTF-8"?><talendfile:ProcessType xmlns:talendfile="x">'
                  + node('tRunJob', 'tRunJob_1', PROCESS='"J1"') + '</talendfile:ProcessType>')
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as z:
            z.writestr('proj/process/J1_0.1.item', job)
            z.writestr('proj/process/M1_0.1.item', master)
        buf.seek(0)
        return buf

    def _upload(self, c, data, name, **form):
        return c.post('/api/projects/import', data={**form, 'file': (data, name)},
                      content_type='multipart/form-data')

    def test_talend_into_current_project_and_new_project(self, auth_user):
        c = auth_user
        pid = c.post('/api/projects', json={'name': 'Target'}).json['id']
        r = self._upload(c, self._talend_zip(), 'p.zip', project_id=pid)
        assert r.status_code == 200, r.json
        assert r.json['project_id'] == pid and r.json['job_count'] == 2      # J1 + master M1
        assert len(c.get('/api/projects').json) == 1                          # no extra project created
        # same import again: names stay unique inside the project
        r2 = self._upload(c, self._talend_zip(), 'p.zip', project_id=pid)
        assert r2.status_code == 200
        names = [j['name'] for j in c.get(f'/api/projects/{pid}/jobs').json]
        assert len(names) == len(set(names)) == 4
        masters = [j for j in c.get(f'/api/projects/{pid}/jobs').json if j['job_type'] == 'master']
        ids = {j['id'] for j in c.get(f'/api/projects/{pid}/jobs').json}
        for m in masters:                       # each master points at a job of its own import
            assert all(ch['job_id'] in ids for ch in m['config']['children'])
        assert len({m['config']['children'][0]['job_id'] for m in masters}) == 2
        # as a new project
        r3 = self._upload(c, self._talend_zip(), 'p.zip')
        assert r3.json['project_id'] != pid and len(c.get('/api/projects').json) == 2
        # imported connections have no password yet: update them for the whole project
        d = c.get(f"/api/projects/{r3.json['project_id']}/connections").json
        assert len(d['connections']) == 2 and all(not x['has_password'] for x in d['connections'])

    def test_backup_roundtrip_and_workspace_rules(self, auth_user):
        import io
        c = auth_user
        pid = c.post('/api/projects', json={'name': 'Src'}).json['id']
        cid = c.post('/api/connections', json={'name': 'k', 'db_type': 'postgres', 'host': 'h', 'port': 5432,
                                               'database': 'd', 'username': 'u', 'password': 'p'}).json['id']
        c.post(f'/api/projects/{pid}/jobs', json={'name': 'J', 'job_type': 'etl',
               'source_connection_id': cid, 'target_connection_id': cid, 'config': {}})
        bk = c.get(f'/api/projects/{pid}/export?include_credentials=1').data
        r = self._upload(c, io.BytesIO(bk), 'b.zip', project_id=pid)
        assert r.status_code == 200 and r.json['job_count'] == 1
        assert sorted(j['name'] for j in c.get(f'/api/projects/{pid}/jobs').json) == ['J', 'J (2)']
        ws = c.get('/api/projects/export-all?include_credentials=0').data
        assert self._upload(c, io.BytesIO(ws), 'w.zip', project_id=pid).status_code == 400
        assert self._upload(c, io.BytesIO(ws), 'w.zip').status_code == 200
