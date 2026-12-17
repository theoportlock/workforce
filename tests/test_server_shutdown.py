import time
from pathlib import Path
import tempfile
import os

import pytest
import requests

from conftest import available_port
from workforce.server import list_servers, start_server
from workforce import utils
from workforce.edit.graph import load_graph, save_graph


def _wait_for(predicate, timeout=8.0, interval=0.1):
    """Wait for predicate to return a truthy value, returning that value or None."""
    start = time.time()
    while time.time() - start < timeout:
        result = predicate()
        if result:
            return result
        time.sleep(interval)
    return None


pytestmark = pytest.mark.usefixtures("network_server")


def test_duplicate_server_prevention():
    original = utils.get_running_server()
    assert original is not None
    host, port, _ = original
    start_server(background=True, host=host, port=port)
    assert utils.get_running_server() == original


def test_singleton_explicit_port(tmp_path, monkeypatch):
    runtime = tmp_path / "explicit-runtime"
    monkeypatch.setenv("WORKFORCE_RUNTIME_DIR", str(runtime))
    port = available_port()
    host = "127.0.0.1"
    endpoint = f"http://{host}:{port}"
    start_server(background=True, host=host, port=port)
    try:
        result = utils.get_running_server()
        assert result is not None and result[1] == port
        assert requests.get(f"{endpoint}/workspaces", timeout=2).status_code == 200
        start_server(background=True, host=host, port=port)
        assert utils.get_running_server() == result
    finally:
        response = requests.post(f"{endpoint}/server/shutdown", timeout=3)
        assert response.status_code == 202
        assert _wait_for(lambda: not (runtime / "server.pid").exists())


def test_server_add_registers_workspace(tmp_path):
    """Test that 'wf server add' registers a workspace and returns workspace metadata."""
    # Create a temporary workfile
    workfile_path = tmp_path / "test_workflow.wf"
    G = load_graph(str(workfile_path))
    save_graph(G, str(workfile_path))
    
    # Resolve server (will find running or start new one)
    server_url = utils.resolve_server()
    
    # Register the workspace via register_workspace utility
    registration = utils.register_workspace(server_url, str(workfile_path))
    
    # Verify registration response
    assert "workspace_id" in registration, "Missing workspace_id in registration"
    assert "url" in registration, "Missing url in registration"
    assert "path" in registration, "Missing path in registration"
    
    workspace_id = registration["workspace_id"]
    assert workspace_id == utils.compute_workspace_id(str(workfile_path))
    
    # Verify the workspace URL is correct
    assert utils.parse_workspace_url(registration["url"]) == (server_url, workspace_id)
    
    # Verify workspace is listed in /workspaces
    resp = requests.get(f"{server_url}/workspaces")
    assert resp.status_code == 200
    workspaces = resp.json().get("workspaces", [])
    workspace_ids = [ws["workspace_id"] for ws in workspaces]
    assert workspace_id in workspace_ids, f"Workspace {workspace_id} not found in /workspaces"


def test_server_add_duplicate_registration(tmp_path):
    """Test that registering the same workspace twice returns same workspace_id."""
    # Create a temporary workfile
    workfile_path = tmp_path / "duplicate_test.wf"
    G = load_graph(str(workfile_path))
    save_graph(G, str(workfile_path))
    
    # Resolve server
    server_url = utils.resolve_server()
    
    # Register the same workspace twice
    reg1 = utils.register_workspace(server_url, str(workfile_path))
    reg2 = utils.register_workspace(server_url, str(workfile_path))
    
    # Should get the same workspace_id both times
    assert reg1["workspace_id"] == reg2["workspace_id"], "Workspace ID changed on re-registration"
    assert reg1["url"] == reg2["url"], "URL changed on re-registration"


def test_server_rm_removes_workspace(tmp_path):
    """Test that 'wf server rm' removes a workspace from the server."""
    # Create a temporary workfile
    workfile_path = tmp_path / "removable.wf"
    G = load_graph(str(workfile_path))
    save_graph(G, str(workfile_path))
    
    # Resolve server
    server_url = utils.resolve_server()
    
    # Register a workspace
    registration = utils.register_workspace(server_url, str(workfile_path))
    workspace_id = registration["workspace_id"]
    
    # Verify it's listed
    resp = requests.get(f"{server_url}/workspaces")
    workspaces = resp.json().get("workspaces", [])
    workspace_ids = [ws["workspace_id"] for ws in workspaces]
    assert workspace_id in workspace_ids
    
    # Remove the workspace
    result = utils.remove_workspace(server_url, workspace_id)
    assert result.get("status") == "removed" or "workspace_id" in result, f"Unexpected response: {result}"
    
    # Verify it's removed from /workspaces
    resp = requests.get(f"{server_url}/workspaces")
    workspaces = resp.json().get("workspaces", [])
    workspace_ids = [ws["workspace_id"] for ws in workspaces]
    assert workspace_id not in workspace_ids, f"Workspace {workspace_id} still in /workspaces after removal"


def test_server_rm_nonexistent_workspace():
    server_url = utils.resolve_server()
    segment = utils.workspace_url_segment("unloaded workspace")
    response = requests.delete(f"{server_url}/workspace/{segment}", timeout=3)
    assert response.status_code == 404
    assert response.json()["error"] == "Workspace not found"


def test_server_add_multiple_workspaces(tmp_path):
    """Test registering multiple different workspaces."""
    # Create multiple workfiles
    workfile1 = tmp_path / "workflow1.wf"
    workfile2 = tmp_path / "workflow2.wf"
    
    G1 = load_graph(str(workfile1))
    save_graph(G1, str(workfile1))
    
    G2 = load_graph(str(workfile2))
    save_graph(G2, str(workfile2))
    
    # Resolve server
    server_url = utils.resolve_server()
    
    # Register both workspaces
    reg1 = utils.register_workspace(server_url, str(workfile1))
    reg2 = utils.register_workspace(server_url, str(workfile2))
    
    # Should have different workspace IDs
    ws_id1 = reg1["workspace_id"]
    ws_id2 = reg2["workspace_id"]
    assert ws_id1 != ws_id2, "Different workfiles should have different workspace IDs"
    
    # Both should be listed
    resp = requests.get(f"{server_url}/workspaces")
    workspaces = resp.json().get("workspaces", [])
    workspace_ids = [ws["workspace_id"] for ws in workspaces]
    assert ws_id1 in workspace_ids
    assert ws_id2 in workspace_ids
    
    # Remove first one
    utils.remove_workspace(server_url, ws_id1)
    
    # Verify first is removed but second remains
    resp = requests.get(f"{server_url}/workspaces")
    workspaces = resp.json().get("workspaces", [])
    workspace_ids = [ws["workspace_id"] for ws in workspaces]
    assert ws_id1 not in workspace_ids
    assert ws_id2 in workspace_ids


def test_list_servers_with_explicit_url(tmp_path, monkeypatch, capsys):
    """list_servers should honor explicit server_url without PID checks."""
    workfile_path = tmp_path / "remote_ls.wf"
    G = load_graph(str(workfile_path))
    save_graph(G, str(workfile_path))

    server_url = utils.resolve_server()
    registration = utils.register_workspace(server_url, str(workfile_path))
    workspace_id = registration["workspace_id"]

    # Simulate missing/stale PID file; list_servers must not rely on it when server_url is provided
    monkeypatch.setattr(utils, "_read_pid_file", lambda: None)

    list_servers(server_url=server_url)

    output = capsys.readouterr().out
    _, port, normalized_url = utils._normalize_server_url(server_url)
    assert f"Workforce Server on port {port}" in output
    assert workspace_id in output
    assert normalized_url in output
