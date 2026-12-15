import socketio
import subprocess
import threading
import logging
import os
from urllib.parse import urlsplit

from workforce import utils

log = logging.getLogger(__name__)

class Runner:
	def __init__(self, base_url: str, workspace_id: str, workfile_path: str, wrapper: str | None = None):
		self.base_url = base_url
		self.workspace_id = workspace_id
		self.workfile_path = workfile_path
		self.workspace_room = f"ws:{workspace_id}"
		self.wrapper = wrapper
		self.run_id = None
		self.sio = socketio.Client(reconnection=False)
		self._event_lock = threading.Lock()
		self._pending_events = []
		self._complete = threading.Event()
		self._finished = threading.Event()
		self._setup_events()

	def _setup_events(self):
		@self.sio.event
		def disconnect(reason=None):
			self._finished.set()

		@self.sio.on("run_complete")
		def on_run_complete(data):
			self._receive("complete", data)

		@self.sio.on("node_ready")
		def on_node_ready(data):
			self._receive("ready", data)

	def _receive(self, event, data):
		with self._event_lock:
			if self.run_id is None:
				self._pending_events.append((event, data))
			else:
				self._handle_event(event, data)

	def _handle_event(self, event, data):
		if data.get("run_id") != self.run_id:
			return
		if event == "complete":
			self._complete.set()
			self._finished.set()
			return
		node_id, label = data.get("node_id"), data.get("label")
		if node_id and label is not None:
			threading.Thread(target=self.execute_node, args=(node_id, label), daemon=True).start()

	def set_node_status(self, node_id, status):
		"""Sends update to server to be processed by the graph worker queue."""
		try:
			payload = {
				"element_type": "node",
				"element_id": node_id,
				"value": status
			}
			if self.run_id:
				payload["run_id"] = self.run_id
			endpoint = "/edit-status"
			utils._post(self.base_url, endpoint, payload)
		except RuntimeError as e:
			log.error(f"Failed to set status {status} for {node_id}: {e}")

	def send_node_log(self, node_id, command, stdout, stderr, pid, error_code):
		"""Sends structured execution data to the server in one request.
		
		Args:
			node_id: The node ID
			command: The command that was executed (string)
			stdout: Standard output from command (string)
			stderr: Standard error from command (string)
			pid: Process ID (int)
			error_code: Exit code (int or None)
		"""
		try:
			endpoint = "/save-node-log"
			utils._post(self.base_url, endpoint, {
				"node_id": node_id,
				"command": str(command) if command else "",
				"stdout": str(stdout) if stdout else "",
				"stderr": str(stderr) if stderr else "",
				"pid": str(pid) if pid else "",
				"error_code": str(error_code) if error_code is not None else ""
			})
		except RuntimeError as e:
			log.error(f"Failed to send log for {node_id}: {e}")

	def execute_node(self, node_id, label):
		"""Execute a single node: set running, run command, set ran/fail."""
		log.info(f"--> Executing node: {label} ({node_id})")
		try:
			self.set_node_status(node_id, "running")

			wrapper = self.wrapper if self.wrapper is not None else "{}"

			if "{}" in wrapper:
				command = wrapper.replace("{}", utils.shell_quote_multiline(label))
			else:
				command = f"{wrapper} {utils.shell_quote_multiline(label)}"

			if not command.strip():
				log.info(f"--> Empty command for {node_id}, marking done.")
				self.send_node_log(node_id, command, "", "", "", None)
				self.set_node_status(node_id, "ran")
				return

			log.debug(f"Executing command: {command}")
			process = subprocess.Popen(
				command,
				shell=True,
				stdout=subprocess.PIPE,
				stderr=subprocess.PIPE,
				text=True
			)
			
			# Send PID to server immediately while process is running
			log.info(f"Process {node_id} started with PID {process.pid}")
			self.send_node_log(node_id, command, "", "", process.pid, "")
			
			stdout, stderr = process.communicate()

			# Send final structured execution data with exit code
			self.send_node_log(node_id, command, stdout, stderr, process.pid, process.returncode)

			if process.returncode == 0:
				log.info(f"--> Node {node_id} completed successfully")
				self.set_node_status(node_id, "ran")
			else:
				log.warning(f"!! Node {node_id} failed with exit code {process.returncode}")
				self.set_node_status(node_id, "fail")

		except Exception as e:
			error_log = f"[Runner internal error]\n{e}"
			self.send_node_log(node_id, "", "", error_log, "", None)
			log.error(f"!! Error executing {node_id}: {e}", exc_info=True)
			self.set_node_status(node_id, "fail")

	def start(self, initial_nodes=None):
		"""Join the room, submit the legacy run, and wait for its completion."""
		endpoint = urlsplit(self.base_url)
		server_url = f"{endpoint.scheme}://{endpoint.netloc}"
		try:
			self.sio.connect(server_url, transports=["websocket"], wait_timeout=10)
			joined = self.sio.call("join_room", {"room": self.workspace_room}, timeout=10)
			if joined is False:
				raise RuntimeError("Workspace is not loaded")
			response = utils._post(self.base_url, "/run", {
				"nodes": initial_nodes or [],
				"socketio_sid": self.sio.get_sid("/"),
				"wrapper": self.wrapper,
				"reservation": os.environ.get("WORKFORCE_RUN_RESERVATION"),
			})
			with self._event_lock:
				self.run_id = response.get("run_id")
				if self.wrapper is None:
					self.wrapper = response.get("wrapper", "{}")
				if not self.run_id:
					return
				for event, data in self._pending_events:
					self._handle_event(event, data)
				self._pending_events.clear()

			self._finished.wait()
			if not self._complete.is_set():
				raise RuntimeError("Runner disconnected before completion")
		except (socketio.exceptions.ConnectionError, socketio.exceptions.TimeoutError) as error:
			raise RuntimeError(f"Could not connect to runner endpoint {server_url}: {error}") from error
		finally:
			if self.sio.connected:
				self.sio.disconnect()
