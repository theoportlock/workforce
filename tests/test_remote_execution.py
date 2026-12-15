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
    monkeypatch.setenv("server_only_probe", "server environment")
    port = available_port()
    endpoint = f"http://127.0.0.1:{port}"
    start_server(port=port)
    monkeypatch.setenv("server_only_probe", "client environment")
    monkeypatch.setenv("WORKFORCE_URL", endpoint)
    monkeypatch.chdir(tmp_path)

    child = tmp_path / "child.wf"
    graph = nx.DiGraph()
    graph.add_node("inside", command='printf "%s\\n" "$server_only_probe"')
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
        result = invoke("workforce", "space", "run", linked["url"])
        assert result.returncode == 0, result.stderr
        assert result.stdout == "[inside]\nserver environment\n"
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
