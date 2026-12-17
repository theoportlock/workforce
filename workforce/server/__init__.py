import json
import os
import signal
import subprocess
import urllib.request
import urllib.error
import time
import socket
import sys
import logging
import threading
import shutil
from logging.handlers import RotatingFileHandler

import platformdirs
from flask import Flask
from flask_socketio import SocketIO
from workforce import utils

# Rename to avoid conflict with local queue.py
import queue as std_queue

# Relative imports to the server package modules
from .context import ServerContext
from .queue import start_graph_worker
from . import routes as server_routes
from . import sockets as server_sockets

log = logging.getLogger(__name__)

# Global app and socketio instances (single server process)
_app = None
_socketio = None
_contexts: dict[str, ServerContext] = {}
_contexts_lock = threading.RLock()
_bind_host: str | None = None
_bind_port: int | None = None
_log_configured = False


def _setup_logging(log_dir: str | None = None):
    """Configure rotating file logging for server, Flask, and SocketIO."""
    global _log_configured
    if _log_configured:
        return

    log_path = utils.log_file_path(log_dir)
    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    handler = RotatingFileHandler(log_path, maxBytes=10 * 1024 * 1024, backupCount=5)
    handler.setFormatter(formatter)
    handler.setLevel(logging.INFO)

    root = logging.getLogger()
    root.setLevel(logging.INFO)

    # Avoid duplicate handlers if re-imported
    existing_paths = [getattr(h, "baseFilename", None) for h in root.handlers]
    if log_path not in existing_paths:
        root.addHandler(handler)

    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    logging.getLogger("werkzeug.serving").setLevel(logging.CRITICAL)
    _log_configured = True


def _pid_file() -> str:
    return utils.pid_file_path()


def _lock_file() -> str:
    return utils.lock_file_path()


def _write_pid_file(host: str, port: int, pid: int):
    path = _pid_file()
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"{host}:{port}\n{pid}\n")


def _read_pid_file() -> tuple[str, int, int] | None:
    return utils._read_pid_file()


def _pid_alive(pid: int) -> bool:
    return utils._pid_alive(pid)


def _acquire_lock() -> bool:
    """Acquire start lock to avoid racing starts. Returns True if lock acquired.

    Cleans up stale lock files older than 30 seconds before attempting to acquire.
    """
    path = _lock_file()

    # Clean up stale lock file (older than 30 seconds)
    if os.path.exists(path):
        try:
            mtime = os.path.getmtime(path)
            if time.time() - mtime > 30:
                os.remove(path)
        except (OSError, IOError):
            pass

    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.close(fd)
        return True
    except FileExistsError:
        return False


def _release_lock():
    try:
        os.remove(_lock_file())
    except OSError:
        pass


def get_app():
    """Lazy initialization of Flask app."""
    global _app, _socketio
    if _app is None:
        _app = Flask(__name__)
        _socketio = SocketIO(
            _app,
            cors_allowed_origins="*",
            async_mode="threading",
            ping_interval=30,
            ping_timeout=90,
        )

        # Clean up old caches to prevent unbounded disk growth
        _cycle_workspace_caches()

        # Register route handlers with the shared app
        server_routes.register_routes(_app)

        # Register socket handlers
        server_sockets.register_socket_handlers(_socketio)

    return _app, _socketio


def get_bind_info() -> tuple[str | None, int | None]:
    """Return the host and port the server believes it is bound to."""
    return _bind_host, _bind_port


def get_or_create_context(
    workspace_id: str, workfile_path: str | None, *, graph=None, autounload=False, source_path=None
) -> ServerContext:
    """Publish an initialized workspace and start its worker exactly once."""
    from workforce import edit

    with _contexts_lock:
        if workspace_id in _contexts:
            return _contexts[workspace_id]
        if graph is None:
            graph = edit.load_graph(workfile_path)

        from workforce.workfile import RESULT_FIELDS

        for _, attrs in graph.nodes(data=True):
            status = attrs.get("status") or "idle"
            if source_path is not None:
                status = "idle"
                for field in RESULT_FIELDS:
                    attrs.pop(field, None)
            elif status == "running":
                status = "fail"
            elif status in ("ready", "run"):
                status = "idle"
            attrs["status"] = status

        _, socketio = get_app()
        ctx = ServerContext(
            workspace_id=workspace_id,
            workfile_path=workfile_path,
            mod_queue=std_queue.Queue(),
            socketio=socketio,
            cached_graph=graph,
            autounload=autounload,
            source_path=source_path,
        )
        start_graph_worker(ctx)
        _contexts[workspace_id] = ctx
        return ctx


