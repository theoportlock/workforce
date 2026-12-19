import json
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import UUID

from conftest import Subscription, gate, wait_for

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
        assert client.post("/workspace/register", json={"path": str(path)}).status_code == 409
        assert client.post("/workspace/register", json={"path": str(path), "reuse": True}).json["url"] == entry["url"]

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


def test_named_registration_and_direct_runs_share_one_id_namespace(server, tmp_path):
    app, socketio = server
    release = tmp_path / "release"
    source = graph_file(tmp_path / "source.wf", command=gate(release))
    duplicate = graph_file(tmp_path / "duplicate.wf")
    for path in (source, duplicate):
        graph = workfile.load(path)
        graph.graph["name"] = "named workflow"
        workfile.save(graph, path)

    runner = socketio.test_client(app)
    sid = socketio.server.manager.sid_from_eio_sid(runner.eio_sid, "/")
    with app.test_client() as client:
        linked = client.post("/workspace/register", json={"path": str(duplicate)})
        assert linked.json["workspace_id"] == "named workflow"
        linked_url = urlsplit(linked.json["url"]).path
        assert client.post("/workspace/register", json={"path": str(source)}).status_code == 409
        run = {"source": str(source), "socketio_sid": sid}
        assert client.post("/workspace/detached/run", json={**run, "name": "named workflow"}).status_code == 409

        output = tmp_path / "output.wf"
        output_id = compute_workspace_id(str(output))
        assert client.post("/workspace/new", json={"name": output_id}).status_code == 201
        output_run = {**run, "output": str(output)}
        conflict = client.post("/workspace/detached/run", json=output_run)
        assert conflict.status_code == 409
        assert conflict.json["error"] == f"Workspace ID already loaded: {output_id}"

        override = client.post("/workspace/detached/run", json={**output_run, "name": "override"})
        assert override.status_code == 202 and override.json["workspace_id"] == "override"
        assert client.post("/workspace/register", json={"path": str(source), "name": "override"}).status_code == 409
        detached_path = f"/workspace/{workspace_url_segment('override')}/info"
        assert client.patch(detached_path, json={"help": "update"}).status_code == 409
        assert client.delete(linked_url).status_code == 200

        second_runner = socketio.test_client(app)
        second_sid = socketio.server.manager.sid_from_eio_sid(second_runner.eio_sid, "/")
        second_run = {**run, "socketio_sid": second_sid, "name": "named workflow"}
        invalid = client.post("/workspace/detached/run", json={**second_run, "nodes": ["missing"]})
        assert invalid.status_code == 400 and get_context("named workflow") is None
        accepted = client.post("/workspace/detached/run", json=second_run)
        assert accepted.status_code == 202 and accepted.json["workspace_id"] == "named workflow"
        assert client.post("/workspace/detached/run", json=second_run).status_code == 409
        release.touch()
        wait_for(lambda: get_context("override") is None and get_context("named workflow") is None)
        second_runner.disconnect()

        entry = client.post("/workspace/register", json={"path": str(source), "name": "custom"})
        assert entry.json["workspace_id"] == "custom"
        assert workfile.load(source).name == "named workflow"
    runner.disconnect()


