from conftest import gate, wait_for


def test_blocking_prerequisites_include_initial_successful_node(workflow):
    graph = workflow(
        {"A": {"command": "exit 5", "status": "ran"}, "B": gate("start"), "C": "echo C"},
        [("A", "C"), ("B", "C")],
    )
    runner = graph.subscribe()
    assert graph.run(runner).status_code == 202
    wait_for(lambda: graph.status("B") == "running")
    assert graph.status("C") == "ready"
    (graph.path.parent / "start").touch()
    assert runner.result()["ok"]
    assert [event["node_id"] for event in runner.received("node_output")] == ["B", "C"]


def test_closed_cycle_is_rejected_without_enrolment(workflow):
    graph = workflow({"A": "echo A", "B": "echo B"}, [("A", "B"), ("B", "A", "non-blocking")])
    runner = graph.subscribe()
    assert graph.run(runner).status_code == 400
    assert graph.status("A") == graph.status("B") == "idle"
    assert not graph.ctx.active()


def test_nonblocking_cycle_dispatches_again_and_reports_failure(workflow):
    graph = workflow(
        {"start": "echo start", "A": 'echo A >> attempts; [ "$(wc -l < attempts)" -lt 3 ]', "B": "echo B"},
        [("start", "A", "non-blocking"), ("A", "B"), ("B", "A", "non-blocking")],
    )
    runner = graph.subscribe()
    assert graph.run(runner).status_code == 202
    assert runner.result()["failed"] == {"A": "failed"}
    assert [event["node_id"] for event in runner.received("node_output")].count("A") == 3


def test_live_edge_removal_unblocks_existing_activation(workflow):
    graph = workflow(
        {"start": "echo start", "A": "echo A", "B": "echo B", "other": gate("done")},
        [("start", "A", "non-blocking"), ("A", "B"), ("B", "A")],
    )
    runner = graph.subscribe()
    assert graph.run(runner).status_code == 202
    wait_for(lambda: graph.status("start") == "ran")
    assert graph.status("A") == "ready"
    assert graph.edit("remove-edge", edge_id="e2").status_code == 200
    wait_for(lambda: graph.status("B") == "ran")
    (graph.path.parent / "done").touch()
    assert runner.result()["ok"]


def test_activation_during_running_node_triggers_after_settlement(workflow):
    graph = workflow(
        {"first": "true", "second": gate("release-second"), "target": gate("release-target")},
        [("first", "target", "non-blocking"), ("second", "target", "non-blocking")],
    )
    caller = graph.subscribe()
    assert graph.run(caller).status_code == 202
    wait_for(lambda: graph.status("target") == "running")
    (graph.path.parent / "release-second").touch()
    wait_for(lambda: graph.status("second") == "ran")
    (graph.path.parent / "release-target").touch()
    assert caller.result()["ok"]
    assert [event["node_id"] for event in caller.received("node_output")].count("target") == 2
