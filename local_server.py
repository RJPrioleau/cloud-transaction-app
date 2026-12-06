"""Local-only server entry point used by start_app.ps1."""
import hashlib
import os
from pathlib import Path
import re
import socket
import subprocess
import sys

from werkzeug.serving import ThreadedWSGIServer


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


class ExclusiveLocalServer(ThreadedWSGIServer):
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
            "sheets_test": bool(app.config.get("SHEETS_TEST_WORKBOOK")),
        }

    app.add_url_rule("/_local/status", "local_status", local_status)
    server = ExclusiveLocalServer("127.0.0.1", port, app)
    print(f"Cloud Transaction App [{fingerprint}] http://127.0.0.1:{port}", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()


def test_workbook_id(root):
    workbook_id = os.environ.get("BILL_PAY_TEST_SPREADSHEET_ID")
    settings = root / "instance" / "sheets-test-workbook-id.txt"
    if workbook_id is None and settings.is_file():
        workbook_id = settings.read_text(encoding="utf-8-sig").strip()
    if not workbook_id or not re.fullmatch(r"[A-Za-z0-9_-]{20,128}", workbook_id):
        raise ValueError("Set BILL_PAY_TEST_SPREADSHEET_ID or save the test workbook ID in instance/sheets-test-workbook-id.txt.")
    return workbook_id


if __name__ == "__main__":
    arguments = sys.argv[1:]
    modes = [option for option in arguments if option in ("--sandbox", "--sheets-test")]
    if len(modes) > 1:
        raise SystemExit("Choose one local test mode.")
    arguments = [argument for argument in arguments if argument not in modes]
    sheets_test = modes == ["--sheets-test"]
    if arguments == ["--fingerprint"]:
        print(source_fingerprint())
    elif arguments == ["--start-background"]:
        child = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve())] + modes,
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
        log_name = ("sheets-test-server.log" if sheets_test else
                    "sandbox-server.log" if modes else "local-server.log")
        log_file = (log_folder / log_name).open("a", encoding="utf-8", buffering=1)
        sys.stdout = log_file
        sys.stderr = log_file
        from app import app

        if modes:
            from sandbox_routes import configure_sandbox
            from sandbox_workspace import SandboxWorkspace, SheetsTestWorkbook

            folder = PROJECT_ROOT / "instance" / "sandbox"
            workbook = None
            if sheets_test:
                workbook_id = test_workbook_id(PROJECT_ROOT)
                folder = PROJECT_ROOT / "instance" / "sheets-test" / workbook_id
                workbook = SheetsTestWorkbook(workbook_id, app.config["BUDGET_CREDENTIALS_FILE"])
            configure_sandbox(app, SandboxWorkspace(folder), workbook)
        serve_local(app, port=5002 if sheets_test else 5001 if modes else 5000)
    else:
        raise SystemExit("Unsupported local server arguments.")
