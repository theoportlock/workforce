"""Exercise CLI-to-server execution over REST and Socket.IO."""

import os
import shlex
import subprocess
import sys
from pathlib import Path

import networkx as nx
import pytest

from conftest import available_port
from workforce import workfile
from workforce.server import start_server
from workforce.utils import RUN_LOCAL_ORIGIN_ENV, compute_workspace_id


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
    graph = nx.DiGraph(name="example")
    graph.add_node("inside", command='printf "%s\\n" "$SERVER_PROBE"; if [ -n "$TEXT" ]; then printf "%s\\n" "$TEXT"; fi')
    workfile.save(graph, child)
    parent = project_directory / "parent.wf"
    nested_snapshot = project_directory / "results" / "child-result.wf"
    nested_snapshot.parent.mkdir()
    graph = nx.DiGraph(name="parent")
    graph.add_node(
        "outside",
        command=(
            './child.wf && ./child.wf -o results/child-result.wf; '
            'status=$?; printf "%s\\n" "$OUTPUT"; exit "$status"'
        ),
    )
    workfile.save(graph, parent)
    before = parent.read_bytes()

    def invoke(*args, timeout=10):
        return subprocess.run(
            [sys.executable, "-m", "workforce", *args], capture_output=True, text=True, timeout=timeout,
        )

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

        result = invoke("server", "load", str(parent))
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "parent"

        child_before = child.read_bytes()
        result = invoke("project/parent.wf", "-o", "snapshot.wf", timeout=20)
        assert result.returncode == 0, result.stderr
        assert result.stdout.count("[inside]\nserver environment\n") == 2
        assert child.read_bytes() == child_before
        assert parent.read_bytes() == before
        snapshot = server_directory / "snapshot.wf"
        assert os.access(snapshot, os.X_OK)
        assert str(snapshot) in result.stdout
        saved = workfile.load(snapshot)
        assert saved.name == "parent"
        assert saved.nodes["outside"]["errcode"] == 0
        saved_child = workfile.load(nested_snapshot)
        assert saved_child.name == "example"
        assert saved_child.nodes["inside"]["stdout"] == "server environment\n"
    finally:
        invoke("server", "down")


@pytest.mark.parametrize("nested", [False, True], ids=["remote", "nested"])
def test_relative_run_resolves_paths_and_preserves_parameters(workflow, tmp_path, monkeypatch, nested):
    from conftest import Subscription
    from workforce import __main__ as cli

    server_directory = tmp_path / "server"
    client_directory = tmp_path / "client"
    server_directory.mkdir()
    client_directory.mkdir()
    project = (client_directory if nested else server_directory) / "project"
    project.mkdir()
    graph = workflow(
        {"A": 'printf "%s\\n" "$PWD" "$INPUT" "$WORK" "$OUTPUT"'},
        wrappers={"shell": "(\n{}\n)"},
        groups=[{"id": "all", "wrappers": ["shell"]}],
    )
    source = project / "analysis.wf"
    source.write_bytes(graph.path.read_bytes())
    saved_path = project / "out.wf"
    monkeypatch.chdir(client_directory)
    endpoint = "https://workforce.example"
    monkeypatch.setenv("WORKFORCE_SERVER_URL", endpoint)
    monkeypatch.delenv("WORKFORCE_URL", raising=False)
    monkeypatch.delenv(RUN_LOCAL_ORIGIN_ENV, raising=False)
    if nested:
        monkeypatch.setenv(RUN_LOCAL_ORIGIN_ENV, endpoint)
    monkeypatch.setattr(cli.WorkspaceClient, "ensure_local_if_needed", lambda _: None)

    class InProcessRunner:
        def __init__(self, client):
            assert client.origin == endpoint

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
                assert response.json["workspace_id"] == compute_workspace_id(str(saved_path))
                result = runner.result()
                assert result["ok"], result
                assert result["output"] == str(saved_path)

    monkeypatch.setattr("workforce.run.client.Runner", InProcessRunner)
    assert cli.main([
        "./project/analysis.wf", "--group", "all", "--INPUT", "results/a 'b'.tsv",
        "--WORK", "results/work", "-o", "project/out.wf",
    ]) == 0
    saved = workfile.load(saved_path)
    assert saved.nodes["A"]["stdout"].splitlines() == [
        str(project), "results/a 'b'.tsv", "results/work", str(saved_path),
    ]
    assert saved.graph["wrappers"] == {"shell": "(\n{}\n)"}
    assert saved.graph["groups"] == [{"id": "all", "wrappers": ["shell"]}]
    assert source.read_bytes() == graph.path.read_bytes()
