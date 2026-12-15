from types import SimpleNamespace
from urllib.parse import urlsplit

import networkx as nx
import pytest

from workforce import __main__ as cli
from workforce.server import destroy_context, get_app, get_context, workspaces


@pytest.fixture
def server():
    app, socketio = get_app()
    yield app, socketio
    for ctx in workspaces.contexts():
        destroy_context(ctx.workspace_id, expected=ctx)
        ctx.worker_thread.join(timeout=2)


def graph_file(path, **attrs):
    graph = nx.DiGraph()
    graph.add_node("A", label="echo A", **attrs)
    nx.write_graphml(graph, path)
    return path


def test_registration_relink_and_browser_share_workspace(server, tmp_path):
    app, _ = server
    path = graph_file(tmp_path / "workflow with spaces.graphml")
    alias = tmp_path / "alias.graphml"
    alias.symlink_to(path)
    dest = tmp_path / "new link.graphml"

    with app.test_client() as client:
        entry = client.post("/workspace/register", json={"path": str(alias), "reuse": False}).json
        assert entry["workspace_id"] == str(path)
        assert client.post("/workspace/register", json={"path": str(path), "reuse": False}).status_code == 409
        assert client.post("/workspace/register", json={"path": str(path)}).json["url"] == entry["url"]

        url = urlsplit(entry["url"]).path
        assert client.get(url).status_code == 200
        assert client.get(url + "/static/app.js").status_code == 200
        assert client.get("/").status_code == 200
        assert b"workflow with spaces" in client.get("/").data

        path.unlink()
        assert client.get("/workspaces").json["workspaces"][0]["link_status"] == "broken"
        client.post(url + "/add-node", json={"label": "echo B"})
        ctx = get_context(entry["workspace_id"])
        ctx.mod_queue.join()
        assert len(client.get(url + "/get-graph").json["nodes"]) == 2
        assert not path.exists()
        assert client.post(url + "/save-as", json={"new_path": str(tmp_path / "missing" / "bad")}).status_code == 400
        assert ctx.workfile_path == str(path)

        saved = client.post(url + "/save-as", json={"new_path": str(dest)}).json
        assert saved["workspace_id"] == entry["workspace_id"]
        assert saved["url"] == entry["url"]
        assert len(nx.read_graphml(dest)) == 2
        assert client.get("/workspaces", query_string={"path": str(dest)}).json["workspaces"][0]["link_status"] == "linked"
        assert client.delete(url).status_code == 200
        ctx.worker_thread.join(timeout=2)
        assert not ctx.worker_thread.is_alive()


def test_reloaded_workfile_drops_transient_execution_state(server, tmp_path):
    app, _ = server
    path = graph_file(tmp_path / "stale.graphml", status="running", pid="31337")
    with app.test_client() as client:
        data = client.post("/workspace/register", json={"path": str(path)}).json
        ctx = get_context(data["workspace_id"])
        assert ctx.snapshot().nodes["A"]["status"] == "fail"
        assert "pid" not in ctx.snapshot().nodes["A"]
        assert client.get("/workspaces?processes=1").json["workspaces"][0]["nodes"] == []


@pytest.mark.parametrize("outcome", ["ran", "fail"])
def test_autounload_waits_for_completion_and_last_subscriber(server, tmp_path, outcome):
    app, socketio = server
    path = graph_file(tmp_path / f"{outcome}.graphml")
    with app.test_client() as client:
        entry = client.post("/workspace/register", json={"path": str(path), "autounload": True}).json
        url = urlsplit(entry["url"]).path
        ctx = get_context(entry["workspace_id"])
        browser = socketio.test_client(app)
        assert browser.emit("join_room", {"room": f"ws:{ctx.workspace_id}"}, callback=True)
        with ctx.state_lock:
            ctx.pending_runs.add("launching")
        assert client.delete(url).status_code == 409
        with ctx.state_lock:
            ctx.pending_runs.clear()
        runner = socketio.test_client(app)
        assert runner.emit("join_room", {"room": f"ws:{ctx.workspace_id}"}, callback=True)
        admission = client.post(url + "/run", json={"socketio_sid": socketio.server.manager.sid_from_eio_sid(runner.eio_sid, "/")})
        assert admission.status_code == 202
        run_id = admission.json["run_id"]
        ctx.mod_queue.join()
        assert client.delete(url).status_code == 409
        rows = client.get("/workspaces?processes=1").json["workspaces"]
        assert rows[0]["nodes"] == [{"node_id": "A", "status": "run"}]
        result = {"element_type": "node", "element_id": "A", "value": outcome, "run_id": run_id}
        assert client.post(url + "/edit-status", json=result).status_code == 202
        ctx.mod_queue.join()
        runner.disconnect()
        assert get_context(ctx.workspace_id) is ctx
        browser.disconnect()
        assert get_context(ctx.workspace_id) is None


def test_bulk_load_uses_list_directory_and_continues_after_errors(server, tmp_path, monkeypatch, capsys):
    app, _ = server
    path = graph_file(tmp_path / "a workspace.graphml")
    listing = tmp_path / "workfiles.txt"
    listing.write_text("# workfiles\nmissing.graphml\na workspace.graphml\n", encoding="utf-8")

    def request(method, url, **kwargs):
        with app.test_client() as client:
            response = client.open(
                urlsplit(url).path, method=method, json=kwargs.get("json"), query_string=kwargs.get("params")
            )
        return SimpleNamespace(
            ok=response.status_code < 400, status_code=response.status_code, json=response.get_json
        )

    monkeypatch.setattr(cli.requests, "request", request)
    assert cli.main(["server", "load", "-r", str(listing)]) == 1
    captured = capsys.readouterr()
    assert captured.out.strip() == str(path)
    assert "missing.graphml" in captured.err
    assert cli.main(["server", "unload", str(path)]) == 0
    assert get_context(str(path)) is None
