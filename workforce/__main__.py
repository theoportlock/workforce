"""Workforce command-line interface."""

import argparse
import ipaddress
import math
import os
import re
import subprocess
import sys
import time
from urllib.parse import quote, urlsplit

import requests

from workforce import __version__, utils

DEFAULT_SERVER = "http://127.0.0.1:5049"
COMMANDS = {"open", "status", "server", "space", "run", "new", "save", "wrapper", "node", "edge", "group"}
RETIRED_COMMANDS = {"web": "open", "edit": "the browser editor"}


class UsageError(Exception):
    pass


class ClientError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class EndpointUnavailable(ClientError):
    pass


def _origin(url):
    try:
        parts = urlsplit(url)
        if (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or parts.username is not None
            or parts.path not in ("", "/")
            or parts.query
            or parts.fragment
            or any(character.isspace() for character in url)
        ):
            raise ValueError
        if parts.port == 0:
            raise ValueError
        host = parts.hostname.lower()
        address = f"[{host}]" if ":" in host else host
        default_port = 443 if parts.scheme == "https" else 80
        port = f":{parts.port}" if parts.port not in (None, default_port) else ""
        return f"{parts.scheme}://{address}{port}"
    except ValueError as error:
        raise UsageError(f"Invalid server URL: {url}") from error


def _loopback(host):
    if host in {"localhost", "localhost."}:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _local_bind(url):
    parts = urlsplit(url)
    if parts.scheme != "http":
        return None
    if parts.hostname == "localhost":
        return "127.0.0.1", parts.port or 80
    if _loopback(parts.hostname):
        return parts.hostname, parts.port or 80
    return None


def _default_workspace():
    return os.environ.get("WORKFORCE_WORKSPACE") or os.environ.get("WORKFORCE_WORKSESSION")


def _target(args, *, defaults=True):
    flag, operand = getattr(args, "space", None), getattr(args, "workspace", None)
    if flag is not None and operand is not None:
        raise UsageError("Use either --space or a positional workspace")
    if flag == "" or operand == "":
        raise UsageError("Workspace must be a nonempty ID, workfile path, or URL")
    return flag or operand or (_default_workspace() if defaults else None)


def _path_like(value):
    return (
        value in ("Workfile", ".", "..")
        or value.lower().endswith((".wf", ".yaml", ".yml"))
        or "/" in value
        or "\\" in value
        or os.path.isfile(value)
    )


