"""Workspace-local selection scheduling and subprocess execution."""

import os
import shutil
import signal
import subprocess
import threading
from dataclasses import dataclass, field

import networkx as nx

from workforce.server.events import Event
from workforce.workfile import group_members


def _server_bash():
    executable = shutil.which("bash.exe" if os.name == "nt" else "bash")
    if executable is None:
        raise FileNotFoundError("Bash is required on the Workforce server's PATH")
    executable = os.path.abspath(executable)
    if os.name == "nt":
        system_root = os.environ.get("SystemRoot", r"C:\Windows")
        launcher_directories = {
            os.path.join(system_root, directory)
            for directory in ("System32", "SysWOW64", "Sysnative")
        }
        if local_app_data := os.environ.get("LOCALAPPDATA"):
            windows_apps = os.path.join(local_app_data, "Microsoft", "WindowsApps")
            launcher_directories.update((
                windows_apps,
                os.path.join(windows_apps, "MicrosoftCorporationII.WindowsSubsystemForLinux_8wekyb3d8bbwe"),
            ))
        launcher_paths = {os.path.normcase(os.path.realpath(path)) for path in launcher_directories}
        executable_paths = {
            os.path.normcase(os.path.realpath(os.path.dirname(executable))),
            os.path.dirname(os.path.normcase(os.path.realpath(executable))),
        }
        if launcher_paths & executable_paths:
            raise OSError(
                "The Workforce server found the Windows WSL launcher. "
                "Put a native Bash installation, such as Git Bash, first on the server's PATH"
            )
    return executable


def wrapper_chain(graph, node):
    return [
        {"group_id": group["id"], "wrapper_id": wrapper}
        for group in graph.graph.get("groups", [])
        if node in group_members(graph, group)
        for wrapper in group["wrappers"]
    ]


@dataclass(frozen=True)
class ExecutionSettings:
    outer_wrapper: str | None
    environment: dict[str, str]
    directory: str | None = None

    def command(self, graph, node):
        command = graph.nodes[node].get("command", "")
        definitions = graph.graph.get("wrappers", {})
        for layer in wrapper_chain(graph, node):
            command = definitions[layer["wrapper_id"]].replace("{}", command)
        if self.outer_wrapper is not None:
            command = self.outer_wrapper.replace("{}", command)
        return command


@dataclass(eq=False)
class Subprocess:
    node: str
    command: str
    process: subprocess.Popen | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)
    cancelled: bool = False
    settled: bool = False

    def stop(self):
        with self.lock:
            if self.settled or self.cancelled:
                return None
            if self.process:
                try:
                    if os.name == "posix":
                        os.killpg(self.process.pid, signal.SIGKILL)
                    else:
                        self.process.kill()
                except ProcessLookupError:
                    pass
            self.cancelled = True
            return "running" if self.process else "queued"


@dataclass(eq=False)
class Selection:
    nodes: set[str]
    retry: set[str]
    sid: str | None
    output: str | None
    failed: dict[str, str] = field(default_factory=dict)
    output_count: int = 0

    @property
    def eligible(self):
        return self.nodes.difference(self.failed)


