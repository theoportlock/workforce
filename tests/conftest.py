"""Shared test fixtures for all tests."""

import pytest
import os
import socket
import tempfile
from urllib.error import URLError
from urllib.request import Request, urlopen
import time
from urllib.parse import urlsplit

import networkx as nx

from workforce import workfile
from workforce.server import destroy_context, get_app, get_context, start_server
from workforce.server.workspaces import contexts


@pytest.fixture(scope="session", autouse=True)
def isolated_runtime(tmp_path_factory):
    """Keep test PID, event log, and cache files out of the user's runtime."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        runtime = tmp_path_factory.mktemp("workforce-runtime")
        monkeypatch.setenv("WORKFORCE_RUNTIME_DIR", str(runtime))
        yield
        pid_file = runtime / "server.pid"
        if pid_file.exists():
            try:
                endpoint = pid_file.read_text().splitlines()[0]
                with urlopen(Request(f"http://{endpoint}/server/shutdown", method="POST"), timeout=2):
                    pass
            except (URLError, OSError):
                pass


def available_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


@pytest.fixture(scope="session")
def network_server(isolated_runtime):
    port = available_port()
    start_server(port=port)
    with pytest.MonkeyPatch.context() as monkeypatch:
        endpoint = f"http://127.0.0.1:{port}"
        monkeypatch.setenv("WORKFORCE_SERVER_URL", endpoint)
        yield endpoint


@pytest.fixture
def temp_graph_file():
    """Create a temporary file for graph storage."""
    fd, path = tempfile.mkstemp(suffix=".wf")
    os.close(fd)
    yield path
    if os.path.exists(path):
        os.unlink(path)


def wait_for(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := predicate():
            return result
        time.sleep(0.01)
    pytest.fail("Timed out waiting for workflow state")


class Subscription:
    def __init__(self, io, app, room=None, *, kind="runner", nodes=None):
        self.io = io
        self.socket = io.test_client(app)
        if room is not None:
            assert self.socket.emit("join_room", {"room": room, "kind": kind, "nodes": nodes}, callback=True)
        self.sid = io.server.manager.sid_from_eio_sid(self.socket.eio_sid, "/")
        self.events = []

    def received(self, event):
        self.events.extend(self.socket.get_received())
        return [item["args"][0] for item in self.events if item["name"] == event]

    def result(self):
        return wait_for(lambda: self.received("run_complete"))[0]

    def disconnect(self):
        if self.socket.is_connected():
            self.socket.disconnect()


class Workflow:
    def __init__(self, app, io, path, registration):
        self.app, self.io, self.path = app, io, path
        self.client = app.test_client()
        self.url = urlsplit(registration["url"]).path
        self.ctx = get_context(registration["workspace_id"])
        self.room = f"ws:{self.ctx.workspace_id}"
        self.clients = []

    def subscribe(self, **options):
        client = Subscription(self.io, self.app, self.room, **options)
        self.clients.append(client)
        return client

    def run(self, client, **payload):
        return self.client.post(self.url + "/run", json={"socketio_sid": client.sid, **payload})

    def edit(self, operation, **payload):
        return self.client.post(self.url + "/" + operation, json=payload)

    def status(self, node):
        return self.ctx.snapshot().nodes[node]["status"]


@pytest.fixture
def workflow(tmp_path):
    app, io = get_app()
    instances = []

    def make(nodes, edges=(), *, wrapper=None, groups=None, name="workflow"):
        path = tmp_path / f"{name}.wf"
        graph = nx.DiGraph(groups=groups or {})
        if wrapper is not None:
            graph.graph["wrapper"] = wrapper
        for node, value in nodes.items():
            attrs = {"command": value} if isinstance(value, str) else value
            graph.add_node(node, **attrs)
        for index, (source, target, *types) in enumerate(edges):
            graph.add_edge(source, target, id=f"e{index}", edge_type=types[0] if types else "blocking")
        workfile.save(graph, path)
        registration = app.test_client().post("/workspace/register", json={"path": str(path)})
        assert registration.status_code == 200, registration.json
        instance = Workflow(app, io, path, registration.json)
        instances.append(instance)
        return instance

    yield make
    for instance in instances:
        for client in instance.clients:
            client.disconnect()
    for ctx in contexts():
        destroy_context(ctx.workspace_id, expected=ctx)
        ctx.worker_thread.join(timeout=2)


def gate(name):
    return f'while [ ! -f "{name}" ]; do sleep .02; done'