def test_workspace_info_renames_running_workspace_and_preserves_data_on_error(server, tmp_path):
    app, socketio = server
    release = tmp_path / "release"
    path = graph_file(tmp_path / "working.wf", command=gate(release))
    with app.test_client() as client:
        entry = client.post("/workspace/register", json={"path": str(path)}).json
        url = urlsplit(entry["url"]).path
        ctx = get_context(entry["workspace_id"])
        assert workfile.load(path).graph.get("name") is None
        assert client.get(url + "/info").json == {
            "name": None, "help": "", "workspace_id": entry["workspace_id"], "url": entry["url"],
        }
        assert client.post("/workspace/new", json={"name": "taken"}).status_code == 201
        original = path.read_bytes()
        assert client.patch(url + "/info", json={"name": "taken", "help": "rejected"}).status_code == 409
        assert client.patch(url + "/info", json={"help": []}).status_code == 400
        assert path.read_bytes() == original

        browser = socketio.test_client(app)
        runner = socketio.test_client(app)
        assert browser.emit("join_room", {"room": f"ws:{ctx.workspace_id}"}, callback=True)
        assert runner.emit("join_room", {"room": f"ws:{ctx.workspace_id}", "kind": "runner"}, callback=True)
        sid = socketio.server.manager.sid_from_eio_sid(runner.eio_sid, "/")
        assert client.post(url + "/run", json={"socketio_sid": sid}).status_code == 202

        help_text = "First line\n  Indented second line\n"
        result = client.patch(url + "/info", json={"name": "Renamed β", "help": help_text}).json
        new_url = urlsplit(result["url"]).path
        assert result["name"] == result["workspace_id"] == "Renamed β"
        assert get_context("Renamed β") is ctx
        assert client.get(url + "/info").status_code == 404
        assert client.get(new_url + "/info").json == result
        assert workfile.load(path).graph["help"] == help_text
        ctx.output_queue.join()
        assert any(event["name"] == "workspace_info" and event["args"] == [result]
                   for event in browser.get_received())

        release.touch()
        wait_for(lambda: ctx.completed)
        ctx.output_queue.join()
        assert any(event["name"] == "run_complete" and event["args"][0]["ok"]
                   for event in runner.get_received())
        path.unlink()
        assert client.patch(new_url + "/info", json={"name": "write failed"}).status_code == 400
        assert client.get(new_url + "/info").json == result
        assert not path.exists() and get_context("write failed") is None
        workfile.save(ctx.snapshot(), path)
        cleared = client.patch(new_url + "/info", json={"name": None, "help": ""}).json
        assert cleared["workspace_id"] == entry["workspace_id"]
        assert "name" not in workfile.load(path).graph and "help" not in workfile.load(path).graph
        path_id = client.patch(url + "/info", json={"name": str(path)}).json
        path_url = urlsplit(path_id["url"]).path
        assert client.patch(path_url + "/info", json={"name": None}).status_code == 200
        assert client.get(path_url + "/info").status_code == 404
        assert client.get("/workspaces", query_string={"path": path}).json["workspaces"][0]["url"] == entry["url"]
        browser.disconnect()
        runner.disconnect()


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


def test_cli_info_reads_edits_and_surfaces_conflicts(cli_using_workflow, capsys):
    graph = cli_using_workflow({"A": "echo A"})
    path = str(graph.path)
    assert cli.main(["space", "info", path, "--name", "analysis", "--help-text", "Line one\n  Line two"]) == 0
    written = capsys.readouterr().out
    assert "Workspace ID: analysis" in written and "Line one\n  Line two" in written
    assert cli.main(["space", "info", "--space", "analysis"]) == 0
    assert capsys.readouterr().out == written
    assert cli.main(["space", "new", "taken"]) == 0
    assert cli.main(["space", "info", "analysis", "--name", "taken"]) == 1
    assert "Workspace ID already loaded: taken" in capsys.readouterr().err
    assert cli.main(["space", "info", "analysis", "--name", "", "--help-text", ""]) == 0
    assert f"Workspace ID: {compute_workspace_id(path)}" in capsys.readouterr().out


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


def test_group_edit_cli_replaces_and_clears_wrapper_assignments(cli_using_workflow):
    graph = cli_using_workflow(
        {"A": "echo A", "B": "echo B"},
        wrappers={"shell": "bash -c '{}'"},
        groups=[
            {"id": "all", "wrappers": ["shell"]},
            {"id": "checks#fast", "nodes": ["A"], "wrappers": ["shell"]},
        ],
    )
    space = ["--space", str(graph.path)]
    assert cli.main(["wrapper", "add", "setup", "env MODE=test {}", *space]) == 0
    assert cli.main(["group", "edit", "all", "--wrappers", "setup", *space]) == 0
    assert cli.main(["group", "edit", "checks#fast", "--wrappers", "setup", "shell", "setup", *space]) == 0
    assert workfile.load(graph.path).graph["groups"] == [
        {"id": "all", "wrappers": ["setup"]},
        {"id": "checks#fast", "nodes": ["A"], "wrappers": ["setup", "shell", "setup"]},
    ]

    assert cli.main(["group", "edit", "all", *space, "--wrappers"]) == 0
    assert workfile.load(graph.path).graph["groups"] == [
        {"id": "all", "wrappers": []},
        {"id": "checks#fast", "nodes": ["A"], "wrappers": ["setup", "shell", "setup"]},
    ]


