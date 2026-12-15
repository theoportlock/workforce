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
COMMANDS = {"open", "status", "server", "space", "run", "new", "save", "convert", "wrapper", "node", "edge", "group"}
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


def _local_bind(url):
    parts = urlsplit(url)
    if parts.scheme != "http":
        return None
    if parts.hostname == "localhost":
        return "127.0.0.1", parts.port or 80
    try:
        if ipaddress.ip_address(parts.hostname).is_loopback:
            return parts.hostname, parts.port or 80
    except ValueError:
        pass
    return None


def _default_workspace():
    return os.environ.get("WORKFORCE_WORKSPACE") or os.environ.get("WORKFORCE_WORKSESSION") or utils.default_workfile()


def _path_like(value):
    return (
        value in ("Workfile", ".", "..")
        or value.lower().endswith((".wf", ".graphml", ".yaml", ".yml"))
        or "/" in value
        or "\\" in value
        or os.path.isfile(value)
    )


class WorkspaceClient:
    def __init__(self, explicit_server=None, target=None):
        self.target = target
        self.exact_id = None
        if target and "://" in target:
            parsed = utils.parse_workspace_url(target)
            if parsed is None:
                raise UsageError(f"Invalid workspace URL: {target}")
            endpoint, self.exact_id = parsed
            self.origin = _origin(endpoint)
            if explicit_server and _origin(explicit_server) != self.origin:
                raise UsageError("Workspace URL conflicts with --server-url")
        else:
            self.origin = _origin(
                explicit_server
                or os.environ.get("WORKFORCE_URL")
                or os.environ.get("WORKFORCE_SERVER_URL")
                or DEFAULT_SERVER
            )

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

    def list(self, *, processes=False, target=False):
        params = {"processes": "1"} if processes else {}
        if target:
            if self.exact_id is not None:
                params["id"] = self.exact_id
            elif self.target:
                params.update(id=self.target, path=os.path.abspath(self.target))
        result = self.request("GET", "/workspaces", params=params)
        if not isinstance(result.get("workspaces"), list):
            raise ClientError(f"Unexpected workspace list from {self.origin}")
        return result["workspaces"]

    def ensure_local_if_needed(self):
        try:
            self.list()
        except EndpointUnavailable:
            bind = _local_bind(self.origin)
            if bind is None:
                raise
            from workforce.server import start_server

            start_server(host=bind[0], port=bind[1], on_demand=True)
            self.list()

    def resolve(self, *, load=False, optional=False):
        if self.target is None:
            if optional:
                return None
            raise UsageError("Supply a workspace or set WORKFORCE_WORKSPACE")
        try:
            matches = self.list(target=True)
            if matches:
                return matches[0]
        except ClientError as error:
            if error.status != 404:
                raise
        if load and self.exact_id is None:
            try:
                return self.request("POST", "/workspace/register", json={
                    "path": os.path.abspath(self.target),
                    "reuse": True,
                })
            except ClientError as error:
                if error.status != 404:
                    raise
        if optional:
            return None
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
    client = WorkspaceClient(args.server_url, args.workspace or _default_workspace())
    client.ensure_local_if_needed()
    workspace = client.resolve(load=True, optional=args.workspace is None)
    url = client.workspace_url(workspace) if workspace else client.origin + "/"
    print(url)
    _launch_browser(url)


def _run(args):
    target = args.workspace or _default_workspace()
    if target is None:
        raise UsageError("Supply a workspace or set WORKFORCE_WORKSPACE")
    client = WorkspaceClient(args.server_url, target)
    direct = args.operation == "bare" and client.exact_id is None and _path_like(target)
    if args.output is not None and not direct:
        raise UsageError("-o requires direct execution of a workfile")
    if args.operation == "bare" and not direct and client.exact_id is None:
        client.exact_id = target
    client.ensure_local_if_needed()
    from workforce.run.client import Runner

    payload = _selection(args)
    if args.wrapper is not None:
        payload["wrapper"] = args.wrapper
    payload["environment"] = {
        name: value for name, value in os.environ.items()
        if re.fullmatch(r"[A-Z][A-Z0-9_]*", name)
    }
    if direct:
        payload["source"] = os.path.abspath(target)
        if args.output is not None:
            payload["output"] = os.path.abspath(args.output)
        return Runner(client).start(payload)
    workspace = client.resolve(load=args.operation != "bare")
    return Runner(client, workspace).start(payload)


def _selection(args):
    return {
        name: value
        for name, attr in (("nodes", "nodes"), ("group", "group"), ("until", "until"), ("from", "from_nodes"))
        if (value := getattr(args, attr, None)) is not None
    }


def _stop(args):
    client = WorkspaceClient(args.server_url, args.workspace or _default_workspace())
    workspace = client.resolve()
    result = client.workspace_request("POST", workspace, "/stop", json=_selection(args))
    for node in result["stopped_nodes"]:
        print(node)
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


