"""Documentation content, part B: steps, execution flow, Talend import, build/schedule, frontend, desktop, security, FAQ."""

from docgen import (callout, code_block, esc, js, lines, p, py, snippet, table, ul, ol, whole)
from content_a import flow


def add(doc):
    # ------------------------------------------------------------------ steps
    doc.section('steps', 'Steps: tProcedure and tSQLExec', f'''
{p('Step components run **around** the main flow (not inside it). Each step is stored as an element of `job.config["steps"]`:')}
{code_block(snippet(r"""
{
  "id": "node_x1", "type": "procedure",        // procedure | sql
  "name": "Set job start",
  "when": "before",                             // before | after_success | after_failure
  "order": 1, "stop_on_error": true,
  "connection_id": "",                          // empty = the job's target connection
  "kind": "procedure", "schema": "LDM_BORG", "procedure": "SET_ETL_JOB_INSRT_STATUS",
  "params": [
    {"name": "P_JOB_NAME", "direction": "IN",  "type": "STRING", "value": "context.JOB"},
    {"name": "P_ID",       "direction": "OUT", "type": "NUMBER", "value": ""}
  ]
}
""", 'json'), notes=[
    ('"when"', "phase", "The phase: before the flow, after it succeeds, or after it fails."),
    ('"order"', "left-to-right in the designer", "The order inside the same phase; it comes from the node's position on the canvas (left to right)."),
    ('"direction": "OUT"', "returned to the context", "OUT values go into the context, so they are available as `context.P_ID` to the following steps and to the query."),
], caption='A step inside job.config')}
<h3>Parameter values</h3>
{table(['Form', 'Meaning'], [
    ['`abc`  or  `123`', 'A literal value (converted to the chosen type)'],
    ['`context.NAME`', 'A value from the job\'s context (for example `Full_Load`)'],
    ['`${OUT_NAME}`', 'An OUT value returned by an earlier step'],
    ['`SYSDATE` / `NOW`', 'The current date and time'],
    ['empty or `NULL`', 'NULL'],
])}
{code_block(py('etl_steps.py', 'resolve_value'), notes=[
    ("s.lower() in ('sysdate'", "special tokens", "Special words for the current date and time."),
    ("_TOKEN.fullmatch(s)", "keeps the native type", "If the value is a lone token (`context.X`) it is returned with its native type (a number stays a number)."),
    ("_lookup(", "case-insensitive lookup", "OUT values are searched first, then the context (letter case is ignored)."),
], caption='resolve_value (etl_steps.py)')}
<h3>Calling the procedure on each database</h3>
{table(['Database', 'Approach', 'Note'], [
    ['Oracle', '`cursor.callproc` / `callfunc` with `cur.var` variables', 'IN, OUT and IN OUT'],
    ['PostgreSQL', '`CALL schema.proc(%s, NULL::numeric)` and `SELECT fn(...)`', 'OUT parameters are sent as `NULL::type` and read from the result row'],
    ['MySQL / MariaDB', '`SET @aos_p0`, `CALL`, then `SELECT @aos_p0`', 'Session variables for OUT parameters'],
    ['SQL Server / Snowflake', 'Not supported', 'The engine itself cannot connect to them yet'],
])}
{code_block(py('etl_steps.py', '_call_oracle'), notes=[
    ("db_types = {", "python type -> Oracle type", "Maps the parameter type to an Oracle type."),
    ("cur.var(t)", "OUT / IN OUT variable", "A variable bound to the cursor that receives the OUT value."),
    ("cur.callproc(name, args)", "run the procedure", "Runs the procedure."),
    ("var.getvalue()", "read the OUT value", "Reads the value after execution."),
    ("conn.commit()", "commit the step", "Each step is committed."),
], caption='_call_oracle')}
{code_block(py('etl_steps.py', '_call_postgres'), notes=[
    ("NULL::", "typed NULL for OUT params", "OUT parameters are passed as a typed `NULL` so PostgreSQL can pick the right overload."),
    ("CALL {name}", "procedures use CALL", "PostgreSQL procedures are called with `CALL`, functions with `SELECT`."),
    ("zip(out_params, row", "map OUT values", "The OUT values come back in a single row, in the same order as the parameters."),
], caption='_call_postgres')}
{code_block(py('etl_steps.py', 'run_step'), notes=[
    ("DatabaseConnector(conn_config)", "own connection", "Each step opens its own connection (its own transaction)."),
    ("finally:", "always disconnect", "The connection is closed even if the step fails."),
], caption='run_step')}
<h3>Hooking the steps into the job</h3>
{code_block(py('etl_engine.py', 'ETLJob._run_steps'), notes=[
    ("x.get('when', 'before') == when", "filter by phase", "Selects only the steps of the requested phase."),
    ("steps.sort(key=lambda x: x.get('order', 0))", "ordered", "Sorts them."),
    ("self.runtime_vars.update(visible)", "OUT -> variables", "The OUT values are kept for the following steps."),
    ("self.config.setdefault('context', {})", "OUT -> context", "They also go into the context, so the query can use them (`context.P_ID`)."),
    ("if stop:", "stop_on_error", "If the step fails and `stop_on_error` is on, the job fails."),
], caption='ETLJob._run_steps')}
{callout('info', '"After failure" steps run only when the status is `FAILED`; they do not run for `STOPPED` (a user stop).')}
''')

    # ------------------------------------------------------------------ execution flow
    doc.section('execution', 'Run path: from the UI to the engine', f'''
{flow([
    ('The UI', 'The Run button calls `POST /api/jobs/<id>/execute` (returns `202` with a `log_id`)'),
    ('execute_job_async', 'Creates a `JobLog` row with status RUNNING and starts a background **thread**'),
    ('_execute_job_thread', 'Opens an app context and calls `execute_job_sync`'),
    ('execute_job_sync', 'Builds the `ETLJob` from the connections and the config, and adds the live callbacks'),
    ('ETLJob.run()', 'Runs the full path (connect, steps, read/write, steps, tETLLog)'),
    ('The UI (polling)', 'Calls `GET /api/jobs/logs/<log_id>` about every 0.6 seconds and shows the log and the counter until the status changes'),
])}
{code_block(py('jobs_extended.py', 'execute_job_async'), notes=[
    ("Project.query.filter_by(id=job.project_id, user_id=current_user.id)", "ownership check", "Makes sure the job belongs to a project of the current user."),
    ("runtime_context = req_data.get('context')", "per-run context", "The UI sends the `Full_Load` and `Time_Zone` chosen for this run."),
    ("Thread(target=_execute_job_thread", "background worker", "The work runs in a thread so the API can answer immediately."),
    ("}), 202", "202 Accepted", "The answer is `202`: execution has started, not finished."),
], caption='execute_job_async')}
{code_block(lines('jobs_extended.py', r'merged_config = dict\(job.config', r'additional_sources = \[\]'), notes=[
    ("existing_context.update(runtime_context)", "run-time overrides", "Context values chosen at run time win over the ones saved in the job."),
    ("'Time_Zone'", "safe defaults", "Default values when they are not supplied."),
], caption='Preparing the context inside execute_job_sync')}
{code_block(lines('jobs_extended.py', r'# connections used by tProcedure', r'etl_job.on_log = _live'), notes=[
    ("step_conns = {}", "connections used by steps", "Steps can use connections other than the source and target, so they are prepared here."),
    ("etl_job.step_connections = step_conns", "hand them to the engine", "They are handed to the ETLJob."),
], caption='Wiring the connections of the steps')}
<h3>Running without the UI (Task Scheduler)</h3>
{p('`aos_cli.py` builds the same `ETLJob`, but from `package.json` instead of the application database. This is what the generated `.bat` runs:')}
{code_block(py('aos_cli.py', 'run_job', max_lines=60), notes=[
    ("connections.get(job.get('source_connection_id'))", "from the package", "The connections come from `package.json` (not from the database)."),
    ("etl.step_connections", "steps connections", "The same wiring for the steps."),
    ("return etl.run()", "same engine", "Exactly the same engine."),
], caption='aos_cli.run_job')}
{code_block(py('aos_cli.py', '_Lock'), notes=[
    ("LOCK_STALE_SECONDS", "ignore very old locks", "A lock older than 12 hours is considered stale and ignored."),
    ("write_text(", "lock file", "A `.running.lock` file prevents two overlapping runs of the same package."),
], caption='_Lock: preventing overlapping runs')}
{table(['Exit code', 'Meaning'], [['0', 'All jobs succeeded'], ['1', 'A job failed'], ['2', 'Problem with the package or the setup'], ['3', 'A previous run is still running']])}
''')

    # ------------------------------------------------------------------ talend
    doc.section('talend', 'Importing Talend projects', f'''
{p('The goal: upload a zip of a Talend project (the project folder, or Export Items) and have its jobs converted into a ready-to-run AOS project, without rebuilding anything.')}
{flow([
    ('Extract', 'Unzip safely (zip-slip protection) and look for `process/*.item`, `context/*.item` and `metadata/connections/*.item`'),
    ('Read the context', 'The `Default` values from the job and from the context repository'),
    ('Parse each process', 'Extract the nodes (`componentName`) and the FLOW connections'),
    ('Build the chains', 'Every path `tXxxInput > (tMap...) > tXxxOutput` becomes an AOS job'),
    ('Connections', 'Convert HOST/PORT/DBNAME/USER into a DBConnection, reusing an identical one'),
    ('Report', 'The jobs, the new connections, the ones that need a password, and the warnings'),
])}
<h3>Component mapping</h3>
{table(['Talend', 'AOS', 'Note'], [
    ['`tOracleInput` · `tPostgresqlInput` · `tMysqlInput` · `tMSSqlInput` · `tDBInput`', 'Source (`source_query` or `source_table`)', 'The query is stored as is and resolved by the engine'],
    ['`tOracleOutput` · `tPostgresqlOutput` · `tDBOutput` ...', 'Target (`target_table` + `data_action` + `match_keys`)', '`key="true"` in the schema becomes `match_keys`'],
    ['`tMap` (simple `row1.COL` expressions)', '`column_mapping`', 'Complex expressions become a warning'],
    ['`tUniqRow`', '`remove_duplicates`', ''],
    ['`tOracleConnection` (shared)', 'DBConnection', 'Resolved from `USE_EXISTING_CONNECTION`'],
    ['`tRunJob` · `tJava` · file components ...', 'Not supported', 'Shown as warnings in the report'],
])}
{code_block(py('talend_import.py', 'eval_java'), notes=[
    ("s.lower() in ('true', 'false')", "literals", "Literal values are understood directly."),
    ("context\\.(\\w+)", "context.NAME", "References to `context.X` are resolved from the Default values."),
    ("ok = False", "unresolved -> warn", "If a variable has no value we record a warning instead of guessing."),
], caption='eval_java: evaluating simple Java expressions (Talend connections)')}
{code_block(py('talend_import.py', 'classify'), notes=[
    ("FAMILIES", "database families", "The supported families: Oracle, PostgreSQL, MySQL, MSSql..."),
    ("return 'input', fam", "component role", "Every component is classified: input / output / connection / passthrough..."),
], caption='classify: classifying the components')}
{code_block(py('talend_import.py', '_parse_tmap'), notes=[
    ("mapperTableEntries", "tMap rows", "Each tMap row is a target column with an expression."),
    ("re.fullmatch(r'\\w+\\.(\\w+)', expr)", "simple expressions only", "Only the `row1.COL` form becomes a mapping; the rest is reported."),
], caption='_parse_tmap')}
{code_block(lines('talend_import.py', r'# Build the chains', r'    jobs = \[\]'), notes=[
    ("successors.setdefault", "graph of FLOW links", "Builds the map of links from the FLOW connections."),
    ("def walk(start)", "input -> output paths", "Walks from every input to every output; each path becomes a job."),
], caption='Building the input > output chains')}
{callout('warn', 'Encrypted Talend passwords (`enc:routine.encryption.key...`) **cannot be decrypted**: the connection is created with an empty password, and the report tells you which ones need one. Also, a tMap with lookups / joins or complex Java expressions needs to be rebuilt by hand.', 'Known limits:')}
<h3>Entry point (API)</h3>
{code_block(py('project_tools.py', 'import_project', max_lines=75), notes=[
    ("zipfile.is_zipfile(path)", "detect the archive", "Detects the type: Talend, or an AOS backup (project / workspace)."),
    ("WORKSPACE_FORMAT", "whole workspace backup", "A workspace backup contains one zip per project."),
    ("_restore_talend(", "Talend path", "The Talend path."),
    ("srv.db.session.rollback()", "all or nothing", "If anything fails the whole import is cancelled."),
], caption='import_project')}
''')

    # ------------------------------------------------------------------ export / build
    doc.section('buildexport', 'Export, Backup, Build and Task Scheduler', f'''
<h3>Project backup</h3>
{p('The zip contains `manifest.json`, `project.json`, `connections.json` and `jobs/*.json`. Only the connections the jobs actually use are included (source, target, the steps\' connections and the join connections).')}
{code_block(py('project_tools.py', '_project_backup_zip'), notes=[
    ("_extra_connection_ids(j.config)", "all referenced connections", "Collects every connection mentioned in the job (even inside the steps)."),
    ("includes_credentials", "passwords optional", "Passwords are optional: a checkbox in the UI."),
    ("z.writestr(f'jobs/", "one file per job", "One file per job, in order."),
], caption='_project_backup_zip')}
{code_block(py('project_tools.py', '_remap_config_connections'), notes=[
    ("conn_map", "old id -> new id", "After an import the connections get new ids; the ids stored inside the config must be updated."),
], caption='_remap_config_connections: fixing ids after an import')}
<h3>The run package (Build)</h3>
{flow([
    ('Build Job / Build Project', 'Collect the chosen jobs in `queue_order`'),
    ('package.json', 'A copy of the jobs + the connections they use (with passwords)'),
    ('run_<name>.bat', 'Runs `aos_cli.py` (or the exe with `--aos-cli`)'),
    ('schedule_daily.bat', 'Registers a daily task in Task Scheduler'),
    ('logs\\', 'One log file per run (the last 30 are kept)'),
])}
{code_block(lines('project_tools.py', r"run_bat = f'run_", r"Path\(pkg_dir, run_bat\)"), notes=[
    ("setup_lines", "locate python or the exe", "Locates the Python interpreter (or the frozen exe) with a path written into the `.bat`."),
    ("--package", "headless run", "Runs the package with no UI."),
    ("exit /b %AOS_EXIT%", "propagate the exit code", "Returns the exit code to Task Scheduler (0 = success)."),
], caption='Generating run_*.bat')}
{code_block(snippet(r"""
@echo off
setlocal
set "AOS_HOME=D:\\Ahmed\\Tools\\AOS-Data-Studio-COMPLETE-v2.0\\AOS-Data-Studio-Complete"
if not defined AOS_PYTHON set "AOS_PYTHON=%AOS_HOME%\\venv\\Scripts\\python.exe"
cd /d "%~dp0"
"%AOS_PYTHON%" "%AOS_HOME%\\aos_cli.py" --package "%~dp0package.json" %*
set "AOS_EXIT=%ERRORLEVEL%"
exit /b %AOS_EXIT%
""".replace('\\\\', '\\'), 'bat'), caption='An example of the generated run_*.bat')}
{p('Run examples: `run_x.bat --context Full_Load=1` (change a context value), `run_x.bat --job "name"` (a single job), `run_x.bat --continue-on-error`.')}
<h3>Windows Task Scheduler</h3>
{code_block(py('project_tools.py', '_create_task'), notes=[
    ("os.name != 'nt'", "Windows only", "The scheduler exists on Windows only."),
    ("[01]\\d|2[0-3]", "HH:MM validation", "Validates the 24-hour time format."),
    ("'schtasks', '/Create'", "schtasks command", "Calls `schtasks` and registers a daily task."),
], caption='_create_task')}
{callout('warn', '`package.json` contains the passwords of the connections it uses. Keep the Build folder somewhere safe, and if you move the application rebuild the package because the `AOS_HOME` path is written inside the `.bat`.')}
''')

    # ------------------------------------------------------------------ frontend
    doc.section('frontend', 'The UI (index.html)', f'''
{p('The whole UI is one file with three parts: **CSS** (a design system based on variables), **HTML** (the shell, the views and the modals) and **JavaScript** (the logic). There is no framework, so everything is a plain `function` on the window.')}
<h3>Design system and theme</h3>
{p('All colours are CSS variables on `:root` and are switched with `data-theme="light"`. The default theme is Dark, saved in `localStorage` (key `aos-theme`).')}
{code_block(lines('index.html', r'^\s+:root \{', r'color-scheme: dark;', include_end=True), notes=[
    ("--brand1", "brand colors from the logo", "The brand colours (cyan to blue) come from the logo."),
    ("--row-h", "fixed table row height", "The table row height is fixed; this is what lets us compute how many rows fit on a page."),
], caption='Design variables (CSS)')}
<h3>Paginated tables instead of scrolling</h3>
{p('Instead of scrolling the page, every table computes how many rows fit in the free space and splits the rest into pages. One engine (`tblSet` / `tblRender`) serves the three tables (connections, projects, jobs).')}
{code_block(js('index.html', 'tblPageSize'), notes=[
    ("wrap.clientHeight", "free height", "The height available to the table."),
    ("Math.floor(", "rows that fit", "Rows per page = the free height divided by the row height (after subtracting the table header)."),
], caption='tblPageSize')}
{code_block(js('index.html', 'tblRender'), notes=[
    ("clientHeight) return", "skip hidden views", "A hidden view is not drawn (it is drawn when it becomes visible)."),
    ("t.q ? t.rows.filter", "search", "Search filters the rows before paging."),
    ("pager.innerHTML", "1-8 of 40 < >", "The pager bar."),
], caption='tblRender')}
{callout('tip', 'The view is redrawn when the window is resized (`resize` with a debounce), so the number of rows adapts to the screen.')}

<h3>The Visual Designer</h3>
{p('The canvas uses a single **world** (`#studio-world`) that is moved and scaled with a CSS transform, so every node and link inside it has fixed "world" coordinates. Converting mouse coordinates to world coordinates happens in `toWorld`. The result: pan and zoom with no scrollbars.')}
{code_block(js('index.html', 'toWorld'), notes=[("VIEW.z", "zoom factor", "Coordinate = (mouse position - view offset) / zoom scale.")], caption='toWorld')}
{code_block(js('index.html', 'setZoom'), notes=[
    ("Math.min(2, Math.max(0.3, z))", "zoom limits", "Zoom limits between 30% and 200%."),
    ("wx = (px - VIEW.x) / VIEW.z", "point under the cursor", "The world point under the mouse before the zoom..."),
    ("VIEW.x = px - wx * z", "keep it under the cursor", "...and we keep it under the mouse after the zoom."),
], caption='setZoom: zoom around the mouse')}
{code_block(js('index.html', 'fitView'), notes=[
    ("Math.min(...studioNodes.map(n => n.x))", "bounding box", "The bounds of all the nodes."),
    ("Math.min(1.15,", "don't over-zoom", "Fit never zooms in past 115%."),
], caption='fitView')}
{code_block(js('index.html', 'drawConnections'), notes=[
    ("linkPath(a, b)", "cubic Bezier", "A Bezier curve from a node's output to the next node's input."),
    ('class="link-hit"', "wide invisible hit-area", "A wide transparent path so hover and click are easy."),
    ('class="link-del"', "delete button on hover", "The delete button appears on hover only (CSS)."),
    ("marker-end", "arrow head", "The arrow head."),
], caption='drawConnections')}
{code_block(js('index.html', 'connectNodes'), caption='connectNodes: connecting by dragging or by clicking')}
<h3>From the drawing to job.config</h3>
{p('On save the nodes become `config`: the first source and target decide the connections and tables, `tMap` provides the `column_mapping`, and the steps are collected in the order of their position on the canvas.')}
{code_block(lines('index.html', r"steps: studioNodes.filter\(x => x.type === 'step'\)", r"etl_log: \(\(\) =>"), notes=[
    (".sort((a, b) => (a.x - b.x)", "left-to-right order", "Step order = their position from left to right."),
    ("stop_on_error", "per step", "The option to stop the job when the step fails."),
], caption='Collecting the steps on save')}
{callout('info', '`visual_layout` is stored in the config for drawing only (positions and links); the real execution relies on the other keys (`source_query`, `column_mapping`, `steps` ...).')}
''')

    # ------------------------------------------------------------------ desktop
    doc.section('desktop', 'The desktop app and building the exe', f'''
{p('`desktop_app.py` starts the Flask server in a background thread on `127.0.0.1:5000` and opens a window (pywebview) on the same address. It also supports a headless mode for running packages.')}
{code_block(whole('desktop_app.py'), notes=[
    ("'--aos-cli' in sys.argv", "headless mode", "If started with `--aos-cli` it runs `aos_cli` and exits, with no window and no server."),
    ("threading.Thread(target=run_server", "server in the background", "The server runs in a background thread."),
    ("wait_for_server()", "wait for /health", "We wait for `/health` before opening the window."),
    ("webview.create_window", "native window", "The app window."),
], caption='desktop_app.py')}
<h3>Where the data lives</h3>
{p('In the exe the application database is saved in `%APPDATA%\\AOS ETL Studio\\aos_etl.db` (not inside the build folder), so rebuilding the exe never deletes your data.')}
{code_block(lines('server.py', r"^_default_db = ", count=14), notes=[
    ("sys, 'frozen'", "running as the packaged exe", "`sys.frozen` is True when the app is packaged with PyInstaller."),
    ("APPDATA", "persistent user data", "The user's folder: it survives every rebuild."),
    ("AOS_DATABASE_URL", "explicit override", "An environment variable to change the location if you want."),
], caption='Choosing the database location')}
<h3>Building</h3>
{code_block(whole('build_desktop.bat'), notes=[
    ("PyInstaller --noconfirm", "one long command", "The whole PyInstaller command is on one line; the table below explains each option."),
], caption='build_desktop.bat')}
{table(['Option', 'Meaning'], [
    ['`--onedir`', 'Build as a folder (`_internal` next to the exe) instead of one file; it opens faster'],
    ['`--windowed`', 'No console window'],
    ['`--icon app.ico`', 'The exe icon'],
    ['`--add-data "index.html;."`', 'Bundle the UI as a data file'],
    ['`--add-data "assets;assets"`', 'Bundle the logo and icons'],
    ['`--add-data "instantclient_19_24;..."`', 'Bundle the Oracle Instant Client (Thick mode for older Oracle databases)'],
    ['`--hidden-import aos_cli / talend_import / project_tools / etl_steps`', 'Modules imported inside functions, which PyInstaller does not see by itself'],
])}
{callout('danger', 'Close the app before building: if the exe is running, PyInstaller fails with `PermissionError: Access is denied` (and the message "Desktop application created" still appears even when the build failed!). Check the date of the exe file after the build.')}
''')

    # ------------------------------------------------------------------ testing
    doc.section('testing', 'Tests', f'''
{p('`test_suite.py` has 24 tests (health, auth, connections, projects, jobs, engine). Run it with `venv\\Scripts\\python.exe -m pytest -q test_suite.py`.')}
{callout('danger', 'The tests call `drop_all()` in the fixture. They must run on a **temporary database** or they will wipe real data. The code now sets `DATABASE_URL` before importing the server and refuses to run if the database is not a test database.', 'Important:')}
{code_block(lines('test_suite.py', r'^import os', r'^import pytest'), notes=[
    ("tempfile.mkdtemp", "throwaway database", "A database in a temporary folder."),
    ("os.environ['DATABASE_URL']", "set BEFORE importing server", "It is set **before** `from server import ...` because Flask-SQLAlchemy binds the engine at creation time."),
], caption='Protecting the real database in test_suite.py')}
{code_block(py('test_suite.py', 'client'), notes=[("refusing to run tests", "safety guard", "If the database is not the one chosen for tests, the test refuses to run.")], caption='fixture: client')}
''')

    # ------------------------------------------------------------------ security
    doc.section('security', 'Security and known limits', f'''
{table(['Topic', 'Current state', 'Recommendation'], [
    ['Connection passwords', 'Stored as plain text in the application database; never sent to the browser', 'Encrypt them in production and protect the database file'],
    ['Export / Build files', 'They contain the connection passwords (when enabled)', 'Keep them somewhere safe, and untick the checkbox if you do not need them'],
    ['`SECRET_KEY`', 'A default value in the code when no environment variable is set', 'Set `SECRET_KEY` in `.env` for any deployment'],
    ['CORS', 'Only localhost is allowed', 'Keep it that way'],
    ['Encrypted Talend passwords', 'Cannot be decrypted', 'Enter them by hand after the import'],
    ['SQL in steps and `source_query`', 'Executed as written (by the user themselves)', 'Use a database account with limited privileges'],
    ['Procedures', 'Oracle / PostgreSQL / MySQL only', 'SQL Server is not supported yet'],
])}
<h3>Common errors and fixes</h3>
{table(['Message / symptom', 'Cause', 'Fix'], [
    ['`column ... already present in table` or `Column mapping error`', 'Two source columns are mapped to the same target column', 'Keep one mapping per target column in the tMap'],
    ['`invalid input syntax for type numeric`', 'A text value (such as a GUID) is going into a numeric column', 'Check the column mapping or change the target column type'],
    ['`no partition of relation ... found for row`', 'A partitioned PostgreSQL table has no partition for that date', 'Add partitions for the needed range (or a default partition)'],
    ['`ORA-01555`', 'A long read from a source that is being modified', 'Shorten the read time or raise the undo retention'],
    ['`ORA-06550` / `ORA-00942` with tETLLog', 'The procedure does not exist or there is no EXECUTE privilege', 'Check the schema, the procedure name and the user\'s privileges'],
    ['Rows Processed stays 0 during a run', 'The job is still reading (no `batch_size`)', 'Set `batch_size` to enable streaming writes'],
    ['The build failed with `PermissionError`', 'The exe is running', 'Close the app and rebuild'],
    ['Port 5000 is busy', 'Another copy of the app / server is running', 'Close the other copy'],
    ['Login returns 500 after running the tests', 'The tests used to wipe the real database (in the past)', 'Fixed: the tests now use a temporary database'],
])}
''')

    # ------------------------------------------------------------------ extend
    doc.section('extend', 'Extending the program', f'''
<h3>Adding a new component to the Designer</h3>
{ol([
    '**The palette:** add a `.palette-node` element with `ondragstart="handleDragStart(event, \'<type>\', \'<component>\')"` in the right group.',
    '**`componentCatalog`:** add the name and the icon.',
    '**`handleDrop`:** add the default settings of the node (a function like `defaultStepConfig`).',
    '**The node look:** `nodeIcon` and `nodeSub` (the description line); if it has no ports, add it to the portless list in `renderNodes`.',
    '**The properties panel:** add a form in `#studio-properties` and wire it in `showPropertiesPanel` and `updateSelectedNode`.',
    '**Saving:** turn the node into a key of `job.config` inside `compileAndSaveVisualJob`.',
    '**The engine:** implement the key in `etl_engine.py` (or `etl_steps.py` for a step), and add validation in `validate_steps` / `_validate_mapping`.',
    '**Build and Backup:** if it refers to connections, add them in `_extra_connection_ids` and `_remap_config_connections`.',
])}
<h3>Adding a database type</h3>
{ol([
    'Add the case in `DatabaseConnector.connect` (and in `get_sqlalchemy_engine` if it supports SQLAlchemy).',
    'Add column reading in `get_connection_columns` (server.py) and the connection type in `SUPPORTED_SOURCE_TYPES`.',
    'If it has procedures: add a `_call_<db>` function in `etl_steps.py`.',
    'Add the family to `FAMILIES` in `talend_import.py` if Talend uses it.',
])}
<h3>Updating this document</h3>
{p('Run `venv\\Scripts\\python.exe docs\\build_docs.py`. It pulls the code from the real files and regenerates `docs/AOS-Studio-Documentation.html`. If you renamed a function mentioned here, the script tells you which one.')}
''')
