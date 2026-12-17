import os
import subprocess
from unittest.mock import Mock

from conftest import gate, wait_for
from workforce import workfile


def output(client):
    return {event["node_id"]: event for event in client.received("node_output")}


def test_runner_passes_rendered_command_to_default_shell(workflow, monkeypatch, tmp_path):
    if os.name == "nt":
        command = "echo %PARAM%"
        wrapper = "{}& exit /b 7"
        monkeypatch.setenv("PATH", str(tmp_path))
    else:
        command = 'printf "%s\\n" "$PARAM"'
        wrapper = "{}\nexit 7"
    popen = Mock(wraps=subprocess.Popen)
    monkeypatch.setattr(subprocess, "Popen", popen)

    graph = workflow({"A": command})
    runner = graph.subscribe()
    assert graph.run(runner, wrapper=wrapper, environment={"PARAM": "two words"}).status_code == 202
    assert not runner.result()["ok"]

    assert popen.call_args.args == (wrapper.replace("{}", command),)
    assert popen.call_args.kwargs["shell"] is True
    assert "executable" not in popen.call_args.kwargs
    assert output(runner)["A"]["stdout"] == "two words\n"
    assert output(runner)["A"]["errcode"] == 7


def test_selected_nodes_share_one_subprocess_and_get_independent_results(workflow):
    graph = workflow(
        {"A": gate("start") + '; printf "A:%s" "$PARAM"',
         "B": 'echo B >> executions; printf "B:%s" "$PARAM"',
         "C": 'printf "C:%s" "$PARAM"'},
        [("A", "B"), ("B", "C")],
        wrappers={"old": "printf old:; (\n{}\n)", "new": "printf unused:; (\n{}\n)"},
        groups=[{"id": "all", "wrappers": ["old"]}, {"id": "changed", "nodes": [], "wrappers": ["new"]}],
    )
    first = graph.subscribe()
    assert graph.run(first, nodes=["A", "B"], environment={"PARAM": "first"}).status_code == 202
    wait_for(lambda: graph.status("A") == "running")
    assert graph.status("B") == "ready"

    assert graph.edit("edit-node-command", node_id="B", command='echo B >> executions; printf "edited:%s" "$PARAM"').status_code == 200
    assert graph.client.put(graph.url + "/wrappers/new", json={"template": "printf new:; (\n{}\n)"}).status_code == 200
    assert graph.client.patch(graph.url + "/groups/all", json={"wrappers": []}).status_code == 200
    assert graph.client.patch(graph.url + "/groups/changed", json={"node_ids": ["B", "C"]}).status_code == 200
    second = graph.subscribe()
    assert graph.run(second, nodes=["B", "C"], environment={"PARAM": "second"}).status_code == 202
    assert graph.status("C") == "ready"
    (graph.path.parent / "start").touch()

    assert first.result()["ok"]
    assert second.result()["ok"]
    assert {node: item["stdout"] for node, item in output(first).items()} == {"A": "old:A:first", "B": "new:edited:first"}
    assert {node: item["stdout"] for node, item in output(second).items()} == {"B": "new:edited:first", "C": "new:C:second"}
    assert (graph.path.parent / "executions").read_text() == "B\n"
    assert graph.edit("edit-status", element_type="node", element_id="B", value="idle").status_code == 200
    fresh = graph.subscribe()
    assert graph.run(fresh, nodes=["B"], environment={"PARAM": "fresh"}).status_code == 202
    assert fresh.result()["ok"]
    assert output(fresh)["B"]["stdout"] == "new:edited:fresh"


def test_disjoint_selections_do_not_enable_edge(workflow):
    graph = workflow({"A": gate("start"), "B": 'echo B'}, [("A", "B")])
    first, second = graph.subscribe(), graph.subscribe()
    assert graph.run(first, nodes=["A"]).status_code == 202
    assert graph.run(second, nodes=["B"]).status_code == 202
    assert second.result()["ok"]
    assert graph.status("A") == "running"
    assert list(output(second)) == ["B"]
    (graph.path.parent / "start").touch()
    assert first.result()["ok"]
    assert list(output(first)) == ["A"]


def test_raw_wrapper_preserves_forwarded_values_and_shell_syntax(workflow):
    command = r"""printf '%s' "$SIGNAL"
printf "%s" "\$not_expanded" >&2"""
    graph = workflow({"A": command})
    runner = graph.subscribe()
    value = "a ' b\n\"c & d"
    assert graph.run(runner, wrapper='export SIGNAL="$PARAM"; (\n{}\n)', environment={"PARAM": value}).status_code == 202
    assert runner.result()["ok"]
    assert output(runner)["A"]["stdout"] == value
    assert output(runner)["A"]["stderr"] == "$not_expanded"
    assert workfile.load(graph.path).nodes["A"]["command"] == command


