import json
from types import SimpleNamespace

from conftest import gate, wait_for
from urllib.parse import urlsplit

import networkx as nx
import pytest

from workforce import __main__ as cli
from workforce import workfile
from workforce.server import destroy_context, get_app, get_context, workspaces
from workforce.utils import compute_workspace_id, workspace_url_segment


@pytest.fixture
def server():
    app, socketio = get_app()
    yield app, socketio
    for ctx in workspaces.contexts():
        destroy_context(ctx.workspace_id, expected=ctx)
        ctx.worker_thread.join(timeout=2)


def graph_file(path, **attrs):
    graph = nx.DiGraph()
    graph.add_node("A", command=attrs.pop("command", "echo A"), **attrs)
    workfile.save(graph, path)
    return path


def test_registration_relink_and_browser_share_workspace(server, tmp_path):
    app, _ = server
    path = graph_file(tmp_path / "workflow with spaces.wf")
    alias = tmp_path / "alias.wf"
    alias.symlink_to(path)
    dest = tmp_path / "new link.wf"

    with app.test_client() as client:
        entry = client.post("/workspace/register", json={"path": str(alias), "reuse": False}).json
        assert entry["workspace_id"] == compute_workspace_id(str(path))
        assert client.post("/workspace/register", json={"path": str(path), "reuse": False}).status_code == 409
        assert client.post("/workspace/register", json={"path": str(path)}).json["url"] == entry["url"]

        url = urlsplit(entry["url"]).path
        assert url == f'/workspace/{entry["workspace_id"]}'
        assert client.get(url).status_code == 200
        legacy_url = f"/workspace/{workspace_url_segment(str(path))}"
        assert client.get(legacy_url + "/get-graph").json == client.get(url + "/get-graph").json
        assert client.get("/workspaces", query_string={"id": str(path)}).json["workspaces"][0]["url"] == entry["url"]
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
        assert len(workfile.load(dest)) == 2
        assert client.get("/workspaces", query_string={"path": str(dest)}).json["workspaces"][0]["link_status"] == "linked"
        assert client.delete(url).status_code == 200
        ctx.worker_thread.join(timeout=2)
        assert not ctx.worker_thread.is_alive()


def test_reloaded_workfile_drops_transient_execution_state(server, tmp_path):
    app, _ = server
    path = graph_file(tmp_path / "stale.wf", status="running", pid="31337")
    with app.test_client() as client:
        data = client.post("/workspace/register", json={"path": str(path)}).json
        ctx = get_context(data["workspace_id"])
        assert ctx.snapshot().nodes["A"]["status"] == "fail"
        assert "pid" not in ctx.snapshot().nodes["A"]
        assert client.get("/workspaces?processes=1").json["workspaces"][0]["nodes"] == []


@pytest.mark.parametrize("outcome", ["ran", "fail"])
def test_autounload_waits_for_completion_and_last_subscriber(server, tmp_path, outcome):
    app, socketio = server
    path = graph_file(tmp_path / f"{outcome}.wf", command="sleep .1" + ("; exit 2" if outcome == "fail" else ""))
    with app.test_client() as client:
        entry = client.post("/workspace/register", json={"path": str(path), "autounload": True}).json
        url = urlsplit(entry["url"]).path
        ctx = get_context(entry["workspace_id"])
        browser = socketio.test_client(app)
        assert browser.emit("join_room", {"room": f"ws:{ctx.workspace_id}"}, callback=True)
        runner = socketio.test_client(app)
        assert runner.emit("join_room", {"room": f"ws:{ctx.workspace_id}", "kind": "runner"}, callback=True)
        sid = socketio.server.manager.sid_from_eio_sid(runner.eio_sid, "/")
        assert client.post(url + "/run", json={"socketio_sid": sid}).status_code == 202
        assert client.delete(url).status_code == 409
        wait_for(lambda: ctx.completed)
        assert ctx.snapshot().nodes["A"]["status"] == outcome
        runner.disconnect()
        assert get_context(ctx.workspace_id) is ctx
        browser.disconnect()
        wait_for(lambda: get_context(ctx.workspace_id) is None)


def test_bulk_load_uses_list_directory_and_continues_after_errors(server, tmp_path, monkeypatch, capsys):
    app, _ = server
    path = graph_file(tmp_path / "a workspace.wf")
    listing = tmp_path / "workfiles.txt"
    listing.write_text("# workfiles\nmissing.wf\na workspace.wf\n", encoding="utf-8")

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
    workspace_id = compute_workspace_id(str(path))
    assert captured.out.strip() == workspace_id
    assert "missing.wf" in captured.err
    assert cli.main(["server", "unload", str(path)]) == 0
    assert get_context(workspace_id) is None