class WorkspaceClient:
    def __init__(self, explicit_server=None, target=None):
        self.target = target
        self.exact_id = None
        configured_server = (
            explicit_server or os.environ.get("WORKFORCE_URL") or os.environ.get("WORKFORCE_SERVER_URL")
        )
        if target and "://" in target:
            parsed = utils.parse_workspace_url(target)
            if parsed is None:
                raise UsageError(f"Invalid workspace URL: {target}")
            endpoint, self.exact_id = parsed
            self.origin = _origin(endpoint)
            if explicit_server and _origin(explicit_server) != self.origin:
                raise UsageError("Workspace URL conflicts with --server-url")
        else:
            self.origin = _origin(configured_server or DEFAULT_SERVER)
        self.implicit_default = self.exact_id is None and not configured_server

    def request(self, method, path, **kwargs):
        try:
            response = requests.request(method, self.origin + path, timeout=(3, 10), **kwargs)
        except (requests.ConnectionError, requests.Timeout) as error:
            raise EndpointUnavailable(f"Cannot connect to Workforce server at {self.origin}: {error}") from error
        except requests.RequestException as error:
            raise ClientError(f"Request to {self.origin} failed: {error}") from error
        try:
            data = response.json()
        except ValueError as error:
            raise ClientError(
                f"Unexpected response from {self.origin} (HTTP {response.status_code})",
                response.status_code,
            ) from error
        if not isinstance(data, dict):
            raise ClientError(f"Unexpected response from {self.origin}")
        if not response.ok:
            raise ClientError(data.get("error") or f"Request failed (HTTP {response.status_code})", response.status_code)
        return data

    def list(self, *, processes=False, target=False, run_paths=False):
        params = {"processes": "1"} if processes else {}
        if target:
            if self.exact_id is not None:
                params["id"] = self.exact_id
            elif self.target:
                path = self.run_path(self.target) if run_paths else os.path.abspath(self.target)
                params.update(id=self.target, path=path)
        result = self.request("GET", "/workspaces", params=params)
        if not isinstance(result.get("workspaces"), list):
            raise ClientError(f"Unexpected workspace list from {self.origin}")
        return result["workspaces"]

    def ensure_local_if_needed(self):
        try:
            self.list()
        except EndpointUnavailable:
            if not self.implicit_default:
                raise
            from workforce.server import start_server

            host, port = _local_bind(self.origin)
            start_server(host=host, port=port, on_demand=True)
            self.list()

    def run_path(self, path):
        local_origin = os.environ.get(utils.RUN_LOCAL_ORIGIN_ENV)
        if self.implicit_default or self.origin == local_origin:
            return os.path.abspath(path)
        return path

    def resolve(self, *, load=False, optional=False, name=None, run_paths=False):
        if self.target is None:
            candidates = [workspace for workspace in self.list() if not workspace.get("detached")]
            if len(candidates) == 1:
                return candidates[0]
            if optional:
                return None
            reason = "Multiple workspaces are loaded" if candidates else "No workspace is loaded"
            raise UsageError(f"{reason}. Use 'wf server ls', then select with --space or WORKFORCE_WORKSPACE")
        try:
            matches = self.list(target=True, run_paths=run_paths)
            if matches:
                if name is not None and name != matches[0]["workspace_id"]:
                    raise ClientError(f"Workspace is already registered as {matches[0]['workspace_id']}", 409)
                return matches[0]
        except ClientError as error:
            if error.status != 404:
                raise
        if load and self.exact_id is None:
            try:
                path = self.run_path(self.target) if run_paths else os.path.abspath(self.target)
                data = {"path": path, "reuse": True}
                if name is not None:
                    data["name"] = name
                return self.request("POST", "/workspace/register", json=data)
            except ClientError as error:
                if error.status != 404:
                    raise
        raise ClientError(f"Workspace is not loaded: {self.target}", 404)

    def workspace_request(self, method, workspace, suffix="", **kwargs):
        path = urlsplit(workspace["url"]).path
        return self.request(method, f"{path}{suffix}", **kwargs)

    def workspace_url(self, workspace):
        return self.origin + urlsplit(workspace["url"]).path


def _launch_browser(url):
    try:
        subprocess.Popen(
            [sys.executable, "-m", "webbrowser", "-t", url],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=sys.platform != "win32",
        )
    except OSError:
        pass  # The command also prints the URL for manual navigation.


def _open(args):
    target = _target(args)
    if args.name is not None and target is None:
        raise UsageError("Supply a workfile with --name")
    client = WorkspaceClient(args.server_url, target)
    client.ensure_local_if_needed()
    workspace = client.resolve(load=True, optional=True, name=args.name)
    url = client.workspace_url(workspace) if workspace else client.origin + "/"
    print(url)
    _launch_browser(url)


def _run(args):
    payload = _selection(args)
    if payload.keys() & {"nodes", "group"} and payload.keys() & {"from", "until"}:
        raise UsageError("Use --nodes, --group, or the --from/--until boundaries")
    target = _target(args)
    client = WorkspaceClient(args.server_url, target)
    direct = args.operation == "bare" and client.exact_id is None and _path_like(target)
    name = getattr(args, "name", None)
    if name is not None and not direct:
        raise UsageError("--name requires direct execution of a workfile")
    if args.operation == "bare" and not direct and client.exact_id is None:
        client.exact_id = target
    client.ensure_local_if_needed()
    from workforce.run.client import Runner

    if args.wrapper is not None:
        payload["wrapper"] = args.wrapper
    payload["environment"] = {
        name.removeprefix("environment_"): value
        for name, value in vars(args).items() if name.startswith("environment_")
    }
    if args.output is not None:
        payload["output"] = client.run_path(args.output) if direct and args.output else args.output
    if direct:
        payload["source"] = client.run_path(target)
        if name is not None:
            payload["name"] = name
        return Runner(client).start(payload)
    workspace = client.resolve(load=args.operation != "bare", run_paths=True)
    return Runner(client, workspace).start(payload)


