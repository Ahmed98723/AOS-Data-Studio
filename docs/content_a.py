"""Documentation content, part A: overview, structure, architecture, data model, API, ETL engine."""

import ast

from docgen import (ROOT, callout, code_block, esc, inline, js, lines, p, py, snippet, src, table, ul, ol, whole)


def flow(items):
    """Vertical flow of boxes: items = [(title, detail)]"""
    out = ['<div class="flow">']
    for i, (t, d) in enumerate(items):
        out.append(f'<div class="fs"><b>{esc(t)}</b><span>{inline(d)}</span></div>')
        if i < len(items) - 1:
            out.append('<div class="fa">↓</div>')
    out.append('</div>')
    return ''.join(out)


ARCH_SVG = '''
<svg class="diagram" viewBox="0 0 920 470" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="architecture">
 <defs><marker id="ar" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0 0L10 5L0 10z" fill="#38bdf8"/></marker></defs>
 <g font-size="14" text-anchor="middle">
  <rect class="box" x="30" y="30" width="230" height="74" rx="12"/><text x="145" y="62" font-weight="700">UI (index.html)</text><text x="145" y="84" font-size="12" fill="#8ea2c4">HTML + CSS + JavaScript</text>
  <rect class="box" x="345" y="30" width="230" height="74" rx="12"/><text x="460" y="62" font-weight="700">Flask - server.py</text><text x="460" y="84" font-size="12" fill="#8ea2c4">REST API + login sessions</text>
  <rect class="box" x="660" y="30" width="230" height="74" rx="12"/><text x="775" y="62" font-weight="700">Application DB (SQLite)</text><text x="775" y="84" font-size="12" fill="#8ea2c4">users · connections · projects · jobs · logs</text>
  <path d="M260 67H345" stroke="#38bdf8" stroke-width="2" marker-end="url(#ar)"/><path d="M575 67H660" stroke="#38bdf8" stroke-width="2" marker-end="url(#ar)"/>

  <rect class="box" x="30" y="170" width="190" height="64" rx="12"/><text x="125" y="198" font-weight="700">jobs_extended.py</text><text x="125" y="218" font-size="12" fill="#8ea2c4">run / stop / logs</text>
  <rect class="box" x="245" y="170" width="190" height="64" rx="12"/><text x="340" y="198" font-weight="700">project_tools.py</text><text x="340" y="218" font-size="12" fill="#8ea2c4">Import · Export · Build · Schedule</text>
  <rect class="box" x="460" y="170" width="190" height="64" rx="12"/><text x="555" y="198" font-weight="700">talend_import.py</text><text x="555" y="218" font-size="12" fill="#8ea2c4">Talend project converter</text>
  <rect class="box" x="675" y="170" width="215" height="64" rx="12"/><text x="782" y="198" font-weight="700">etl_steps.py</text><text x="782" y="218" font-size="12" fill="#8ea2c4">tProcedure · tSQLExec</text>
  <path d="M460 104V170" stroke="#38bdf8" stroke-width="2" marker-end="url(#ar)"/>
  <path d="M440 104L150 170" stroke="#38bdf8" stroke-width="2" marker-end="url(#ar)"/>
  <path d="M480 104L340 170" stroke="#38bdf8" stroke-width="2" marker-end="url(#ar)" opacity=".6"/>
  <path d="M340 234V250L555 250V234" stroke="#38bdf8" stroke-width="1.6" fill="none" opacity=".6"/>

  <rect class="box" x="195" y="320" width="330" height="80" rx="12" style="stroke:#22d3ee"/><text x="360" y="352" font-weight="700">etl_engine.py</text><text x="360" y="374" font-size="12" fill="#8ea2c4">ETLJob · DatabaseConnector · resolve_context_variables</text>
  <path d="M125 234V320H195" stroke="#38bdf8" stroke-width="2" fill="none" marker-end="url(#ar)"/>
  <path d="M782 234V277H400V320" stroke="#38bdf8" stroke-width="1.6" fill="none" marker-end="url(#ar)" opacity=".7"/>

  <rect class="box" x="30" y="330" width="130" height="64" rx="12"/><text x="95" y="357" font-weight="700">aos_cli.py</text><text x="95" y="378" font-size="12" fill="#8ea2c4">Task Scheduler</text>
  <path d="M160 362H195" stroke="#38bdf8" stroke-width="2" marker-end="url(#ar)"/>

  <rect class="box" x="600" y="310" width="140" height="48" rx="10"/><text x="670" y="339" font-weight="700">Source DB</text>
  <rect class="box" x="600" y="372" width="140" height="48" rx="10"/><text x="670" y="401" font-weight="700">Target DB</text>
  <path d="M525 345H600" stroke="#38bdf8" stroke-width="2" marker-end="url(#ar)"/><path d="M525 385H600" stroke="#38bdf8" stroke-width="2" marker-end="url(#ar)"/>
  <text x="820" y="345" font-size="12" fill="#8ea2c4">Oracle · PostgreSQL</text><text x="820" y="365" font-size="12" fill="#8ea2c4">MySQL · MariaDB · SQLite</text>
  <rect class="box" x="30" y="425" width="860" height="34" rx="10" style="stroke-dasharray:5 4"/><text x="460" y="447" font-size="13" fill="#8ea2c4">desktop_app.py runs Flask in a thread and shows the UI in a native window (pywebview); PyInstaller packs it all into AOS Studio.exe</text>
 </g>
</svg>'''