def test_failure_skips_downstream_but_waits_for_independent_work(workflow):
    graph = workflow({"A": "printf fail >&2; exit 4", "B": "echo B", "C": gate("done")}, [("A", "B")])
    observer = graph.subscribe(kind="web", nodes=["A"])
    runner = graph.subscribe()
    assert graph.run(runner).status_code == 202
    wait_for(lambda: output(runner).get("A"))
    assert output(runner)["A"]["errcode"] == 4
    assert graph.status("B") == "idle"
    assert not runner.received("run_complete")
    (graph.path.parent / "done").touch()
    assert runner.result()["failed"] == {"A": "failed", "B": "skipped after upstream failure"}
    assert set(output(observer)) == {"A"}
    assert not observer.received("run_complete")
    assert output(runner)["C"]["errcode"] == 0


def test_retry_first_failed_node_resets_previously_successful_descendants(workflow):
    graph = workflow(
        {"A": {"command": "echo A", "status": "fail"},
         "B": {"command": "echo B", "status": "ran", "stdout": "old"},
         "C": {"command": "echo C", "status": "fail"}},
        [("A", "B"), ("B", "C")],
    )
    runner = graph.subscribe()
    assert graph.run(runner).status_code == 202
    assert runner.result()["ok"]
    assert list(output(runner)) == ["A", "B", "C"]


def test_overlapping_selection_applies_deferred_entry_points(workflow):
    graph = workflow(
        {"A": gate("start"), "B": "echo B", "C": "echo C", "D": "echo D"},
        [("A", "B"), ("B", "C")],
    )
    first, second = graph.subscribe(), graph.subscribe()
    assert graph.run(first, nodes=["A", "B"]).status_code == 202
    assert graph.run(second, nodes=["B", "C", "D"]).status_code == 202
    assert graph.status("D") == "ready"
    (graph.path.parent / "start").touch()
    assert first.result()["ok"]
    assert second.result()["ok"]
    assert list(output(second)) == ["B", "C", "D"]


def test_stop_group_and_disconnect_use_server_processes(workflow):
    graph = workflow({"A": "sleep 30", "B": gate("done")}, groups=[{"id": "one", "nodes": ["A"]}])
    runner = graph.subscribe()
    assert graph.run(runner).status_code == 202
    wait_for(lambda: graph.status("A") == graph.status("B") == "running")
    pid_log = graph.client.get(graph.url + "/get-node-log/A").json
    assert pid_log["pid"] > 0
    assert "pid" not in workfile.load(graph.path).nodes["A"]
    runner.disconnect()
    assert graph.status("A") == graph.status("B") == "running"
    assert graph.edit("stop", group="one").json["stopped_nodes"] == ["A"]
    wait_for(lambda: graph.status("A") == "fail")
    assert graph.status("B") == "running"
    (graph.path.parent / "done").touch()
    wait_for(lambda: graph.status("B") == "ran")


def test_stop_queued_node_cancels_overlapping_work_and_skips_dependents(workflow):
    graph = workflow({"A": gate("done"), "B": "echo B", "C": "echo C"}, [("A", "B"), ("B", "C")])
    primary, overlap = graph.subscribe(), graph.subscribe()
    assert graph.run(primary).status_code == 202
    wait_for(lambda: graph.status("A") == "running")
    assert graph.run(overlap, nodes=["B", "C"]).status_code == 202
    stopped = graph.edit("stop", nodes=["B"], cancel_queued=True).json
    assert stopped["cancelled_nodes"] == ["B"] and stopped["cancelled"] == 1
    assert stopped["killed"] == 0
    assert overlap.result()["failed"] == {"B": "stopped", "C": "skipped after upstream failure"}
    assert graph.status("B") == graph.status("C") == "idle"
    (graph.path.parent / "done").touch()
    assert not primary.result()["ok"]
    assert list(output(primary)) == ["A"]


def test_run_uses_intersection_of_multiple_boundaries(workflow):
    graph = workflow({node: f"echo {node}" for node in "ABCDE"}, [("A", "B"), ("B", "C"), ("D", "E")])
    runner = graph.subscribe()
    assert graph.run(runner, **{"from": ["A", "D"], "until": ["B", "D"]}).status_code == 202
    assert runner.result()["ok"]
    assert set(output(runner)) == {"A", "B", "D"}
    assert graph.status("C") == graph.status("E") == "idle"
    assert graph.run(runner, **{"from": ["C"], "until": ["A"]}).status_code == 400


