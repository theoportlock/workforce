import os
import re
import shlex
import shutil
import subprocess
import time
import uuid

import networkx as nx
from flask import current_app, g, jsonify, request, send_from_directory

from workforce import edit, workfile
from workforce.server import workspaces
from workforce.server.execution import ExecutionSettings, select_nodes, wrap_command, wrapper_chain
from workforce.server.sockets import claim_workspace, release_workspace
from workforce.utils import (
    RUN_LOCAL_ORIGIN_ENV,
    compute_workspace_id,
    http_origin,
    workspace_id_from_segment,
    workspace_url_segment,
)
from workforce.web import frontend_file

ENV_NAME = re.compile(r"[A-Z][A-Z0-9_]*")
MANUAL_STATUSES = {"", "idle", "ran", "fail", "run"}


def _json_object():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise workspaces.WorkspaceError("Expected a JSON object", 400)
    return data


def _node_ids(data):
    ids = data.get("node_ids")
    if not isinstance(ids, list) or not ids or not all(isinstance(node, str) for node in ids):
        raise workspaces.WorkspaceError("node_ids must be a nonempty list of node IDs", 400)
    return ids


def _selected_node_ids(graph, data):
    if "node_ids" not in data:
        return list(graph)
    ids = list(dict.fromkeys(_node_ids(data)))
    missing = next((node for node in ids if node not in graph), None)
    if missing is not None:
        raise workspaces.WorkspaceError(f"Unknown node: {missing}", 404)
    return ids


def _wrapped_workfile_lookup(templates, directory):
    # A marker separates the lookup result from any output produced by the wrappers.
    probe = r'printf "\000workforce-open\000%s\000%s\000" "$(pwd -P)" "$PATH"'
    try:
        result = subprocess.run(
            wrap_command(probe, templates), shell=True, stdin=subprocess.DEVNULL,
            cwd=directory if os.path.isdir(directory) else None, capture_output=True, timeout=5,
        )
    except subprocess.TimeoutExpired as error:
        raise workspaces.WorkspaceError("Workfile lookup in the all group timed out", 400) from error
    except OSError as error:
        raise workspaces.WorkspaceError(f"Workfile lookup in the all group failed: {error}", 400) from error

    payload = result.stdout.partition(b"\0workforce-open\0")[2]
    fields = payload.split(b"\0", 2)
    if result.returncode or len(fields) != 3 or not os.path.isabs(fields[0]):
        detail = result.stderr.decode(errors="replace").strip()
        message = "Workfile lookup in the all group failed"
        raise workspaces.WorkspaceError(f"{message}: {detail}" if detail else message, 400)

    directory, path = map(os.fsdecode, fields[:2])
    search_path = os.pathsep.join(os.path.join(directory, entry) for entry in path.split(os.pathsep))
    return directory, search_path


def _referenced_workfile_paths(commands, directory, templates):
    references = {}
    for command in commands:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        try:
            for token in lexer:
                if token.startswith("--") and "=" in token:
                    token = token.split("=", 1)[1]
                if token.endswith(".wf"):
                    references[token] = None
        except ValueError as error:
            raise workspaces.WorkspaceError(str(error), 400) from error
    if not references:
        raise workspaces.WorkspaceError("The selected nodes have no literal .wf paths", 400)

    search_path = None
    if templates:
        directory, search_path = _wrapped_workfile_lookup(templates, directory)
    paths = {}
    for reference in references:
        path = os.path.join(directory, reference)
        if not os.path.isfile(path):
            path = shutil.which(reference, path=search_path) if not os.path.dirname(reference) else None
            if path is None or not os.path.isfile(path):
                continue
        paths[workspaces.canonical_path(path)] = None
    if not paths:
        raise workspaces.WorkspaceError("None of the referenced .wf files were found on the server", 404)
    return paths


def _workspace():
    if g.ctx is None:
        raise workspaces.WorkspaceError("Workspace not found", 404)
    return g.ctx


def serialize_graph_lightweight(graph, ready_edges=()):
    data = nx.node_link_data(graph, edges="links")
    data["graph"] = {
        **graph.graph,
        "wrappers": graph.graph.get("wrappers", {}),
        "groups": graph.graph.get("groups", []),
    }
    for node in data["nodes"]:
        node["wrapper_chain"] = wrapper_chain(graph, node["id"])
        node["label"] = node.get("name", node.get("command", ""))
        for field in workfile.RESULT_FIELDS:
            node.pop(field, None)
    for edge in data["links"]:
        edge["ready"] = edge.get("id") in ready_edges
        if edge["ready"]:
            edge["status"] = "to_run"
    return data