def _selection(args):
    return {
        name: value
        for name, attr in (("nodes", "nodes"), ("group", "group"), ("until", "until"), ("from", "from_nodes"))
        if (value := getattr(args, attr, None)) is not None
    }


def _stop(args):
    client = WorkspaceClient(args.server_url, _target(args))
    workspace = client.resolve()
    result = client.workspace_request("POST", workspace, "/stop", json={**_selection(args), "cancel_queued": True})
    for node in result["stopped_nodes"]:
        print(node)
    for node in result.get("cancelled_nodes", []):
        print(node)
    print(f"Queued cancelled: {result.get('cancelled', 0)}. Running stopped: {result['killed']}.")
    for error in result["errors"]:
        print(error, file=sys.stderr)
    return int(bool(result["errors"]))


def _convert(args):
    from xml.etree.ElementTree import ParseError

    import networkx as nx
    from workforce import workfile

    try:
        workfile.convert_graphml(args.source, args.destination)
    except (ValueError, nx.NetworkXException, ParseError) as error:
        raise RuntimeError(str(error)) from error
    print(args.destination)


def _batch_workspace(client, target, server_url):
    try:
        workspace = client.resolve(optional=True)
        if workspace is not None:
            client.workspace_request("POST", workspace, "/node-statuses", json={"node_ids": [target]})
            return client, workspace, False
    except ClientError as error:
        if error.status != 404:
            raise

    if "://" in target and utils.parse_workspace_url(target) is None:
        return client, None, False
    legacy = WorkspaceClient(server_url, target)
    try:
        return legacy, legacy.resolve(), True
    except ClientError as error:
        if error.status != 404:
            raise
    return client, None, False


