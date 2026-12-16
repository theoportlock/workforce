"""Exercise CLI-to-server execution over REST and Socket.IO."""

import os
import shlex
import subprocess
import sys
from pathlib import Path

import networkx as nx

from conftest import available_port
from workforce import workfile
from workforce.server import start_server


def test_linked_and_nested_detached_execution(tmp_path, monkeypatch):
    directory = tmp_path / "bin"
    directory.mkdir()
    launcher = directory / "workforce"
    launcher.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -m workforce "$@"\n')
    launcher.chmod(0o700)
    monkeypatch.setenv("PATH", f"{directory}{os.pathsep}{os.environ['PATH']}")
    repository = Path(__file__).resolve().parents[1]
    pythonpath = os.pathsep.join(filter(None, (str(repository), os.environ.get("PYTHONPATH"))))
    monkeypatch.setenv("PYTHONPATH", pythonpath)
    monkeypatch.setenv("WORKFORCE_RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.delenv("TEXT", raising=False)
    monkeypatch.setenv("SERVER_PROBE", "server environment")
    port = available_port()
    endpoint = f"http://127.0.0.1:{port}"
    server_directory = tmp_path / "server"
    client_directory = tmp_path / "client"
    project_directory = server_directory / "project"
    for path in (server_directory, client_directory, project_directory):
        path.mkdir()
    monkeypatch.chdir(server_directory)
    start_server(port=port)
    monkeypatch.setenv("SERVER_PROBE", "client environment")
    monkeypatch.setenv("PATH", r"C:\Windows\System32;C:\Windows")
    monkeypatch.setenv("WORKFORCE_URL", endpoint)
    monkeypatch.chdir(client_directory)

    child = project_directory / "child.wf"
    graph = nx.DiGraph()
    graph.add_node("inside", command='printf "%s\\n" "$SERVER_PROBE"; if [ -n "$TEXT" ]; then printf "%s\\n" "$TEXT"; fi')
    workfile.save(graph, child)
    parent = project_directory / "parent.wf"
    graph = nx.DiGraph()
    graph.add_node("outside", command='./child.wf; status=$?; printf "%s\\n" "$OUTPUT"; exit "$status"')
    workfile.save(graph, parent)
    before = parent.read_bytes()

    def invoke(*args):
        return subprocess.run([sys.executable, "-m", "workforce", *args], capture_output=True, text=True, timeout=10)

    try:
        result = invoke("server", "load", str(child), "--name", "example")
        assert result.returncode == 0, result.stderr
        result = invoke("space", "run", "example", "--TEXT", "works fine", "--PATH", "/no-bash", "-o", "here.wf")
        assert result.returncode == 0, result.stderr
        assert result.stdout == "[inside]\nserver environment\nworks fine\n"
        linked_snapshot = server_directory / "here.wf"
        assert os.access(linked_snapshot, os.X_OK)
        saved_node = workfile.load(linked_snapshot).nodes["inside"]
        assert saved_node["stdout"] == "server environment\nworks fine\n"
        assert saved_node["status"] == "ran"
        assert workfile.load(child).nodes["inside"]["status"] == "ran"

        absolute_snapshot = tmp_path / "absolute.wf"
        result = invoke("run", "example", "--output", str(absolute_snapshot))
        assert result.returncode == 0, result.stderr
        assert workfile.load(absolute_snapshot).nodes["inside"] == saved_node

        result = invoke("run", "example", "--output", "project/child.wf")
        assert result.returncode == 1
        assert "Output workfile must differ from the source" in result.stderr

        result = invoke("project/parent.wf", "-o", "snapshot.wf")
        assert result.returncode == 0, result.stderr
        assert "server environment" in result.stdout
        assert parent.read_bytes() == before
        snapshot = server_directory / "snapshot.wf"
        assert os.access(snapshot, os.X_OK)
        assert str(snapshot) in result.stdout
        assert workfile.load(snapshot).nodes["outside"]["errcode"] == 0
    finally:
        invoke("server", "down")


def test_remote_relative_run_uses_server_paths_and_preserves_parameters(workflow, tmp_path, monkeypatch):
    from conftest import Subscription
    from workforce import __main__ as cli

    server_directory = tmp_path / "server"
    project = server_directory / "project"
    project.mkdir(parents=True)
    client_directory = tmp_path / "client"
    client_directory.mkdir()
    graph = workflow(
        {"A": 'printf "%s\\n" "$PWD" "$INPUT" "$WORK" "$OUTPUT"'},
        wrappers={"shell": "(\n{}\n)"},
        groups=[{"id": "all", "wrappers": ["shell"]}],
    )
    source = project / "analysis.wf"
    source.write_bytes(graph.path.read_bytes())
    monkeypatch.chdir(client_directory)
    monkeypatch.setenv("WORKFORCE_SERVER_URL", "https://workforce.example")
    monkeypatch.delenv("WORKFORCE_URL", raising=False)
    monkeypatch.setattr(cli.WorkspaceClient, "ensure_local_if_needed", lambda _: None)

    class InProcessRemoteRunner:
        def __init__(self, client):
            assert client.origin == "https://workforce.example"

        def start(self, payload):
            assert Path.cwd() == client_directory
            runner = Subscription(graph.io, graph.app)
            graph.clients.append(runner)
            with monkeypatch.context() as server:
                server.chdir(server_directory)
                response = graph.client.post("/workspace/detached/run", json={
                    **payload, "socketio_sid": runner.sid,
                })
                assert response.status_code == 202, response.json
                assert runner.result()["ok"]

    monkeypatch.setattr("workforce.run.client.Runner", InProcessRemoteRunner)
    assert cli.main([
        "./project/analysis.wf", "--group", "all", "--INPUT", "results/a 'b'.tsv",
        "--WORK", "results/work", "-o", "project/out.wf",
    ]) == 0
    saved_path = project / "out.wf"
    saved = workfile.load(saved_path)
    assert saved.nodes["A"]["stdout"].splitlines() == [
        str(project), "results/a 'b'.tsv", "results/work", str(saved_path),
    ]
    assert saved.graph["wrappers"] == {"shell": "(\n{}\n)"}
    assert saved.graph["groups"] == [{"id": "all", "wrappers": ["shell"]}]
    assert source.read_bytes() == graph.path.read_bytes()
