import json
import logging
import os
import queue
import threading
import time
import uuid
from collections import deque
from concurrent.futures import Future
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger(__name__)


@dataclass
class ServerContext:
    """Own the graph, queued operations, and live clients for a workspace."""

    workspace_id: str
    workfile_path: str | None
    server_cache_dir: str
    mod_queue: queue.Queue
    socketio: Any = None
    events: Any = None
    client_count: int = 0
    created_at: float = field(default_factory=time.time)
    worker_thread: threading.Thread | None = None
    runner_clients: dict[str, dict] = field(default_factory=dict)
    active_runs: dict[str, dict] = field(default_factory=dict)
    active_node_run: dict[str, str] = field(default_factory=dict)
    edge_runs: dict[str, str] = field(default_factory=dict)
    cached_graph: Any = None
    managed: bool = False
    autounload: bool = False
    completed_run: bool = False
    closing: bool = False
    link_error: bool = False
    state_lock: Any = field(default_factory=threading.RLock)
    pending_runs: set[str] = field(default_factory=set)
    subscribers: set[str] = field(default_factory=set)
    processed_requests: deque = field(default_factory=lambda: deque(maxlen=1000))

    def __post_init__(self):
        from workforce.server.events import EventBus
        from workforce.utils import runtime_dir

        if self.events is None:
            self.events = EventBus(log_file=str(Path(runtime_dir()) / "events.log"))

    @property
    def client_summary(self):
        runner_sids = {client.get("socketio_sid") for client in self.runner_clients.values()}
        return {"runner": len(self.runner_clients), "web": len(self.subscribers - runner_sids)}

    def snapshot(self):
        from workforce.edit import load_graph

        with self.state_lock:
            if self.managed:
                return self.cached_graph.copy()
            return load_graph(self.workfile_path)

    def link_status(self):
        if self.workfile_path is None:
            return "unlinked"
        if self.link_error or not os.path.isfile(self.workfile_path):
            return "broken"
        return "linked"

    def persist_graph(self, destination=None):
        from workforce.edit import save_graph

        path = destination if destination is not None else self.workfile_path
        if path is None:
            return
        if destination is None and not os.path.isfile(path):
            self.link_error = True
            return
        graph = self.snapshot()
        if self.managed:
            for _, attrs in graph.nodes(data=True):
                attrs.pop("pid", None)
        try:
            save_graph(graph, path)
        except OSError:
            if destination is not None:
                raise
            self.link_error = True
            log.exception("Could not persist workspace %s", self.workspace_id)
        else:
            self.link_error = False

    def submit(self, operation):
        """Wait for a workspace operation ordered with graph mutations."""
        with self.state_lock:
            if self.closing:
                raise RuntimeError("Workspace has been unloaded")
            future = Future()
            self.mod_queue.put((future, operation))
        return future.result()

    def active(self):
        return bool(self.pending_runs or self.active_runs)

    def add_runner_client(self, run_id, socketio_sid=None, server_runner=False):
        self.runner_clients[run_id] = {
            "connected_at": time.time(),
            "socketio_sid": socketio_sid,
            "server_runner": server_runner,
        }
        self.client_count = len(self.runner_clients)

    def remove_runner_client(self, run_id):
        self.runner_clients.pop(run_id, None)
        self.client_count = len(self.runner_clients)

    def should_destroy(self):
        return (
            self.autounload
            and self.completed_run
            and not self.active()
            and not self.subscribers
            and not self.runner_clients
            and self.mod_queue.empty()
        )

    def enqueue(self, func: Callable, *args, idempotency_key=None, **kwargs):
        with self.state_lock:
            if self.closing:
                return {"status": "error", "error": "Workspace has been unloaded"}
            if idempotency_key:
                if idempotency_key in self.processed_requests:
                    return {"status": "duplicate", "idempotency_key": idempotency_key}
                self.processed_requests.append(idempotency_key)
            if not self.managed:
                self._cache_legacy_request(func, args, kwargs, idempotency_key)
            self.mod_queue.put((func, args, kwargs))
            return {"status": "queued", "idempotency_key": idempotency_key}

    def _cache_legacy_request(self, func, args, kwargs, idempotency_key):
        try:
            request_file = os.path.join(self.server_cache_dir, f"{uuid.uuid4()}.json")
            payload = {
                "operation": getattr(func, "__name__", str(func)),
                "args": args,
                "kwargs": kwargs,
                "idempotency_key": idempotency_key,
            }
            with open(request_file, "w", encoding="utf-8") as handle:
                json.dump(payload, handle)
        except (OSError, TypeError) as error:
            log.warning("Failed to cache request: %s", error)

    def enqueue_status(self, workfile_path, element_type, element_id, value, run_id=None):
        from workforce.edit import edit_status_in_graph

        with self.state_lock:
            if self.closing:
                return {"status": "error", "error": "Workspace has been unloaded"}
            if run_id and element_type == "node":
                run = self.active_runs.setdefault(run_id, {"nodes": set()})
                if value == "run" or (
                    value in ("running", "ran", "fail") and element_id not in self.active_node_run
                ):
                    self.active_node_run[element_id] = run_id
                    run["nodes"].add(element_id)
            elif run_id and element_type == "edge":
                self.edge_runs[element_id] = run_id
            return self.enqueue(edit_status_in_graph, workfile_path, element_type, element_id, value)
