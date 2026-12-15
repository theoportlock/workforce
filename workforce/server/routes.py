import uuid
import logging
import os
import signal
import subprocess
import sys
import threading
from flask import current_app, request, g, jsonify, send_from_directory
from workforce import edit
import networkx as nx
from workforce.web import frontend_file
from workforce.server import workspaces
from workforce.utils import http_origin, workspace_id_from_segment, workspace_url_segment

log = logging.getLogger(__name__)


def _json_object():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise workspaces.WorkspaceError("Expected a JSON object", 400)
    return data


def serialize_graph_lightweight(G):
    """Serialize graph excluding heavyweight attributes (logs, wrapper).

    Returns node-link format with only essential rendering data:
    - nodes: id, label, x, y, status (excludes log, stdout, stderr, pid, etc.)
    - links: source, target, id, status
    - graph: empty dict (no wrapper)
    """
    data = nx.node_link_data(G, edges="links")

    # Strip heavyweight attributes from nodes
    heavyweight_attrs = {"log", "stdout", "stderr", "pid", "command", "error_code"}
    for node in data.get("nodes", []):
        for attr in heavyweight_attrs:
            node.pop(attr, None)

    # Remove wrapper from graph metadata
    data["graph"] = {}

    return data


def disconnect_runner(ctx, run_id):
    """Retire a legacy runner and settle any work it left in progress."""
    from workforce.server.workspaces import maybe_autounload

    with ctx.state_lock:
        client = ctx.runner_clients.get(run_id)
        if client is None:
            return
        if run_id in ctx.active_runs:
            graph = ctx.snapshot()
            for node_id, owner in list(ctx.active_node_run.items()):
                attrs = graph.nodes.get(node_id, {})
                if owner != run_id or attrs.get("status") not in ("run", "running"):
                    continue
                pid = str(attrs.get("pid", ""))
                if client["server_runner"] and pid.isdigit() and int(pid) > 0:
                    try:
                        os.kill(int(pid), signal.SIGKILL)
                    except OSError:
                        log.debug("Could not stop runner process %s", pid, exc_info=True)
                ctx.enqueue(edit.edit_status_in_graph, ctx.workfile_path, "node", node_id, "fail")
        ctx.remove_runner_client(run_id)
        maybe_autounload(ctx)


def _spawn_runner_for_workspace(ctx, workspace_url, nodes, wrapper):
    token = uuid.uuid4().hex
    ctx.pending_runs.add(token)
    cmd = [sys.executable, "-m", "workforce", "run", workspace_url, "--wrapper", wrapper]
    if nodes:
        cmd.extend(["--nodes", *nodes])
    env = os.environ.copy()
    env["WORKFORCE_RUN_RESERVATION"] = token

    try:
        process = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
    except OSError:
        ctx.pending_runs.remove(token)
        raise

    def release_reservation():
        process.wait()
        with ctx.state_lock:
            ctx.pending_runs.discard(token)
            workspaces.maybe_autounload(ctx)

    threading.Thread(target=release_reservation, daemon=True).start()


