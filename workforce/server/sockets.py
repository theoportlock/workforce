"""Subscribe Socket.IO clients to workspace events."""

import threading

from flask import request
from flask_socketio import emit

_subscription_lock = threading.Lock()


def claim_workspace(socketio, sid, subscription_id):
    """Bind a live subscription to one workspace for its connection lifetime."""
    if not isinstance(sid, str):
        return False
    room = f"ws:{subscription_id}"
    with _subscription_lock:
        if not socketio.server.manager.is_connected(sid, "/"):
            return False
        joined = socketio.server.rooms(sid, namespace="/")
        if any(current.startswith("ws:") and current != room for current in joined):
            return False
        try:
            socketio.server.enter_room(sid, room, namespace="/")
        except ValueError:
            return False
        return True


def release_workspace(socketio, sid, subscription_id):
    with _subscription_lock:
        socketio.server.leave_room(sid, f"ws:{subscription_id}", namespace="/")


def register_socket_handlers(socketio):
    @socketio.on("join_room")
    def join_workspace(data):
        from workforce.server import get_context
        from workforce.server.routes import serialize_graph_lightweight

        if not isinstance(data, dict):
            return False
        room = data.get("room")
        if not isinstance(room, str) or not room.startswith("ws:"):
            return False
        ctx = get_context(room[3:])
        if ctx is None:
            return False
        kind = data.get("kind", "web")
        nodes = data.get("nodes")
        if kind not in {"web", "runner"} or (
            nodes is not None and (
                not isinstance(nodes, list) or not all(isinstance(node, str) for node in nodes)
            )
        ):
            return False
        with ctx.state_lock:
            if ctx.closing or ctx.workspace_id != room[3:] or not claim_workspace(
                socketio, request.sid, ctx.subscription_id
            ):
                return False
            first_join = request.sid not in ctx.subscribers
            ctx.subscribers[request.sid] = (kind, None if nodes is None else set(nodes))
            if first_join and kind == "web" and nodes is None:
                graph = serialize_graph_lightweight(ctx.cached_graph, ctx.scheduler.ready_edges)
                emit("initial_state", {**graph, "link_status": ctx.link_status()})
        return True

    @socketio.on("disconnect")
    def on_disconnect(reason=None):
        from workforce.server.workspaces import contexts

        sid = request.sid
        for ctx in contexts():
            with ctx.state_lock:
                if sid in ctx.subscribers:
                    ctx.post(lambda ctx=ctx: ctx.subscribers.pop(sid, None))
