import networkx as nx
import pytest

from workforce import workfile


def test_yaml_roundtrip_preserves_commands_groups_and_results(tmp_path):
    graph = nx.DiGraph(name="example", wrappers={"shell": "export X=1\nbash -c {}; bash -c {}"}, groups=[
        {"id": "all", "wrappers": ["shell"]},
        {"id": "both", "nodes": ["A", "B"], "wrappers": ["shell", "shell"]},
        {"id": "empty", "nodes": [], "wrappers": []},
    ])
    graph.add_node("A", command="printf 'one\\n'\nprintf 'two\\n'\n", status="ran", errcode=0,
                   x=10, y=20, stdout="one\ntwo\n", pid=999)
    graph.add_node("B", command="true", status="running")
    graph.add_edge("A", "B", id="edge", edge_type="non-blocking", ready=True)
    path = tmp_path / "example.wf"
    workfile.save(graph, path)
    assert path.read_text().startswith("#!/usr/bin/env workforce\n")
    restored = workfile.load(path)
    assert restored.nodes["A"]["command"] == graph.nodes["A"]["command"]
    assert restored.nodes["A"]["errcode"] == 0
    assert restored.nodes["A"]["stdout"] == "one\ntwo\n"
    assert "pid" not in restored.nodes["A"]
    assert restored["A"]["B"] == {"id": "edge", "edge_type": "non-blocking"}
    assert restored.graph["groups"] == graph.graph["groups"]
    assert restored.graph["wrappers"] == graph.graph["wrappers"]


def test_convert_uses_legacy_command_source_and_never_overwrites(tmp_path):
    source = tmp_path / "workflow-legacy.wf"
    an_export = nx.DiGraph()
    an_export.add_node("A", label="echo A", command="old executed wrapper", error_code="0", pid="99")
    an_export.add_node("B", label="echo B")
    an_export.add_edge("A", "B", id="e1", edge_type="non_blocking")
    nx.write_graphml(an_export, source)
    original = source.read_bytes()
    destination = tmp_path / "workflow.wf"
    workfile.convert_graphml(source, destination)
    graph = workfile.load(destination)
    assert graph.nodes["A"]["command"] == "echo A"
    assert graph.nodes["A"]["errcode"] == 0
    assert graph["A"]["B"]["edge_type"] == "non-blocking"
    assert graph.graph["wrappers"] == {} and graph.graph["groups"] == []
    with pytest.raises(FileExistsError):
        workfile.convert_graphml(source, destination)
    assert source.read_bytes() == original


def test_duplicate_yaml_node_id_is_rejected(tmp_path):
    path = tmp_path / "workflow.wf"
    path.write_text("nodes:\n  A: {command: true}\n  A: {command: false}\n")
    with pytest.raises(workfile.WorkfileError, match="Duplicate"):
        workfile.load(path)


def test_converter_rejects_a_legacy_wrapper(tmp_path):
    source = tmp_path / "legacy.graphml"
    destination = tmp_path / "converted.wf"
    nx.write_graphml(nx.DiGraph(wrapper="echo before; {}"), source)
    with pytest.raises(workfile.WorkfileError, match="named .* template"):
        workfile.convert_graphml(source, destination)
    assert not destination.exists()


@pytest.mark.parametrize(("configuration", "message"), [
    ("wrapper: 'bash -c {}'", "wrappers and assign it through groups"),
    ("groups: {}", "ordered list"),
    ("wrappers: {shell: echo}", "at least one literal"),
    ("wrappers: {shell: 'bash -c {}', shell: 'bash -c {}'}", "Duplicate"),
    ("groups: [{id: all}, {id: all}]", "Duplicate group ID"),
    ("groups: [{id: 'group with spaces', nodes: []}]", "Group ID must not contain whitespace"),
    ("groups: [{id: all, nodes: []}]", "must omit nodes"),
    ("groups: [{id: bad, nodes: [A, A]}]", "duplicate node IDs"),
    ("groups: [{id: bad, nodes: [missing]}]", "existing node IDs"),
    ("groups: [{id: all, wrappers: [missing]}]", "unknown wrapper"),
])
def test_invalid_wrapper_configuration(tmp_path, configuration, message):
    path = tmp_path / "workflow.wf"
    path.write_text(f"nodes: {{A: {{}}}}\n{configuration}\n")
    with pytest.raises(workfile.WorkfileError, match=message):
        workfile.load(path)


def test_omitted_configuration_defaults_to_empty(tmp_path):
    path = tmp_path / "workflow.wf"
    path.write_text("nodes: {}\n")
    graph = workfile.load(path)
    assert graph.graph["wrappers"] == {}
    assert graph.graph["groups"] == []