def _graph_operation(args):
    import json

    operation = args.operation
    node_ids = getattr(args, "node_ids", [])
    if operation == "node_rm" and bool(node_ids) == args.all:
        raise UsageError("Supply node IDs or --all")
    legacy_id = getattr(args, "legacy_node_id", None)
    if legacy_id is not None:
        if len(node_ids) > 1:
            raise UsageError("Use positional node IDs or --id")
        args.workspace = next(iter(node_ids), None)
        node_ids = [legacy_id]
    if operation.startswith("node_edit_") and args.value is None:
        field = operation.removeprefix("node_edit_")
        if args.space or len(node_ids) != (4 if field == "position" else 3):
            raise UsageError("Supply the edit value with --to")
        args.workspace, node, *values = node_ids
        node_ids = [node]
        args.value = values if field == "position" else values[0]

    client = WorkspaceClient(args.server_url, _target(args))
    client.ensure_local_if_needed()
    workspace = None
    if (operation in {"group_add", "node_clear", "node_rm"} and args.space is None
            and len(node_ids) > 1 and _path_like(node_ids[0])):
        client, workspace, legacy = _batch_workspace(client, node_ids[0], args.server_url)
        if legacy:
            node_ids = node_ids[1:]
    if workspace is None:
        workspace = client.resolve(load=True)
    path, fields, method = {
        "wrapper_ls": ("/get-graph", (), "GET"),
        "wrapper_add": ("/wrappers", ("wrapper_id", "template"), "POST"),
        "wrapper_edit": ("/wrappers", ("template",), "PUT"),
        "wrapper_rm": ("/wrappers", (), "DELETE"),
        "node_add": ("/add-node", ("command", "node_id", "after", "x", "y"), "POST"),
        "node_edit_status": ("/edit-nodes", ("value",), "POST"),
        "node_edit_command": ("/edit-nodes", ("value",), "POST"),
        "node_edit_name": ("/edit-nodes", ("value",), "POST"),
        "node_edit_position": ("/edit-nodes", ("value",), "POST"),
        "node_ls": ("/list-nodes", (), "GET"),
        "node_status": ("/node-statuses", (), "POST"),
        "node_open": ("/open-node-workfiles", (), "POST"),
        "node_clear": ("/remove-node-logs", (), "POST"),
        "node_reset": ("/edit-nodes", (), "POST"),
        "node_rm": ("/remove-node", (), "POST"),
        "edge_ls": ("/list-edges", (), "GET"),
        "edge_add": ("/add-edge", ("source", "target", "edge_type"), "POST"),
        "edge_type": ("/edit-edge-type", ("edge_id", "edge_type"), "POST"),
        "edge_rm": ("/remove-edge", ("edge_id",), "POST"),
        "group_ls": ("/groups", (), "GET"),
        "group_add": ("/groups", ("group_id",), "POST"),
        "group_edit": ("/groups", ("wrappers",), "PATCH"),
        "group_rm": ("/groups", (), "DELETE"),
    }[operation]
    data = {name: getattr(args, name) for name in fields}
    if node_ids:
        data["node_ids"] = node_ids
    if operation.startswith("node_edit_"):
        data["field"] = operation.removeprefix("node_edit_")
    elif operation == "node_reset":
        data["field"] = "reset"
    elif operation == "node_rm" and args.all:
        data["all"] = True
    elif operation in {"group_edit", "group_rm"}:
        path += "/" + quote(args.group_id, safe="")
    elif operation in {"wrapper_edit", "wrapper_rm"}:
        path += "/" + quote(args.wrapper_id, safe="")
    result = client.workspace_request(
        method, workspace, path, **({"json": data} if method in {"POST", "PUT", "PATCH"} else {})
    )
    if operation == "wrapper_ls":
        print(json.dumps(result["graph"]["wrappers"], ensure_ascii=False, indent=2))
    elif operation == "node_open":
        for linked in result["workspaces"]:
            url = client.workspace_url(linked)
            print(url)
            _launch_browser(url)
        for error in result.get("errors", ()):
            print(f"workforce: {error}", file=sys.stderr)
    elif operation in {"node_add", "edge_add", "group_add", "wrapper_add"}:
        print(result[operation.replace("_add", "_id")])
    elif operation == "node_status":
        print(json.dumps(result["nodes"][0] if len(node_ids) == 1 else result, ensure_ascii=False, indent=2))
    elif method == "GET":
        print(json.dumps(result, ensure_ascii=False, indent=2))


def _up(args):
    client = WorkspaceClient(args.server_url)
    if args.host is not None:
        if args.server_url:
            raise UsageError("Use --host and --port or --server-url to configure the bind address")
        host, port = args.host, args.port or 5049
    else:
        bind = _local_bind(client.origin)
        if bind is None:
            raise UsageError("Use --host to select a network bind address")
        host, port = bind[0], args.port or bind[1]
    from workforce.server import start_server

    start_server(background=not args.foreground, host=host, port=port)


def _down(args):
    client = WorkspaceClient(args.server_url)
    client.request("POST", "/server/shutdown")
    print(f"Shutdown requested for {client.origin}")


def _status(args):
    target = _target(args, defaults=False)
    client = WorkspaceClient(args.server_url, target)
    workspace = client.resolve() if target else None
    entries = [workspace] if workspace else client.list()
    print(client.origin)
    _print_workspaces(client, entries)


def _list_workspaces(args):
    client = WorkspaceClient(args.server_url)
    _print_workspaces(client, client.list(), show_url=True)


