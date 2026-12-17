import pytest

from conftest import wait_for


def test_graph_mutation_returns_applied_id_and_broadcasts_to_workspace(workflow):
    graph = workflow({})
    peer = graph.subscribe(kind="web")
    other = workflow({}, name="other").subscribe(kind="web")
    response = graph.edit("add-node", node_id="A", command="echo A")
    assert response.json == {"node_id": "A"}
    event = wait_for(lambda: peer.received("graph_update"))[0]
    assert event["nodes"][0]["id"] == "A"
    assert not other.received("graph_update")


@pytest.mark.parametrize(("endpoint", "payload", "expected"), [
    ("edit-node-position", {"node_id": "A", "x": 7, "y": 10}, {"A": 7}),
    ("edit-node-positions", {"positions": [
        {"node_id": "A", "x": 7, "y": 10}, {"node_id": "C", "x": 9, "y": 12},
    ]}, {"A": 7, "C": 9}),
])
def test_position_event_contains_only_updated_nodes(workflow, endpoint, payload, expected):
    graph = workflow({"A": "", "B": "", "C": ""})
    peer = graph.subscribe(kind="web")
    response = graph.edit(endpoint, **payload)
    assert response.json == {"status": "updated", "count": len(expected)}
    event = wait_for(lambda: peer.received("graph_update"))[0]
    assert event["op"] == "position"
    assert {node["id"]: node["x"] for node in event["nodes"]} == expected


def test_runner_only_receives_selected_output_and_terminal_event(workflow):
    graph = workflow({"A": "echo A", "B": "echo B"})
    runner = graph.subscribe()
    watcher = graph.subscribe(kind="web")
    assert graph.run(runner, nodes=["B"]).status_code == 202
    assert runner.result()["ok"]
    assert [event["node_id"] for event in runner.received("node_output")] == ["B"]
    assert not watcher.received("node_output")
    assert not watcher.received("run_complete")
    assert graph.status("A") == "idle"


def test_socket_subscription_stays_in_one_workspace(workflow):
    first = workflow({"A": ""}, name="first")
    second = workflow({"B": ""}, name="second")
    watcher = first.subscribe(kind="web")
    assert not watcher.socket.emit("join_room", {"room": second.room}, callback=True)
    assert second.edit("add-node", node_id="new", command="echo unrelated").status_code == 200
    second.ctx.output_queue.join()
    assert not watcher.received("graph_update")