def test_group_edit_cli_reports_invalid_edits(cli_using_workflow, capsys):
    graph = cli_using_workflow(
        {"A": "echo A"},
        wrappers={"shell": "bash -c '{}'"},
        groups=[{"id": "all", "wrappers": ["shell"]}],
    )
    original = graph.path.read_bytes()
    space = ["--space", str(graph.path)]
    assert cli.main(["group", "edit", "all", "--wrappers", "shell", "missing", *space]) == 1
    assert "Group all references unknown wrapper: missing" in capsys.readouterr().err
    assert cli.main(["group", "edit", "missing", "--wrappers", "shell", *space]) == 1
    assert "Group not found" in capsys.readouterr().err
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["group", "edit", "all", *space])
    assert exit_info.value.code == 2
    assert "the following arguments are required: --wrappers" in capsys.readouterr().err
    assert graph.path.read_bytes() == original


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


def test_direct_runs_get_distinct_short_ids(cli_using_workflow, tmp_path, monkeypatch, capsys):
    release = tmp_path / "release"
    linked = cli_using_workflow({"A": f'{gate(release)}; printf "%s\\n" "$RUN_LABEL"'}, name="alpha")
    assert linked.client.patch(linked.url + "/info", json={"name": "alpha"}).status_code == 200
    original = linked.path.read_bytes()
    candidates = iter([
        UUID("12345678-0000-4000-8000-000000000001"),
        UUID("12345678-0000-4000-8000-000000000002"),
        UUID("9abcdeff-0000-4000-8000-000000000003"),
    ])
    monkeypatch.setattr(workspaces, "uuid", SimpleNamespace(uuid4=lambda: next(candidates)))

    runs = []
    for label, workspace_id in [("first", "detached-12345678"), ("second", "detached-9abcdeff")]:
        runner = Subscription(linked.io, linked.app)
        linked.clients.append(runner)
        response = linked.client.post("/workspace/detached/run", json={
            "source": str(linked.path), "socketio_sid": runner.sid, "environment": {"RUN_LABEL": label},
        })
        assert response.status_code == 202, response.json
        assert response.json["workspace_id"] == workspace_id
        runs.append((label, workspace_id, runner))

    assert cli.main(["server", "ls"]) == 0
    listing = capsys.readouterr().out
    assert f"alpha\tlinked\t{linked.path}\t" in listing
    for _, workspace_id, _ in runs:
        assert f"{workspace_id}\tdetached\t-\t" in listing

    release.touch()
    for label, workspace_id, runner in runs:
        result = runner.result()
        assert result["ok"] and result["workspace_id"] == workspace_id
        assert "output" not in result
        assert [event["stdout"] for event in runner.received("node_output")] == [f"{label}\n"]
    wait_for(lambda: all(get_context(workspace_id) is None for _, workspace_id, _ in runs))
    assert cli.main(["server", "ls"]) == 0
    listing = capsys.readouterr().out
    assert f"alpha\tlinked\t{linked.path}\t" in listing
    assert "detached-" not in listing
    assert linked.path.read_bytes() == original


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


