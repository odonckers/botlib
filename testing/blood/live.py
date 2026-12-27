"""Drive pure-Blood botlib (wire-probe) against a live pure-Blood botd daemon.

Requires BOTD_BIN pointing to a built pure-Blood `botd` executable.
Uses a disposable PostgreSQL cluster initialized with BOTD_SCHEMA
(defaulting to sibling ../botd/store/initialize.sql when present) and a
private 0700 XDG directory under /private/tmp (or system temp).

When BOTD_BIN is unset, exits 0 after printing a skip message.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time

from replay import process, step
from wire_ref import FrameReader, command_id, encode_frame


class WireClient:
    """Minimal stdlib-only Wire v1 Unix socket client."""

    def __init__(self, path: Path, timeout: float = 5.0) -> None:
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(timeout)
        self.sock.connect(str(path))
        self.reader = FrameReader()
        self.queue: list[dict] = []

    def send(self, frame: dict) -> None:
        self.sock.sendall(encode_frame(frame))

    def read(self) -> dict:
        while not self.queue:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise AssertionError("daemon closed socket unexpectedly")
            self.queue.extend(self.reader.push(chunk))
        return self.queue.pop(0)

    def hello(self) -> dict:
        self.send({"type": "hello", "protocol": 1, "client": "botlib-live"})
        reply = self.read()
        assert reply.get("type") == "hello", reply
        assert reply.get("role") == "operator", reply
        assert isinstance(reply.get("log_id"), str) and reply["log_id"], reply
        return reply

    def request(self, req_id: int, method: str, **fields) -> None:
        self.send({"type": "request", "id": req_id, "body": {"method": method, **fields}})

    def result(self, req_id: int) -> dict:
        while True:
            msg = self.read()
            if msg.get("type") == "error" and msg.get("id") == req_id:
                raise AssertionError(f"request {req_id} failed: {msg}")
            if msg.get("type") == "response" and msg.get("id") == req_id:
                return msg["body"]

    def close(self) -> None:
        self.sock.close()


def poll(probe, until, timeout: float = 10.0) -> dict:
    end = time.monotonic() + timeout
    state = {}
    while time.monotonic() < end:
        state = step(probe, "poll")
        if until(state):
            return state
        assert not state["error"], state
    raise AssertionError(f"timed out waiting for probe state; last={state}")


def start_daemon(botd_bin: Path, env: dict[str, str], sock_path: Path) -> subprocess.Popen:
    proc = subprocess.Popen(
        [str(botd_bin), "serve"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            stderr = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
            raise AssertionError(f"botd exited early (code={proc.returncode}): {stderr}")
        if sock_path.exists():
            try:
                client = WireClient(sock_path, timeout=1.0)
                client.close()
                return proc
            except OSError:
                pass
        time.sleep(0.05)
    proc.terminate()
    proc.wait(timeout=5)
    raise TimeoutError(f"botd socket did not become ready at {sock_path}")


def stop_daemon(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            code = proc.wait(timeout=5)
            assert code == 0, f"botd exited with code {code}"
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
            raise


def default_schema_path() -> Path | None:
    candidate = Path(__file__).resolve().parents[3] / "botd" / "store" / "initialize.sql"
    return candidate if candidate.is_file() else None


def resolve_schema() -> Path:
    raw = os.environ.get("BOTD_SCHEMA", "").strip()
    if raw:
        path = Path(raw).resolve()
        if not path.is_file():
            raise SystemExit(f"BOTD_SCHEMA does not exist: {path}")
        return path
    found = default_schema_path()
    if found is not None:
        return found
    raise SystemExit("BOTD_SCHEMA is unset and sibling ../botd/store/initialize.sql was not found")


def make_private_dirs(home: Path) -> dict[str, Path]:
    dirs = {
        "config": home / "c",
        "data": home / "d",
        "state": home / "s",
        "runtime": home / "r",
    }
    for d in dirs.values():
        d.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(d, 0o700)
    return dirs


def run_live(probe_bin: str, botd_bin: Path, schema_path: Path) -> None:
    tmp_base = "/private/tmp" if Path("/private/tmp").is_dir() else None
    home = Path(tempfile.mkdtemp(prefix="botlib-l.", dir=tmp_base)).resolve()
    os.chmod(home, 0o700)
    pg_dir = home / "pg"
    pg_env = {
        "HOME": str(home),
        "PATH": os.environ["PATH"],
        "PGHOST": str(home),
        "PGDATABASE": "postgres",
        "LC_ALL": "C",
    }

    def pg_run(*args) -> None:
        subprocess.run(args, check=True, env=pg_env, stdout=subprocess.DEVNULL, timeout=30)

    pg_started = False
    daemon: subprocess.Popen | None = None
    old_umask = os.umask(0o077)
    try:
        pg_run("initdb", "-D", str(pg_dir), "-A", "trust", "--no-locale", "-E", "UTF8")
        pg_run(
            "pg_ctl",
            "-D",
            str(pg_dir),
            "-l",
            str(home / "postgres.log"),
            "-o",
            f"-k '{home}' -c listen_addresses='' -c unix_socket_permissions=0700",
            "start",
        )
        pg_started = True
        pg_run(
            "psql",
            "-X",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            "CREATE ROLE writer LOGIN NOSUPERUSER;"
            "REVOKE EXECUTE ON FUNCTION pg_try_advisory_lock(integer,integer),"
            "pg_try_advisory_xact_lock(integer,integer) FROM PUBLIC;"
            "GRANT CREATE ON SCHEMA public TO writer",
        )
        pg_run("psql", "-X", "-U", "writer", "-v", "ON_ERROR_STOP=1", "-f", str(schema_path))

        dirs = make_private_dirs(home)
        db_url = f"host='{home}' dbname=postgres user=writer"
        daemon_env = {
            "HOME": str(home),
            "PATH": os.environ["PATH"],
            "USER": os.environ.get("USER", "tester"),
            "XDG_CONFIG_HOME": str(dirs["config"]),
            "XDG_DATA_HOME": str(dirs["data"]),
            "XDG_STATE_HOME": str(dirs["state"]),
            "XDG_RUNTIME_DIR": str(dirs["runtime"]),
            "BOTD_DATABASE_URL": db_url,
        }
        sock_path = dirs["runtime"] / "botd" / "server.sock"

        # 1. Start daemon and verify operator hello + management snapshot + seed project.
        daemon = start_daemon(botd_bin, daemon_env, sock_path)
        ctrl = WireClient(sock_path)
        try:
            hello = ctrl.hello()
            log_id = hello["log_id"]
            assert isinstance(hello.get("server"), str) and hello["server"], hello

            ctrl.request(1, "subscribe_management", subscription=1)
            snap = ctrl.read()
            assert snap.get("type") == "snapshot" and snap.get("subscription") == 1, snap
            assert snap["body"].get("kind") == "shell", snap
            assert "threads" in snap["body"] and "bots" in snap["body"], snap
            sub_res = ctrl.result(1)
            assert sub_res.get("kind") == "subscribed", sub_res

            project_id = command_id()
            ctrl.request(
                2,
                "project_command",
                project=project_id,
                command_id=command_id(),
                command={"type": "create", "title": "Highlands", "root": str(home)},
            )
            proj_res = ctrl.result(2)
            assert proj_res.get("result") == "accepted", proj_res
            print("PASS hello (operator, log_id), subscribe_management snapshot, project create")
        finally:
            ctrl.close()

        # 2. Drive wire-probe: inventory -> create_session -> reopen -> send_message.
        thread_id = command_id()
        title = "Hudson Highlands"
        turn_id = command_id()
        item_id = command_id()
        send_cmd = command_id()

        with process([probe_bin, "--local", str(sock_path), "local", "--inventory"]) as first:
            step(first, "open")
            inv = poll(first, lambda s: s["live"])
            assert inv["log"] == log_id, (inv["log"], log_id)

            created_wire = step(
                first,
                "create",
                epoch=inv["epoch"],
                command=command_id(),
                thread=thread_id,
                project=project_id,
                title=title,
                model="test",
                profile="local",
            )
            assert created_wire["wire"], "create_session produced no wire bytes"
            created = poll(
                first,
                lambda s: s["result"] == "accepted" and any(t["id"] == thread_id for t in s["threads"]),
            )
            (row,) = [t for t in created["threads"] if t["id"] == thread_id]
            assert row["title"] == title and row["project"] == project_id, row

            step(first, "reopen", epoch=created["epoch"], thread=thread_id)
            ready = poll(first, lambda s: s["live"] and s["exists"])
            assert ready["thread"] == thread_id and ready["log"] == log_id, ready

            sent_wire = step(
                first,
                "send",
                epoch=ready["epoch"],
                command=send_cmd,
                turn=turn_id,
                item=item_id,
                text="fix the test",
            )
            assert sent_wire["wire"], "send_message produced no wire bytes"
            after_send = poll(
                first,
                lambda s: s["result"] == "accepted" and any(t["id"] == turn_id for t in s["turns"]),
            )
            assert after_send["version"] > ready["version"], (after_send["version"], ready["version"])
            print("PASS inventory, create_session, reopen, send_message receipt and projection")

            # 3. Verify live transcript projection on a second independent client.
            with process([probe_bin, "--local", str(sock_path), thread_id]) as second:
                step(second, "open")
                second_state = poll(
                    second,
                    lambda s: s["live"] and s["exists"] and any(t["id"] == turn_id for t in s["turns"]),
                )
                assert second_state["log"] == log_id, (second_state["log"], log_id)
                assert second_state["thread"] == thread_id, second_state
                assert second_state["version"] == after_send["version"], (
                    second_state["version"],
                    after_send["version"],
                )
                assert second_state["turns"] == after_send["turns"], (
                    second_state["turns"],
                    after_send["turns"],
                )
                assert second_state["items"] == after_send["items"], (
                    second_state["items"],
                    after_send["items"],
                )
                print("PASS second client observes committed live transcript projection")

            # 4. Restart daemon and confirm log_id and committed state survive.
            stop_daemon(daemon)
            daemon = None
            disconnected = poll(first, lambda s: not s["live"])
            assert disconnected["epoch"] > after_send["epoch"], disconnected
            assert not sock_path.exists(), f"socket left behind at {sock_path}"

            daemon = start_daemon(botd_bin, daemon_env, sock_path)
            step(first, "open")
            restored = poll(first, lambda s: s["live"] and s["exists"])
            assert restored["log"] == log_id, (restored["log"], log_id)
            assert restored["thread"] == thread_id, restored
            assert restored["version"] == after_send["version"], (
                restored["version"],
                after_send["version"],
            )
            assert restored["turns"] == after_send["turns"], (restored["turns"], after_send["turns"])
            assert restored["items"] == after_send["items"], (restored["items"], after_send["items"])
            print("PASS daemon restart preserves log_id and committed state")
    finally:
        if daemon is not None:
            stop_daemon(daemon)
        if pg_started:
            subprocess.run(
                ("pg_ctl", "-D", str(pg_dir), "-m", "fast", "stop"),
                check=False,
                env=pg_env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=30,
            )
        os.umask(old_umask)
        shutil.rmtree(home, ignore_errors=True)


def main() -> int:
    raw_bin = os.environ.get("BOTD_BIN", "").strip()
    if not raw_bin:
        print("SKIP live test: BOTD_BIN is unset")
        return 0
    if len(sys.argv) < 2:
        raise SystemExit("usage: python3 testing/blood/live.py <path-to-wire-probe>")
    probe_bin = sys.argv[1]
    botd_bin = Path(raw_bin).resolve()
    if not botd_bin.is_file() or not os.access(botd_bin, os.X_OK):
        raise SystemExit(f"BOTD_BIN is not an executable file: {botd_bin}")
    schema_path = resolve_schema()
    run_live(probe_bin, botd_bin, schema_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
