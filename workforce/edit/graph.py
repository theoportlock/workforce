"""Graph editing operations shared by browser and CLI."""

import os
import uuid

import networkx as nx

from workforce import workfile


def load_graph(path):
    if isinstance(path, nx.DiGraph):
        return path
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        graph = nx.DiGraph()
        save_graph(graph, path)
        return graph
    return workfile.load(path)


def save_graph(graph, path, **options):
    if not isinstance(path, nx.DiGraph):
        workfile.save(graph, path, **options)


def add_node_to_graph(path, label="", x=None, y=None, status="idle", command=None, *, node_id=None, after=None):
    graph = load_graph(path)
    node_id = str(uuid.uuid4()) if node_id is None else workfile.identifier(node_id, "Node ID")
    if node_id in graph:
        return {"error": f"Duplicate node ID: {node_id}", "code": 409}
    command = label if command is None else command
    if not isinstance(command, str):
        return {"error": "Command must be a string"}
    if after is not None:
        if after not in graph:
            return {"error": f"Unknown node: {after}", "code": 404}
        origin = graph.nodes[after]
        x = float(origin.get("x", 0)) + (100 if x is None else float(x))
        y = float(origin.get("y", 0)) + (0 if y is None else float(y))
    x, y = workfile.coordinates(0 if x is None else x, 0 if y is None else y)
    graph.add_node(node_id, command=command, x=x, y=y, status=status or "idle")
    if after is not None:
        graph.add_edge(after, node_id, id=str(uuid.uuid4()), edge_type="blocking")
    save_graph(graph, path)
    return {"node_id": node_id}


def remove_nodes_from_graph(path, node_ids):
    graph = load_graph(path)
    missing = next((node for node in node_ids if node not in graph), None)
    if missing is not None:
        return {"error": f"Unknown node: {missing}", "code": 404}
    graph.remove_nodes_from(node_ids)
    removed = set(node_ids)
    graph.graph["groups"] = {
        group: tuple(node for node in members if node not in removed)
        for group, members in graph.graph.get("groups", {}).items()
    }
    save_graph(graph, path)
    return {"status": "removed"}


def remove_node_from_graph(path, node_id):
    return remove_nodes_from_graph(path, [node_id])


def _normalize_edge_type(edge_type):
    edge_type = "blocking" if not edge_type else edge_type.replace("_", "-")
    if edge_type not in workfile.EDGE_TYPES:
        raise workfile.WorkfileError("Edge type must be blocking or non-blocking")
    return edge_type


def add_edge_to_graph(path, source, target, edge_type="blocking"):
    graph = load_graph(path)
    if source not in graph or target not in graph:
        return {"error": "Both source and target must exist", "code": 404}
    if graph.has_edge(source, target):
        return {"error": f"Edge from {source} to {target} already exists", "code": 409}
    edge_id = str(uuid.uuid4())
    graph.add_edge(source, target, id=edge_id, edge_type=_normalize_edge_type(edge_type))
    save_graph(graph, path)
    return {"edge_id": edge_id}


def edge_endpoints(graph, edge_id):
    return next(((u, v) for u, v, attrs in graph.edges(data=True) if attrs.get("id") == edge_id), None)


def edit_edge_type_in_graph(path, source, target, edge_type):
    graph = load_graph(path)
    if not graph.has_edge(source, target):
        return {"error": "Edge not found", "code": 404}
    graph[source][target]["edge_type"] = _normalize_edge_type(edge_type)
    save_graph(graph, path)
    return {"status": "updated"}


def remove_edge_from_graph(path, source, target):
    graph = load_graph(path)
    if not graph.has_edge(source, target):
        return {"error": "Edge not found", "code": 404}
    graph.remove_edge(source, target)
    save_graph(graph, path)
    return {"status": "removed"}


def edit_status_in_graph(path, element_type, element_id, value):
    return edit_statuses_in_graph(path, [{"element_type": element_type, "element_id": element_id, "value": value}])


def edit_statuses_in_graph(path, updates):
    graph = load_graph(path)
    attributes = []
    for update in updates:
        element_type = update.get("element_type")
        element_id = update.get("element_id")
        if element_type == "node" and element_id in graph:
            attributes.append(graph.nodes[element_id])
        elif element_type == "edge" and (edge := edge_endpoints(graph, element_id)):
            attributes.append(graph.edges[edge])
        else:
            return {"error": f"Unknown {element_type}: {element_id}", "code": 404}
    for attrs, update in zip(attributes, updates):
        attrs["status"] = update.get("value", "idle")
    save_graph(graph, path)
    return {"status": "updated", "count": len(updates)}


def edit_node_position_in_graph(path, node_id, x, y):
    return edit_node_positions_in_graph(path, [{"node_id": node_id, "x": x, "y": y}])


def edit_node_positions_in_graph(path, positions):
    graph = load_graph(path)
    updates = {}
    missing = []
    for position in positions:
        node_id = position.get("node_id")
        if node_id in graph:
            x, y = workfile.coordinates(position.get("x"), position.get("y"))
            updates[node_id] = {"x": x, "y": y}
        else:
            missing.append(node_id)
    nx.set_node_attributes(graph, updates)
    save_graph(graph, path)
    return {"status": "updated", "count": len(updates), **({"missing_nodes": missing} if missing else {})}


def edit_wrapper_in_graph(path, wrapper):
    graph = load_graph(path)
    if wrapper is None:
        graph.graph.pop("wrapper", None)
    elif isinstance(wrapper, str):
        graph.graph["wrapper"] = wrapper
    else:
        return {"error": "Wrapper must be a string"}
    save_graph(graph, path)
    return {"status": "updated"}


def edit_node_label_in_graph(path, node_id, label):
    graph = load_graph(path)
    if node_id not in graph:
        return {"error": "Node not found", "code": 404}
    graph.nodes[node_id]["name"] = workfile.identifier(label, "Display name")
    save_graph(graph, path)
    return {"status": "updated"}


def edit_node_command_in_graph(path, node_id, command):
    graph = load_graph(path)
    if node_id not in graph:
        return {"error": "Node not found", "code": 404}
    if not isinstance(command, str):
        return {"error": "Command must be a string"}
    graph.nodes[node_id]["command"] = command
    remove_node_logs_in_graph(graph, [node_id])
    save_graph(graph, path)
    return {"status": "updated"}


def remove_node_logs_in_graph(path, node_ids):
    graph = load_graph(path)
    missing = next((node for node in node_ids if node not in graph), None)
    if missing is not None:
        return {"error": f"Unknown node: {missing}", "code": 404}
    for node_id in node_ids:
        for field in workfile.RESULT_FIELDS:
            graph.nodes[node_id].pop(field, None)
    save_graph(graph, path)
    return {"status": "cleared", "count": len(set(node_ids))}


def add_group_to_graph(graph, node_ids, group_id=None):
    group_id = str(uuid.uuid4()) if group_id is None else workfile.identifier(group_id, "Group ID")
    groups = graph.graph.get("groups", {})
    if group_id in groups:
        return {"error": f"Duplicate group ID: {group_id}", "code": 409}
    if any(node not in graph for node in node_ids):
        return {"error": "All group nodes must exist", "code": 404}
    graph.graph["groups"] = {**groups, group_id: tuple(dict.fromkeys(node_ids))}
    return {"group_id": group_id}


def remove_group_from_graph(graph, group_id):
    groups = graph.graph.get("groups", {}).copy()
    if group_id not in groups:
        return {"error": "Group not found", "code": 404}
    del groups[group_id]
    graph.graph["groups"] = groups
    return {"status": "removed"}
