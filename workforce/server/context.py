"""Workspace state, mutation queue, and output fan-out."""

import logging
import os
import queue
import threading
import time
import uuid
from collections import deque
from concurrent.futures import Future
from copy import deepcopy
from dataclasses import dataclass, field

from workforce import workfile
from workforce.server.events import Event, EventBus
from workforce.server.execution import Scheduler

log = logging.getLogger(__name__)


@dataclass
class ServerContext:
    workspace_id: str
    workfile_path: str | None
    mod_queue: queue.Queue
    cached_graph: object
    socketio: object
    autounload: bool = False
    source_path: str | None = None
    created_at: float = field(default_factory=time.time)
    worker_thread: threading.Thread | None = None
    output_queue: queue.Queue = field(default_factory=queue.Queue)
    events: EventBus = field(default_factory=EventBus)
    state_lock: threading.RLock = field(default_factory=threading.RLock)
    submission_lock: threading.RLock = field(default_factory=threading.RLock)
    subscribers: dict = field(default_factory=dict)
    completed: bool = False
    closing: bool = False
    link_error: bool = False
    announced_edges: frozenset[str] = field(default_factory=frozenset)
    processed_requests: deque = field(default_factory=lambda: deque(maxlen=1000))
    subscription_id: str = field(default_factory=lambda: uuid.uuid4().hex, init=False)
    retired_path_ids: set[str] = field(default_factory=set, init=False)

    def __post_init__(self):
        self.scheduler = Scheduler(self)
        self.events.subscribe("GRAPH_UPDATED", lambda event: self.publish("graph_update", event.payload))
        self.events.subscribe("NODE_STATUS", lambda event: self.publish_node("status_change", event.payload))
        self.events.subscribe("NODE_OUTPUT", lambda event: self.publish_node("node_output", event.payload))

    @property
    def client_summary(self):
        return {
            "web": sum(kind == "web" for kind, _ in self.subscribers.values()),
            "runner": sum(kind == "runner" for kind, _ in self.subscribers.values()),
        }

    def snapshot(self):
        with self.state_lock:
            graph = self.cached_graph.copy()
            graph.graph["groups"] = deepcopy(graph.graph.get("groups", []))
            graph.graph["wrappers"] = graph.graph.get("wrappers", {}).copy()
            return graph

    def link_status(self):
        if self.workfile_path is None:
            return "unlinked"
        if self.link_error or not os.path.isfile(self.workfile_path):
            return "broken"
        return "linked"

    def persist_graph(self, destination=None, *, overwrite=True):
        path = destination if destination is not None else self.workfile_path
        if path is None:
            return
        was_broken = self.link_error
        try:
            workfile.save(self.cached_graph, path, overwrite=overwrite, require_existing=destination is None)
        except OSError:
            if destination is not None:
                raise
            self.link_error = True
            if not was_broken:
                log.warning("Could not persist workspace %s", self.workspace_id, exc_info=True)
        else:
            self.link_error = False
        if destination is None and self.link_error != was_broken:
            self.events.emit(Event("GRAPH_UPDATED", {"link_status": self.link_status()}))

    def submit(self, operation):
        future = Future()
        with self.submission_lock:
            if self.closing:
                raise RuntimeError("Workspace has been unloaded")
            self.mod_queue.put((operation, future))
        return future.result()

    def post(self, operation):
        with self.submission_lock:
            if not self.closing:
                self.mod_queue.put((operation, None))

    def active(self):
        return bool(self.scheduler.selections or self.scheduler.processes)

    def should_destroy(self):
        return (
            self.completed and not self.active() and self.mod_queue.empty()
            and (self.source_path is not None or (self.autounload and not self.subscribers))
        )

    def publish(self, event, payload, *, sid=None):
        data = {"workspace_id": self.workspace_id, **payload}
        recipients = (sid,) if sid is not None else self.subscribers
        for recipient in recipients:
            self.output_queue.put((event, data, recipient))

    def publish_readiness(self):
        ready = frozenset(self.scheduler.ready_edges)
        if ready != self.announced_edges:
            self.announced_edges = ready
            self.publish("edge_readiness", {"edges": sorted(ready)})

    def publish_node(self, event, payload):
        node = payload["node_id"]
        recipients = {
            sid for sid, (kind, nodes) in self.subscribers.items()
            if kind == "web" and (node in nodes if nodes is not None else event == "status_change")
        }
        for selection in self.scheduler.selections:
            if not selection.sid or node not in selection.nodes:
                continue
            if event == "node_output":
                selection.output_count += 1
                self.publish(event, {**payload, "sequence": selection.output_count}, sid=selection.sid)
                recipients.discard(selection.sid)
            else:
                recipients.add(selection.sid)
        for sid in recipients:
            self.publish(event, payload, sid=sid)

    def finish(self, selection):
        from workforce.server.workspaces import WorkspaceError, output_path

        self.completed = True
        result = {"ok": not selection.failed, "failed": selection.failed, "output_count": selection.output_count}
        if selection.output is not None:
            try:
                path = output_path(self.workfile_path or self.source_path, selection.output)
                workfile.save(self.cached_graph, path, executable=True)
                result["output"] = path
            except (OSError, WorkspaceError) as error:
                result.update(ok=False, error=f"Could not write output workfile: {error}")
        if selection.sid:
            self.publish("run_complete", result, sid=selection.sid)

    def mutate(self, operation, *args, idempotency_key=None, event="structure", **kwargs):
        from workforce.server.routes import serialize_graph_lightweight
        from workforce.server.workspaces import WorkspaceError

        if idempotency_key:
            previous = next((result for key, result in self.processed_requests if key == idempotency_key), None)
            if previous is not None:
                return previous
        graph = self.snapshot()
        try:
            result = operation(graph, *args, **kwargs)
        except (TypeError, ValueError) as error:
            raise WorkspaceError(str(error), 400) from error
        if "error" in result:
            raise WorkspaceError(result["error"], result.get("code", 400))
        removed = self.cached_graph.nodes.keys() - graph.nodes.keys()
        self.cached_graph = graph
        self.scheduler.edited(removed)
        if event == "position":
            positions = args[0]
            nodes = {position.get("node_id") for position in positions if isinstance(position.get("node_id"), str)}
            data = {"nodes": [
                {"id": node, "x": graph.nodes[node]["x"], "y": graph.nodes[node]["y"]}
                for node in graph if node in nodes
            ]}
        else:
            data = serialize_graph_lightweight(graph, self.scheduler.ready_edges)
        self.events.emit(Event("GRAPH_UPDATED", {**data, "op": event, "link_status": self.link_status()}))
        if idempotency_key:
            self.processed_requests.append((idempotency_key, result))
        return result