def test_already_successful_node_finishes_without_dispatch(workflow):
    graph = workflow({"A": {"command": "exit 2", "status": "ran", "errcode": 0}})
    runner = graph.subscribe()
    assert graph.run(runner).status_code == 202
    assert runner.result()["ok"]
    assert not output(runner)


def test_removed_node_process_cannot_update_replacement(workflow):
    graph = workflow({"reuse": gate("old") + "; echo stale", "independent": gate("other")})
    runner = graph.subscribe()
    assert graph.run(runner).status_code == 202
    wait_for(lambda: graph.status("reuse") == "running")
    assert graph.edit("remove-node", node_ids=["reuse"]).status_code == 200
    assert graph.edit("add-node", node_id="reuse", command="echo replacement").status_code == 200
    (graph.path.parent / "old").touch()
    (graph.path.parent / "other").touch()
    assert runner.result()["failed"] == {"reuse": "removed during execution"}
    wait_for(lambda: not graph.ctx.active())
    assert "reuse" not in output(runner)
    node = graph.ctx.snapshot().nodes["reuse"]
    assert node["command"] == "echo replacement"
    assert node["status"] == "idle" and "stdout" not in node


def test_selections_expand_ancestors_descendants_or_groups(workflow):
    for suffix, selection, expected in [
        ("until", {"until": "B"}, {"A", "B"}),
        ("from", {"from": ["B"]}, {"B", "C"}),
        ("group", {"group": "middle"}, {"B"}),
    ]:
        graph = workflow(
            {node: f"echo {node}" for node in "ABCD"},
            [("A", "B"), ("B", "C")], groups=[{"id": "middle", "nodes": ["B"]}], name=suffix,
        )
        runner = graph.subscribe()
        assert graph.run(runner, **selection).status_code == 202
        assert runner.result()["ok"]
        assert set(output(runner)) == expected


def test_detached_results_are_isolated_and_source_is_untouched(workflow, tmp_path):
    from conftest import Subscription

    graph = workflow({"A": {"command": gate("done") + '; printf "%s" "$PARAM"; exit 4', "status": "ran"}})
    source = graph.path.read_bytes()
    first, second = (Subscription(graph.io, graph.app) for _ in range(2))
    graph.clients.extend((first, second))
    outputs = [tmp_path / "one.wf", tmp_path / "two.wf"]
    contexts = []
    for client, path in zip((first, second), outputs):
        accepted = graph.client.post("/workspace/detached/run", json={
            "source": str(graph.path), "output": str(path),
            "environment": {"PARAM": path.stem}, "socketio_sid": client.sid,
        })
        assert accepted.status_code == 202
        contexts.append(accepted.json["workspace_id"])
    assert contexts[0] != contexts[1]
    (tmp_path / "done").touch()
    for client, path in zip((first, second), outputs):
        assert not client.result()["ok"]
        assert output(client)["A"]["stdout"] == path.stem
        assert workfile.load(path).nodes["A"]["errcode"] == 4
    assert graph.path.read_bytes() == source


def test_detached_rechecks_symlink_destination_and_reports_write_failure(workflow, tmp_path):
    from conftest import Subscription

    graph = workflow({"A": gate("done")})
    before = graph.path.read_bytes()
    client = Subscription(graph.io, graph.app)
    graph.clients.append(client)
    path = tmp_path / "alias.wf"
    path.symlink_to(graph.path)
    payload = {"source": str(graph.path), "output": str(path), "socketio_sid": client.sid}
    assert graph.client.post("/workspace/detached/run", json=payload).status_code == 400
    path.unlink()
    path.symlink_to(tmp_path / "separate.wf")
    assert graph.client.post("/workspace/detached/run", json=payload).status_code == 202
    path.unlink()
    path.symlink_to(graph.path)
    (tmp_path / "done").touch()
    result = client.result()
    assert result["ok"] is False
    assert "Output workfile must differ" in result["error"]
    assert graph.path.read_bytes() == before


