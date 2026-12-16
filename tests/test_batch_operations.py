import networkx as nx

from conftest import wait_for
from workforce import edit, workfile


def test_batch_status_edit_is_atomic(workflow):
    graph = workflow({"A": "", "B": ""})
    updates = [
        {"element_type": "node", "element_id": "A", "value": "ran"},
        {"element_type": "node", "element_id": "missing", "value": "fail"},
    ]
    assert graph.edit("edit-statuses", updates=updates).status_code == 404
    assert graph.status("A") == graph.status("B") == "idle"
    updates[1]["element_id"] = "B"
    assert graph.edit("edit-statuses", updates=updates).json["count"] == 2
    assert graph.status("A") == "ran"
    assert graph.status("B") == "fail"


def test_reset_to_idle_persists_for_the_requested_nodes(workflow):
    graph = workflow({
        "A": {"command": "echo A", "status": "ran", "stdout": "A\n"},
        "B": {"command": "exit 1", "status": "fail"},
    })
    reset_a = {"element_type": "node", "element_id": "A", "value": "idle"}
    reset_b = {**reset_a, "element_id": "B"}
    assert graph.edit("edit-statuses", updates=[reset_a]).status_code == 200
    assert graph.status("A") == "idle"
    assert graph.status("B") == "fail"
    assert graph.edit("edit-statuses", updates=[reset_a, reset_b]).status_code == 200
    saved = workfile.load(graph.path)
    assert [saved.nodes[node]["status"] for node in ("A", "B")] == ["idle", "idle"]
    assert saved.nodes["A"]["stdout"] == "A\n"


def test_batch_output_clear_keeps_command_and_is_atomic():
    graph = nx.DiGraph()
    graph.add_node("A", command="echo A", status="ran", stdout="A\n", errcode=0)
    graph.add_node("B", command="echo B", status="fail", stderr="B\n", errcode=1)
    assert edit.remove_node_logs_in_graph(graph, ["A", "missing"])["code"] == 404
    assert graph.nodes["A"]["stdout"] == "A\n"
    assert edit.remove_node_logs_in_graph(graph, ["A", "B"])["count"] == 2
    assert graph.nodes["A"] == {"command": "echo A", "status": "ran"}
    assert graph.nodes["B"] == {"command": "echo B", "status": "fail"}


def test_node_add_after_and_remove_group_membership(workflow):
    graph = workflow({"A": ""})
    assert graph.edit("add-node", node_id="B", after="A", command="echo B").status_code == 200
    assert graph.edit("add-node", node_id="B", command="duplicate").status_code == 409
    assert graph.edit("groups", group_id="group", node_ids=["A", "B"]).status_code == 200
    assert graph.edit("edit-node-label", node_id="B", label="Display").status_code == 200
    node = graph.ctx.snapshot().nodes["B"]
    assert node["name"] == "Display" and node["command"] == "echo B" and node["x"] == 100
    assert graph.ctx.snapshot().has_edge("A", "B")
    assert graph.edit("remove-node", node_ids=["B"]).status_code == 200
    assert graph.ctx.snapshot().graph["groups"] == [{"id": "group", "nodes": ["A"], "wrappers": []}]
    assert not graph.ctx.snapshot().edges


def test_wrapper_and_group_edits_are_atomic_and_published(workflow):
    graph = workflow({"A": "true", "B": "true"})
    observer = graph.subscribe(kind="web")
    invalid = graph.edit("groups", group_id="two words")
    assert invalid.status_code == 400
    assert invalid.json["error"] == "Group ID must not contain whitespace"
    assert graph.edit("wrappers", wrapper_id="shell", template="bash -c {}").status_code == 200
    assert graph.edit("groups", group_id="first", node_ids=["A"], wrappers=["shell", "shell"]).status_code == 200
    assert graph.edit("groups", group_id="all", wrappers=["shell"]).status_code == 200
    assert graph.client.put(graph.url + "/group-order", json={"group_ids": ["all", "first"]}).status_code == 200
    state = graph.client.get(graph.url + "/get-graph").json
    assert next(node["wrapper_chain"] for node in state["nodes"] if node["id"] == "A") == [
        {"group_id": group_id, "wrapper_id": "shell"} for group_id in ["all", "first", "first"]
    ]
    wait_for(lambda: any(update["graph"] == state["graph"] for update in observer.received("graph_update")))
    assert graph.client.delete(graph.url + "/wrappers/shell").status_code == 409
    assert graph.client.patch(graph.url + "/groups/first", json={"node_ids": ["B"], "wrappers": ["missing"]}).status_code == 400
    assert graph.client.put(graph.url + "/group-order", json={"group_ids": ["all", "stale"]}).status_code == 409
    assert graph.client.get(graph.url + "/get-graph").json == state
    assert graph.edit("add-node", node_id="C", command="true").status_code == 200
    listed = graph.client.get(graph.url + "/groups").json["groups"]
    assert [group["id"] for group in listed] == ["all", "first"]
    assert listed[0]["nodes"] == ["A", "B", "C"]

    for group in ("first", "all"):
        assert graph.client.patch(graph.url + "/groups/" + group, json={"wrappers": []}).status_code == 200
    assert graph.client.delete(graph.url + "/wrappers/shell").status_code == 200
    assert graph.client.get(graph.url + "/get-graph").json["graph"]["wrappers"] == {}