def _graph_operation(args):
    import json

    client = WorkspaceClient(args.server_url, args.workspace or _default_workspace())
    client.ensure_local_if_needed()
    workspace = client.resolve(load=True)
    operation = args.operation
    path, fields, method = {
        "wrapper_cat": ("/get-graph", (), "GET"),
        "wrapper_edit": ("/edit-wrapper", ("wrapper",), "POST"),
        "node_add": ("/add-node", ("command", "node_id", "after", "x", "y"), "POST"),
        "node_command": ("/edit-node-command", ("node_id", "command"), "POST"),
        "node_name": ("/edit-node-label", ("node_id", "label"), "POST"),
        "node_status_edit": ("/edit-status", (), "POST"),
        "node_position": ("/edit-node-position", ("node_id", "x", "y"), "POST"),
        "node_ls": ("/list-nodes", (), "GET"),
        "node_status": ("/get-node-log", (), "GET"),
        "node_open": ("/open-node-workfiles", ("node_id",), "POST"),
        "node_clear": ("/remove-node-logs", ("node_ids",), "POST"),
        "node_rm": ("/remove-node", ("node_ids",), "POST"),
        "edge_ls": ("/list-edges", (), "GET"),
        "edge_add": ("/add-edge", ("source", "target", "edge_type"), "POST"),
        "edge_type": ("/edit-edge-type", ("edge_id", "edge_type"), "POST"),
        "edge_rm": ("/remove-edge", ("edge_id",), "POST"),
        "group_ls": ("/groups", (), "GET"),
        "group_add": ("/groups", ("group_id", "node_ids"), "POST"),
        "group_rm": ("/groups", (), "DELETE"),
    }[operation]
    data = {name: getattr(args, name) for name in fields}
    if operation == "node_status_edit":
        data = {"element_type": "node", "element_id": args.node_id, "value": args.status}
    if operation == "node_status":
        path += "/" + quote(args.node_id, safe="")
    elif operation == "group_rm":
        path += "/" + quote(args.group_id, safe="")
    result = client.workspace_request(method, workspace, path, **({"json": data} if method == "POST" else {}))
    if operation == "wrapper_cat":
        print(result["graph"]["wrapper"])
    elif operation == "node_open":
        for linked in result["workspaces"]:
            url = client.workspace_url(linked)
            print(url)
            _launch_browser(url)
    elif operation in {"node_add", "edge_add", "group_add"}:
        print(result[operation.replace("_add", "_id")])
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
    client = WorkspaceClient(args.server_url, args.workspace)
    workspace = client.resolve() if args.workspace else None
    workspaces = [workspace] if workspace else client.list()
    print(client.origin)
    print("WORKSPACE\tLINK\tWORKFILE")
    for entry in sorted(workspaces, key=lambda item: item["workspace_id"]):
        print(f'{entry["workspace_id"]}\t{entry["link_status"]}\t{entry["workfile_path"] or "-"}')


def _ps(args):
    target = args.workspace
    if args.operation == "space_ps":
        target = target or _default_workspace()
        if target is None:
            raise UsageError("Supply a workspace or set WORKFORCE_WORKSPACE")
    client = WorkspaceClient(args.server_url, target)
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
            raise UsageError("Use 'server load -r <list-file>' without a workfile, --name, or --autounload")
        directory = os.path.dirname(os.path.abspath(args.list_file))
        with open(args.list_file, encoding="utf-8") as handle:
            entries = [line.strip() for line in handle]
        paths = [os.path.join(directory, entry) for entry in entries if entry and not entry.startswith("#")]
    else:
        if not args.workfile:
            raise UsageError("Supply a workfile or use -r <list-file>")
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
    client = WorkspaceClient(args.server_url, args.workspace)
    client.workspace_request("DELETE", client.resolve())


def _new(args):
    client = WorkspaceClient(args.server_url)
    value = args.name_or_path
    payload = {"path": os.path.abspath(value)} if _path_like(value) else {"name": value}
    workspace = client.request("POST", "/workspace/new", json=payload)
    print(workspace["workspace_id"])


def _save(args):
    client = WorkspaceClient(args.server_url, args.workspace)
    client.workspace_request(
        "POST", client.resolve(), "/save-as", json={"new_path": os.path.abspath(args.workfile)}
    )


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
        selection.add_argument("--until", metavar="NODE_ID")
        selection.add_argument("--from", dest="from_nodes", nargs="+", metavar="NODE_ID")


def _run_arguments(parser, *, direct=False):
    parser.add_argument("workspace", nargs="?")
    _selection_arguments(parser)
    parser.add_argument("--wrapper", metavar="TEMPLATE")
    if direct:
        parser.add_argument("-o", "--output", metavar="WORKFILE")
    else:
        parser.set_defaults(output=None)


