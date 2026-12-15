"""Read, write, and convert Workforce workfiles."""

import math
import os
import stat
import tempfile
import uuid
from pathlib import Path

import networkx as nx
import yaml

SHEBANG = "#!/usr/bin/env workforce"
DEFAULT_WRAPPER = 'bash -c "{}"'
NODE_STATES = {"idle", "ready", "run", "running", "ran", "fail"}
EDGE_TYPES = {"blocking", "non-blocking"}
RESULT_FIELDS = ("errcode", "stdout", "stderr", "log")


class WorkfileError(ValueError):
    """An invalid workfile or unsupported legacy workflow."""


class WorkfileLoader(yaml.SafeLoader):
    # The workfile schema has no Boolean fields. Preserve shell commands and IDs
    # such as true, false, on, and off when they are written as plain scalars.
    yaml_implicit_resolvers = {
        prefix: [(tag, pattern) for tag, pattern in patterns if tag != "tag:yaml.org,2002:bool"]
        for prefix, patterns in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }

    def construct_mapping(self, node, deep=False):
        result = super().construct_mapping(node, deep=deep)
        if len(result) != len(node.value):
            raise WorkfileError("Duplicate YAML mapping key")
        return result


class WorkfileDumper(yaml.SafeDumper):
    pass


def _represent_text(dumper, value):
    style = "|" if "\n" in value else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


WorkfileDumper.add_representer(str, _represent_text)


def _mapping(value, field):
    if not isinstance(value, dict):
        raise WorkfileError(f"{field} must be a mapping")
    return value


def identifier(value, field="ID"):
    if not isinstance(value, str) or not value.strip() or any(ord(c) < 32 for c in value):
        raise WorkfileError(f"{field} must be a nonempty string without control characters")
    return value


def coordinates(x, y):
    try:
        result = float(x), float(y)
        if all(math.isfinite(value) for value in result):
            return result
    except (ValueError, TypeError, OverflowError):
        pass
    raise WorkfileError("Coordinates must be finite numbers")


def load(path):
    path = Path(path)
    contents = path.read_text(encoding="utf-8")
    if contents.lstrip().startswith("<"):
        raise WorkfileError("Convert GraphML first with 'workforce convert SOURCE DESTINATION'")
    try:
        data = yaml.load(contents, Loader=WorkfileLoader)
    except yaml.YAMLError as error:
        raise WorkfileError(f"Invalid YAML: {error}") from error
    data = _mapping(data, "Workfile")
    graph = nx.DiGraph(name=identifier(data.get("name", path.stem), "Workfile name"))
    if "wrapper" in data:
        if not isinstance(data["wrapper"], str):
            raise WorkfileError("Wrapper must be a string")
        graph.graph["wrapper"] = data["wrapper"]
    for node_id, attrs in _mapping(data.get("nodes", {}), "nodes").items():
        identifier(node_id, "Node ID")
        attrs = _mapping(attrs, f"Node {node_id}")
        command = attrs.get("command", "")
        if not isinstance(command, str):
            raise WorkfileError(f"Command for node {node_id} must be a string")
        pos = _mapping(attrs.get("pos", {}), f"Position for node {node_id}")
        x, y = coordinates(pos.get("x", 0), pos.get("y", 0))
        status = attrs.get("status", "idle")
        if not isinstance(status, str) or status not in NODE_STATES:
            raise WorkfileError(f"Invalid status for node {node_id}")
        node = {"command": command, "x": x, "y": y, "status": status}
        if "name" in attrs:
            node["name"] = identifier(attrs["name"], "Display name")
        for key in RESULT_FIELDS:
            if key in attrs:
                if key == "errcode" and type(attrs[key]) is not int:
                    raise WorkfileError(f"errcode for node {node_id} must be an integer")
                if key != "errcode" and not isinstance(attrs[key], str):
                    raise WorkfileError(f"{key} for node {node_id} must be a string")
                node[key] = attrs[key]
        graph.add_node(node_id, **node)

    for edge_id, attrs in _mapping(data.get("edges", {}), "edges").items():
        identifier(edge_id, "Edge ID")
        attrs = _mapping(attrs, f"Edge {edge_id}")
        source = identifier(attrs.get("source"), "Edge source")
        target = identifier(attrs.get("target"), "Edge target")
        edge_type = attrs.get("type", "blocking")
        if source not in graph or target not in graph:
            raise WorkfileError(f"Edge {edge_id} references an unknown node")
        if graph.has_edge(source, target):
            raise WorkfileError(f"Duplicate edge from {source} to {target}")
        if not isinstance(edge_type, str) or edge_type not in EDGE_TYPES:
            raise WorkfileError(f"Invalid type for edge {edge_id}")
        graph.add_edge(source, target, id=edge_id, edge_type=edge_type)

    groups = {}
    for group_id, members in _mapping(data.get("groups", {}), "groups").items():
        identifier(group_id, "Group ID")
        if not isinstance(members, list) or any(
            not isinstance(member, str) or member not in graph for member in members
        ):
            raise WorkfileError(f"Group {group_id} must list existing node IDs")
        groups[group_id] = tuple(dict.fromkeys(members))
    graph.graph["groups"] = groups
    return graph