def _print_workspaces(client, entries, *, show_url=False):
    print("WORKSPACE\tLINK\tWORKFILE" + ("\tURL" if show_url else ""))
    for entry in sorted(entries, key=lambda item: item["workspace_id"]):
        link = "detached" if entry.get("detached") else entry["link_status"]
        row = [entry["workspace_id"], link, entry["workfile_path"] or "-"]
        if show_url:
            row.append(client.workspace_url(entry))
        print("\t".join(row))


def _ps(args):
    scoped = args.operation == "space_ps"
    target = _target(args, defaults=scoped)
    client = WorkspaceClient(args.server_url, target)
    if scoped and target is None:
        target = client.exact_id = client.resolve()["workspace_id"]
    while True:
        entries = client.list(processes=True, target=target is not None)
        if target is not None and not entries:
            raise ClientError(f"Workspace is not loaded: {target}", 404)
        if args.operation == "top" and sys.stdout.isatty():
            print("\033[2J\033[H", end="")
        print("WORKSPACE\tNODE\tSTATE")
        for entry in sorted(entries, key=lambda item: item["workspace_id"]):
            for node in entry["nodes"]:
                status = "running" if node["status"] == "running" else "queued"
                print(f'{entry["workspace_id"]}\t{node["node_id"]}\t{status}')
        sys.stdout.flush()
        if args.operation != "top":
            return
        time.sleep(args.interval)


def _load(args):
    if args.list_file is not None:
        if args.workfile or args.name is not None or args.autounload:
            raise UsageError("Use 'server load --list FILE' without a workfile, --name, or --autounload")
        directory = os.path.dirname(os.path.abspath(args.list_file))
        with open(args.list_file, encoding="utf-8") as handle:
            entries = [line.strip() for line in handle]
        paths = [os.path.join(directory, entry) for entry in entries if entry and not entry.startswith("#")]
    else:
        if not args.workfile:
            raise UsageError("Supply a workfile or use --list FILE")
        paths = [args.workfile]
    client = WorkspaceClient(args.server_url)
    failed = False
    for path in paths:
        try:
            workspace = client.request("POST", "/workspace/register", json={
                "path": os.path.abspath(path),
                "name": args.name,
                "autounload": args.autounload,
                "reuse": False,
            })
            print(workspace["workspace_id"])
        except ClientError as error:
            print(f"workforce: {path}: {error}", file=sys.stderr)
            failed = True
    return int(failed)


def _unload(args):
    client = WorkspaceClient(args.server_url, _target(args))
    client.workspace_request("DELETE", client.resolve())


def _new(args):
    client = WorkspaceClient(args.server_url)
    value = args.name_or_path
    if args.file is not None:
        payload = {"name": value, "path": os.path.abspath(args.file)}
    else:
        payload = {"path": os.path.abspath(value)} if _path_like(value) else {"name": value}
    workspace = client.request("POST", "/workspace/new", json=payload)
    print(workspace["workspace_id"])


def _save(args):
    client = WorkspaceClient(args.server_url, _target(args))
    client.workspace_request(
        "POST", client.resolve(), "/save-as",
        json={"new_path": os.path.abspath(args.workfile), "force": args.force},
    )


def _info(args):
    client = WorkspaceClient(args.server_url, _target(args))
    workspace = client.resolve()
    updates = {}
    if args.name is not None:
        updates["name"] = args.name or None
    if args.help_text is not None:
        updates["help"] = args.help_text
    if updates:
        result = client.workspace_request("PATCH", workspace, "/info", json=updates)
    else:
        result = client.workspace_request("GET", workspace, "/info")
    print(f"Workspace ID: {result['workspace_id']}")
    print(f"URL: {client.workspace_url(result)}")
    print(f"Name: {result['name'] or '(unset)'}")
    if result["help"]:
        print(result["help"])


def _interval(value):
    seconds = float(value)
    if not math.isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError("the refresh interval must be positive and finite")
    return seconds