def api_rows():
    rows = []
    for rel in ('server.py', 'jobs_extended.py', 'project_tools.py'):
        tree = ast.parse(src(rel))
        prefix = ''
        for n in tree.body:   # blueprint url_prefix
            if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call) and getattr(n.value.func, 'id', '') == 'Blueprint':
                for kw in n.value.keywords:
                    if kw.arg == 'url_prefix':
                        prefix = kw.value.value
        for n in tree.body:
            if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for d in n.decorator_list:
                if isinstance(d, ast.Call) and getattr(d.func, 'attr', '') == 'route':
                    path = prefix + d.args[0].value
                    methods = ['GET']
                    for kw in d.keywords:
                        if kw.arg == 'methods':
                            methods = [e.value for e in kw.value.elts]
                    auth = 'Yes' if any(getattr(x, 'id', '') == 'login_required' for x in n.decorator_list) else 'No'
                    doc = (ast.get_docstring(n) or '').split('\n')[0]
                    rows.append((path, methods, auth, n.name, doc, rel))
    return rows


def add(doc):
    # ------------------------------------------------------------------ 1. overview
    doc.section('intro', 'Overview', f'''
<div class="hero"><h1>AOS Studio - Advanced Orchestration Studio</h1>
<p>A Windows ETL tool: design jobs visually (Talend-style), move data between databases, and build a runnable
package (<code>.bat</code>) that Windows Task Scheduler can run every day. This document explains the program from the inside:
architecture, code, and how each part works, with real, syntax-highlighted code excerpts and numbered comments.</p></div>
{callout('tip', 'The numbered comments `[1]` `[2]` shown on the code are not part of the original files: they are annotations added by this document, and they are removed automatically when you press "Copy".')}
<h3>What the program does</h3>
{ul([
    '**Connections:** define and test connections to Oracle, PostgreSQL, MySQL/MariaDB, SQL Server, SQLite, Snowflake and REST/GraphQL (jobs actually run on Oracle, PostgreSQL, MySQL and SQLite).',
    '**Visual Designer:** drag and connect components: source, then tMap / tJoin / tFilterRow, then target, plus tProcedure, tSQLExec and tETLLog steps.',
    '**Execution:** run from the UI with a live log, a live row counter, a real Stop button, and batched writes (commit every N rows).',
    '**Talend import:** convert a Talend project (jobs, connections, context) into a ready-to-run AOS project.',
    '**Build / Schedule:** a `.bat` + `package.json` package that runs without the UI and from Task Scheduler.',
    '**Export / Backup:** back up one project or all projects; restore them with Import.',
    '**Desktop app:** `AOS Studio.exe` with its own window; its data lives in `%APPDATA%`.',
])}
<h3>Technology stack</h3>
{table(['Layer', 'Technology', 'Purpose'], [
    ['Server', 'Python 3 + Flask + Flask-SQLAlchemy + Flask-Login', 'REST API, login sessions, application database'],
    ['Engine', 'pandas + SQLAlchemy + oracledb / psycopg2 / pymysql / sqlite3', 'Reading, transforming and writing data'],
    ['UI', 'HTML + CSS + JavaScript (no framework)', 'One file, `index.html`, holds styles and logic'],
    ['Desktop', 'pywebview + PyInstaller', 'The app window and the packaged exe'],
    ['Tests', 'pytest', '`test_suite.py` (24 tests)'],
])}
''')

    # ------------------------------------------------------------------ 2. structure
    doc.section('structure', 'Project structure', f'''
{p('The main folder is `AOS-Data-Studio-Complete`. The table shows what each file is responsible for:')}
{table(['File / folder', 'Role'], [
    ['`server.py`', 'The Flask app: models (User, DBConnection, Project, Job, JobLog), login, CRUD for connections, projects and jobs, blueprint registration'],
    ['`etl_engine.py`', 'The heart of the program: `ETLJob` (extract / transform / load), `DatabaseConnector`, context-variable resolution'],
    ['`etl_steps.py`', '`tProcedure` and `tSQLExec` steps and how they run before / after the flow'],
    ['`jobs_extended.py`', 'Blueprint that runs jobs (in a thread), stops them, and serves logs and live progress'],
    ['`project_tools.py`', 'Import / Export / Build / Scheduler (blueprint)'],
    ['`talend_import.py`', 'Reads a Talend project and converts it into job specifications'],
    ['`aos_cli.py`', 'Headless runner: runs a built package from the generated `.bat`'],
    ['`desktop_app.py`', 'Entry point of the desktop app (window + local server + `--aos-cli` mode)'],
    ['`index.html`', 'The whole UI (CSS + HTML + JS)'],
    ['`assets/brand/`', 'Logo and icons'],
    ['`build_desktop.bat`', 'Builds `dist\\AOS Studio\\AOS Studio.exe` with PyInstaller'],
    ['`builds/`', 'Output of Build (a folder and a zip per build)'],
    ['`instance/aos_etl.db`', 'Application database when running from source (for the exe: `%APPDATA%\\AOS ETL Studio\\aos_etl.db`)'],
    ['`test_suite.py`', 'pytest tests (they use a temporary database)'],
    ['`docs/`', 'This document and its generator (`build_docs.py`)'],
])}
<h3>Running the program</h3>
{code_block(snippet(r"""
:: From source (web) - then open http://localhost:5000
venv\\Scripts\\python.exe server.py

:: Tests
venv\\Scripts\\python.exe -m pytest -q test_suite.py

:: Build the desktop app
build_desktop.bat
""".replace('\\\\', '\\'), 'bat'), caption='Basic commands')}
''')

    # ------------------------------------------------------------------ 3. architecture
    doc.section('architecture', 'Architecture', f'''
{p('The program is made of clear layers: the UI talks to the REST API; the API stores data in the application database and starts the engine; the engine is the part that actually connects to the source and target databases.')}
{ARCH_SVG}
<h3>Design principles</h3>
{ul([
    "**The engine is independent of Flask:** `etl_engine.py` and `etl_steps.py` do not import Flask, so the same code runs from the UI and from `aos_cli.py` (Task Scheduler).",
    "**A job is data (JSON):** all of a job's settings (tables, mapping, steps, batch size...) are stored in the `Job.config` column and travel unchanged through Export and Build.",
    "**A build is self-contained:** `package.json` carries a copy of the jobs and connections, so it runs without the application database and without logging in.",
    "**No UI framework:** everything is in `index.html`; it talks to the API with `fetch` and session cookies.",
])}
''')

    # ------------------------------------------------------------------ 4. data model
    doc.section('datamodel', 'Data model', f'''
{p("There are only five tables in the application database. `Job.config` is the most important column: it is a JSON column that carries all of the job's settings.")}
{table(['Table', 'Purpose', 'Main columns'], [
    ['`user`', 'User accounts', '`username`, `email`, `password_hash`'],
    ['`db_connection`', 'Database connections', '`db_type`, `host`, `port`, `database`, `username`, `password`, `schema`'],
    ['`project`', 'An ETL project', '`name`, `description`, `version`, `status`'],
    ['`job`', 'A job inside a project', '`source_connection_id`, `target_connection_id`, `config` (JSON), `status`'],
    ['`job_log`', 'One row per run', '`status`, `message`, `rows_processed`, `duration_seconds`'],
])}
<h3>The Job</h3>
{code_block(py('server.py', 'Job'), notes=[
    ("source_connection_id = db.Column", "FK to source connection", "Each job points to its source and target connections by id (it does not copy their details)."),
    ("config = db.Column(db.JSON", "all job settings", "A JSON column with all of the job's settings: tables, mapping, steps, batch_size, visual_layout... (see the key table in the engine section)."),
    ("logs = db.relationship", "one-to-many run history", "Each run creates a `job_log` row; deleting the job deletes its logs (`cascade`)."),
], caption='Job model (server.py)')}
<h3>The Connection (and passwords)</h3>
{code_block(py('server.py', 'DBConnection.to_dict'), notes=[
    ("'has_password'", "never send the password", "The password is **never sent to the browser**; only a `has_password` flag is. When editing, leave the field empty to keep the current password."),
], caption='DBConnection.to_dict')}
{callout('warn', 'The password is stored in the application database as plain text (the `password` column). The comment in the code itself says it needs encryption in production. Protect the database file and the Export / Build files because they contain passwords.', 'Security note:')}
<h3>The run log</h3>
{code_block(py('server.py', 'JobLog'), notes=[
    ("status = db.Column", "RUNNING / SUCCESS / FAILED / STOPPED", "Run states: `RUNNING` while it works, then `SUCCESS`, `FAILED`, or `STOPPED` (when the user stopped it)."),
    ("message = db.Column", "the live log text", "The whole log text. It is updated during the run (live progress) and written in full at the end."),
    ("rows_processed", "live row counter", "The row counter the UI shows: it grows with reading and with every batch."),
], caption='JobLog')}
''')

    # ------------------------------------------------------------------ 5. API
    rows = api_rows()
    groups = {'/api/auth': 'Authentication', '/api/connections': 'Connections', '/api/projects': 'Projects', '/api/jobs': 'Jobs'}
    body = [p(f'This table is generated automatically from the code ({len(rows)} endpoints). "Auth" = Yes means the endpoint needs a logged-in session (`@login_required`).')]
    for prefix, label in groups.items():
        sel = [r for r in rows if r[0].startswith(prefix)]
        if not sel:
            continue
        body.append(f'<h3>{label}</h3>')
        body.append(table(['Method', 'Path', 'Auth', 'Description', 'File'],
                          [['/'.join(r[1]), f'`{r[0]}`', r[2], r[4] or r[3], f'`{r[5]}`']
                           for r in sorted(sel, key=lambda x: x[0])]))
    other = [r for r in rows if not any(r[0].startswith(k) for k in groups)]
    if other:
        body.append('<h3>Other</h3>')
        body.append(table(['Method', 'Path', 'Auth', 'Description', 'File'],
                          [['/'.join(r[1]), f'`{r[0]}`', r[2], r[4] or r[3], f'`{r[5]}`'] for r in other]))
    body.append(callout('info', 'The run endpoints (`/api/jobs/<id>/execute`, `/stop`, `/logs/<log_id>`) and the import / export / build endpoints are described in detail in the next sections.'))
    doc.section('api', 'REST API reference', ''.join(body))

    # ------------------------------------------------------------------ 6. ETL engine
    doc.section('engine', 'The ETL engine (etl_engine.py)', f'''
{p('The engine takes the source and target connection settings plus the job `config`, and runs: **connect, (steps before), read, transform, write, (steps after)**. It returns a result with the status, the row count and the log.')}
<h3>Job settings (job.config)</h3>
{table(['Key', 'Type', 'Meaning'], [
    ['`source_table` / `source_query`', 'string', 'Source table or SQL query (supports `context.X` and the Talend form `" + context.X + "`)'],
    ['`target_table`', 'string', 'Target table (`schema.table` is allowed)'],
    ['`data_action`', 'string', '`insert` / `update` / `insert_or_update` / `update_or_insert` / `delete` / `scd_type_1` / `scd_type_2`'],
    ['`match_keys`', 'list', 'Matching columns for update / upsert / delete / SCD'],
    ['`column_mapping`', 'object', '`{source_column: target_column}` (tMap)'],
    ['`batch_size`', 'number', 'Commit every N rows and write while reading (0 = a single commit at the end)'],
    ['`context`', 'object', 'Variables such as `Full_Load` and `Time_Zone`'],
    ['`steps`', 'list', 'tProcedure / tSQLExec steps (see the Steps section)'],
    ['`etl_log`', 'object', 'tETLLog settings (the ETL_JOBS_LOG procedures)'],
    ['`filters`, `remove_duplicates`, `data_types`', 'mixed', 'Filtering, de-duplication and type conversion'],
    ['`scd`', 'object', 'SCD settings (type, tracked_columns and the date column names)'],
    ['`join_rules`', 'list', 'tJoin rules with extra sources'],
    ['`visual_layout`', 'object', 'Node positions and links in the Designer (drawing only)'],
])}

<h3>Connecting to databases</h3>
{p('`ConnectionConfig` is plain data, and `DatabaseConnector.connect()` opens the right connection for the `db_type`. Oracle tries a Service Name first and then a SID if the listener refuses.')}
{code_block(py('etl_engine.py', 'ConnectionConfig'), caption='ConnectionConfig')}
{code_block(lines('etl_engine.py', r"elif self.config.db_type == 'oracle':", r"elif self.config.db_type == 'sqlite':"), notes=[
    ("database.startswith('(')", "full TNS descriptor", "If the Database field starts with `(` it is treated as a full DSN (a TNS descriptor)."),
    ("service_name=database", "try Service Name first", "The first attempt uses a Service Name."),
    ("12514", "fallback to SID", "If the listener returns `ORA-12514` (unknown service) it retries with a SID automatically."),
], caption='Oracle connection inside DatabaseConnector.connect')}

<h3>Context variables (Talend style)</h3>
{p('Queries imported from Talend are written in Java form, such as `" + context.Full_Load + "`. This function turns them into real values before execution:')}
{code_block(py('etl_engine.py', 'resolve_context_variables', max_lines=62), notes=[
    ("found_vars = set(", "find context.X names", "Finds every `context.NAME` inside the query."),
    ("fvar_lower in ('time_zone'", "built-in defaults", "Safe defaults for `Time_Zone` (3) and `Full_Load` (2) when they are not supplied."),
    ("concat_pattern", "Java concat -> value", "Replaces the Java concatenation form (quote + context.X + quote) with the value itself."),
], caption='resolve_context_variables (excerpt)')}
''')

    doc.section('engine-run', 'Job run cycle', f'''
{p('`ETLJob.run()` calls `_run_main()` and, if the job failed, then runs the "after failure" steps. `_run_main` is the complete sequence:')}
{flow([
    ('1. Validate', 'The mapping (two columns on the same target?) and the steps (empty procedure name?) before touching any database'),
    ('2. Connect', 'Open the source and target connections'),
    ('3. tETLLog', 'Call the start procedure: a `FAIL` row in ETL_JOBS_LOG'),
    ('4. "Before" steps', 'tProcedure / tSQLExec in order'),
    ('5. The flow', 'If `batch_size > 0`: read, write, commit for every batch. Otherwise: read everything, transform, then write'),
    ('6. "After success" steps', 'Run only if the write succeeded'),
    ('7. tETLLog', 'The end procedure: the row becomes `SUCCESS`'),
])}
{code_block(py('etl_engine.py', 'ETLJob._run_main'), notes=[
    ("_validate_mapping() or self._validate_steps()", "fail fast", "Validate first: if the mapping or the steps are wrong we fail with a clear message without touching any database."),
    ("self.log_job_start()", "FAIL row in ETL_JOBS_LOG", "tETLLog start: the row is written as `FAIL` and becomes `SUCCESS` only if the job finishes."),
    ("self._run_steps('before')", "pre steps", "Steps before the flow (for example a procedure or a truncate)."),
    ("self._can_stream()", "streaming mode", "If `batch_size` is set (and the job does not need all of the data) we use streaming writes."),
    ("self._check_stop()", "stop checkpoint", "A checkpoint: if the user pressed Stop, `JobStopped` is raised."),
    ("except JobStopped", "STOPPED status", "A stop returns the `STOPPED` status (not `FAILED`); the ETL_JOBS_LOG row stays `FAIL`."),
    ("finally:", "always close", "The connections are always closed."),
], caption='ETLJob._run_main')}
{code_block(py('etl_engine.py', 'ETLJob.run'), notes=[
    ("after_failure", "failure steps", "If the job failed (not STOPPED), the 'after failure' steps run (for example a notification or a cleanup)."),
], caption='ETLJob.run')}
''')

    doc.section('engine-extract', 'Read, transform and write', f'''
<h3>Reading (extract)</h3>
{p('It builds the query (a whole table or a query after context resolution) and runs it on the source. If the query mentions `ETL_JOBS_LOG` and tETLLog is not enabled, a "bridge" reads that log table from the target instead.')}
{code_block(py('etl_engine.py', 'ETLJob.extract', max_lines=58), notes=[
    ("is_query = bool(query)", "table vs query", "If `source_table` contains SELECT / WITH / FROM it is treated as a query automatically."),
    ("resolve_context_variables(query, context)", "resolve context", "Resolves the context variables in the query."),
    ("self._etl_log_cfg()", "tETLLog skips the bridge", "When tETLLog is enabled `ETL_JOBS_LOG` is left exactly as written (no read from the target)."),
], caption='ETLJob.extract (excerpt)')}
<h3>Transforming (transform)</h3>
{p('Simple transformations on the DataFrame: renaming columns with the mapping (keeping only the mapped columns), filtering, de-duplication and type conversion.')}
{code_block(py('etl_engine.py', 'ETLJob.transform', max_lines=40), notes=[
    ("df.rename(columns=column_mapping)", "apply tMap mapping", "Renames columns from source names to target names."),
    ("df = df[mapped_target_cols]", "keep mapped columns only", "Only the mapped columns are kept; the rest are dropped."),
    ("operator == 'equals'", "simple row filters", "Simple filters: equals / contains / greater_than / less_than."),
], caption='ETLJob.transform (excerpt)')}
<h3>Writing and the data actions</h3>
{p('`insert` writes directly with pandas. The other actions (update / upsert / delete / SCD) run row by row with SQLAlchemy, and every batch (`batch_size`) is its own transaction.')}
{code_block(py('etl_engine.py', 'DatabaseConnector.apply_dataframe_action', max_lines=70), notes=[
    ("aliases = {", "accept UI labels", "Accepts labels written with spaces and normalises them (`insert or update` becomes `insert_or_update`)."),
    ("Match keys are required", "keys needed for non-insert", "Every action other than `insert` needs `match_keys`."),
    ("bs = int(batch_size or 0)", "batch = transaction", "The batch size; each batch gets its own `engine.begin()`, which means its own commit."),
    ("scd_type_2", "history rows", "SCD2: closes the old row (end date + is_current) and inserts a new row."),
], caption='apply_dataframe_action (excerpt)')}
{code_block(py('etl_engine.py', 'DatabaseConnector._insert_part'), notes=[
    ("engine.begin()", "one commit per batch", "Each batch runs inside `engine.begin()`: it is committed as soon as it finishes."),
    ("session_replication_role", "PostgreSQL only", "On PostgreSQL foreign-key checks are switched off during the load (for dimension tables)."),
    ("on_conflict_do_nothing", "idempotent insert", "The insert ignores conflicts instead of failing."),
], caption='_insert_part: write one batch with its own commit')}
{callout('warn', 'With `batch_size`, if the job fails halfway the batches that were already committed stay in the table (there is no rollback for them). With `insert` rows can be duplicated if you re-run; use `insert_or_update` for safe re-runs.', 'Note:')}
''')

    doc.section('engine-stream', 'Streaming writes in batches', f'''
{p('The original problem: reading fetched every row first and only then writing started, so the target table stayed empty during the whole read. With `batch_size` the job now **reads N rows, writes them and commits, then continues**. This reduces locks and undo usage on big tables.')}
{code_block(py('etl_engine.py', 'ETLJob._can_stream'), notes=[
    ("remove_duplicates", "needs all rows", "De-duplication needs all of the data, so there is no streaming with it."),
    ("join_rules", "joins need all rows", "The same applies to tJoin."),
], caption='_can_stream: when to use streaming')}
{code_block(py('etl_engine.py', 'ETLJob._run_streaming'), notes=[
    ("chunks = self.extract()", "generator of DataFrames", "In streaming mode `extract` returns a generator of DataFrames instead of one DataFrame."),
    ("self.transform(chunk, quiet=True)", "per-chunk transform", "Transform each chunk (without repeating the log lines)."),
    ("apply_dataframe_action(", "write + commit", "Write the chunk with its own commit."),
    ("self.rows_processed = total", "live counter", "The counter counts the rows that were actually **written**."),
    ("on_rows", "UI progress hook", "A callback that updates `JobLog.rows_processed` so the screen updates live."),
], caption='_run_streaming')}
{code_block(py('etl_engine.py', 'ETLJob._iter_query'), notes=[
    ("chunksize=size", "pandas chunked read", "`read_sql(..., chunksize=N)` returns the rows in batches from the same cursor."),
], caption='_iter_query')}
{callout('info', 'The read stays open while the job writes. On Oracle, if the source table is being modified during a long run, `ORA-01555 (snapshot too old)` can appear.')}
''')

    doc.section('engine-stop', 'Stop and live progress', f'''
{p('Stopping is **cooperative**: the button sets a flag on the `ETLJob`, the code checks it between stages and between batches, and we also try to cancel the running query on the database itself.')}
{code_block(py('etl_engine.py', 'ETLJob.request_stop'), notes=[
    ("self.stop_event.set()", "set the flag", "The flag that `_check_stop()` looks at."),
    ("'cancel', 'interrupt'", "cancel the running query", "`cancel()` on Oracle and PostgreSQL, `interrupt()` on SQLite: it cuts the running query."),
], caption='request_stop')}
{code_block(py('jobs_extended.py', 'stop_job'), notes=[
    ("_ACTIVE_JOBS.get(rl.id)", "find the real worker", "A registry of the jobs running right now (`log_id` to `ETLJob`); it is what carries the stop to the real worker."),
    ("rl.status = 'STOPPED'", "orphan logs only closed", "Orphan logs (the app was closed during a run) are simply closed, with no worker to stop."),
], caption='stop_job (jobs_extended.py)')}
<h3>Live progress</h3>
{code_block(lines('jobs_extended.py', r'# Live progress', r'etl_job.on_log = _live', include_end=True), notes=[
    ("def _live(job_obj, message)", "called for every log line", "Every log line is sent to this callback."),
    ("Committed", "parse progress", "The row count is read from the `Committed X/Y` and `Rows extracted` lines."),
    ("db.session.commit()", "UI polls this row", "The screen polls `/api/jobs/logs/<id>` about every 0.6 seconds and reads this row."),
], caption='Live progress inside execute_job_sync')}
''')

    doc.section('engine-log', 'tETLLog: recording runs in ETL_JOBS_LOG', f'''
{p('A component that calls a procedure in your database when the job starts (it writes a `FAIL` row) and another one when the job succeeds (it turns the row into `SUCCESS`). The first procedure returns the ID through an OUT parameter.')}
{code_block(py('etl_engine.py', 'ETLJob.log_job_start'), notes=[
    ("cur.var(int)", "OUT variable", "An OUT variable to receive the ID that the procedure returns."),
    ("cur.callproc(proc, [job_name, out])", "call the INSERT procedure", "Calls `SET_ETL_JOB_INSRT_STATUS(job_name, OUT id)`."),
    ("self.etl_log_id", "kept for the end", "The ID is kept so the end procedure updates the same row."),
    ("conn.commit()", "procedure commits too", "A safety commit."),
], caption='log_job_start (Oracle / PostgreSQL)')}
{SNIPPET_SQL}
''')


SNIPPET_SQL = code_block(snippet(r"""
CREATE OR REPLACE PROCEDURE LDM_BORG.SET_ETL_JOB_INSRT_STATUS(P_JOB_NAME VARCHAR2, P_ID OUT NUMBER) AS
BEGIN
    SELECT ETL_LOG_ID_SEQ.NEXTVAL INTO P_ID FROM DUAL;
    INSERT INTO ETL_JOBS_LOG(ID, JOB_NAME, START_DATE, STATUS_FLAG, STATUS_DESC)
    VALUES (P_ID, P_JOB_NAME, SYSDATE, 2, 'FAIL');   -- starts as FAIL
    COMMIT;
END;
/
CREATE OR REPLACE PROCEDURE LDM_BORG.SET_ETL_JOB_UPDT_STATUS(P_ID NUMBER) AS
BEGIN
    UPDATE ETL_JOBS_LOG SET END_DATE = SYSDATE, STATUS_FLAG = 1, STATUS_DESC = 'SUCCESS' WHERE ID = P_ID;
    COMMIT;
END;
/
""", 'sql'), caption='The procedures expected in the database (example)')