@pytest.fixture
def cli_using_workflow(workflow, monkeypatch):
    app, _ = get_app()

    def request(client, method, path, **kwargs):
        with app.test_client() as http:
            response = http.open(path, method=method, query_string=kwargs.get("params"), json=kwargs.get("json"))
            if response.status_code >= 400:
                raise cli.ClientError(response.json["error"], response.status_code)
            return response.json

    monkeypatch.delenv("WORKFORCE_WORKSPACE", raising=False)
    monkeypatch.delenv("WORKFORCE_WORKSESSION", raising=False)
    monkeypatch.setattr(cli.WorkspaceClient, "request", request)
    return workflow


def test_graph_cli_uses_the_registered_workspace_and_preserves_ids(cli_using_workflow, capsys):
    graph = cli_using_workflow({"A": "echo A"})
    target = str(graph.path)
    assert cli.main(["node", "add", target, "echo B", "--id", "B", "--after", "A"]) == 0
    assert capsys.readouterr().out.strip() == "B"
    assert cli.main(["node", "edit", "name", target, "B", "Second"]) == 0
    assert cli.main(["group", "add", target, "A", "B", "--id", "both"]) == 0
    assert cli.main(["wrapper", "add", "--space", target, "setup", "bash -c {}"]) == 0
    assert cli.main(["wrapper", "edit", "--space", target, "setup", "echo setup; bash -c {}"]) == 0
    capsys.readouterr()
    assert cli.main(["wrapper", "ls", "--space", target]) == 0
    assert json.loads(capsys.readouterr().out) == {"setup": "echo setup; bash -c {}"}
    assert cli.main(["wrapper", "add", "--space", target, "unused", "bash -c {}"]) == 0
    assert cli.main(["wrapper", "rm", "--space", target, "unused"]) == 0
    assert cli.main(["group", "add", "--space", target, "--id", "empty"]) == 0
    edge_id = graph.ctx.snapshot().edges["A", "B"]["id"]
    assert cli.main(["edge", "edit", "type", target, edge_id, "--nonblocking"]) == 0
    saved = workfile.load(target)
    assert saved.graph["wrappers"] == {"setup": "echo setup; bash -c {}"}
    assert saved.graph["groups"] == [
        {"id": "both", "nodes": ["A", "B"], "wrappers": []},
        {"id": "empty", "nodes": [], "wrappers": []},
    ]
    assert saved.nodes["B"]["command"] == "echo B" and saved.nodes["B"]["name"] == "Second"
    assert saved.edges["A", "B"] == {"id": edge_id, "edge_type": "non-blocking"}


def test_node_cli_batched_edits_and_all_node_reset(cli_using_workflow, capsys):
    graph = cli_using_workflow({
        "A": {"command": "echo A", "status": "ran", "stdout": "A\n"},
        "B": {"command": "echo B", "status": "fail", "stderr": "B\n"},
    }, [("A", "B")])

    assert cli.main(["node", "status", "A", "B"]) == 0
    assert [node["node_id"] for node in json.loads(capsys.readouterr().out)["nodes"]] == ["A", "B"]
    assert cli.main(["node", "status", "--id", "B", str(graph.path)]) == 0
    assert json.loads(capsys.readouterr().out)["node_id"] == "B"
    assert cli.main(["node", "edit", "command", "A", "missing", "--to", "echo NEW"]) == 1
    assert graph.ctx.snapshot().nodes["A"]["command"] == "echo A"
    assert cli.main(["node", "reset", "B"]) == 0
    assert graph.status("B") == "idle" and "stderr" not in graph.ctx.snapshot().nodes["B"]
    assert cli.main(["node", "edit", "status", "--to", "idle"]) == 0
    assert graph.ctx.snapshot().nodes["A"]["stdout"] == "A\n"
    assert cli.main(["node", "edit", "status", "A", "B", "--to", "ran"]) == 0
    assert cli.main(["node", "clear"]) == 0
    assert all(node["status"] == "ran" and "stdout" not in node and "stderr" not in node
               for _, node in graph.ctx.snapshot().nodes(data=True))
    assert cli.main(["node", "edit", "name", "A", "B", "--to", "Shared"]) == 0
    assert cli.main(["node", "edit", "command", "A", "B", "--to", "echo shared"]) == 0
    assert cli.main(["node", "edit", "position", "A", "B", "--to", "12", "34"]) == 0
    assert cli.main(["node", "reset"]) == 0
    for _, node in workfile.load(graph.path).nodes(data=True):
        assert node["status"] == "idle" and node["name"] == "Shared"
        assert node["command"] == "echo shared" and (node["x"], node["y"]) == (12, 34)
    assert graph.edit("add-node", node_id=str(graph.path), command="echo path ID").status_code == 200
    assert cli.main(["node", "rm", str(graph.path), "A"]) == 0
    assert set(graph.ctx.snapshot()) == {"B"}
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["node", "rm"])
    assert exit_info.value.code == 2
    assert cli.main(["node", "rm", "--all"]) == 0
    assert not graph.ctx.snapshot()


