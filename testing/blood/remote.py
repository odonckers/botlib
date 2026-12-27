"""Exercise TCP loopback and stdio bridge RemoteSession transports offline."""

import json
import socket
import sys
import time

from wire_ref import encode_frame
from replay import CORPUS, process, step


BRIDGE_SERVER = r"""
import json, sys

def read_frame():
    head = sys.stdin.buffer.read(4)
    if len(head) < 4:
        return None
    n = int.from_bytes(head, "big")
    return json.loads(sys.stdin.buffer.read(n))

def write_frame(obj):
    data = json.dumps(obj, separators=(",", ":")).encode()
    sys.stdout.buffer.write(len(data).to_bytes(4, "big") + data)
    sys.stdout.buffer.flush()

hello_in = read_frame()
assert hello_in and hello_in["type"] == "hello", hello_in
corpus = [json.loads(line) for line in open(sys.argv[1])]
hello, initial, delta1, delta2, record, opened = corpus[:6]
write_frame(dict(hello, heartbeat_ms=150))
sub = read_frame()
assert sub and sub["body"]["method"] == "subscribe", sub
cred = read_frame()
assert cred and cred["type"] == "credit", cred
for f in (initial, delta1, delta2, record, opened):
    write_frame(f)
hb = read_frame()
assert hb and hb["type"] == "heartbeat", hb
"""


def recv_frame(conn):
    n = int.from_bytes(conn.recv(4, socket.MSG_WAITALL), "big")
    assert 0 < n <= 16777216
    return json.loads(conn.recv(n, socket.MSG_WAITALL))


def poll_until(probe, pred, timeout=5):
    end = time.monotonic() + timeout
    state = None
    while time.monotonic() < end:
        state = step(probe, "poll")
        if pred(state):
            return state
        assert not state["error"], state
    raise AssertionError(state)


def run_tcp(executable):
    hello, initial, delta1, delta2, record, opened, *_ = map(
        json.loads, CORPUS.read_text().splitlines()
    )
    thread = initial["body"]["stream"]["id"]
    token = "bdt_" + "a" * 64
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(3)
        port = listener.getsockname()[1]
        uri = f"tcp://127.0.0.1:{port}"
        with process([executable, "--remote", "tcp", uri, thread, token]) as probe:
            step(probe, "open")
            with listener.accept()[0] as conn:
                conn.settimeout(2)
                hello_in = recv_frame(conn)
                assert hello_in["type"] == "hello"
                assert hello_in["token"] == token
                # Split hello to verify incremental framing over TCP.
                raw = encode_frame(dict(hello, heartbeat_ms=150))
                conn.sendall(raw[:3])
                assert not step(probe, "poll")["live"]
                conn.sendall(raw[3:])
                poll_until(probe, lambda s: s["log"])
                sub = recv_frame(conn)
                assert sub["body"]["method"] == "subscribe"
                assert sub["body"]["target"]["thread"] == thread
                assert recv_frame(conn)["type"] == "credit"
                conn.sendall(
                    b"".join(
                        map(encode_frame, [initial, delta1, delta2, record, opened])
                    )
                )
                live = poll_until(probe, lambda s: s["pending"])
                assert live["live"] and not live["streaming"]
                # Wait for heartbeat to fire on the loopback connection.
                time.sleep(0.2)
                step(probe, "poll")
                assert recv_frame(conn)["type"] == "heartbeat"
            # Server closed socket; next poll must disconnect cleanly.
            lost = step(probe, "poll")
            assert not lost["live"] and lost["epoch"] > live["epoch"]
    print("PASS remote tcp loopback (hello+token, snapshot, event, heartbeat, disconnect)")


def run_bridge(executable):
    corpus_lines = list(map(json.loads, CORPUS.read_text().splitlines()))
    thread = corpus_lines[1]["body"]["stream"]["id"]
    with process(
        [
            executable,
            "--remote",
            "bridge",
            thread,
            sys.executable,
            "-u",
            "-c",
            BRIDGE_SERVER,
            str(CORPUS),
        ]
    ) as probe:
        step(probe, "open")
        live = poll_until(probe, lambda s: s["pending"])
        assert live["live"] and not live["streaming"]
        time.sleep(0.2)
        step(probe, "poll")
        lost = poll_until(probe, lambda s: not s["live"])
        assert lost["epoch"] > live["epoch"]
    print("PASS remote stdio bridge (hello, snapshot, event, heartbeat, disconnect)")


if __name__ == "__main__":
    run_tcp(sys.argv[1])
    run_bridge(sys.argv[1])