def test_cli_opens_selected_workfiles_using_workspace_paths_and_server_path(
    cli_using_workflow, tmp_path, monkeypatch, capsys,
):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    local = graph_file(tmp_path / "local child.wf")
    local.chmod(0o600)
    shadowed = graph_file(bin_dir / local.name)
    on_path = graph_file(bin_dir / "on-path.wf")
    nonexecutable = graph_file(bin_dir / "nonexecutable.wf")
    nonexecutable.chmod(0o600)
    absolute = graph_file(tmp_path / "absolute child.wf")
    unselected = graph_file(tmp_path / "unselected.wf")
    (tmp_path / "alias.wf").symlink_to(local)
    graph = cli_using_workflow({
        "A": f'echo missing.wf "{local.name}" ./alias.wf "{absolute}"',
        "B": f'wf --input="{on_path.name}"; echo {nonexecutable.name}',
        "C": f'./{unselected.name}',
    })
    monkeypatch.setenv("PATH", str(bin_dir))
    opened = []
    monkeypatch.setattr(cli, "_launch_browser", opened.append)

    server_url = "http://remote.example:6500"
    assert cli.main(["node", "open", "A", "B", "--space", graph.ctx.workspace_id, "--server-url", server_url]) == 0
    output = capsys.readouterr()
    expected_ids = [compute_workspace_id(str(file)) for file in (local, absolute, on_path)]
    assert opened == [f"{server_url}/workspace/{workspace_url_segment(id_)}" for id_ in expected_ids]
    assert output.out.splitlines() == opened
    assert not output.err
    assert all(get_context(id_) is not None for id_ in expected_ids)
    assert all(workspaces.find_by_path(str(file)) is None for file in (shadowed, nonexecutable, unselected))


def test_cli_opens_valid_workfile_and_reports_registration_error(cli_using_workflow, tmp_path, monkeypatch, capsys):
    invalid = tmp_path / "invalid.wf"
    invalid.write_text("invalid: [", encoding="utf-8")
    child = graph_file(tmp_path / "child.wf")
    graph = cli_using_workflow({"A": "./invalid.wf", "B": "./child.wf"})
    opened = []
    monkeypatch.setattr(cli, "_launch_browser", opened.append)

    assert cli.main(["node", "open", "A", "B"]) == 0
    assert len(opened) == 1
    assert workspaces.find_by_path(str(child)) is not None
    assert str(invalid) in capsys.readouterr().err
    result = graph.edit("open-node-workfiles", node_id="A")
    assert result.status_code == 400
    assert str(invalid) in result.json["error"]


def test_open_node_workfiles_uses_all_group_environment(workflow, tmp_path):
    project = tmp_path / "project"
    scripts = project / "scripts"
    scripts.mkdir(parents=True)
    child = graph_file(scripts / "from env.wf")
    local = graph_file(project / "relative.wf")
    (project / "env.sh").write_text('echo setting up\nexport PATH="scripts:$PATH"\n', encoding="utf-8")
    graph = workflow(
        {"A": '"from env.wf" ./relative.wf; touch node-ran'},
        wrappers={
            "source": "bash -c '. ./env.sh && {}'",
            "project": "cd project && ({})",
            "specific": "exit 9; {}",
        },
        groups=[
            {"id": "all", "wrappers": ["source", "project"]},
            {"id": "specific", "nodes": ["A"], "wrappers": ["specific"]},
        ],
    )

    result = graph.edit("open-node-workfiles", node_ids=["A"])
    assert result.status_code == 200, result.json
    assert [item["workfile_path"] for item in result.json["workspaces"]] == [str(child), str(local)]
    assert graph.status("A") == "idle"
    assert not (project / "node-ran").exists()


def test_open_node_workfiles_reports_missing_or_absent_references(workflow, tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    graph = workflow({"missing": "./missing.wf missing.wf", "plain": "echo no references"})

    missing = graph.edit("open-node-workfiles", node_ids=["missing"])
    assert missing.status_code == 404
    assert "referenced .wf files were found on the server" in missing.json["error"]
    plain = graph.edit("open-node-workfiles", node_ids=["plain"])
    assert plain.status_code == 400
    assert "no literal .wf paths" in plain.json["error"]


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