def select_nodes(graph, filters, *, running=False):
    from workforce.server.workspaces import WorkspaceError

    keys = [key for key in ("nodes", "group", "until", "from") if filters.get(key) is not None]
    if not keys:
        return set(graph)
    if (len(keys) > 1 and set(keys) != {"from", "until"}) or (
        running and any(key not in {"nodes", "group"} for key in keys)
    ):
        raise WorkspaceError("Choose one selection option", 400)
    key = keys[0]
    value = filters[key]
    if key == "group":
        for group in graph.graph.get("groups", []):
            if value == group["id"]:
                return set(group_members(graph, group))
        raise WorkspaceError(f"Unknown group: {value}", 400)

    def expand(key):
        seeds = filters[key]
        if key == "until" and isinstance(seeds, str):
            seeds = [seeds]
        if not isinstance(seeds, list) or not all(isinstance(node, str) for node in seeds):
            raise WorkspaceError(f"{key} requires node IDs", 400)
        if not seeds:
            if key == "nodes":
                return set(graph)
            raise WorkspaceError(f"{key} requires at least one node ID", 400)
        unknown = next((node for node in seeds if node not in graph), None)
        if unknown is not None:
            raise WorkspaceError(f"Unknown node: {unknown}", 400)
        selected = set(seeds)
        if key in {"from", "until"}:
            reachable = nx.ancestors if key == "until" else nx.descendants
            for node in seeds:
                selected.update(reachable(graph, node))
        return selected

    selected = set.intersection(*(expand(key) for key in keys))
    if len(keys) > 1 and not selected:
        raise WorkspaceError("No path connects the specified from and until nodes", 400)
    return selected


