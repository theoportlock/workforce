"""Run each workspace's graph mutations and output delivery in FIFO order."""

import logging
import threading

log = logging.getLogger(__name__)


def start_graph_worker(ctx):
    def worker():
        from workforce.server import destroy_context

        while True:
            item = ctx.mod_queue.get()
            try:
                if item is None:
                    return
                operation, future = item
                with ctx.state_lock:
                    try:
                        if ctx.closing:
                            raise RuntimeError("Workspace has been unloaded")
                        result = operation()
                    except Exception as error:
                        if future is None:
                            log.exception("Workspace operation failed: %s", ctx.workspace_id)
                        else:
                            future.set_exception(error)
                    else:
                        if future is not None:
                            future.set_result(result)
                    with ctx.submission_lock:
                        if ctx.should_destroy():
                            destroy_context(ctx.workspace_id, expected=ctx)
            finally:
                ctx.mod_queue.task_done()

    def publish():
        while True:
            item = ctx.output_queue.get()
            try:
                if item is None:
                    return
                event, payload, room = item
                ctx.socketio.emit(event, payload, room=room)
            except Exception:
                log.exception("Could not deliver workspace event for %s", ctx.workspace_id)
            finally:
                ctx.output_queue.task_done()

    threading.Thread(target=publish, daemon=True, name=f"workforce-output-{ctx.workspace_id}").start()
    ctx.worker_thread = threading.Thread(target=worker, daemon=True, name=f"workforce-graph-{ctx.workspace_id}")
    ctx.worker_thread.start()
