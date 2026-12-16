"""Integration checks for the workspace registry and graph API."""

import time
from urllib.parse import urlsplit

import networkx as nx

from workforce import workfile
import pytest
import requests
import socketio

from workforce import utils


@pytest.fixture(scope="module")
def server_url(network_server):
    return utils.resolve_server()


@pytest.fixture
def temp_workfile(tmp_path):
    path = tmp_path / "work file.wf"
    workfile.save(nx.DiGraph(), path)
    return str(path)


def registered_workspaces(server_url):
    response = requests.get(f"{server_url}/workspaces", timeout=3)
    response.raise_for_status()
    return {workspace["workspace_id"]: workspace for workspace in response.json()["workspaces"]}


def wait_for_node(url, label):
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        response = requests.get(f"{url}/get-graph", timeout=3)
        response.raise_for_status()
        for node in response.json()["nodes"]:
            if node["label"] == label:
                return node
        time.sleep(0.05)
    pytest.fail(f"Node {label!r} was not published")


def test_server_accessible(server_url):
    assert utils.get_running_server() is not None
    assert isinstance(registered_workspaces(server_url), dict)


def test_registration_reuses_canonical_link(server_url, temp_workfile, tmp_path):
    alias = tmp_path / "alias.wf"
    alias.symlink_to(temp_workfile)
    workspace = utils.register_workspace(server_url, str(alias))
    try:
        workspace_id = utils.compute_workspace_id(temp_workfile)
        assert workspace["workspace_id"] == workspace_id
        assert utils.register_workspace(server_url, temp_workfile)["url"] == workspace["url"]
        assert utils.parse_workspace_url(workspace["url"]) == (server_url, workspace_id)
        url_segment = urlsplit(workspace["url"]).path.rsplit("/", 1)[1]
        assert url_segment == workspace_id
    finally:
        utils.remove_workspace(server_url, workspace["workspace_id"])


def test_workspace_survives_its_last_client_disconnect(server_url, temp_workfile):
    workspace = utils.register_workspace(server_url, temp_workfile)
    workspace_id = workspace["workspace_id"]
    client = socketio.Client(reconnection=False)
    try:
        client.connect(server_url, transports=["websocket"], wait_timeout=3)
        assert client.call("join_room", {"room": f"ws:{workspace_id}"}, timeout=3)
        diagnostic = registered_workspaces(server_url)[workspace_id]
        assert diagnostic["link_status"] == "linked"
        assert diagnostic["client_count"] == 1
        assert "created_at" in diagnostic
        client.disconnect()
        assert workspace_id in registered_workspaces(server_url)
    finally:
        if client.connected:
            client.disconnect()
        utils.remove_workspace(server_url, workspace["workspace_id"])
    assert workspace_id not in registered_workspaces(server_url)


def test_multiple_workspace_graphs_stay_isolated(server_url, temp_workfile, tmp_path):
    second_path = tmp_path / "second.wf"
    workfile.save(nx.DiGraph(), second_path)
    first = utils.register_workspace(server_url, temp_workfile)
    second = utils.register_workspace(server_url, str(second_path))
    try:
        response = requests.post(
            f'{first["url"]}/add-node', json={"label": "isolated", "status": ""}, timeout=3
        )
        assert response.status_code == 200
        assert wait_for_node(first["url"], "isolated")["status"] == "idle"
        assert requests.get(f'{second["url"]}/get-graph', timeout=3).json()["nodes"] == []
        utils.remove_workspace(server_url, first["workspace_id"])
        assert first["workspace_id"] not in registered_workspaces(server_url)
        assert second["workspace_id"] in registered_workspaces(server_url)
    finally:
        for workspace in (first, second):
            if workspace["workspace_id"] in registered_workspaces(server_url):
                utils.remove_workspace(server_url, workspace["workspace_id"])


def test_graph_mutations_persist_across_unload_and_reload(server_url, temp_workfile):
    workspace = utils.register_workspace(server_url, temp_workfile)
    try:
        response = requests.post(
            f'{workspace["url"]}/add-node',
            json={"label": "Persistent Node", "x": 10, "y": 20, "status": ""},
            timeout=3,
        )
        assert response.status_code == 200
        node = wait_for_node(workspace["url"], "Persistent Node")
        utils.remove_workspace(server_url, workspace["workspace_id"])
        assert node["id"] in workfile.load(temp_workfile)
        assert utils.register_workspace(server_url, temp_workfile)["url"] == workspace["url"]
        assert wait_for_node(workspace["url"], "Persistent Node")["id"] == node["id"]
    finally:
        if workspace["workspace_id"] in registered_workspaces(server_url):
            utils.remove_workspace(server_url, workspace["workspace_id"])


def test_missing_registration_path_is_rejected(server_url):
    response = requests.post(f"{server_url}/workspace/register", json={}, timeout=3)
    assert response.status_code == 400
    assert "path" in response.json()["error"]


def test_unloaded_workspace_returns_not_found(server_url):
    segment = utils.workspace_url_segment("unloaded workspace")
    response = requests.get(f"{server_url}/workspace/{segment}/get-graph", timeout=3)
    assert response.status_code == 404