def _port(value):
    port = int(value)
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("the port must be between 1 and 65535")
    return port


def _selection_arguments(parser, *, stop=False):
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--nodes", *(["--node"] if stop else []), nargs="+", metavar="NODE_ID")
    selection.add_argument("--group", metavar="GROUP_ID")
    if not stop:
        parser.add_argument("--until", nargs="+", metavar="NODE_ID")
        parser.add_argument("--from", dest="from_nodes", nargs="+", metavar="NODE_ID")


def _workspace_arguments(parser, *, positional=True):
    parser.add_argument("--space", metavar="WORKSPACE", help="workspace ID, workfile path, or URL")
    if positional:
        parser.add_argument("workspace", nargs="?", help=argparse.SUPPRESS)
    return parser


def _run_arguments(parser, *, direct=False, environment_names=()):
    parser.epilog = "Pass workflow variables with --NAME VALUE or --NAME=VALUE (uppercase names)."
    for name in environment_names:
        parser.add_argument(f"--{name}", dest=f"environment_{name}", help=argparse.SUPPRESS,
                            default=argparse.SUPPRESS)
    if direct:
        parser.add_argument("workspace")
    else:
        _workspace_arguments(parser)
    _selection_arguments(parser)
    parser.add_argument("--wrapper", metavar="TEMPLATE")
    output_help = "save a results workfile relative to the server's working directory"
    if direct:
        output_help += (
            ". Direct workfile runs use the invoking directory with the implicit local server "
            "or when launched by a node on the selected server"
        )
    parser.add_argument("-o", "--output", metavar="WORKFILE", help=output_help)
    if direct:
        parser.add_argument(
            "--name", metavar="ID",
            help=(
                "set the workspace ID for direct execution. By default, the server derives the ID "
                "from the resolved output path when supplied or generates a short temporary ID"
            ),
        )


