from conftest import gate, wait_for
from workforce import workfile


def test_save_as_preserves_state_and_linked_id(workflow, tmp_path):
    graph = workflow(
        {"A": {"command": "echo A", "status": "ran", "errcode": 0}, "B": "echo B"}, [("A", "B")],
        wrappers={"shell": "bash -c {}"}, groups=[{"id": "both", "nodes": ["A", "B"], "wrappers": ["shell"]}],
    )
    destination = tmp_path / "saved.wf"
    response = graph.edit("save-as", new_path=str(destination))
    assert response.status_code == 200
    assert response.json["new_workspace_id"] == graph.ctx.workspace_id
    assert graph.ctx.workfile_path == str(destination)
    saved = workfile.load(destination)
    assert saved.nodes["A"]["errcode"] == 0
    assert saved.nodes["B"]["status"] == "idle"
    assert saved.graph["groups"] == [{"id": "both", "nodes": ["A", "B"], "wrappers": ["shell"]}]
    assert saved.graph["wrappers"] == {"shell": "bash -c {}"}


def test_save_as_while_running_relinks_future_execution_writes(workflow, tmp_path):
    graph = workflow({"A": gate("done") + "; echo A"})
    runner = graph.subscribe()
    assert graph.run(runner).status_code == 202
    wait_for(lambda: graph.status("A") == "running")
    destination = tmp_path / "saved.wf"
    assert graph.edit("save-as", new_path=str(destination)).status_code == 200
    assert workfile.load(destination).nodes["A"]["status"] == "running"
    (tmp_path / "done").touch()
    assert runner.result()["ok"]
    assert workfile.load(destination).nodes["A"]["stdout"] == "A\n"
    assert workfile.load(graph.path).nodes["A"]["status"] == "running"


def test_save_validation_and_other_workspace(workflow, tmp_path):
    graph = workflow({"A": "echo A"})
    other = workflow({"B": "echo B"}, name="other")
    assert graph.edit("save-as").status_code == 400
    assert graph.edit("save-as", new_path=str(other.path)).status_code == 409
    assert graph.edit("save-as", new_path=str(tmp_path / "missing" / "workfile.wf")).status_code == 400
    assert graph.ctx.workfile_path == str(graph.path)
    assert set(workfile.load(other.path)) == {"B"}