def destroy_context(workspace_id: str, *, expected=None):
    """Close the worker and remove this registration, even if the ID is later reused."""
    ctx = expected if expected is not None else get_context(workspace_id)
    if ctx is None:
        return
    with ctx.state_lock, ctx.submission_lock, _contexts_lock:
        if expected is not None:
            workspace_id = ctx.workspace_id
        if _contexts.get(workspace_id) is not ctx:
            return
        ctx.closing = True
        for process in ctx.scheduler.processes:
            try:
                process.stop()
            except OSError:
                log.warning("Could not stop process for %s", ctx.workspace_id, exc_info=True)
        ctx.socketio.close_room(f"ws:{ctx.subscription_id}", namespace="/")
        del _contexts[workspace_id]
        ctx.mod_queue.put(None)
        ctx.output_queue.put(None)


def _cache_root() -> str:
    if os.environ.get("WORKFORCE_RUNTIME_DIR"):
        return os.path.join(utils.runtime_dir(), "cache")
    return platformdirs.user_cache_dir("workforce")


def _cycle_workspace_caches(max_cache_size_mb: int = 500, max_age_days: int = 7):
    """Remove expired caches, then evict the oldest until under the size limit."""
    root = _cache_root()
    if not os.path.exists(root):
        return

    try:
        entries = []
        now = time.time()
        for name in os.listdir(root):
            path = os.path.join(root, name)
            if os.path.isdir(path):
                try:
                    size = sum(
                        os.path.getsize(os.path.join(directory, filename))
                        for directory, _, filenames in os.walk(path)
                        for filename in filenames
                    )
                    entries.append((os.path.getmtime(path), size, path))
                except OSError:
                    pass

        total_size = sum(size for _, size, _ in entries)
        max_size = max_cache_size_mb * 1024 * 1024
        for mtime, size, path in sorted(entries, key=lambda entry: entry[0]):
            age = (now - mtime) / 86400
            if age > max_age_days:
                reason = f"old cache {os.path.basename(path)} (age: {age:.1f} days)"
            elif total_size > max_size:
                reason = f"cache {os.path.basename(path)} to stay under size limit ({size / 1024 / 1024:.1f} MB)"
            else:
                break
            try:
                shutil.rmtree(path, ignore_errors=True)
                log.info("Removed %s", reason)
                total_size -= size
            except Exception as error:
                log.warning("Failed to remove %s: %s", path, error)
    except Exception as error:
        log.warning("Error cycling workspace caches: %s", error)


def _clear_all_caches():
    """Remove all workspace caches. Used by manual stop_server()."""
    root = _cache_root()
    if not os.path.exists(root):
        return
    try:
        shutil.rmtree(root, ignore_errors=True)
        log.info("Cleared all workspace caches")
    except Exception as e:
        log.warning(f"Failed to clear workspace caches: {e}")


def get_context(workspace_id: str) -> ServerContext | None:
    """Retrieve existing context, do not create."""
    with _contexts_lock:
        return _contexts.get(workspace_id)


def is_port_in_use(port: int, host: str = "0.0.0.0") -> bool:
    """Check if a port is already in use on any interface."""
    with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
            return False  # Port is free
        except OSError:
            return True  # Port is in use


def _is_compatible_server(host: str, port: int) -> bool:
    """Check whether something listening on the port looks like a Workforce server."""
    probe = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
    url = f"{utils.http_origin(probe, port)}/workspaces"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=1) as resp:
            if resp.status != 200:
                return False
            data = json.load(resp)
            return "workspaces" in data
    except (urllib.error.URLError, urllib.error.HTTPError, ValueError, TimeoutError):
        return False