def _parser(environment_names=()):
    parser = argparse.ArgumentParser(prog="workforce", description="Manage and run Workforce workspaces")
    parser.add_argument("--server-url", metavar="URL", help="select a Workforce server")
    parser.add_argument("-v", "--version", action="version", version=f"Workforce version {__version__}")
    commands = parser.add_subparsers(title="commands")

    def command(group, name, handler, help_text, aliases=(), operation=None):
        leaf = group.add_parser(name, aliases=aliases, help=help_text, description=help_text, allow_abbrev=False)
        leaf.set_defaults(handler=handler, operation=operation or name)
        return leaf

    server = commands.add_parser("server", help="Manage what the server hosts and executes")
    admin = server.add_subparsers(dest="server_command", required=True)
    for group in (commands, admin):
        open_ = _workspace_arguments(command(group, "open", _open, "Open a workspace or the server index"), positional=False)
        open_.add_argument("workspace", nargs="?", help="workspace to open")
        open_.add_argument("--name", metavar="ID", help="ID to use when registering a workfile")
        _workspace_arguments(command(group, "status", _status, "Show registered workspaces and workfile links"))
    command(admin, "ls", _list_workspaces, "List all loaded workspaces")
    up = command(admin, "up", _up, "Start a local Workforce server", ["start"])
    up.add_argument("--foreground", action="store_true")
    up.add_argument("--host", metavar="ADDRESS", help="explicitly choose an address to bind")
    up.add_argument("--port", type=_port)
    command(admin, "down", _down, "Request shutdown", ["stop"])
    _workspace_arguments(command(admin, "ps", _ps, "List queued and running nodes"))
    top = _workspace_arguments(command(admin, "top", _ps, "Refresh the process list"))
    top.add_argument("-n", "--interval", type=_interval, default=2.0, metavar="SECONDS")
    load = command(admin, "load", _load, "Register linked YAML workfiles")
    load.add_argument("workfile", nargs="?")
    load.add_argument("-r", "--list", dest="list_file", metavar="LIST_FILE")
    load.add_argument("--name", metavar="ID")
    load.add_argument("--autounload", action="store_true")
    _workspace_arguments(command(admin, "unload", _unload, "Remove a workspace from the server"))

    space = commands.add_parser("space", help="Manage individual workspace contents and state")
    actions = space.add_subparsers(dest="space_command", required=True)
    _workspace_arguments(
        command(actions, "ps", _ps, "List queued and running nodes in a workspace", operation="space_ps")
    )
    stop = _workspace_arguments(command(actions, "stop", _stop, "Cancel queued work and stop running nodes"))
    _selection_arguments(stop, stop=True)
    info = _workspace_arguments(command(actions, "info", _info, "Show or edit workflow name and help"))
    info.add_argument("--name", metavar="NAME", help="set the workflow name, or pass an empty string to clear it")
    info.add_argument("--help-text", metavar="TEXT", help="set the workflow help, or pass an empty string to clear it")
    for group in (commands, actions):
        _run_arguments(command(group, "run", _run, "Run a linked workspace"), environment_names=environment_names)
        new = command(group, "new", _new, "Create a workspace")
        new.add_argument("name_or_path", metavar="ID")
        new.add_argument("--file", metavar="FILE")
        save = _workspace_arguments(command(group, "save", _save, "Save and relink a workspace"))
        save.add_argument("workfile")
        save.add_argument("--force", action="store_true", help="replace an existing destination workfile")

    def subgroup(group, name, help_text):
        return group.add_parser(name, help=help_text).add_subparsers(required=True)

    def graph_command(group, name, operation, help_text, *arguments, multiple=False):
        leaf = _workspace_arguments(
            command(group, name, _graph_operation, help_text, operation=operation), positional=not multiple
        )
        if multiple:
            selection_help = "node IDs to remove" if operation == "node_rm" else "node IDs (default: all nodes)"
            if operation == "group_add":
                selection_help = "node IDs (default: empty group)"
            leaf.add_argument("node_ids", nargs="*", metavar="NODE_ID", help=selection_help)
        for argument in arguments:
            leaf.add_argument(argument)
        return leaf

    wrappers = subgroup(commands, "wrapper", "Manage named shell wrapper templates")
    graph_command(wrappers, "ls", "wrapper_ls", "List wrappers")
    graph_command(wrappers, "add", "wrapper_add", "Create a wrapper", "wrapper_id", "template")
    graph_command(wrappers, "edit", "wrapper_edit", "Update a wrapper", "wrapper_id", "template")
    graph_command(wrappers, "rm", "wrapper_rm", "Remove an unused wrapper", "wrapper_id")
    nodes = subgroup(commands, "node", "Create and edit graph nodes")
    add = graph_command(nodes, "add", "node_add", "Add a command node", "command")
    add.add_argument("--id", dest="node_id")
    add.add_argument("--after")
    add.add_argument("-x", type=float)
    add.add_argument("-y", type=float)
    node_edits = subgroup(nodes, "edit", "Edit a node")
    for field, value in (("status", "STATUS"), ("command", "COMMAND"), ("name", "NAME"), ("position", ("X", "Y"))):
        edit_nodes = graph_command(node_edits, field, f"node_edit_{field}", f"Change the nodes' {field}", multiple=True)
        if field == "position":
            edit_nodes.add_argument("--to", dest="value", nargs=2, metavar=value)
        else:
            edit_nodes.add_argument("--to", dest="value", metavar=value)
    graph_command(nodes, "ls", "node_ls", "List nodes")
    for name, help_text in (("status", "Show node status and latest results"), ("open", "Open workfiles referenced by nodes")):
        graph_command(nodes, name, f"node_{name}", help_text, multiple=True).add_argument(
            "--id", dest="legacy_node_id", help=argparse.SUPPRESS
        )
    graph_command(nodes, "clear", "node_clear", "Clear captured results for selected nodes", multiple=True)
    graph_command(nodes, "reset", "node_reset", "Reset selected nodes to idle and clear results", multiple=True)
    graph_command(nodes, "rm", "node_rm", "Remove selected nodes", multiple=True).add_argument(
        "--all", action="store_true", help="remove every node in the workspace"
    )

    def edge_type(leaf, *, required=False):
        flags = leaf.add_mutually_exclusive_group(required=required)
        flags.add_argument("--blocking", dest="edge_type", action="store_const", const="blocking")
        flags.add_argument("--nonblocking", dest="edge_type", action="store_const", const="non-blocking")

    edges = subgroup(commands, "edge", "Create and edit dependencies")
    edge_type(graph_command(edges, "add", "edge_add", "Add a dependency", "source", "target"))
    edge_edits = subgroup(edges, "edit", "Edit a dependency")
    edge_type(graph_command(edge_edits, "type", "edge_type", "Change the edge type", "edge_id"), required=True)
    graph_command(edges, "ls", "edge_ls", "List dependencies")
    graph_command(edges, "rm", "edge_rm", "Remove a dependency", "edge_id")
    groups = subgroup(commands, "group", "Manage named node selections")
    add_group = graph_command(groups, "add", "group_add", "Create a group", multiple=True)
    add_group.add_argument("--id", dest="group_id")
    edit_group = _workspace_arguments(
        command(groups, "edit", _graph_operation, "Update a group's wrapper assignments", operation="group_edit"),
        positional=False,
    )
    edit_group.add_argument("group_id", metavar="GROUP_ID")
    edit_group.add_argument(
        "--wrappers", nargs="*", required=True, metavar="WRAPPER_ID",
        help="replace the wrapper list in inner-to-outer order. Pass no IDs to clear it.",
    )
    graph_command(groups, "ls", "group_ls", "List groups")
    graph_command(groups, "rm", "group_rm", "Remove a group", "group_id")
    return parser


