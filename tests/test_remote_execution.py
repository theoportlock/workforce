"""Exercise CLI-to-server execution over REST and Socket.IO."""

import os
import shlex
import subprocess
import sys
from pathlib import Path

import networkx as nx

from conftest import available_port
from workforce import utils, workfile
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
    monkeypatch.delenv("INPUT", raising=False)
    monkeypatch.setenv("server_only_probe", "server environment")
    port = available_port()
    endpoint = f"http://127.0.0.1:{port}"
    start_server(port=port)
    monkeypatch.setenv("server_only_probe", "client environment")
    monkeypatch.setenv("WORKFORCE_URL", endpoint)
    monkeypatch.chdir(tmp_path)

    child = tmp_path / "child.wf"
    graph = nx.DiGraph()
    graph.add_node("inside", command='printf "%s\\n" "$server_only_probe"; if [ -n "$INPUT" ]; then printf "%s\\n" "$INPUT"; fi')
    workfile.save(graph, child)
    parent = tmp_path / "parent.wf"
    graph = nx.DiGraph()
    graph.add_node("outside", command='./child.wf; status=$?; printf "%s\\n" "$OUTPUT"; exit "$status"')
    workfile.save(graph, parent)
    before = parent.read_bytes()

    def invoke(*args):
        return subprocess.run(args, capture_output=True, text=True, timeout=10)

    try:
        linked = utils.register_workspace(endpoint, str(child))
        result = invoke("workforce", "space", "run", linked["url"], "--INPUT", "a linked argument")
        assert result.returncode == 0, result.stderr
        assert result.stdout == "[inside]\nserver environment\na linked argument\n"
        assert workfile.load(child).nodes["inside"]["status"] == "ran"

        result = invoke("./parent.wf", "-o", "snapshot.wf")
        assert result.returncode == 0, result.stderr
        assert "server environment" in result.stdout
        assert str(tmp_path / "snapshot.wf") in result.stdout
        assert parent.read_bytes() == before
        snapshot = tmp_path / "snapshot.wf"
        assert os.access(snapshot, os.X_OK)
        assert workfile.load(snapshot).nodes["outside"]["errcode"] == 0
    finally:
        invoke("workforce", "server", "down")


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
        wrappers={"shell": "bash -c {}"},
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
    assert saved.graph["wrappers"] == {"shell": "bash -c {}"}
    assert saved.graph["groups"] == [{"id": "all", "wrappers": ["shell"]}]
    assert source.read_bytes() == graph.path.read_bytes()