def test_cli_workspace_default_ignores_detached_and_server_ls_lists_it(cli_using_workflow, monkeypatch, capsys):
    linked = cli_using_workflow({"A": "echo A"})
    detached = workspaces.detached(str(linked.path))
    assert cli.main(["node", "ls"]) == 0
    assert json.loads(capsys.readouterr().out)["nodes"][0]["id"] == "A"

    other = cli_using_workflow({"B": "echo B"}, name="other")
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["node", "ls"])
    assert exit_info.value.code == 2
    assert "wf server ls" in capsys.readouterr().err
    monkeypatch.setenv("WORKFORCE_WORKSPACE", str(other.path))
    assert cli.main(["node", "status"]) == 0
    assert json.loads(capsys.readouterr().out)["nodes"][0]["node_id"] == "B"
    assert cli.main(["server", "ls"]) == 0
    output = capsys.readouterr().out
    assert str(linked.path) in output and str(other.path) in output
    assert f"{detached.workspace_id}\tdetached\t-\thttp://" in output
    assert cli.main(["server", "status", "--space", str(linked.path)]) == 0
    assert str(other.path) not in capsys.readouterr().out


def test_cli_named_open_create_and_protected_save(cli_using_workflow, tmp_path, monkeypatch):
    cli_using_workflow({"A": "echo A"})
    source = graph_file(tmp_path / "source.wf")
    destination = graph_file(tmp_path / "destination.wf", command="echo preserve")
    created = tmp_path / "created.wf"
    opened = []
    monkeypatch.setattr(cli, "_launch_browser", opened.append)
    assert cli.main(["server", "open", str(source), "--name", "source"]) == 0
    assert cli.main(["open", str(source), "--name", "source"]) == 0
    assert opened[0] == opened[1]
    assert cli.main(["open", str(source), "--name", "different"]) == 1
    assert cli.main(["new", "draft", "--file", str(created)]) == 0
    assert get_context("draft").workfile_path == str(created)
    assert cli.main(["save", str(destination), "--space", "source"]) == 1
    assert workfile.load(destination).nodes["A"]["command"] == "echo preserve"
    assert cli.main(["save", str(destination), "--space", "source", "--force"]) == 0
    assert get_context("source").workfile_path == str(destination)
    assert workfile.load(destination).nodes["A"]["command"] == "echo A"


def test_cli_opens_distinct_workfiles_across_selected_nodes(cli_using_workflow, tmp_path, monkeypatch):
    cli_using_workflow({"A": "./child.wf", "B": "workforce child.wf", "C": "echo plain"})
    child = graph_file(tmp_path / "child.wf")
    opened = []
    monkeypatch.setattr(cli, "_launch_browser", opened.append)
    assert cli.main(["node", "open"]) == 0
    assert len(opened) == 1 and get_context(compute_workspace_id(str(child))) is not None


def test_cli_open_and_new_use_short_default_workspace_ids(cli_using_workflow, tmp_path, monkeypatch, capsys):
    cli_using_workflow({"A": "echo A"})
    source = graph_file(tmp_path / "Workfile.wf")
    destination = tmp_path / ("long-directory-name" * 5) / source.name
    destination.parent.mkdir()
    opened = []
    monkeypatch.setattr(cli, "_launch_browser", opened.append)

    assert cli.main(["open", str(source)]) == 0
    assert cli.main(["new", str(destination)]) == 0
    created_id = capsys.readouterr().out.splitlines()[-1]
    assert cli.main(["open", str(destination)]) == 0
    first_id, second_id = (urlsplit(url).path.rsplit("/", 1)[1] for url in opened)
    assert first_id == compute_workspace_id(str(source))
    assert second_id == created_id == compute_workspace_id(str(destination))
    assert first_id != second_id
    assert all(len(workspace_id) == 15 and workspace_id.startswith("ws_") for workspace_id in (first_id, second_id))


def test_cli_stop_reports_queued_and_running_counts(cli_using_workflow, capsys):
    graph = cli_using_workflow({"A": gate("done"), "B": "echo B"}, [("A", "B")])
    runner = graph.subscribe()
    assert graph.run(runner).status_code == 202
    wait_for(lambda: graph.status("A") == "running")
    assert cli.main(["space", "stop"]) == 0
    assert "Queued cancelled: 1. Running stopped: 1." in capsys.readouterr().out
    assert runner.result()["failed"] == {"A": "stopped", "B": "stopped"}