def register_routes(app):
    """Register all routes with workspace routing middleware."""

    # Import here to avoid circular dependency
    from workforce.server import get_context
    from workforce.utils import compute_workspace_id

    @app.errorhandler(workspaces.WorkspaceError)
    def workspace_error(error):
        return jsonify({"error": str(error)}), error.status

    @app.before_request
    def extract_workspace_id():
        segment = (request.view_args or {}).get("workspace_id")
        g.workspace_id = workspace_id_from_segment(segment) if segment is not None else None
        g.ctx = get_context(g.workspace_id) if g.workspace_id is not None else None
        if g.workspace_id is not None:
            request.view_args["workspace_id"] = g.workspace_id

    @app.get("/")
    def server_home():
        from flask import render_template

        items = [workspaces.describe(ctx, request.host_url) for ctx in workspaces.contexts()]
        return render_template("index.html", items=items)

    @app.get("/workspaces")
    def list_workspaces():
        from workforce.server import get_bind_info

        bind_host, bind_port = get_bind_info()
        path = request.args.get("path")
        requested_id = request.args.get("id")
        if path is not None:
            selected = workspaces.find_by_path(workspaces.canonical_path(path))
            if selected is None and requested_id is not None:
                selected = get_context(requested_id)
        elif requested_id is not None:
            selected = get_context(requested_id)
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
            reuse=data.get("reuse", True) is True,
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

    @app.route("/workspace/<workspace_id>/get-graph", methods=["GET"])
    def get_graph(workspace_id):
        ctx = g.ctx
        if not ctx:
            return jsonify({"error": "Workspace not found"}), 404

        G = ctx.snapshot()
        data = nx.node_link_data(G, edges="links")

        # Strip heavyweight attributes from nodes (logs)
        heavyweight_attrs = {"log", "stdout", "stderr", "pid", "command", "error_code"}
        for node in data.get("nodes", []):
            for attr in heavyweight_attrs:
                node.pop(attr, None)

        # Include wrapper in initial load
        data["graph"] = G.graph
        data["graph"].setdefault("wrapper", "{}")
        data["link_status"] = ctx.link_status()
        return jsonify(data)

    @app.route("/workspace/<workspace_id>/get-node-log/<node_id>", methods=["GET"])
    def get_node_log(workspace_id, node_id):
        ctx = g.ctx
        if not ctx:
            return jsonify({"error": "Workspace not found"}), 404

        G = ctx.snapshot()
        if node_id in G.nodes:
            node = G.nodes[node_id]

            # Check if node has new structured execution data
            if any(
                key in node
                for key in ["command", "stdout", "stderr", "pid", "error_code"]
            ):
                command = node.get("command", "")
                stdout = node.get("stdout", "")
                stderr = node.get("stderr", "")
                pid = node.get("pid", "")
                error_code = node.get("error_code", "")

                # Format as requested: COMMAND:\n... STDOUT:\n... STDERR:\n... PID:\n... Error code:\n...
                log_text = f"COMMAND:\n{command}\n\nSTDOUT:\n{stdout}\n\nSTDERR:\n{stderr}\n\nPID:\n{pid}\n\nError code:\n{error_code}"
                return jsonify({"log": log_text})

            # Fallback to old log format if present
            if "log" in node:
                log_text = node.get("log", "[No log available for this node]")
                return jsonify({"log": log_text})

            return jsonify({"log": "[No log available for this node]"})
        else:
            return jsonify({"error": "Node not found"}), 404

    @app.route("/workspace/<workspace_id>/add-node", methods=["POST"])
    def add_node(workspace_id):
        ctx = g.ctx
        if not ctx:
            return jsonify({"error": "Workspace not found"}), 404

        data = request.get_json(force=True)
        # Extract idempotency key from header or request data
        idempotency_key = request.headers.get("X-Idempotency-Key") or data.get(
            "idempotency_key"
        )
        result = ctx.enqueue(
            edit.add_node_to_graph,
            ctx.workfile_path,
            data["label"],
            data.get("x", 0),
            data.get("y", 0),
            data.get("status", ""),
            data.get("command"),
            idempotency_key=idempotency_key,
        )
        return jsonify(result), 202

    @app.route("/workspace/<workspace_id>/remove-node", methods=["POST"])
    def remove_node(workspace_id):
        ctx = g.ctx
        if not ctx:
            return jsonify({"error": "Workspace not found"}), 404

        data = request.get_json(force=True)
        result = ctx.enqueue(
            edit.remove_node_from_graph, ctx.workfile_path, data["node_id"]
        )
        return jsonify(result), 202

    @app.route("/workspace/<workspace_id>/add-edge", methods=["POST"])
    def add_edge(workspace_id):
        ctx = g.ctx
        if not ctx:
            return jsonify({"error": "Workspace not found"}), 404

        data = request.get_json(force=True)
        result = ctx.enqueue(
            edit.add_edge_to_graph,
            ctx.workfile_path,
            data["source"],
            data["target"],
            data.get("edge_type", "blocking"),
        )
        return jsonify(result), 202

    @app.route("/workspace/<workspace_id>/edit-edge-type", methods=["POST"])
    def edit_edge_type(workspace_id):
        ctx = g.ctx
        if not ctx:
            return jsonify({"error": "Workspace not found"}), 404

        data = request.get_json(force=True)
        result = ctx.enqueue(
            edit.edit_edge_type_in_graph,
            ctx.workfile_path,
            data["source"],
            data["target"],
            data.get("edge_type", "blocking"),
        )
        return jsonify(result), 202

    @app.route("/workspace/<workspace_id>/remove-edge", methods=["POST"])
    def remove_edge(workspace_id):
        ctx = g.ctx
        if not ctx:
            return jsonify({"error": "Workspace not found"}), 404

        data = request.get_json(force=True)
        result = ctx.enqueue(
            edit.remove_edge_from_graph,
            ctx.workfile_path,
            data["source"],
            data["target"],
        )
        return jsonify(result), 202

    @app.route("/workspace/<workspace_id>/edit-status", methods=["POST"])
    def edit_status(workspace_id):
        ctx = g.ctx
        if not ctx:
            return jsonify({"error": "Workspace not found"}), 404

        data = request.get_json(force=True)
        result = ctx.enqueue_status(
            ctx.workfile_path,
            data["element_type"],
            data["element_id"],
            data.get("value", ""),
            data.get("run_id"),
        )
        return jsonify(result), 202

    @app.route("/workspace/<workspace_id>/edit-statuses", methods=["POST"])
    def edit_statuses(workspace_id):
        """Batch update statuses for multiple elements (nodes/edges)."""
        ctx = g.ctx
        if not ctx:
            return jsonify({"error": "Workspace not found"}), 404

        data = request.get_json(force=True)
        updates = data.get("updates", [])

        if not updates:
            return jsonify({"error": "updates array required"}), 400

        # Queue batch operation (no run tracking for batch clears)
        result = ctx.enqueue(edit.edit_statuses_in_graph, ctx.workfile_path, updates)
        return jsonify(result), 202

    @app.route("/workspace/<workspace_id>/remove-node-logs", methods=["POST"])
    def remove_node_logs(workspace_id):
        """Remove execution logs from multiple nodes."""
        ctx = g.ctx
        if not ctx:
            return jsonify({"error": "Workspace not found"}), 404

        data = request.get_json(force=True)
        node_ids = data.get("node_ids", [])

        if not node_ids:
            return jsonify({"error": "node_ids array required"}), 400

        result = ctx.enqueue(
            edit.remove_node_logs_in_graph, ctx.workfile_path, node_ids
        )
        return jsonify(result), 202

    @app.route("/workspace/<workspace_id>/edit-node-position", methods=["POST"])
    def edit_node_position(workspace_id):
        ctx = g.ctx
        if not ctx:
            return jsonify({"error": "Workspace not found"}), 404

        data = request.get_json(force=True)
        result = ctx.enqueue(
            edit.edit_node_position_in_graph,
            ctx.workfile_path,
            data["node_id"],
            data["x"],
            data["y"],
        )
        return jsonify(result), 202

    @app.route("/workspace/<workspace_id>/edit-node-positions", methods=["POST"])
    def edit_node_positions(workspace_id):
        """Batch update positions for multiple nodes."""
        ctx = g.ctx
        if not ctx:
            return jsonify({"error": "Workspace not found"}), 404

        data = request.get_json(force=True)
        positions = data.get("positions", [])

        if not positions:
            return jsonify({"error": "positions array required"}), 400

        result = ctx.enqueue(
            edit.edit_node_positions_in_graph, ctx.workfile_path, positions
        )
        return jsonify(result), 202

    @app.route("/workspace/<workspace_id>/edit-wrapper", methods=["POST"])
    def edit_wrapper(workspace_id):
        ctx = g.ctx
        if not ctx:
            return jsonify({"error": "Workspace not found"}), 404

        data = request.get_json(force=True)
        result = ctx.enqueue(
            edit.edit_wrapper_in_graph, ctx.workfile_path, data.get("wrapper")
        )
        return jsonify(result), 202

    @app.route("/workspace/<workspace_id>/edit-node-label", methods=["POST"])
    def edit_node_label(workspace_id):
        ctx = g.ctx
        if not ctx:
            return jsonify({"error": "Workspace not found"}), 404

        data = request.get_json(force=True)
        result = ctx.enqueue(
            edit.edit_node_label_in_graph,
            ctx.workfile_path,
            data["node_id"],
            data["label"],
        )
        return jsonify(result), 202

    @app.route("/workspace/<workspace_id>/edit-node-command", methods=["POST"])
    def edit_node_command(workspace_id):
        ctx = g.ctx
        if not ctx:
            return jsonify({"error": "Workspace not found"}), 404
        data = request.get_json(force=True)
        result = ctx.enqueue(
            edit.edit_node_command_in_graph,
            ctx.workfile_path,
            data["node_id"],
            data["command"],
        )
        return jsonify(result), 202

    @app.route("/workspace/<workspace_id>/list-nodes", methods=["GET"])
    def list_nodes(workspace_id):
        ctx = g.ctx
        if not ctx:
            return jsonify({"error": "Workspace not found"}), 404
        G = ctx.snapshot()
        return jsonify({"nodes": [{"id": node_id, **attrs} for node_id, attrs in G.nodes(data=True)]})

    @app.route("/workspace/<workspace_id>/list-edges", methods=["GET"])
    def list_edges(workspace_id):
        ctx = g.ctx
        if not ctx:
            return jsonify({"error": "Workspace not found"}), 404
        G = ctx.snapshot()
        return jsonify({"edges": [{"id": attrs.get("id", f"{source}->{target}"), "source": source, "target": target, **attrs} for source, target, attrs in G.edges(data=True)]})

    @app.route("/workspace/<workspace_id>/save-node-log", methods=["POST"])
    def save_node_log_api(workspace_id):
        ctx = g.ctx
        if not ctx:
            return jsonify({"error": "Workspace not found"}), 404

        data = request.get_json(force=True)

        # Handle both old format (single "log" field) and new format (structured fields)
        if "log" in data and len(data) == 2:  # Old format: node_id + log
            # Backward compatibility: single log string
            result = ctx.enqueue(
                edit.save_node_log_in_graph,
                ctx.workfile_path,
                data["node_id"],
                data["log"],
            )
        else:
            # New format: structured execution data
            result = ctx.enqueue(
                edit.save_node_execution_data_in_graph,
                ctx.workfile_path,
                data.get("node_id"),
                data.get("command", ""),
                data.get("stdout", ""),
                data.get("stderr", ""),
                data.get("pid", ""),
                data.get("error_code", ""),
            )
        return jsonify(result), 202

    @app.post("/workspace/<workspace_id>/client-connect")
    def client_connect(workspace_id):
        data = request.get_json(silent=True) or {}
        ctx = g.ctx
        if ctx is None:
            path = data.get("workfile_path")
            if not path or workspace_id != compute_workspace_id(path):
                raise workspaces.WorkspaceError("Workspace not found", 404)
            ctx = workspaces.register(path, reuse=True)
        client_type = (data.get("client_type") or "web").lower()
        return jsonify({
            "status": "connected",
            "workspace_id": ctx.workspace_id,
            "url": workspaces.workspace_url(request.host_url, ctx.workspace_id),
            "client_id": str(uuid.uuid4()) if client_type != "runner" else None,
            "client_type": client_type,
        })

    @app.post("/workspace/<workspace_id>/client-disconnect")
    def client_disconnect(workspace_id):
        data = request.get_json(silent=True) or {}
        if g.ctx is not None and data.get("client_type") == "runner":
            disconnect_runner(g.ctx, data.get("client_id"))
        return jsonify({"status": "disconnected", "workspace_id": workspace_id})

    @app.post("/workspace/<workspace_id>/run")
    def run_pipeline(workspace_id):
        from workforce.server import get_bind_info

        ctx = g.ctx
        if ctx is None:
            raise workspaces.WorkspaceError("Workspace not found", 404)
        data = request.get_json(silent=True) or {}
        selected_nodes = data.get("nodes") or []
        if not isinstance(selected_nodes, list) or not all(isinstance(node, str) for node in selected_nodes):
            raise workspaces.WorkspaceError("nodes must be a list of node IDs", 400)
        socketio_sid = data.get("socketio_sid")
        bind_host, bind_port = get_bind_info()
        loopback_host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(bind_host, bind_host)
        origin = http_origin(loopback_host, bind_port) if loopback_host and bind_port else request.host_url
        workspace_url = workspaces.workspace_url(origin, ctx.workspace_id)

        def admit():
            graph = ctx.snapshot()
            unknown = next((node_id for node_id in selected_nodes if node_id not in graph), None)
            if unknown is not None:
                raise workspaces.WorkspaceError(f"Unknown node: {unknown}", 400)
            wrapper = data.get("wrapper")
            if wrapper is None:
                wrapper = graph.graph.get("wrapper", "{}")
            selection = graph.subgraph(selected_nodes) if selected_nodes else graph
            if edit.has_blocking_cycle(nx.DiGraph(selection)):
                raise workspaces.WorkspaceError("Run blocked: blocking edges contain a cycle", 400)
            if not socketio_sid:
                try:
                    _spawn_runner_for_workspace(ctx, workspace_url, selected_nodes, wrapper)
                except OSError as error:
                    raise workspaces.WorkspaceError(f"Could not start runner: {error}", 500) from error
                return {"status": "runner_spawned", "workspace_id": ctx.workspace_id}, 202

            reservation = data.get("reservation")
            server_runner = isinstance(reservation, str) and reservation in ctx.pending_runs
            if server_runner:
                ctx.pending_runs.remove(reservation)
            roots = [node for node, degree in selection.in_degree() if degree == 0]
            if selected_nodes:
                start = roots or selected_nodes
            else:
                failed = [node for node, attrs in graph.nodes(data=True) if attrs.get("status") == "fail"]
                start = failed or [node for node in roots if not graph.nodes[node].get("status")] or roots
            if not start:
                return {"status": "no nodes to start", "wrapper": wrapper}, 200

            run_id = uuid.uuid4().hex
            ctx.add_runner_client(run_id, socketio_sid, server_runner)
            ctx.active_runs[run_id] = {"nodes": set(selected_nodes), "subset_only": bool(selected_nodes)}
            for node_id in start:
                ctx.enqueue(edit.edit_status_in_graph, ctx.workfile_path, "node", node_id, "")
                ctx.enqueue_status(ctx.workfile_path, "node", node_id, "run", run_id)
            return {"status": "started", "run_id": run_id, "client_id": run_id, "wrapper": wrapper}, 202

        result, status = workspaces.submit(ctx, admit)
        return jsonify(result), status

    @app.route("/workspace/<workspace_id>/clients", methods=["GET"])
    def list_clients(workspace_id):
        ctx = g.ctx
        if not ctx:
            return jsonify({"error": "Workspace not found"}), 404

        runner = []
        try:
            G = ctx.snapshot()
        except Exception:
            G = None

        for rid, meta in ctx.runner_clients.items():
            nodes_total = len(
                ctx.active_runs.get(rid, {}).get("nodes", set()) or []
            ) or (len(G.nodes) if G else 0)
            nodes_running = 0
            nodes_failed = 0
            if G:
                for node_id, attrs in G.nodes(data=True):
                    if ctx.active_node_run.get(node_id) != rid:
                        continue
                    if attrs.get("status") == "running":
                        nodes_running += 1
                    if attrs.get("status") == "fail":
                        nodes_failed += 1
            runner.append(
                {
                    "client_id": rid,
                    "run_id": rid,
                    "connected_at": meta.get("connected_at"),
                    "socketio_sid": meta.get("socketio_sid"),
                    "nodes_total": nodes_total,
                    "nodes_running": nodes_running,
                    "nodes_failed": nodes_failed,
                }
            )

        return jsonify({"web": [], "runner": runner})


    @app.route("/workspace/<workspace_id>/runs", methods=["GET"])
    def list_runs(workspace_id):
        ctx = g.ctx
        if not ctx:
            return jsonify({"error": "Workspace not found"}), 404

        runs = []
        try:
            G = ctx.snapshot()
        except Exception:
            G = None

        for rid, meta in ctx.active_runs.items():
            nodes_scope = meta.get("nodes") or set()
            subset_only = bool(meta.get("subset_only"))
            nodes_running = 0
            nodes_failed = 0
            nodes_total = (
                len(nodes_scope) if nodes_scope else (len(G.nodes) if G else 0)
            )
            if G:
                for node_id, attrs in G.nodes(data=True):
                    if nodes_scope and node_id not in nodes_scope:
                        continue
                    if (
                        ctx.active_node_run.get(node_id) not in (None, rid)
                        and ctx.active_node_run.get(node_id) != rid
                    ):
                        continue
                    if attrs.get("status") == "running":
                        nodes_running += 1
                    if attrs.get("status") == "fail":
                        nodes_failed += 1
            runs.append(
                {
                    "run_id": rid,
                    "subset_only": subset_only,
                    "nodes_total": nodes_total,
                    "nodes_running": nodes_running,
                    "nodes_failed": nodes_failed,
                }
            )

        return jsonify({"runs": runs})

    @app.route("/workspace/<workspace_id>/stop", methods=["POST"])
    def stop_runs(workspace_id):
        """Stop all active runs: kill running processes and mark nodes as failed."""
        ctx = g.ctx
        if not ctx:
            return jsonify({"error": "Workspace not found"}), 404
        try:
            G = ctx.snapshot()
            running_nodes = []
            killed = 0
            errors = []

            # Attempt to kill processes for nodes marked as running
            for node_id, attrs in G.nodes(data=True):
                if attrs.get("status") == "running":
                    running_nodes.append(node_id)
                    pid_raw = attrs.get("pid", "")
                    pid_str = str(pid_raw).strip() if pid_raw is not None else ""
                    owner = ctx.active_node_run.get(node_id)
                    client = ctx.runner_clients.get(owner, {})
                    if client.get("server_runner") and pid_str.isdigit() and int(pid_str) > 0:
                        try:
                            os.kill(int(pid_str), signal.SIGKILL)
                            killed += 1
                        except Exception as e:
                            errors.append(f"{node_id}:{pid_str}:{e}")

            # Mark all running nodes as failed (enqueue through worker)
            # This will prevent edge propagation since failed nodes don't mark outgoing edges
            for node_id in running_nodes:
                # Get the run_id for this node if it's being tracked
                run_id = ctx.active_node_run.get(node_id)
                ctx.enqueue_status(ctx.workfile_path, "node", node_id, "fail", run_id)

            log.info(
                f"Stop runs: killed {killed} processes, stopped {len(running_nodes)} nodes"
            )
            return jsonify(
                {"killed": killed, "errors": errors, "stopped_nodes": running_nodes}
            ), 200
        except Exception as e:
            log.exception("Error in /stop endpoint")
            return jsonify({"error": str(e)}), 500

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
            # Older browser bookmarks can still declare a linked GraphML file.
            path = request.args.get("workfile_path")
            if path and compute_workspace_id(path) == workspace_id:
                ctx = workspaces.register(path, reuse=True)
                from flask import redirect

                return redirect(workspaces.workspace_url(request.host_url, ctx.workspace_id))
            raise workspaces.WorkspaceError("Workspace not found", 404)

        base_path = f"/workspace/{workspace_url_segment(workspace_id)}"
        html_path = frontend_file("index.html")
        with open(html_path, "r", encoding="utf-8") as f:
            html = f.read()

        html = html.replace(
            '<script src="./static/app.js"></script>',
            f'<script src="{base_path}/static/app.js"></script>',
            1,
        )

        # Support Vite-built index shells that emit absolute /assets/* URLs.
        html = html.replace(
            'src="/assets/', f'src="{base_path}/static/assets/'
        )
        html = html.replace(
            'href="/assets/', f'href="{base_path}/static/assets/'
        )
        html = html.replace('href="/favicon.svg"', f'href="{base_path}/static/favicon.svg"')

        from jinja2.utils import htmlsafe_json_dumps

        context = {
            "workspaceId": workspace_id,
            "baseUrl": base_path,
            "workfilePath": ctx.workfile_path,
            "linkStatus": ctx.link_status(),
        }
        bootstrap_script = (
            "<script>"
            f"window.__WORKSPACE_ID__ = {htmlsafe_json_dumps(workspace_id)};"
            f"window.__WORKSPACE_BASE_URL__ = {htmlsafe_json_dumps(base_path)};"
            f"window.workforceLaunchContext = {htmlsafe_json_dumps(context)};"
            "</script>"
        )

        if "</head>" in html:
            html = html.replace("</head>", f"{bootstrap_script}</head>", 1)
        else:
            html = f"{bootstrap_script}{html}"

        return current_app.response_class(html, mimetype="text/html")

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
        new_path = _json_object().get("new_path")
        if not new_path:
            raise workspaces.WorkspaceError("new_path required", 400)
        new_path = workspaces.save(g.ctx, new_path)
        result = workspaces.describe(g.ctx, request.host_url)
        result.update(
            status="saved",
            new_path=new_path,
            new_workspace_id=g.ctx.workspace_id,
            new_base_url=result["url"],
        )
        return jsonify(result)