class Scheduler:
    """All scheduler state is owned by the context's serialized worker."""

    def __init__(self, ctx):
        self.ctx = ctx
        self.selections = []
        self.settings = {}
        self.processes = set()
        self.current = {}
        self.ready_edges = set()

    @property
    def graph(self):
        return self.ctx.cached_graph

    def admit(self, nodes, settings, *, sid=None, output=None, force=False):
        from workforce.server.workspaces import WorkspaceError

        if sid and any(selection.sid == sid for selection in self.selections):
            raise WorkspaceError("This subscription already has an active request", 409)
        statuses = {node: self.graph.nodes[node]["status"] for node in nodes}
        active = any(node in self.current or status == "ready" for node, status in statuses.items())
        waiting = {node for node, status in statuses.items() if status == "idle"}
        failed = {node for node, status in statuses.items() if status == "fail"}
        selection = Selection(nodes, failed, sid, output)
        seeds = self._retry_seeds(selection)
        roots = self._roots(waiting)
        if (waiting or failed) and not (active or seeds or roots or force):
            raise WorkspaceError("Selection has no usable entry point", 400)

        self.selections.append(selection)
        for node in nodes:
            self.settings.setdefault(node, settings)
        for node in waiting:
            self._status(node, "ready")
        for source, target, attrs in self.graph.subgraph(nodes).edges(data=True):
            if (attrs["edge_type"] == "blocking" and target in waiting
                    and statuses[source] == "ran" and source not in self.current):
                self.ready_edges.add(attrs["id"])

        if force:
            for node in nodes - self.current.keys():
                self._dispatch(node, self._enabled())
        elif active:
            self.ctx.persist_graph()
            self.ctx.publish_readiness()
            return
        else:
            if seeds:
                self._start_retries(selection, seeds)
            else:
                enabled = self._enabled()
                for node in roots:
                    self._dispatch(node, enabled)
        self.advance()

    def _status(self, node, status):
        self.graph.nodes[node]["status"] = status
        self.ctx.events.emit(Event("NODE_STATUS", {"node_id": node, "status": status}))

    def _enabled(self):
        membership = [selection.eligible for selection in self.selections]
        return {
            (source, target): attrs
            for source, target, attrs in self.graph.edges(data=True)
            if any(source in nodes and target in nodes for nodes in membership)
        }

    def _roots(self, waiting):
        return [node for node, degree in self.graph.subgraph(waiting).in_degree() if degree == 0]

    def _retry_seeds(self, selection):
        graph = self.graph.subgraph(selection.eligible)
        failed = {
            node for node in selection.retry
            if node in graph and graph.nodes[node]["status"] == "fail" and node not in self.current
        }
        return [node for node in graph if node in failed and not (nx.ancestors(graph, node) & failed)]

    def _start_retries(self, selection, seeds):
        graph = self.graph.subgraph(selection.eligible)
        downstream = set().union(*(nx.descendants(graph, seed) for seed in seeds))
        reset = downstream - self.current.keys() - set(seeds)
        for node in reset:
            self._status(node, "ready")
        selection.retry.difference_update(reset.union(seeds))
        enabled = self._enabled()
        for node in seeds:
            self._dispatch(node, enabled)

    def _dispatch(self, node, enabled):
        if node in self.current:
            return
        for edge in self.graph.in_edges(node):
            if edge in enabled:
                self.ready_edges.discard(enabled[edge]["id"])
        settings = self.settings[node]
        task = Subprocess(node, settings.command(self.graph, node))
        self.current[node] = task
        self.processes.add(task)
        self._status(node, "run")
        worker = threading.Thread(target=self._execute, args=(task, settings), daemon=True)
        try:
            worker.start()
        except RuntimeError as error:
            self.ctx.post(lambda message=str(error): self.complete(task, 1, "", message))

    def _execute(self, task, settings):
        try:
            with task.lock:
                if not task.cancelled:
                    task.process = subprocess.Popen(
                        [_server_bash(), "-c", task.command], stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                        encoding="utf-8", errors="replace", env={**os.environ, **settings.environment},
                        cwd=settings.directory,
                        start_new_session=os.name == "posix",
                    )
            if task.process is None:
                self.ctx.post(lambda: self.complete(task, -9, "", "Execution stopped"))
                return
            self.ctx.post(lambda: self.started(task))
            stdout, stderr = task.process.communicate()
            code = task.process.returncode
        except (OSError, ValueError) as error:
            code, stdout, stderr = 1, "", str(error)
        finally:
            with task.lock:
                task.settled = True
        self.ctx.post(lambda: self.complete(task, code, stdout, stderr))

    def started(self, task):
        if self.current.get(task.node) is task:
            self._status(task.node, "running")
            self.ctx.persist_graph()

    def complete(self, task, code, stdout, stderr):
        self.processes.discard(task)
        node = task.node
        if self.current.get(node) is not task:
            return
        del self.current[node]
        if task.cancelled and code == 0:
            code = -9
        attrs = self.graph.nodes[node]
        attrs.pop("log", None)
        attrs.update(errcode=code, stdout=stdout, stderr=stderr, executed_command=task.command)
        self._status(node, "ran" if code == 0 else "fail")
        self.ctx.events.emit(Event("NODE_OUTPUT", {
            "node_id": node, "errcode": code, "stdout": stdout, "stderr": stderr,
        }))
        enabled = self._enabled()
        if code == 0:
            self.ready_edges.update(attrs["id"] for (source, _), attrs in enabled.items() if source == node)
        else:
            self._propagate_failure(node, enabled, "stopped" if task.cancelled else "failed")
        self.advance()

    def _propagate_failure(self, node, enabled, reason="failed"):
        dependency = nx.DiGraph()
        dependency.add_node(node)
        dependency.add_edges_from(enabled)
        skipped = {
            target for target in nx.descendants(dependency, node)
            if self.graph.nodes[target]["status"] == "ready" and target not in self.current
        }
        for target in skipped:
            self._status(target, "idle")
        self.ready_edges.difference_update(
            attrs["id"] for (_, target), attrs in enabled.items() if target in skipped
        )
        for selection in self.selections:
            if node in selection.nodes:
                selection.failed.setdefault(node, reason)
            for target in selection.nodes.intersection(skipped):
                selection.failed.setdefault(target, "skipped after upstream failure")

    def edited(self, removed):
        for node in removed:
            self.current.pop(node, None)
            self.settings.pop(node, None)
            for selection in self.selections:
                if node in selection.nodes:
                    selection.nodes.remove(node)
                    selection.failed[node] = "removed during execution"
        self.advance()

    def set_manual_status(self, node, value):
        previous = self.graph.nodes[node]["status"]
        self._status(node, value)
        if node in self.current:
            return
        if value == "fail":
            self._propagate_failure(node, self._enabled())
        elif value == "idle" or (value == "ran" and previous != "ran"):
            for selection in self.selections:
                if node in selection.nodes:
                    selection.failed.setdefault(node, "status changed before execution")

    def _activate(self, enabled):
        self.ready_edges.intersection_update(attrs["id"] for attrs in enabled.values())
        for node in self.settings:
            if node in self.current or self.graph.nodes[node]["status"] not in {"ready", "ran"}:
                continue
            incoming = [enabled[edge] for edge in self.graph.in_edges(node) if edge in enabled]
            if any(edge["id"] in self.ready_edges for edge in incoming) and all(
                edge["edge_type"] != "blocking" or edge["id"] in self.ready_edges for edge in incoming
            ):
                self._dispatch(node, enabled)

    def advance(self):
        """Consume activations, give deferred entry points a chance, then settle callers."""
        enabled = self._enabled()
        self._activate(enabled)
        dependency = nx.DiGraph()
        dependency.add_nodes_from(self.settings)
        dependency.add_edges_from(enabled)
        finished = []
        for selection in tuple(self.selections):
            live = selection.eligible
            if live.intersection(self.current):
                continue
            waiting = {node for node in live if self.graph.nodes[node]["status"] == "ready"}
            failed = {node for node in live if self.graph.nodes[node]["status"] == "fail"}
            if any(nx.ancestors(dependency, node).intersection(self.current) for node in waiting | failed):
                continue
            if seeds := self._retry_seeds(selection):
                self._start_retries(selection, seeds)
                continue
            # Defer only entry points with no current prerequisite in this selection.
            # Nodes skipped by failure have already been removed from its eligibility.
            # Pending arrivals on a feedback edge are considered before this fallback.
            if roots := self._roots(waiting):
                for node in roots:
                    # A ready node with an enabled unsatisfied blocking prerequisite
                    # outside the waiting set cannot be used as a deferred entry.
                    if all(
                        edge["edge_type"] != "blocking" or edge["id"] in self.ready_edges
                        for endpoint in self.graph.in_edges(node) if (edge := enabled.get(endpoint))
                    ):
                        self._dispatch(node, enabled)
                if live.intersection(self.current):
                    continue
            for node in waiting | failed:
                selection.failed.setdefault(node, "blocked")
            for node in live - waiting - failed:
                if self.graph.nodes[node]["status"] != "ran":
                    selection.failed.setdefault(node, "did not complete")
            finished.append(selection)

        for selection in finished:
            self.selections.remove(selection)
        remaining = set().union(*(selection.eligible for selection in self.selections))
        for node in self.settings.keys() - remaining:
            if node not in self.current and self.graph.nodes[node]["status"] == "ready":
                self._status(node, "idle")
            del self.settings[node]
        self.ready_edges.intersection_update(attrs["id"] for attrs in self._enabled().values())
        self.ctx.persist_graph()
        self.ctx.publish_readiness()
        for selection in finished:
            self.ctx.finish(selection)

    def stop(self, nodes, *, cancel_queued=False):
        stopped = []
        pending = []
        errors = []
        for node, task in self.current.items():
            if node in nodes:
                try:
                    state = task.stop()
                    if state == "running" or (state == "queued" and not cancel_queued):
                        stopped.append(node)
                    elif state == "queued":
                        pending.append(node)
                except OSError as error:
                    errors.append(f"{node}: {error}")
        queued = [
            node for node in sorted(nodes - self.current.keys())
            if self.graph.nodes[node]["status"] == "ready"
        ] if cancel_queued else []
        if queued:
            enabled = self._enabled()
            for node in queued:
                self._status(node, "idle")
            for node in queued:
                self._propagate_failure(node, enabled, "stopped")
            self.advance()
        queued.extend(pending)
        return {
            "killed": len(stopped), "stopped_nodes": stopped,
            "cancelled": len(queued), "cancelled_nodes": queued, "errors": errors,
        }