def save(graph, path, *, overwrite=True, executable=False, require_existing=False):
    path = Path(path)
    data = {"name": graph.graph.get("name") or path.stem}
    if "wrapper" in graph.graph:
        data["wrapper"] = graph.graph["wrapper"]
    data["nodes"] = {}
    for node_id, attrs in graph.nodes.items():
        x, y = coordinates(attrs.get("x", 0), attrs.get("y", 0))
        node = {"command": attrs.get("command", attrs.get("label", "")), "pos": {"x": x, "y": y}}
        if attrs.get("name"):
            node["name"] = attrs["name"]
        node["status"] = attrs.get("status") or "idle"
        for key in RESULT_FIELDS:
            if key in attrs:
                node[key] = attrs[key]
        data["nodes"][node_id] = node
    data["edges"] = {
        attrs.get("id") or _edge_id(source, target): {
            "source": source, "target": target, "type": attrs.get("edge_type", "blocking")
        }
        for source, target, attrs in graph.edges(data=True)
    }
    data["groups"] = {
        group: list(nodes) for group, nodes in graph.graph.get("groups", {}).items()
    }
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except FileNotFoundError:
        if require_existing:
            raise
        mode = 0o600
        executable = True
    if executable:
        mode |= stat.S_IXUSR
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=path.parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
            stream.write(SHEBANG + "\n")
            yaml.dump(data, stream, Dumper=WorkfileDumper, sort_keys=False, allow_unicode=True)
            stream.flush()
            os.chmod(temporary, mode)
            os.fsync(stream.fileno())
        if overwrite:
            if require_existing:
                path.stat()
            os.replace(temporary, path)
        else:
            os.link(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _edge_id(source, target):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, repr((source, target))))


def convert_graphml(source, destination):
    """Convert legacy graph data without executing or overwriting the source."""
    legacy = nx.read_graphml(source)
    if not legacy.is_directed():
        raise WorkfileError("Workforce requires a directed graph")
    graph = nx.DiGraph(name=legacy.graph.get("name") or Path(destination).stem)
    wrapper = legacy.graph.get("wrapper")
    if wrapper:
        graph.graph["wrapper"] = wrapper if "{}" in wrapper else wrapper + " {}"
    for node_id, attrs in legacy.nodes(data=True):
        status = attrs.get("status") or "idle"
        if status not in NODE_STATES:
            raise WorkfileError(f"Invalid legacy status for node {node_id}: {status}")
        node = {
            "command": attrs.get("label", attrs.get("command", "")),
            "x": attrs.get("x", 0),
            "y": attrs.get("y", 0),
            "status": status,
        }
        for field in ("stdout", "stderr", "log"):
            if field in attrs:
                node[field] = str(attrs[field])
        error_code = attrs.get("errcode", attrs.get("error_code"))
        if error_code not in (None, ""):
            node["errcode"] = int(error_code)
        graph.add_node(node_id, **node)
    edge_ids = set()
    for source_id, target_id, attrs in legacy.edges(data=True):
        if graph.has_edge(source_id, target_id):
            raise WorkfileError(f"Duplicate edge from {source_id} to {target_id}")
        edge_id = attrs.get("id") or _edge_id(source_id, target_id)
        if edge_id in edge_ids:
            raise WorkfileError(f"Duplicate edge ID: {edge_id}")
        edge_ids.add(edge_id)
        edge_type = (attrs.get("edge_type") or "blocking").replace("_", "-")
        if edge_type not in EDGE_TYPES:
            raise WorkfileError(f"Invalid type for edge {edge_id}: {edge_type}")
        graph.add_edge(source_id, target_id, id=edge_id, edge_type=edge_type)
    save(graph, destination, overwrite=False, executable=True)