def _print_workfile_help(path):
    from workforce import workfile

    if not os.path.isfile(path):
        return
    try:
        help_text = workfile.load(path).graph.get("help")
    except (OSError, workfile.WorkfileError, UnicodeError):
        return
    if help_text:
        print(f"\n{help_text}", end="" if help_text.endswith("\n") else "\n")


def main(argv=None):
    global_options = argparse.ArgumentParser(prog="workforce", add_help=False, allow_abbrev=False)
    global_options.add_argument("--server-url")
    options, remaining = global_options.parse_known_args(argv)
    environment_names = set()
    for token in remaining:
        if token == "--":
            break
        if match := re.fullmatch(r"--([A-Z][A-Z0-9_]*)(?:=.*)?", token, flags=re.DOTALL):
            environment_names.add(match[1])
    parser = _parser(sorted(environment_names))
    if not remaining:
        parser.print_help()
        return 0
    try:
        first = remaining[0]
        if first in RETIRED_COMMANDS:
            raise UsageError(f"Use {RETIRED_COMMANDS[first]} in place of '{first}'")
        if first == "convert":
            migration = argparse.ArgumentParser(prog="workforce convert", allow_abbrev=False)
            migration.add_argument("source")
            migration.add_argument("destination")
            return _convert(migration.parse_args(remaining[1:])) or 0
        if first not in COMMANDS and not first.startswith("-"):
            bare = argparse.ArgumentParser(prog="workforce", allow_abbrev=False)
            _run_arguments(bare, direct=True, environment_names=sorted(environment_names))
            try:
                args = bare.parse_args(remaining)
            except SystemExit as error:
                if error.code == 0:
                    _print_workfile_help(first)
                raise
            args.handler = _run
            args.operation = "bare"
        else:
            args = parser.parse_args(remaining)
        args.server_url = options.server_url
        return args.handler(args) or 0
    except UsageError as error:
        parser.error(str(error))
    except (ClientError, RuntimeError, OSError, UnicodeError) as error:
        print(f"workforce: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
