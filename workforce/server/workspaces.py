"""Workspace registration and lifecycle operations shared by client interfaces."""

import os
import uuid

import networkx as nx

from workforce import edit, workfile
from workforce.server.events import Event
from workforce.utils import compute_workspace_id, workspace_url_segment


class WorkspaceError(Exception):
    def __init__(self, message, status):
        super().__init__(message)
        self.status = status


def canonical_path(path):
    if not isinstance(path, str) or not path or "\x00" in path:
        raise WorkspaceError("A workfile path is required", 400)
    return os.path.realpath(os.path.abspath(path))


def workspace_url(origin, workspace_id):
    return f"{origin.rstrip('/')}/workspace/{workspace_url_segment(workspace_id)}"


def find_by_path(path):
    from workforce.server import _contexts, _contexts_lock

    with _contexts_lock:
        return next((ctx for ctx in _contexts.values() if ctx.workfile_path == path), None)


def find_by_id(workspace_id):
    from workforce.server import _contexts, _contexts_lock

    with _contexts_lock:
        ctx = _contexts.get(workspace_id)
        if ctx is None and os.path.isabs(workspace_id):
            # Preserve old path bookmarks unless this path was an ID explicitly retired by a rename.
            linked = find_by_path(workspace_id)
            if linked is not None and workspace_id not in linked.retired_path_ids:
                return linked
        return ctx


def contexts():
    from workforce.server import _contexts, _contexts_lock

    with _contexts_lock:
        return list(_contexts.values())


def describe(ctx, origin, processes=False):
    with ctx.state_lock:
        data = {
            "workspace_id": ctx.workspace_id,
            "url": workspace_url(origin, ctx.workspace_id),
            "workfile_path": ctx.workfile_path,
            "detached": ctx.source_path is not None,
            "link_status": ctx.link_status(),
            "client_count": sum(ctx.client_summary.values()),
            "clients": ctx.client_summary,
            "created_at": ctx.created_at,
        }
        if processes:
            data["nodes"] = [
                {"node_id": node_id, "status": attrs["status"]}
                for node_id, attrs in sorted(ctx.snapshot().nodes(data=True))
                if attrs.get("status") in ("ready", "run", "running")
            ]
        return data


def validate_id(workspace_id):
    try:
        workfile.info_fields({"name": workspace_id})
    except workfile.WorkfileError as error:
        raise WorkspaceError(str(error), 400) from error


def _check_available(workspace_id, registered, *, current=None):
    existing = registered.get(workspace_id)
    if existing is not None and existing is not current:
        raise WorkspaceError(f"Workspace ID already loaded: {workspace_id}", 409)


def _load(path):
    try:
        return workfile.load(path)
    except FileNotFoundError as error:
        raise WorkspaceError(f"Workfile not found: {path}", 404) from error
    except (OSError, ValueError) as error:
        raise WorkspaceError(f"Could not load workfile {path}: {error}", 400) from error


def output_path(source, destination):
    resolved = canonical_path(destination)
    if resolved == source or (
        source is not None and os.path.exists(source) and os.path.exists(resolved)
        and os.path.samefile(source, resolved)
    ):
        raise WorkspaceError("Output workfile must differ from the source", 400)
    return resolved


def detached(path, output=None, *, name=None):
    from workforce.server import _contexts, _contexts_lock, get_or_create_context

    source = canonical_path(path)
    destination = output_path(source, output) if output is not None else None
    graph = _load(source)
    workspace_id = name
    if workspace_id is None and destination is not None:
        workspace_id = compute_workspace_id(destination)
    with _contexts_lock:
        if workspace_id is None:
            while True:
                workspace_id = f"detached-{uuid.uuid4().hex[:8]}"
                if workspace_id not in _contexts:
                    break
        else:
            validate_id(workspace_id)
            _check_available(workspace_id, _contexts)
        return get_or_create_context(workspace_id, None, graph=graph, source_path=source)


def register(path, *, name=None, autounload=False, reuse=False):
    from workforce.server import _contexts, _contexts_lock, get_or_create_context

    path = canonical_path(path)
    if name is not None:
        validate_id(name)
    with _contexts_lock:
        linked = find_by_path(path)
        if linked and reuse and (name is None or name == linked.workspace_id):
            return linked
        if linked:
            raise WorkspaceError(f"Workfile already linked to workspace {linked.workspace_id}", 409)
        graph = _load(path)
        workspace_id = name if name is not None else graph.graph.get("name", compute_workspace_id(path))
        _check_available(workspace_id, _contexts)
        return get_or_create_context(workspace_id, path, graph=graph, autounload=autounload)


