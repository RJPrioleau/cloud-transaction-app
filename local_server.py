"""Local-only server entry point used by start_app.ps1."""
import hashlib
import os
from pathlib import Path
import socket
import subprocess
import sys

from werkzeug.serving import BaseWSGIServer


PROJECT_ROOT = Path(__file__).resolve().parent


def source_fingerprint(root=PROJECT_ROOT):
    digest = hashlib.sha256()
    files = sorted(root.glob("*.py")) + sorted((root / "templates").glob("*.html"))
    for path in files:
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()[:12]


class ExclusiveLocalServer(BaseWSGIServer):
    allow_reuse_address = False

    def server_bind(self):
        if sys.platform == "win32":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def serve_local(app, port=5000):
    fingerprint = source_fingerprint()

    def local_status():
        return {
            "application": "cloud-transaction-app",
            "project_root": str(PROJECT_ROOT),
            "pid": os.getpid(),
            "fingerprint": fingerprint,
            "sandbox": bool(app.config.get("SANDBOX_WORKSPACE")),
        }

    app.add_url_rule("/_local/status", "local_status", local_status)
    server = ExclusiveLocalServer("127.0.0.1", port, app)
    print(f"Cloud Transaction App [{fingerprint}] http://127.0.0.1:{port}", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    arguments = sys.argv[1:]
    sandbox_mode = "--sandbox" in arguments
    if sandbox_mode:
        arguments.remove("--sandbox")
    if arguments == ["--fingerprint"]:
        print(source_fingerprint())
    elif arguments == ["--start-background"]:
        child = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve())] + (["--sandbox"] if sandbox_mode else []),
            cwd=PROJECT_ROOT,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
        )
        print(child.pid)
    elif not arguments:
        os.chdir(PROJECT_ROOT)
        log_folder = PROJECT_ROOT / "logs"
        log_folder.mkdir(exist_ok=True)
        log_name = "sandbox-server.log" if sandbox_mode else "local-server.log"
        log_file = (log_folder / log_name).open("a", encoding="utf-8", buffering=1)
        sys.stdout = log_file
        sys.stderr = log_file
        from app import app

        if sandbox_mode:
            from sandbox_routes import configure_sandbox
            from sandbox_workspace import SandboxWorkspace

            configure_sandbox(app, SandboxWorkspace(PROJECT_ROOT / "instance" / "sandbox"))
        serve_local(app, port=5001 if sandbox_mode else 5000)
    else:
        raise SystemExit("Unsupported local server arguments.")