def _parser():
    parser = argparse.ArgumentParser(prog="workforce", description="Manage and run Workforce workspaces")
    parser.add_argument("--server-url", metavar="URL", help="select a Workforce server")
    parser.add_argument("-v", "--version", action="version", version=f"Workforce version {__version__}")
    commands = parser.add_subparsers(title="commands")

    def command(group, name, handler, help_text, aliases=(), operation=None):
        leaf = group.add_parser(name, aliases=aliases, help=help_text, description=help_text, allow_abbrev=False)
        leaf.set_defaults(handler=handler, operation=operation or name)
        return leaf

    command(commands, "open", _open, "Open a workspace or the server index").add_argument("workspace", nargs="?")
    command(commands, "status", _status, "Show registered workspaces and workfile links").add_argument("workspace", nargs="?")
    server = commands.add_parser("server", help="Manage what the server hosts and executes")
    admin = server.add_subparsers(dest="server_command", required=True)
    up = command(admin, "up", _up, "Start a local Workforce server", ["start"])
    up.add_argument("--foreground", action="store_true")
    up.add_argument("--host", metavar="ADDRESS", help="explicitly choose an address to bind")
    up.add_argument("--port", type=_port)
    command(admin, "down", _down, "Request shutdown", ["stop"])
    command(admin, "ps", _ps, "List queued and running nodes").add_argument("workspace", nargs="?")
    top = command(admin, "top", _ps, "Refresh the process list")
    top.add_argument("workspace", nargs="?")
    top.add_argument("-n", type=_interval, default=2.0, dest="interval", metavar="SECONDS")
    load = command(admin, "load", _load, "Register linked YAML workfiles")
    load.add_argument("workfile", nargs="?")
    load.add_argument("-r", dest="list_file", metavar="LIST_FILE")
    load.add_argument("--name", metavar="ID")
    load.add_argument("--autounload", action="store_true")
    command(admin, "unload", _unload, "Remove a workspace from the server").add_argument("workspace")

    space = commands.add_parser("space", help="Manage individual workspace contents and state")
    actions = space.add_subparsers(dest="space_command", required=True)
    command(actions, "ps", _ps, "List queued and running nodes in a workspace", operation="space_ps").add_argument(
        "workspace", nargs="?"
    )
    stop = command(actions, "stop", _stop, "Stop selected workspace subprocesses")
    stop.add_argument("workspace", nargs="?")
    _selection_arguments(stop, stop=True)
    for group in (commands, actions):
        _run_arguments(command(group, "run", _run, "Run a linked workspace"))
        command(group, "new", _new, "Create a workspace").add_argument("name_or_path")
        save = command(group, "save", _save, "Save and relink a workspace")
        save.add_argument("workspace")
        save.add_argument("workfile")

    convert = command(commands, "convert", _convert, "Convert a GraphML workfile to executable YAML")
    convert.add_argument("source")
    convert.add_argument("destination")

    def subgroup(group, name, help_text):
        return group.add_parser(name, help=help_text).add_subparsers(required=True)

    def graph_command(group, name, operation, help_text, *arguments):
        leaf = command(group, name, _graph_operation, help_text, operation=operation)
        leaf.add_argument("workspace")
        for argument in arguments:
            leaf.add_argument(argument)
        return leaf

    wrappers = subgroup(commands, "wrapper", "View and edit the graph wrapper")
    graph_command(wrappers, "cat", "wrapper_cat", "Show the graph wrapper")
    graph_command(wrappers, "edit", "wrapper_edit", "Set the graph wrapper", "wrapper")
    nodes = subgroup(commands, "node", "Create and edit graph nodes")
    add = graph_command(nodes, "add", "node_add", "Add a command node", "command")
    add.add_argument("--id", dest="node_id")
    add.add_argument("--after")
    add.add_argument("-x", type=float)
    add.add_argument("-y", type=float)
    node_edits = subgroup(nodes, "edit", "Edit a node")
    graph_command(node_edits, "status", "node_status_edit", "Change node status", "node_id", "status")
    graph_command(node_edits, "command", "node_command", "Change the command", "node_id", "command")
    graph_command(node_edits, "name", "node_name", "Change the display name", "node_id", "label")
    graph_command(node_edits, "position", "node_position", "Change the canvas position", "node_id", "x", "y")
    graph_command(nodes, "ls", "node_ls", "List nodes")
    for name in ("status", "open"):
        graph_command(nodes, name, f"node_{name}", f"{name.capitalize()} a node").add_argument(
            "--id", dest="node_id", required=True
        )
    for name in ("clear", "rm"):
        graph_command(nodes, name, f"node_{name}", f"{name.capitalize()} selected nodes").add_argument(
            "node_ids", nargs="+"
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
    add_group = graph_command(groups, "add", "group_add", "Create a group")
    add_group.add_argument("node_ids", nargs="+")
    add_group.add_argument("--id", dest="group_id")
    graph_command(groups, "ls", "group_ls", "List groups")
    graph_command(groups, "rm", "group_rm", "Remove a group", "group_id")
    return parser


def main(argv=None):
    parser = _parser()
    global_options = argparse.ArgumentParser(prog="workforce", add_help=False, allow_abbrev=False)
    global_options.add_argument("--server-url")
    options, remaining = global_options.parse_known_args(argv)
    if not remaining:
        parser.print_help()
        return 0
    try:
        first = remaining[0]
        if first in RETIRED_COMMANDS:
            raise UsageError(f"Use {RETIRED_COMMANDS[first]} in place of '{first}'")
        if first not in COMMANDS and not first.startswith("-"):
            bare = argparse.ArgumentParser(prog="workforce", allow_abbrev=False)
            _run_arguments(bare, direct=True)
            args = bare.parse_args(remaining)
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