def _settings(ctx, data, endpoint, output=None):
    outer = data.get("wrapper")
    if outer is not None:
        try:
            workfile.wrapper_template(outer, "Run wrapper")
        except workfile.WorkfileError as error:
            raise workspaces.WorkspaceError(str(error), 400) from error
    env = data.get("environment", {})
    if not isinstance(env, dict) or not all(
        ENV_NAME.fullmatch(name) and isinstance(value, str) and "\0" not in value
        for name, value in env.items()
    ):
        raise workspaces.WorkspaceError("Environment must map uppercase names to strings", 400)
    environment = {**env, "WORKFORCE_URL": endpoint, RUN_LOCAL_ORIGIN_ENV: endpoint}
    if output is not None:
        environment["OUTPUT"] = output
    path = ctx.workfile_path or ctx.source_path
    directory = os.path.dirname(path) if path is not None else None
    return ExecutionSettings(
        outer, environment,
        directory if directory and os.path.isdir(directory) else None,
    )


def _subprocess_endpoint():
    from workforce.server import get_bind_info

    host, port = get_bind_info()
    if host and port:
        return http_origin({"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host), port)
    return request.host_url.rstrip("/")


def _live_subscription(ctx, sid):
    return isinstance(sid, str) and ctx.socketio.server.manager.is_connected(sid, "/")


def register_routes(app):
    """Register all routes with workspace routing middleware."""

    @app.errorhandler(workspaces.WorkspaceError)
    def workspace_error(error):
        return jsonify({"error": str(error)}), error.status

    @app.before_request
    def extract_workspace_id():
        if "WORKFORCE_LAST_REQUEST" in app.config:
            app.config["WORKFORCE_LAST_REQUEST"] = time.monotonic()
        segment = (request.view_args or {}).get("workspace_id")
        g.workspace_id = workspace_id_from_segment(segment) if segment is not None else None
        g.ctx = workspaces.find_by_id(g.workspace_id) if g.workspace_id is not None else None
        if g.ctx is not None:
            g.workspace_id = g.ctx.workspace_id
        if g.workspace_id is not None:
            request.view_args["workspace_id"] = g.workspace_id

    def frontend_shell(filename, static_url, globals_):
        from jinja2.utils import htmlsafe_json_dumps

        with open(frontend_file(filename), encoding="utf-8") as shell:
            html = shell.read()
        for attribute in ("src", "href"):
            html = html.replace(f'{attribute}="/assets/', f'{attribute}="{static_url}/assets/')
        html = html.replace('href="/favicon.svg"', f'href="{static_url}/favicon.svg"')
        bootstrap = "".join(
            f"window.{key} = {htmlsafe_json_dumps(value)};"
            for key, value in globals_.items()
        )
        html = html.replace("</head>", f"<script>{bootstrap}</script></head>", 1)
        return current_app.response_class(html, mimetype="text/html")

    @app.get("/frontend/<path:asset_path>")
    def home_static_asset(asset_path):
        return send_from_directory(os.path.dirname(frontend_file("home.html")), asset_path)

    @app.get("/")
    def server_home():
        items = [
            workspaces.describe(ctx, request.host_url)
            for ctx in workspaces.contexts() if ctx.source_path is None
        ]
        return frontend_shell("home.html", "/frontend", {
            "workforceHome": {"items": items, "onDemand": "WORKFORCE_LAST_REQUEST" in app.config},
        })

    @app.get("/workspaces")
    def list_workspaces():
        from workforce.server import get_bind_info

        bind_host, bind_port = get_bind_info()
        path = request.args.get("path")
        requested_id = request.args.get("id")
        if path is not None:
            selected = workspaces.find_by_path(workspaces.canonical_path(path))
            if selected is None and requested_id is not None:
                selected = workspaces.find_by_id(requested_id)
        elif requested_id is not None:
            selected = workspaces.find_by_id(requested_id)
        else:
            selected = None
        if path is not None or requested_id is not None:
            if selected is None:
                raise workspaces.WorkspaceError("Workspace is not loaded", 404)
            contexts = [selected]
        else:
            contexts = workspaces.contexts()
        return jsonify({
            "server": {
                "host": bind_host,
                "port": bind_port,
                "lan_enabled": bool(bind_host and bind_host not in ("127.0.0.1", "::1", "localhost")),
            },
            "workspaces": [
                workspaces.describe(ctx, request.host_url, request.args.get("processes") == "1")
                for ctx in contexts if not ctx.closing
            ],
        })

    @app.post("/workspace/register")
    def register_workspace():
        data = _json_object()
        ctx = workspaces.register(
            data.get("path") or data.get("workfile_path"),
            name=data.get("name"),
            autounload=data.get("autounload") is True,
            reuse=data.get("reuse") is True,
        )
        result = workspaces.describe(ctx, request.host_url)
        result["path"] = result["workfile_path"]
        return jsonify(result)

    @app.post("/workspace/new")
    def new_workspace():
        data = _json_object()
        ctx = workspaces.new(name=data.get("name"), path=data.get("path"))
        return jsonify(workspaces.describe(ctx, request.host_url)), 201

    @app.post("/server/shutdown")
    def request_shutdown():
        shutdown = app.config.get("WORKFORCE_SHUTDOWN")
        if shutdown is None:
            raise workspaces.WorkspaceError("Shutdown is unavailable for this server", 503)
        response = jsonify({"status": "shutting down"})
        response.status_code = 202
        response.call_on_close(shutdown)
        return response

    @app.get("/openapi.json")
    def openapi_document():
        from workforce.server.openapi import WORKSPACE_API

        return jsonify(WORKSPACE_API)

    def mutate(operation, *args, **kwargs):
        ctx = _workspace()
        return jsonify(workspaces.submit(ctx, lambda: ctx.mutate(operation, *args, **kwargs)))

    @app.get("/workspace/<workspace_id>/get-graph")
    def get_graph(workspace_id):
        ctx = _workspace()
        with ctx.state_lock:
            data = serialize_graph_lightweight(ctx.cached_graph, ctx.scheduler.ready_edges)
            return jsonify({**data, "link_status": ctx.link_status()})

    @app.get("/workspace/<workspace_id>/info")
    def get_workspace_info(workspace_id):
        return jsonify(workspaces.info(_workspace(), request.host_url))

    @app.patch("/workspace/<workspace_id>/info")
    def edit_workspace_info(workspace_id):
        return jsonify(workspaces.update_info(_workspace(), _json_object(), request.host_url))

    def node_status(ctx, node_id):
        graph = ctx.cached_graph
        attrs = graph.nodes[node_id]
        task = ctx.scheduler.current.get(node_id)
        pid = task.process.pid if task and task.process else None
        result = {key: attrs[key] for key in workfile.RESULT_FIELDS if key in attrs}
        command = attrs.get("command", "")
        if task is not None:
            result["executed_command"] = task.command
        displayed_command = result.get("executed_command", command)
        command_heading = "COMMAND" if "executed_command" in result else "SAVED COMMAND"
        displayed_result = result if task is None else {}
        log_text = (
            f"{command_heading}:\n{displayed_command}\n\nSTDOUT:\n{displayed_result.get('stdout', '')}"
            f"\n\nSTDERR:\n{displayed_result.get('stderr', '')}\n\nPID:\n{pid or ''}"
            f"\n\nExit code:\n{displayed_result.get('errcode', '')}"
        )
        if "executed_command" in result:
            result["log"] = log_text
        else:
            result.setdefault("log", log_text)
        incident = list(graph.in_edges(node_id, data=True))
        incident.extend(edge for edge in graph.out_edges(node_id, data=True) if edge[1] != node_id)
        return {
            "node_id": node_id, "command": command, "status": attrs["status"], "pid": pid,
            **result,
            "edges": [
                {"source": source, "target": target, **edge,
                 "ready": edge["id"] in ctx.scheduler.ready_edges}
                for source, target, edge in incident
            ],
        }

    @app.get("/workspace/<workspace_id>/get-node-log/<path:node_id>")
    def get_node_log(workspace_id, node_id):
        ctx = _workspace()
        with ctx.state_lock:
            if node_id not in ctx.cached_graph:
                raise workspaces.WorkspaceError("Node not found", 404)
            return jsonify(node_status(ctx, node_id))

    @app.post("/workspace/<workspace_id>/node-statuses")
    def node_statuses(workspace_id):
        ctx = _workspace()
        data = _json_object()
        with ctx.state_lock:
            return jsonify({"nodes": [node_status(ctx, node) for node in _selected_node_ids(ctx.cached_graph, data)]})

    @app.post("/workspace/<workspace_id>/add-node")
    def add_node(workspace_id):
        data = _json_object()
        return mutate(
            edit.add_node_to_graph, data.get("label", ""), data.get("x"), data.get("y"),
            command=data.get("command"), node_id=data.get("node_id"), after=data.get("after"),
            idempotency_key=request.headers.get("X-Idempotency-Key") or data.get("idempotency_key"),
        )

    @app.post("/workspace/<workspace_id>/open-node-workfiles")
    def open_node_workfiles(workspace_id):
        ctx = _workspace()
        data = _json_object()
        if "node_id" in data and "node_ids" not in data:
            data["node_ids"] = [data["node_id"]]
        with ctx.state_lock:
            graph = ctx.cached_graph
            nodes = _selected_node_ids(graph, data)
            directory = os.path.dirname(ctx.workfile_path or ctx.source_path or "") or os.getcwd()
            commands = [graph.nodes[node]["command"] for node in nodes]
            definitions = graph.graph.get("wrappers", {})
            templates = [
                definitions[wrapper_id]
                for group in graph.graph.get("groups", [])
                if group["id"] == "all"
                for wrapper_id in group["wrappers"]
            ]
        opened = []
        failures = []
        for path in _referenced_workfile_paths(commands, directory, templates):
            try:
                opened.append(workspaces.register(path, reuse=True))
            except workspaces.WorkspaceError as error:
                failures.append(error)
        result = {"workspaces": [
            workspaces.describe(linked, request.host_url) for linked in opened
        ]}
        if failures:
            errors = [str(error) for error in failures]
            if not opened:
                raise workspaces.WorkspaceError("\n".join(errors), failures[0].status)
            result["errors"] = errors
        return jsonify(result)

    @app.post("/workspace/<workspace_id>/remove-node")
    def remove_node(workspace_id):
        data = _json_object()
        if data.get("all") is True:
            if "node_id" in data or "node_ids" in data:
                raise workspaces.WorkspaceError("Choose node IDs or all nodes", 400)
            return mutate(lambda graph: edit.remove_nodes_from_graph(graph, list(graph)))
        if "node_id" in data and "node_ids" not in data:
            data["node_ids"] = [data["node_id"]]
        return mutate(edit.remove_nodes_from_graph, _node_ids(data))

    @app.post("/workspace/<workspace_id>/add-edge")
    def add_edge(workspace_id):
        data = _json_object()
        return mutate(edit.add_edge_to_graph, data.get("source"), data.get("target"), data.get("edge_type"))

    def apply_edge_edit(operation, data, *args):
        def change(graph):
            endpoints = (data.get("source"), data.get("target"))
            if "edge_id" in data:
                endpoints = edit.edge_endpoints(graph, data["edge_id"])
                if endpoints is None:
                    return {"error": "Edge not found", "code": 404}
            return operation(graph, *endpoints, *args)

        return mutate(change)

    @app.post("/workspace/<workspace_id>/edit-edge-type")
    def edit_edge_type(workspace_id):
        data = _json_object()
        return apply_edge_edit(edit.edit_edge_type_in_graph, data, data.get("edge_type"))

    @app.post("/workspace/<workspace_id>/remove-edge")
    def remove_edge(workspace_id):
        return apply_edge_edit(edit.remove_edge_from_graph, _json_object())

    def apply_statuses(ctx, updates, endpoint, *, reset_nodes=()):
        graph = ctx.cached_graph
        for update in updates:
            if not isinstance(update, dict):
                raise workspaces.WorkspaceError("Invalid status update", 400)
            kind, node = update.get("element_type"), update.get("element_id")
            value = update.get("value", "idle")
            if not isinstance(node, str) or not isinstance(value, str):
                raise workspaces.WorkspaceError("Invalid status update", 400)
            if kind == "edge" and value in {"", "idle"} and edit.edge_endpoints(graph, node):
                continue
            if kind != "node" or node not in graph:
                raise workspaces.WorkspaceError(f"Unknown {kind}: {node}", 404)
            if value not in MANUAL_STATUSES:
                raise workspaces.WorkspaceError("Manual status must be idle, ran, fail, or run", 400)

        if reset_nodes:
            edit.remove_node_logs_in_graph(graph, reset_nodes)
        for update in updates:
            node, value = update["element_id"], update.get("value") or "idle"
            if update["element_type"] == "edge":
                ctx.scheduler.ready_edges.discard(node)
            elif value == "run":
                ctx.scheduler.admit({node}, _settings(ctx, {}, endpoint), force=True)
            else:
                ctx.scheduler.set_manual_status(node, value)
        ctx.scheduler.advance()
        ctx.publish("graph_update", {
            **serialize_graph_lightweight(graph, ctx.scheduler.ready_edges),
            "op": "structure", "link_status": ctx.link_status(),
        })
        return {"status": "updated", "count": len(updates)}

    def change_status(updates):
        ctx = _workspace()
        endpoint = _subprocess_endpoint()
        if not isinstance(updates, list) or not updates:
            raise workspaces.WorkspaceError("updates must be a nonempty list", 400)
        return jsonify(workspaces.submit(ctx, lambda: apply_statuses(ctx, updates, endpoint)))

    @app.post("/workspace/<workspace_id>/edit-status")
    def edit_status(workspace_id):
        return change_status([_json_object()])

    @app.post("/workspace/<workspace_id>/edit-statuses")
    def edit_statuses(workspace_id):
        return change_status(_json_object().get("updates"))

    @app.post("/workspace/<workspace_id>/remove-node-logs")
    def remove_node_logs(workspace_id):
        data = _json_object()
        return mutate(lambda graph: edit.remove_node_logs_in_graph(graph, _selected_node_ids(graph, data)))

    @app.post("/workspace/<workspace_id>/edit-nodes")
    def edit_nodes(workspace_id):
        ctx = _workspace()
        data = _json_object()
        field, value = data.get("field"), data.get("value")
        endpoint = _subprocess_endpoint()
        try:
            if field == "reset":
                value = "idle"
            elif field == "status":
                if not isinstance(value, str) or value not in MANUAL_STATUSES:
                    raise ValueError("Manual status must be idle, ran, fail, or run")
            elif field == "name":
                value = workfile.identifier(value, "Display name")
            elif field == "position":
                if not isinstance(value, list) or len(value) != 2:
                    raise ValueError("Position requires two coordinates")
                value = workfile.coordinates(*value)
            elif field != "command" or not isinstance(value, str):
                raise ValueError("Invalid node edit field or value")
        except ValueError as error:
            raise workspaces.WorkspaceError(str(error), 400) from error

        def apply():
            nodes = _selected_node_ids(ctx.cached_graph, data)
            if field in ("status", "reset"):
                updates = [{"element_type": "node", "element_id": node, "value": value} for node in nodes]
                return apply_statuses(ctx, updates, endpoint, reset_nodes=nodes if field == "reset" else ())
            if field == "position":
                x, y = value
                positions = [{"node_id": node, "x": x, "y": y} for node in nodes]
                return ctx.mutate(edit.edit_node_positions_in_graph, positions, event="position")

            operation = edit.edit_node_command_in_graph if field == "command" else edit.edit_node_label_in_graph

            def change(graph):
                for node in nodes:
                    result = operation(graph, node, value)
                    if "error" in result:
                        return result
                return {"status": "updated", "count": len(nodes)}

            return ctx.mutate(change)

        return jsonify(workspaces.submit(ctx, apply))

    @app.post(
        "/workspace/<workspace_id>/edit-node-position",
        defaults={"single": True},
        endpoint="edit_node_position",
    )
    @app.post("/workspace/<workspace_id>/edit-node-positions")
    def edit_node_positions(workspace_id, single=False):
        data = _json_object()
        positions = [data] if single else data.get("positions")
        if not isinstance(positions, list) or not positions or not all(isinstance(p, dict) for p in positions):
            raise workspaces.WorkspaceError("positions must be a nonempty list of objects", 400)
        return mutate(edit.edit_node_positions_in_graph, positions, event="position")

    @app.post("/workspace/<workspace_id>/wrappers")
    def add_wrapper(workspace_id):
        data = _json_object()
        return mutate(edit.set_wrapper_in_graph, data.get("wrapper_id"), data.get("template"), create=True)

    @app.put("/workspace/<workspace_id>/wrappers/<path:wrapper_id>")
    def edit_wrapper(workspace_id, wrapper_id):
        return mutate(edit.set_wrapper_in_graph, wrapper_id, _json_object().get("template"))

    @app.delete("/workspace/<workspace_id>/wrappers/<path:wrapper_id>")
    def remove_wrapper(workspace_id, wrapper_id):
        return mutate(edit.remove_wrapper_from_graph, wrapper_id)

    @app.post("/workspace/<workspace_id>/edit-node-label")
    def edit_node_label(workspace_id):
        data = _json_object()
        return mutate(edit.edit_node_label_in_graph, data.get("node_id"), data.get("label"))

    @app.post("/workspace/<workspace_id>/edit-node-command")
    def edit_node_command(workspace_id):
        data = _json_object()
        return mutate(edit.edit_node_command_in_graph, data.get("node_id"), data.get("command"))

    @app.get("/workspace/<workspace_id>/list-nodes")
    def list_nodes(workspace_id):
        graph = _workspace().snapshot()
        return jsonify({"nodes": [{"id": node, **attrs} for node, attrs in graph.nodes(data=True)]})

    @app.get("/workspace/<workspace_id>/list-edges")
    def list_edges(workspace_id):
        graph = _workspace().snapshot()
        return jsonify({"edges": [
            {"source": source, "target": target, **attrs} for source, target, attrs in graph.edges(data=True)
        ]})

    @app.get("/workspace/<workspace_id>/groups")
    def list_groups(workspace_id):
        graph = _workspace().snapshot()
        groups = []
        for group in graph.graph.get("groups", []):
            nodes = list(workfile.group_members(graph, group))
            groups.append({
                **group, "nodes": nodes,
                "edges": [attrs["id"] for _, _, attrs in graph.subgraph(nodes).edges(data=True)],
            })
        return jsonify({"groups": groups})

    def group_fields(data):
        return {
            field: data[key]
            for key, field in (("node_ids", "nodes"), ("wrappers", "wrappers"))
            if key in data
        }

    @app.post("/workspace/<workspace_id>/groups")
    def add_group(workspace_id):
        data = _json_object()
        return mutate(edit.add_group_to_graph, group_fields(data), data.get("group_id"))

    @app.patch("/workspace/<workspace_id>/groups/<path:group_id>")
    def edit_group(workspace_id, group_id):
        return mutate(edit.edit_group_in_graph, group_id, group_fields(_json_object()))

    @app.put("/workspace/<workspace_id>/group-order")
    def reorder_groups(workspace_id):
        return mutate(edit.reorder_groups_in_graph, _json_object().get("group_ids"))

    @app.delete("/workspace/<workspace_id>/groups/<path:group_id>")
    def remove_group(workspace_id, group_id):
        return mutate(edit.remove_group_from_graph, group_id)

    @app.post("/workspace/<workspace_id>/client-connect")
    def client_connect(workspace_id):
        data = _json_object()
        ctx = g.ctx
        if ctx is None:
            path = data.get("workfile_path")
            if not path or workspace_id != compute_workspace_id(path, hash_length=8):
                raise workspaces.WorkspaceError("Workspace not found", 404)
            ctx = workspaces.register(path, reuse=True)
        return jsonify({
            "status": "connected",
            "client_id": str(uuid.uuid4()),
            "client_type": "web",
            "workspace_id": ctx.workspace_id,
            "url": workspaces.workspace_url(request.host_url, ctx.workspace_id),
        })

    @app.post("/workspace/<workspace_id>/client-disconnect")
    def client_disconnect(workspace_id):
        return jsonify({"status": "disconnected", "workspace_id": workspace_id})

    def admit(ctx, data, endpoint, *, detached=False):
        sid = data.get("socketio_sid")
        if not detached and sid is not None and (not _live_subscription(ctx, sid) or sid not in ctx.subscribers):
            raise workspaces.WorkspaceError("Join the workspace before running it", 400)
        nodes = select_nodes(ctx.cached_graph, data)
        output = data.get("output")
        source = ctx.source_path if detached else ctx.workfile_path or ctx.source_path
        destination = workspaces.output_path(source, output) if output is not None else None
        settings = _settings(ctx, data, endpoint, destination)
        if detached:
            if not claim_workspace(ctx.socketio, sid, ctx.subscription_id):
                raise workspaces.WorkspaceError("Connect a fresh result subscription before running", 400)
            ctx.subscribers[sid] = ("runner", None)
        ctx.scheduler.admit(nodes, settings, sid=sid, output=output)

    @app.post("/workspace/<workspace_id>/run")
    def run_pipeline(workspace_id):
        ctx = _workspace()
        data = _json_object()
        endpoint = _subprocess_endpoint()
        workspaces.submit(ctx, lambda: admit(ctx, data, endpoint))
        return jsonify({"status": "accepted"}), 202

    @app.post("/workspace/detached/run")
    def run_detached():
        from workforce.server import destroy_context

        data = _json_object()
        endpoint = _subprocess_endpoint()
        sid = data.get("socketio_sid")
        ctx = workspaces.detached(data.get("source"), data.get("output"), name=data.get("name"))
        try:
            workspaces.submit(ctx, lambda: admit(ctx, data, endpoint, detached=True))
        except Exception:
            if isinstance(sid, str):
                release_workspace(ctx.socketio, sid, ctx.subscription_id)
            destroy_context(ctx.workspace_id, expected=ctx)
            raise
        return jsonify({"status": "accepted", "workspace_id": ctx.workspace_id}), 202

    @app.get("/workspace/<workspace_id>/clients")
    def list_clients(workspace_id):
        ctx = _workspace()
        with ctx.state_lock:
            return jsonify(ctx.client_summary)

    @app.post("/workspace/<workspace_id>/stop")
    def stop_nodes(workspace_id):
        ctx = _workspace()
        data = request.get_json(silent=True)
        if data is None:
            data = {}
        elif not isinstance(data, dict):
            raise workspaces.WorkspaceError("Expected a JSON object", 400)
        cancel_queued = data.get("cancel_queued", False)
        if not isinstance(cancel_queued, bool):
            raise workspaces.WorkspaceError("cancel_queued must be a boolean", 400)
        return jsonify(workspaces.submit(ctx, lambda: ctx.scheduler.stop(
            select_nodes(ctx.cached_graph, data, running=True), cancel_queued=cancel_queued,
        )))

    @app.delete("/workspace/<workspace_id>")
    def delete_workspace(workspace_id):
        if g.ctx is None:
            raise workspaces.WorkspaceError("Workspace not found", 404)
        workspaces.unload(g.ctx)
        return jsonify({"status": "removed", "workspace_id": workspace_id})

    @app.get("/workspace/<workspace_id>")
    def workspace_shell(workspace_id):
        if g.workspace_id is None:
            raise workspaces.WorkspaceError("Invalid workspace ID format", 404)
        ctx = g.ctx
        if ctx is None:
            # Older browser bookmarks can still declare a linked workfile.
            path = request.args.get("workfile_path")
            if path and compute_workspace_id(path, hash_length=8) == workspace_id:
                ctx = workspaces.register(path, reuse=True)
                from flask import redirect

                return redirect(workspaces.workspace_url(request.host_url, ctx.workspace_id))
            raise workspaces.WorkspaceError("Workspace not found", 404)

        base_path = f"/workspace/{workspace_url_segment(workspace_id)}"
        context = {
            "workspaceId": workspace_id,
            "baseUrl": base_path,
            "workfilePath": ctx.workfile_path,
            "linkStatus": ctx.link_status(),
        }
        return frontend_shell("index.html", f"{base_path}/static", {
            "__WORKSPACE_ID__": workspace_id,
            "__WORKSPACE_BASE_URL__": base_path,
            "workforceLaunchContext": context,
        })

    @app.get("/workspace/<workspace_id>/")
    def workspace_shell_trailing_slash(workspace_id):
        from flask import redirect

        return redirect(f"/workspace/{workspace_url_segment(workspace_id)}")

    @app.get("/workspace/<workspace_id>/static/<path:asset_path>")
    def workspace_static_asset(workspace_id, asset_path):
        if g.ctx is None:
            raise workspaces.WorkspaceError("Workspace not found", 404)
        static_dir = frontend_file("index.html")
        return send_from_directory(os.path.dirname(static_dir), asset_path)

    @app.post("/workspace/<workspace_id>/save-as")
    def save_as(workspace_id):
        if g.ctx is None:
            raise workspaces.WorkspaceError("Workspace not found", 404)
        data = _json_object()
        new_path = data.get("new_path")
        if not new_path:
            raise workspaces.WorkspaceError("new_path required", 400)
        force = data.get("force", True)
        if not isinstance(force, bool):
            raise workspaces.WorkspaceError("force must be a boolean", 400)
        new_path = workspaces.save(g.ctx, new_path, force=force)
        result = workspaces.describe(g.ctx, request.host_url)
        result.update(
            status="saved",
            new_path=new_path,
            new_workspace_id=g.ctx.workspace_id,
            new_base_url=result["url"],
        )
        return jsonify(result)