def test_saved_layers_and_outer_pipefail_propagate_failure(workflow):
    graph = workflow(
        {"A": r"""printf '%s\n' "a \"quote\" and $PARAM" 'single $dollar {braces}'
exit 7"""},
        wrappers={
            "inner": "printf 'inner\\n'; (\n{}\n)",
            "outer": "printf 'outer\\n'; (\n{}\n)",
        },
        groups=[
            {"id": "specific", "nodes": ["A"], "wrappers": ["inner", "inner"]},
            {"id": "all", "wrappers": ["outer"]},
        ],
    )
    runner = graph.subscribe()
    assert graph.run(
        runner,
        group="all",
        environment={"PARAM": "'quoted'"},
        wrapper="bash <<'SCRIPT'\nset -o pipefail; (\n{}\n) 2>&1 | tail -n 4\nSCRIPT",
    ).status_code == 202
    assert not runner.result()["ok"]
    result = output(runner)["A"]
    assert result["errcode"] == 7
    assert result["stdout"] == 'inner\ninner\na "quote" and \'quoted\'\nsingle $dollar {braces}\n'


def test_invalid_run_wrapper_does_not_enroll_nodes(workflow):
    graph = workflow({"A": "echo A"})
    runner = graph.subscribe()
    assert graph.run(runner, wrapper="bash -c {q}").status_code == 400
    assert graph.status("A") == "idle"


def test_forced_run_uses_saved_wrappers(workflow):
    graph = workflow(
        {"A": {"status": "ran", "command": "echo node"}},
        wrappers={"shell": "printf forced:; (\n{}\n)"},
        groups=[{"id": "all", "wrappers": ["shell"]}],
    )
    assert graph.edit("edit-status", element_type="node", element_id="A", value="run").status_code == 200
    wait_for(lambda: graph.status("A") == "ran")
    assert graph.ctx.snapshot().nodes["A"]["stdout"] == "forced:node\n"


def test_repeated_placeholders_use_the_same_inner_command(workflow):
    graph = workflow(
        {"A": "printf '%s\\n' \"a 'quote'\""},
        wrappers={"twice": "(\n{}\n); (\n{}\n)"},
        groups=[{"id": "all", "wrappers": ["twice"]}],
    )
    runner = graph.subscribe()
    assert graph.run(runner, wrapper="(\n{}\n); (\n{}\n)").status_code == 202
    assert runner.result()["ok"]
    assert output(runner)["A"]["stdout"] == "a 'quote'\n" * 4


def test_log_keeps_rendered_timing_command_after_wrapper_changes(workflow, tmp_path):
    from shlex import quote

    command = gate("release") + "; printf 'done'"
    wrappers = {
        "workdir": f"cd {quote(str(tmp_path))}; (\n{{}}\n)",
        "time": "bash <<'SCRIPT'\ntime (\n{}\n)\nSCRIPT",
    }
    graph = workflow(
        {"A": command},
        wrappers=wrappers,
        groups=[{"id": "all", "wrappers": ["workdir", "time"]}],
    )
    expected = f"bash <<'SCRIPT'\ntime (\ncd {quote(str(tmp_path))}; (\n{command}\n)\n)\nSCRIPT"
    runner = graph.subscribe()
    assert graph.run(runner).status_code == 202
    wait_for(lambda: graph.status("A") == "running")

    def read_log():
        return graph.client.get(graph.url + "/get-node-log/A").json

    active = read_log()
    assert active["command"] == command
    assert active["executed_command"] == expected
    assert active["log"].startswith(f"COMMAND:\n{expected}\n\n")
    assert graph.client.put(graph.url + "/wrappers/time", json={"template": "{}"}).status_code == 200
    (tmp_path / "release").touch()
    assert runner.result()["ok"]
    saved = workfile.load(graph.path).nodes["A"]
    assert saved["stdout"] == "done"
    assert "real" in saved["stderr"]
    assert saved["executed_command"] == expected
    completed = read_log()
    assert completed["executed_command"] == expected
    assert completed["log"].startswith(f"COMMAND:\n{expected}\n\nSTDOUT:\ndone")
    assert graph.edit("remove-node-logs", node_ids=["A"]).status_code == 200
    assert "executed_command" not in read_log()


def test_wrapper_uses_quotes_written_in_the_template(workflow):
    graph = workflow(
        {"A": 'printf "%s" "$TEXT"'},
        wrappers={"shell": "bash -c '{}'"},
        groups=[{"id": "all", "wrappers": ["shell"]}],
    )
    runner = graph.subscribe()
    assert graph.run(runner, environment={"TEXT": "a value with spaces"}).status_code == 202
    assert runner.result()["ok"]
    assert output(runner)["A"]["stdout"] == "a value with spaces"
    assert graph.client.get(graph.url + "/get-node-log/A").json["executed_command"] == (
        "bash -c 'printf \"%s\" \"$TEXT\"'"
    )
