"""Block for a server-owned execution and print its subscribed node results."""

import sys
import threading
from urllib.parse import urlsplit

import socketio


class Runner:
    def __init__(self, client, workspace=None):
        self.client = client
        self.workspace = workspace
        self.socket = socketio.Client(reconnection=False)
        self.finished = threading.Event()
        self.result = None
        self.error = None
        self._lock = threading.Lock()
        self._pending = {}
        self._next_output = 1
        self.socket.on("node_output", self._output)
        self.socket.on("run_complete", self._complete)
        self.socket.on("disconnect", lambda *_: self.finished.set())

    def _output(self, data):
        with self._lock:
            self._pending[data["sequence"]] = data
            try:
                while self._next_output in self._pending:
                    output = self._pending.pop(self._next_output)
                    print(f"[{output['node_id']}]", flush=True)
                    for stream, field in ((sys.stdout, "stdout"), (sys.stderr, "stderr")):
                        if output[field]:
                            stream.write(output[field])
                            stream.flush()
                    self._next_output += 1
            except OSError as error:
                self.error = error
                self.finished.set()
            if self._received_result():
                self.finished.set()

    def _complete(self, data):
        with self._lock:
            self.result = data
            if self._received_result():
                self.finished.set()

    def _received_result(self):
        return self.result is not None and self._next_output > self.result["output_count"]

    def start(self, payload):
        try:
            self.socket.connect(self.client.origin, transports=["websocket"], wait_timeout=10)
            if self.workspace is not None:
                room = f"ws:{self.workspace['workspace_id']}"
                if not self.socket.call("join_room", {"room": room, "kind": "runner"}, timeout=10):
                    raise RuntimeError("Workspace is not loaded")
                path = urlsplit(self.workspace["url"]).path + "/run"
            else:
                path = "/workspace/detached/run"
            self.client.request("POST", path, json={**payload, "socketio_sid": self.socket.get_sid("/")})
            self.finished.wait()
            if self.error:
                raise self.error
            if not self._received_result():
                raise RuntimeError("Disconnected before the server sent an execution result")
            if self.result.get("error"):
                print(self.result["error"], file=sys.stderr)
            for node, reason in self.result.get("failed", {}).items():
                print(f"{node}: {reason}", file=sys.stderr)
            return 0 if self.result["ok"] else 1
        except socketio.exceptions.SocketIOError as error:
            raise RuntimeError(f"Could not subscribe to execution: {error}") from error
        finally:
            if self.socket.connected:
                self.socket.disconnect()
