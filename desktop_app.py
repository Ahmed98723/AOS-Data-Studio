"""Windows desktop launcher for AOS Studio (Advanced Orchestration Studio).

It hosts the existing Flask application locally and displays it in a native
WebView window. The web version remains available through server.py/run.bat.
"""

import os
import sys

# Headless mode used by built packages (Task Scheduler): no window, no server.
#   "AOS Studio.exe" --aos-cli --package <dir|package.json> [--job NAME]
if '--aos-cli' in sys.argv:
    import aos_cli
    sys.exit(aos_cli.main([a for a in sys.argv[1:] if a != '--aos-cli']))

import threading
import time
from urllib import request as urlrequest

import webview

from server import app, db


HOST = '127.0.0.1'
PORT = int(os.getenv('AOS_DESKTOP_PORT', '5000'))
APP_URL = f'http://{HOST}:{PORT}'


def run_server():
    with app.app_context():
        db.create_all()
        try:
            from server import encrypt_legacy_passwords
            encrypt_legacy_passwords()
        except Exception:
            pass
        try:
            from jobs_extended import close_orphan_logs
            close_orphan_logs()
        except Exception:
            pass
    app.run(host=HOST, port=PORT, debug=False, use_reloader=False)


def wait_for_server(timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urlrequest.urlopen(f'{APP_URL}/health', timeout=1) as response:
                if response.status == 200:
                    return
        except Exception:
            time.sleep(0.2)
    raise RuntimeError('AOS Studio local server did not start.')


def resource_path(filename):
    base_dir = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base_dir, filename)


if __name__ == '__main__':
    threading.Thread(target=run_server, daemon=True, name='aos-etl-server').start()
    wait_for_server()
    webview.create_window(
        'AOS Studio - Advanced Orchestration Studio',
        APP_URL,
        width=1440,
        height=900,
        min_size=(1024, 700),
    )
    # Without this the embedded browser silently ignores every file download
    # (Export job/project, Build job .zip, backups...).
    webview.settings['ALLOW_DOWNLOADS'] = True
    webview.start(icon=resource_path('app.ico'))