def start_server(
    background: bool = True,
    host: str = "127.0.0.1",
    port: int = 5049,
    log_dir: str | None = None,
    *,
    on_demand: bool = False,
):
    """Start a local server at the requested address and port."""

    log_dir = log_dir or os.environ.get("WORKFORCE_LOG_DIR")
    skip_lock = os.environ.get("WORKFORCE_SKIP_LOCK", "0") in ("1", "true", "True")
    pid_info = _read_pid_file()

    if pid_info:
        existing_host, existing_port, existing_pid = pid_info
        if _pid_alive(existing_pid) and _is_compatible_server(existing_host, existing_port):
            if port != existing_port:
                raise RuntimeError(f"A local Workforce server is already running on port {existing_port}")
            print(
                f"Server already running on http://{existing_host}:{existing_port} (pid {existing_pid})"
            )
            return
        utils._remove_pid_file()

    lock_acquired = True if skip_lock else _acquire_lock()
    if not lock_acquired:
        if on_demand:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if _is_compatible_server(host, port):
                    return
                time.sleep(0.1)
        raise RuntimeError(
            "Another server start is in progress or server already running"
        )

    if background:
        try:
            _launch_background_server(host, port, log_dir, on_demand=on_demand)
        finally:
            _release_lock()
        return

    from werkzeug.serving import make_server

    app = None
    global _bind_host, _bind_port
    _bind_host, _bind_port = host, port

    listener = None
    old_signal_handler = None
    listener_stopped = threading.Event()

    def terminate(_signum, _frame):
        raise KeyboardInterrupt

    try:
        _setup_logging(log_dir)
        app, socketio = get_app()
        listener = make_server(host, port, app, threaded=True)
        app.config["WORKFORCE_SHUTDOWN"] = listener.shutdown
        _write_pid_file(host, port, os.getpid())
        if threading.current_thread() is threading.main_thread():
            old_signal_handler = signal.signal(signal.SIGTERM, terminate)
        if on_demand:
            app.config["WORKFORCE_LAST_REQUEST"] = time.monotonic()
            _watch_idle_server(app, listener, socketio, listener_stopped)
        log.info("Starting Workforce server on %s", utils.http_origin(host, port))
        listener.serve_forever()
    except KeyboardInterrupt:
        log.info("Server interrupted")
    finally:
        listener_stopped.set()
        if old_signal_handler is not None:
            signal.signal(signal.SIGTERM, old_signal_handler)
        if app is not None:
            app.config.pop("WORKFORCE_SHUTDOWN", None)
            app.config.pop("WORKFORCE_LAST_REQUEST", None)
        if listener is not None:
            listener.server_close()
        for ctx in server_routes.workspaces.contexts():
            destroy_context(ctx.workspace_id, expected=ctx)
            if ctx.worker_thread is not None:
                ctx.worker_thread.join(timeout=2)
        pid_info = _read_pid_file()
        if pid_info is not None and pid_info[2] == os.getpid():
            os.unlink(_pid_file())
        _release_lock()


def _watch_idle_server(app, listener, socketio, stopped):
    def watch():
        idle_since = time.monotonic()
        while not stopped.wait(1):
            busy = bool(socketio.server.eio.sockets)
            for ctx in server_routes.workspaces.contexts():
                with ctx.state_lock:
                    busy |= ctx.active() or bool(ctx.subscribers) or not ctx.mod_queue.empty()
            if busy:
                idle_since = time.monotonic()
            elif time.monotonic() - max(idle_since, app.config.get("WORKFORCE_LAST_REQUEST", 0)) >= 10:
                listener.shutdown()
                return

    threading.Thread(target=watch, daemon=True, name="workforce-idle-monitor").start()


def _launch_background_server(host, port, log_dir, *, on_demand=False):
    endpoint = utils.http_origin(host, port)
    if _is_compatible_server(host, port):
        print(f"Server already running on {endpoint}")
        return
    if is_port_in_use(port, host=host):
        raise RuntimeError(f"Port {port} on {host} is already in use")

    env = os.environ.copy()
    env["WORKFORCE_SKIP_LOCK"] = "1"
    package_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    pythonpath = env.get("PYTHONPATH", "")
    if package_root not in pythonpath.split(os.pathsep):
        env["PYTHONPATH"] = os.pathsep.join(filter(None, (package_root, pythonpath)))

    command = [sys.executable, "-m", "workforce.server", "--host", host, "--port", str(port)]
    if log_dir:
        command.extend(("--log-dir", log_dir))
    if on_demand:
        command.append("--on-demand")
    print(f"Starting background server on {endpoint}")
    process = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0,
        start_new_session=sys.platform != "win32",
    )
    ready = False
    try:
        deadline = time.monotonic() + 10
        while process.poll() is None and time.monotonic() < deadline:
            if _is_compatible_server(host, port):
                ready = True
                print(f"Server ready at {endpoint}")
                return
            time.sleep(0.2)
        raise RuntimeError(f"Background Workforce server failed to start at {endpoint}")
    finally:
        if not ready and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def stop_server():
    """Stop the server via PID file, clear caches, and preserve logs."""

    pid_info = _read_pid_file()
    if not pid_info:
        print("No server registered. Use 'wf server start' to launch a server.")
        _clear_all_caches()
        _release_lock()
        return

    host, port, pid = pid_info
    if not _pid_alive(pid):
        log.info("Server pid not alive; cleaning up artifacts")
        utils._remove_pid_file()
        _clear_all_caches()
        _release_lock()
        return

    try:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/PID", str(pid)],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            os.kill(pid, signal.SIGTERM)
        log.info(f"Sent termination signal to server pid {pid}")
    except Exception as e:
        log.warning(f"Failed to signal server pid {pid}: {e}")

    # Wait briefly for shutdown
    for _ in range(20):
        time.sleep(0.25)
        if not _pid_alive(pid):
            break

    if _pid_alive(pid):
        log.warning(f"Server pid {pid} is still alive after SIGTERM")
    else:
        log.info("Server stopped")

    utils._remove_pid_file()
    _release_lock()
    _clear_all_caches()