def new(*, name=None, path=None):
    from workforce.server import _contexts, _contexts_lock, get_or_create_context

    if name is None and path is None:
        raise WorkspaceError("Supply a workspace name or a workfile path", 400)
    path = canonical_path(path) if path is not None else None
    workspace_id = compute_workspace_id(path) if name is None else name
    validate_id(workspace_id)
    with _contexts_lock:
        if workspace_id in _contexts or (path and find_by_path(path)):
            raise WorkspaceError(f"Workspace already loaded: {workspace_id}", 409)
        graph = nx.DiGraph(wrappers={}, groups=[])
        if name is not None:
            graph.graph["name"] = name
        if path:
            try:
                edit.save_graph(graph, path, overwrite=False)
            except FileExistsError as error:
                raise WorkspaceError(f"Workfile already exists: {path}", 409) from error
            except OSError as error:
                raise WorkspaceError(f"Could not create workfile {path}: {error}", 400) from error
        return get_or_create_context(workspace_id, path, graph=graph)


def info(ctx, origin):
    with ctx.state_lock:
        return {
            "name": ctx.cached_graph.graph.get("name"),
            "help": ctx.cached_graph.graph.get("help", ""),
            "workspace_id": ctx.workspace_id,
            "url": workspace_url(origin, ctx.workspace_id),
        }


def update_info(ctx, data, origin):
    from workforce.server import _contexts, _contexts_lock

    if not data or data.keys() - {"name", "help"}:
        raise WorkspaceError("Supply a name, help text, or both", 400)
    fields = data.copy()
    if "name" in fields and fields["name"] is None:
        del fields["name"]
    try:
        fields = workfile.info_fields(fields)
    except workfile.WorkfileError as error:
        raise WorkspaceError(str(error), 400) from error

    def update():
        if ctx.source_path is not None:
            raise WorkspaceError("Cannot edit info for a detached run", 409)
        previous_id = ctx.workspace_id
        workspace_id = previous_id
        if "name" in data:
            workspace_id = fields.get("name")
            if workspace_id is None:
                if ctx.workfile_path is None:
                    raise WorkspaceError("An unlinked workspace requires a name", 400)
                workspace_id = compute_workspace_id(ctx.workfile_path)

        graph = ctx.snapshot()
        for field in data:
            graph.graph.pop(field, None)
        graph.graph.update(fields)
        with _contexts_lock:
            _check_available(workspace_id, _contexts, current=ctx)
            if ctx.workfile_path is not None:
                try:
                    workfile.save(graph, ctx.workfile_path, require_existing=True)
                except OSError as error:
                    raise WorkspaceError(f"Could not save workfile {ctx.workfile_path}: {error}", 400) from error
                if ctx.link_error:
                    ctx.link_error = False
                    ctx.events.emit(Event("GRAPH_UPDATED", {"link_status": "linked"}))
            ctx.cached_graph = graph
            if workspace_id != previous_id:
                del _contexts[previous_id]
                if os.path.isabs(previous_id):
                    ctx.retired_path_ids.add(previous_id)
                ctx.workspace_id = workspace_id
                _contexts[workspace_id] = ctx
        result = info(ctx, origin)
        ctx.publish("workspace_info", result)
        return result

    return submit(ctx, update)


def save(ctx, path, *, force=True):
    from workforce.server import _contexts_lock

    path = canonical_path(path)

    def relink():
        if ctx.source_path is not None:
            raise WorkspaceError("Save a detached run with its output option", 400)
        with _contexts_lock:
            linked = find_by_path(path)
            if linked and linked is not ctx:
                raise WorkspaceError(f"Workfile already linked to workspace {linked.workspace_id}", 409)
            try:
                ctx.persist_graph(destination=path, overwrite=force or path == ctx.workfile_path)
            except FileExistsError as error:
                raise WorkspaceError(f"Workfile already exists: {path}. Use --force to replace it", 409) from error
            except OSError as error:
                raise WorkspaceError(f"Could not save workfile {path}: {error}", 400) from error
            ctx.workfile_path = path
        ctx.events.emit(Event("GRAPH_UPDATED", {"link_status": "linked"}))
        return path

    return submit(ctx, relink)


def unload(ctx):
    from workforce.server import destroy_context

    def remove():
        if ctx.active():
            raise WorkspaceError("Cannot unload a workspace with active runs", 409)
        destroy_context(ctx.workspace_id, expected=ctx)

    submit(ctx, remove)


def submit(ctx, operation):
    try:
        return ctx.submit(operation)
    except RuntimeError as error:
        raise WorkspaceError(str(error), 404) from error


def maybe_autounload(ctx):
    from workforce.server import destroy_context

    with ctx.state_lock:
        if ctx.should_destroy():
            destroy_context(ctx.workspace_id, expected=ctx)
