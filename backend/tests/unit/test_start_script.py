"""start.sh must leave a running copy alone and say plainly why it did not start.

On December 4, 2026 the owner started the app while a copy was already running: the second copy failed to bind the
port, and its clean-up on exit stopped the first copy's Celery workers."""
import shutil
import socket
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
pytestmark = pytest.mark.skipif(not (shutil.which("bash") and shutil.which("curl")), reason="bash and curl needed")


class _Health(BaseHTTPRequestHandler):
    def do_GET(self):   # noqa: N802
        body = b'{"status":"ok"}'
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def _run(port: int, *args: str) -> subprocess.CompletedProcess:
    import os

    return subprocess.run(["bash", str(ROOT / "start.sh"), *args], capture_output=True, text=True, cwd=ROOT,
                          timeout=60, env={**os.environ, "AIMM_PORT": str(port)})


def test_second_start_reports_the_running_copy_and_starts_nothing():
    server = HTTPServer(("127.0.0.1", 0), _Health)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        out = _run(port, "--api")
    finally:
        server.shutdown()
        server.server_close()
    assert out.returncode == 0, out.stderr
    assert f"already running: http://localhost:{port}" in out.stdout and "Nothing was started" in out.stdout
    for line in ("Celery worker", "Starting FastAPI", "Stopping Celery worker", "Virtual environment"):
        assert line not in out.stdout, line   # no worker started, none stopped, nothing bound


@pytest.mark.skipif(not shutil.which("ss"), reason="ss needed")
def test_port_held_by_another_program_is_named():
    with socket.socket() as other:   # listens, but is not this app: it never answers the health request
        other.bind(("127.0.0.1", 0))
        other.listen(1)
        out = _run(other.getsockname()[1], "--api")
    assert out.returncode == 1
    assert "in use by another program" in out.stdout and "Celery worker" not in out.stdout