def list_servers(server_url: str | None = None):
    """List active workspace contexts with connection URLs."""
    if server_url:
        _, bind_port, base_url = utils._normalize_server_url(server_url)
        pid = 0
    else:
        pid_info = _read_pid_file()
        if not pid_info or not _pid_alive(pid_info[2]):
            if pid_info:
                utils._remove_pid_file()
            print("Server is not running.")
            print("Start the server with: wf server start")
            return
        host, port, pid = pid_info
        base_url = f"http://{host}:{port}"

    try:
        with urllib.request.urlopen(f"{base_url}/workspaces", timeout=2) as response:
            data = json.load(response)
        workspaces = data.get("workspaces", [])
        access = {"": base_url}
        warn_local = False
        if not server_url:
            bind = data.get("server", {})
            bind_host, bind_port = bind.get("host") or host, int(bind.get("port") or port)
            lan_enabled = bind.get("lan_enabled", bind_host not in ("127.0.0.1", "localhost"))
            local_ip = _lan_address()
            bound_to_all = lan_enabled or bind_host in ("0.0.0.0", "::", "0:0:0:0:0:0:0:0")
            warn_local = not bound_to_all and bind_host in ("127.0.0.1", "localhost")
            if local_ip and bound_to_all:
                access = {
                    "Local": f"http://127.0.0.1:{bind_port}",
                    "LAN": f"http://{local_ip}:{bind_port}",
                }

        rule = "=" * 80
        identity = f"Workforce Server (pid {pid})" if pid > 0 else "Workforce Server"
        print(rule, f"{identity} on port {bind_port}", rule, sep="\n")
        if "" in access:
            print(f"\n📍 Access URL: {base_url}")
            if warn_local:
                print("   ⚠️  Server bound to localhost only (not accessible from LAN)")
                print("   To enable LAN access: wf server stop && wf server start --host 0.0.0.0")
        else:
            print("\n📍 Access URLs:")
            for label, url in access.items():
                print(f"  {label + ':':<10}{url}")

        if not workspaces:
            print("\n📂 No active workspaces")
            print("   Open a workflow with: wf web")
            return

        print(f"\n📂 Active Workspaces ({len(workspaces)}):")
        print("-" * 80)
        for workspace in workspaces:
            workspace_id = workspace["workspace_id"]
            clients = workspace.get("clients", {}) or {}
            web, runner = clients.get("web", 0), clients.get("runner", 0)
            print(f"\n  Workspace: {workspace_id}")
            print(f"  File:      {workspace['workfile_path']}")
            print(f"  Clients:   {web + runner} (Web: {web}, Runner: {runner})")
            suffix = f"/workspace/{workspace_id}"
            if "" in access:
                print(f"  URL:       {base_url}{suffix}")
            else:
                print("  URLs:")
                for label, url in access.items():
                    print(f"    {label + ':':<9}{url}{suffix}")
        print("\n" + rule)
    except Exception as error:
        print(f"Error communicating with server: {error}")


def _lan_address():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("8.8.8.8", 80))
            address = probe.getsockname()[0]
            if not address.startswith("127."):
                return address
    except OSError:
        return None


# CLI shims
def cmd_start(args):
    # Default to background mode, unless --foreground is specified
    foreground = getattr(args, "foreground", False)
    host = getattr(args, "host", "127.0.0.1")
    port = getattr(args, "port", 5000)
    log_dir = getattr(args, "log_dir", None)
    try:
        start_server(background=not foreground, host=host, port=port, log_dir=log_dir)
    except KeyboardInterrupt:
        # User interrupted or Windows file operation interrupted - server may have started
        pass


def cmd_stop(args):
    stop_server()


def cmd_list(args):
    list_servers(server_url=getattr(args, "server_url", None))
