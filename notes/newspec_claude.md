Workforce – Software Architecture Specification
Version 2.0 · Revised 10 December 2026
System: Workforce Description: Executable-workfile workflow editor and execution engine for pipelines of connected shell commands. Architecture style: Machine-wide server, started on demand, hosting isolated workflow workspaces with server-side execution.
1. System overview
Workforce creates and runs shell commands in the order defined by a directed graph. It sits alongside Make, Snakemake, Nextflow, Galaxy workflows, QIIME 2 plugin workflows and AnADMA2, and differs from them in three ways: workflows are plain-text executable files, graphs may contain cycles, and a live server lets several clients edit and run workflows at the same time.
A single machine-wide Workforce Server manages multiple workspaces. Each workspace is an independent workflow loaded from a YAML workfile (.wf). Its workspace ID is the resolved absolute path of the workfile (symlinks resolved), unless an explicit ID is assigned with --name.
The system has three primary components:
1.  Workforce Server: authoritative owner of workflow state, workspace management, mutation processing, scheduling and shell-command execution.
2.  Web Editor: React-based interface for visualising, editing and monitoring workflows.
3.  CLI: command-line interface to the same server. It starts the server when one is needed.
Design principles
• Server authority. Web and CLI clients never execute workflow commands or modify graph state themselves. They submit requests to the server.
• Feature parity. Every operation available in the web editor must be possible from the CLI.
• Executable workfiles. A workfile can be run directly (./workfile.wf) through a #!/usr/bin/env workforce shebang. A nested workflow is simply a workfile invocation inside another workfile’s node command.
• Multiuser. Multiple clients and users may edit and run the same or different workspaces concurrently.
• Full or subgraph runs. An execution covers the full graph or a subgraph.
• Server on demand. A short-lived run does not need to leave a server behind. A running server stays up while other runs or editing sessions are active. A systemd service that keeps a persistent server available from boot (for example for devices on a tailscale network) is planned.
Deployment and trust model
Workforce must work for a single user on one machine, for several users on a shared login node (for example NeSI), and on networked hosts. Authentication is out of scope. The server binds to localhost by default and network access requires explicit opt-in. Any client that can reach the server can trigger any workspace.
2. Architecture components
2.1 Workforce Server
Technology: Flask + Socket.IO Default address: 127.0.0.1:5049 (override with WORKFORCE_URL)
Server lifecycle
• Started explicitly with workforce server up (background) or workforce server up --foreground, or automatically by a run command when no server is reachable at the configured URL.
• Stopped with workforce server down, which sends a shutdown request to the server at the configured URL.
• Two servers cannot share a port. The intent is one active server per machine.
• Planned: a systemd service that starts a persistent server at boot.
Workspace Registry
• Maps workspace IDs to ServerContext instances.
• Registration is explicit (workforce space load, workforce space new) or implicit (running a workfile that is not yet loaded).
• Registering an ID that is already in use is an error.
• A workspace is removed only by an explicit unload (CLI or web index), by completion of an --autounload run, or by server shutdown. There is no idle eviction.
ServerContext
Each registered workspace has an isolated ServerContext that owns:
• The graph state, held in memory.
• A workspace-specific mutation queue and event bus.
• Client subscriptions (client ID → subscribed node set).
• A PID table for running subprocesses. PIDs live only in server memory and are never written to a workfile.
• A serialized graph worker thread.
• Execution and subprocess management for that workspace.
• The linked workfile path, if any, and a link-health flag.
Contexts must not share mutable graph state, mutation queues or subscription tables.
Workfile link health
If a linked workfile is moved or deleted, nothing happens until the next persist or change. The workspace is then flagged as having a broken link (a red indicator in the web editor and an error in workforce status). It remains in memory and fully usable. workforce space save <workspace> <workfile> relinks it.
Workspace REST API
Workspace-scoped operations for graph retrieval and editing, run requests, node and edge status updates, wrapper configuration, group management, output retrieval, process stop requests and workspace status. The API is described by a published OpenAPI specification. All graph mutations are routed through the relevant mutation queue.
Socket.IO Event Layer
• Clients join the room ws:<workspace_id>. Events are broadcast only to clients in the relevant workspace.
• Status changes, stdout, stderr and error codes are delivered per client, filtered to the node set that client subscribed to. A CLI client that selected specific nodes is subscribed only to those nodes. With no selection it is subscribed to all nodes.
• A dropped connection is simply a disconnect. There is no replay or resynchronisation protocol; a client reconnects and reloads state through REST.
Serialized graph worker and execution engine
The worker, one per ServerContext, processes graph mutations and coordinates execution:
1.  Consume queued mutations sequentially.
2.  Apply changes to the authoritative in-memory graph.
3.  Persist changes (Section 3.6).
4.  Emit domain events through the workspace event bus.
5.  Evaluate scheduling after each relevant state change.
6.  Launch shell commands as operating-system subprocesses.
7.  Monitor subprocesses and capture PID, exit code, stdout and stderr.
8.  Queue execution results as state changes processed by the same worker.
9.  Propagate successful completion along outgoing edges.
Subprocesses run independently of the worker and never block it. Subprocess completion returns as a queued mutation, so it cannot race with an edit or deletion of the same node.
2.2 Web Editor
Technology: React, TypeScript, React Flow, Vite.
• Index page: load and unload workfiles as workspaces and open a workspace page.
• Workspace page: a React Flow node and edge editor with live status, output and run controls (Section 10).
• Communication: HTTP REST through a JSON web bridge that translates frontend actions into workspace-scoped requests, and Socket.IO for live updates.
• Link indicator: a red indicator when a workspace’s workfile link is broken.
2.3 CLI
The CLI is a REST client of the server with full feature parity with the web editor. The command set is in Section 9.
Variable
Meaning
WORKFORCE_URL
Server address. Default 127.0.0.1:5049.
WORKFORCE_WORKSPACE
Default workspace (workfile path or workspace ID) when none is given.
If <workspace> is a workfile path that is not yet loaded, the CLI loads it first. Run commands block: the CLI subscribes to the nodes it selected (all nodes if none), streams their output and returns when those nodes have finished.
3. Workfile format and data model
3.1 Workfile
Workfiles are YAML with a .wf extension and may be executable through the shebang #!/usr/bin/env workforce. GraphML is no longer a supported format; a single conversion script migrates existing GraphML workfiles.
#!/usr/bin/env workforce
name: species_correlation      # defaults to the filename
wrapper: bash -c "{}"          # default; {} is replaced raw by the node command
nodes:
  filter:
    command: |
      tail -n +2 $DATA > filtered.tsv
    pos: {x: 100, y: 200}
  correlate:
    command: python correlate.py filtered.tsv $OUT
    pos: {x: 350, y: 200}
edges:
  e1:
    source: filter
    target: correlate
    type: blocking             # or nonblocking
groups:
  analysis: [filter, correlate]
Commands and positions live in the same file, and diffs behave as ordinary YAML diffs. There is no schema version field.
3.2 Nodes
Each node is a shell command, keyed by a unique ID, with:
• ID: user-chosen (--id) or generated. An ID already in use is an error.
• command: the shell command; may be multi-line.
• pos: canvas position.
• status: idle, ready, run, running, ran or fail (Section 5.1).
• errcode, stdout, stderr: captured results, stored in the workfile.
• PID: server memory only.
Editing a node’s command clears its captured output.
3.3 Edges
Edges are directed, keyed by a unique ID, with source, target, type and status.
• Blocking (default): a prerequisite. The target cannot run until all its in-run incoming blocking edges are ready.
• Non-blocking: can trigger the target without acting as an additional prerequisite.
• status: ready while activated by successful completion of the source within a run; absent otherwise.
The graph may contain cycles. It is not restricted to a DAG.
3.4 Groups
Groups are named collections of nodes, together with the edges interconnecting them. A group can be a target for run and stop commands. In the web editor, clicking a group selects its nodes, and selected nodes can be assigned to a group. (Not yet implemented.)
3.5 Wrapper, parameters and output workfiles
Wrapper. A graph-level template that wraps every node command. {} is replaced raw, with no quoting or escaping, and multi-line commands are supported. Because substitution is raw, a node command must be valid inside the wrapper (for example, double quotes inside the default bash -c "{}" need care). The wrapper is also where working directory, environment setup and containers are handled, for example cd ~/work; bash -c '{}' or docker run image bash -c "{}".
Parameters. Parameters are environment variables only, placed ahead of the wrapper in the subprocess environment:
DATA='results/species.tsv' OUT='results/species_correlation.tsv' ./species_correlation.wf -o results/species_correlation_out.wf
Output workfile. -o <path> writes the same workfile with run state attached (status, errcode, stdout, stderr per node), forming an executable log. The path may equal the source workfile. Without -o, an executable run leaves the file untouched and keeps run state in memory.
3.6 Persistence
• For a workspace linked to a workfile, every graph mutation and every node status change triggers an atomic rewrite (write temporary file, then rename) performed by the graph worker.
• External edits to a linked workfile are not detected and are overwritten by the next server write.
• stdout and stderr are stored in the workfile with no size limit. Keep outputs small, for example with tail in the wrapper.
• PIDs are never persisted.
• There is no run history, undo/redo or versioning. Only the latest state exists.
4. Execution lifecycle
Execution is coordinated and performed entirely by the server. There are no run IDs; a run is not a stored object (see Section 5).
1.  Run request. A user runs a workflow from the web editor, workforce space run, workforce <workspace> or ./workfile.wf.
2.  Workspace resolution. The CLI starts the server if none is reachable, then loads the workfile as a workspace if needed.
3.  Run registration. The server resolves the participating node set and enrols nodes (Section 5.2).
4.  Dispatch. Nodes moved to run are launched by the execution engine as subprocesses, with the wrapper applied and parameters in the environment. The node becomes running and its PID is recorded in memory.
5.  Monitoring. The server captures stdout, stderr and the exit code.
6.  Completion. Exit code 0 sets ran. Any non-zero exit sets fail.
7.  Persistence and broadcast. The state change is queued, persisted and delivered to subscribed clients.
8.  Propagation. After ran, outgoing edges are activated and targets are evaluated (Section 5.3).
9.  Completion for clients. A client’s run completes when none of its subscribed nodes is in ready, run or running.
Nested workfiles. A node command may invoke another workfile (./child.wf). The invoked CLI finds the running server, registers the child as its own workspace, runs it, and returns when its subscribed nodes finish. The parent node completes with the CLI’s exit status.
5. Scheduler and dependency semantics
5.1 Node states
State
Meaning
idle
Not participating in any active run.
ready
Enrolled in a run and waiting for prerequisites or a trigger.
run
Dispatched for execution (transient).
running
Subprocess active.
ran
Completed with exit code 0.
fail
Exited non-zero, or marked failed after a server restart.
Primary lifecycle: idle → ready → run → running → ran. Failure and retry: running → fail, then fail → run when a later run request includes the failed node. When an upstream node fails, enrolled downstream nodes return to idle.
Status on nodes replaces run IDs and allowed-node tracking.
5.2 Run boundary and enrolment
A run request defines a node set D:
• Nodes given by --nodes, --group, or the frontend selection.
• --until X: X and all its ancestors. --from X Y: X, Y and all their descendants.
• If nothing is defined or selected, D is the entire graph.
Only nodes in D participate, and only edges with both endpoints in D take part in propagation. Nodes and edges outside D must not influence scheduling. A node outside D that previously ran does not satisfy a prerequisite.
On registration, each node in D is handled by its current status:
Current status
Effect
idle
Becomes ready.
running
Unchanged; it keeps running.
ran
Unchanged.
fail
Becomes run (retry).
Starting nodes: if every node in D was idle, nodes with in-degree zero within D are moved to run. If D contains failed nodes, those are the starting nodes and the in-degree rule is not applied.
Because state lives on nodes and edges, several run requests can be active on one workspace and merge through these rules.
5.3 Dependency readiness and propagation
When a node completes with ran, each outgoing edge inside D is set to ready and an edge-status event is emitted. Each such change triggers a check of the target node (when it is enrolled):
• Blocking: the target becomes runnable when every incoming blocking edge from a node in D is ready.
• Non-blocking: a ready non-blocking edge triggers the target if no incoming blocking edge from D is still outstanding.
• When the target is dispatched, the activation flags on its incoming edges are consumed (cleared) and the target moves to run.
5.4 Cycles and repeated triggers
Workforce supports cyclic graphs and repeated activation. Activations are consumed on dispatch, and the node stays enrolled so later activations can trigger it again. There is no iteration limit, which suits continuous programs and loops. Commands and graph design provide the stopping condition, or the user stops the nodes (Section 5.6).
5.5 Failure
A non-zero exit sets the node to fail. The workspace output stream delivers the error code and stderr to subscribed clients. Enrolled downstream nodes return to idle. A retry is a new run request that includes the failed node.
5.6 Stopping
workforce space stop terminates the PIDs of the selected nodes, a group, or all running nodes in the workspace. There is no graceful stop, signal escalation or timeout. A killed node exits non-zero and is handled as a failure.
5.7 Limits
There are no server-enforced limits: no cap on concurrent subprocesses, no per-node timeout and no maximum iterations. Resource management (SLURM srun, containers, working directory) is the wrapper’s job. A wrapper that queues for a long time simply leaves the node running.
6. Communication architecture
Communication
Protocol
Purpose
Web Editor → Server
HTTP REST
Graph operations, edits and run requests
CLI → Server
HTTP REST
Workflow management and run requests
Web Editor ↔ Server
Socket.IO
Live graph, status and output updates
CLI ↔ Server
Socket.IO
Subscribed node output while a run blocks
Server → Subprocess
OS process execution
Launch wrapped shell commands
Subprocess → Server
Process monitoring, stdout, stderr
Execution results
Mutation consistency. All client-originated mutations follow Client → REST API → Workspace Mutation Queue → Graph Worker → in-memory graph → workfile. Concurrent edits from several browser tabs, or from the CLI and web together, are resolved by queue order. Execution state changes use the same queue.
Event isolation. Each workspace has the room ws:<workspace_id>. Clients subscribed to one workspace never receive another workspace’s events.
7. Execution and concurrency model
• Each workspace has its own ServerContext and graph worker; graph mutations are serialized within it.
• Subprocesses run independently of the worker, so mutation processing is never blocked.
• Any number of eligible nodes may run concurrently.
• Each subprocess is associated with its workspace and node ID, and its PID is held in the ServerContext.
• Process completion is reported back to the owning ServerContext as a queued state change.
• Workspace state is isolated from all other workspaces.
8. Failure and recovery
• Server restart or shutdown: subprocesses are not adopted. Nodes that were running are marked fail.
• Broken workfile link: flagged to clients (Section 2.1); the in-memory workspace continues.
• Client disconnect: no replay; the client reconnects and reloads through REST.
• Duplicate IDs: a request that reuses a workspace or node ID is rejected with an error.
• Port conflict: a second server on the same port fails to start.
9. CLI reference
Workspace arguments accept a workfile path or a workspace ID. <cmd> is a command string.
Server and status
Command
Description
workforce server up [--foreground]
Start the server in the background, or in the foreground.
workforce server down
Send a shutdown request to the server at WORKFORCE_URL.
workforce server ps [workspace]
List running nodes in the queue.
workforce server top <workspace> -n 2
Same as ps, refreshing.
workforce status
Show workspaces on the server and the URL.
Workspaces
Command
Description
workforce space load <workfile> [--name <id>] [--autounload]
Add a workfile to the server, optionally with its own ID. With --autounload, unload when the run finishes.
workforce space load -r <workfiles>
Load each workfile in a list, like pip install -r.
workforce space unload <workspace>
Remove the workspace from the server.
workforce space new <workspace>
Create a blank workspace. If a path, create a blank workfile then load it. Alias: workforce new.
workforce space save <workspace> <workfile>
Save and relink the workspace to that workfile. Alias: workforce save.
workforce space ps
List running nodes in the queue.
Running and stopping
Command
Description
workforce space run <workspace>
Run the workspace. Alias: workforce <workspace>.
... --nodes n1 n2
Run with the specific nodes as the set D.
... --group <groupid>
Run the nodes in a group.
... --until n1
Run from in-degree 0 to n1.
... --from n1 n2
Run from n1, n2 to out-degree 0.
... --wrapper '<wrapper>'
Run with a specific wrapper.
workforce space stop [--node n1 n2 | --group g1]
Kill the processes of those nodes or group, or all if none given.
Wrapper, nodes, edges and groups
Command
Description
workforce wrapper cat <workspace>
View the wrapper.
workforce wrapper edit <workspace> '<wrapper>'
Change the wrapper.
workforce node add <workspace> <cmd> [--id ID] [--after ID] -x X -y Y
Add a node and print its ID. --id must be unique. --after also draws an edge from that node (default offset +100 in x).
workforce node edit status <workspace> <id> <status>
Change node status.
workforce node edit command <workspace> <id> <cmd>
Change the command and clear the log.
workforce node edit name <workspace> <id> <name>
Change the node name.
workforce node ls <workspace>
List nodes and IDs.
workforce node status --id <id> <workspace>
Show node and edge information including logs.
workforce node open <workfile> --id <id>
Load every .wf referenced in the node’s command into the server.
workforce edge add <workspace> <src> <tgt> [--blocking | --nonblocking]
Add an edge (blocking by default).
workforce edge edit type <workspace> <id> --blocking | --nonblocking
Change the edge type.
workforce edge ls <workspace>
List edges and IDs.
workforce group add <workspace> <nodeIDs>
Add nodes (and their interconnecting edges) to a group.
workforce group ls <workspace>
List groups.
workforce group rm <workspace> <groupID>
Remove a group.
Running a workfile directly (./workfile.wf, or workforce <workspace>) behaves as workforce space run and starts a server if needed.
10. Web editor interaction reference
Interaction
Action
Index page
Load and unload workfiles as workspaces.
Double-click a node
Edit its command.
Double-click empty canvas
Add a node.
Drag from right (source) handle to left (target) handle
Draw a blocking edge.
Shift + right-click drag
Draw a non-blocking edge.
Double-click or right-click an edge
Change its type.
r
Run (from selected nodes, or the default selection if none).
d
Delete selected nodes.
w
Edit the wrapper.
e
Edit the selected node.
c
Clear the selected nodes’ log.
o
Open any .wf files referenced in the selected node’s command.
Click a group
Select the group’s nodes.
Assign selected nodes to a group
Add them to a named group.
Log shortcut
View a node’s PID, error code, stdout and stderr.
If no nodes are selected, a run uses failed nodes first and in-degree-zero nodes otherwise (Section 5.2).
11. Architectural constraints
1.  One machine-wide Workforce Server per port, managing multiple workspaces.
2.  Each workspace has an isolated ServerContext.
3.  The server is the authoritative owner of workflow state and executes all shell commands.
4.  Each workspace has a serialized graph mutation worker; all mutations pass through its queue.
5.  YAML workfiles are the durable storage. Writes are atomic.
6.  Web and CLI clients communicate only through the server REST API and Socket.IO.
7.  Real-time updates use workspace-isolated rooms.
8.  Subprocess execution must not block mutation processing.
9.  PIDs are held in server memory only.
10.  Node states are idle, ready, run, running, ran and fail. There are no run IDs.
11.  The scheduler supports blocking and non-blocking dependencies, cyclic graphs and repeated triggers.
12.  Runs may use the full graph or an induced subgraph, and the run boundary constrains propagation.
13.  Every web operation is available from the CLI.
14.  The server binds to localhost by default.
12. Architecture diagram requirements
Use a landscape, left-to-right composition: Users → Web Editor / CLI → Workforce Server (Scheduler + Execution Engine) → Shell Subprocesses. YAML workfiles sit below the server, connected to their ServerContexts.
Include:
• One prominent Workforce Server container with a Workspace Registry.
• Multiple separately coloured ServerContext containers, each with a serialized graph worker, mutation queue and in-memory PID table.
• A REST API and Socket.IO event layer, with a web bridge between the frontend and the REST API.
• A React Flow workflow canvas and a CLI client, with the CLI shown auto-starting the server.
• An integrated scheduler and execution engine.
• Server-launched shell subprocesses downstream of the server.
• Multiple YAML workfile icons, including an executable run with in-memory state and an -o output workfile.
• Live event feedback to the web editor, and a red broken-link indicator.
• A compact legend of node states: idle → ready → run → running → ran, plus fail.
• A cyclic workflow example.
• Explicit full-graph and subset-run boundaries.
• A nested workfile example (a node command invoking another workfile).
Visual
Meaning
Solid arrows
HTTP REST requests and responses
Dashed arrows
Socket.IO events
Distinct execution-coloured arrows
Server-launched subprocess execution
Separate coloured containers
Workspace isolation
File icons
YAML workfiles
Numbered arrows
Execution lifecycle
13. Explicit anti-requirements
The architecture must not depict:
• A cloud-distributed microservices system.
• A database server or GraphML replacing YAML workfile persistence.
• Direct web or CLI writes to workfiles.
• Clients mutating server-owned graph state directly.
• A single shared graph state across workspaces.
• A separate Runner Client or external execution service.
• Run IDs or stored run objects.
• A DAG-only workflow model.
• Dependency propagation outside a run’s induced subgraph.
• Subprocess execution blocking the graph mutation worker.
• Authentication, execution limits or timeouts as server features.
14. Changes from v1
• GraphML replaced by executable YAML workfiles with -o output workfiles.
• Server auto-started by run commands; planned systemd service; localhost-only by default.
• Run IDs and allowed-node tracking replaced by node states idle → ready → run → running → ran, with enrolment rules.
• PIDs moved out of the workfile into server memory.
• Failure now resets downstream nodes to idle; server restart marks running nodes fail.
• Added workspace naming, link health, groups, nested workfiles, per-client output subscriptions, no execution limits and a full CLI reference.
15. Open questions
1.  Run linkage. Is a workspace created by ./workfile.wf linked to the source file (so web edits during the run are written back) or detached and in memory only?
2.  Parameter forwarding. How does the CLI decide which environment variables to send to the server (all, a declared list, or only those given inline)? What happens when concurrent runs of one workspace carry different parameters?
3.  Wrapper override. Where is --wrapper stored without run objects, and does it affect other concurrent runs of the workspace?
4.  Shared machines. One server per machine runs subprocesses as the server’s OS user. Is that acceptable on a shared login node?
5.  Cycle state. After a node in a cycle completes, does it show ran until re-triggered or return to ready? From which statuses can an activation re-trigger it?
6.  Mixed enrolment. If D contains ran and idle nodes but no failed nodes, nothing starts under the current rule, because ran nodes do not re-activate their edges. Intended?
7.  Failure scope. Are branches not downstream of a failure unaffected? Are edge flags cleared on failure?
8.  Completion and exit codes. Is the quiescence rule in Section 4 correct, and does the CLI exit non-zero when any subscribed node fails (needed for nested workfiles)?
9.  Autounload. Does an autounloaded workspace stay if other clients are subscribed? What happens on error?
10.  Restart. Besides running, how should persisted ready and run states be treated on load?
11.  Selection semantics. Selected nodes now define the run boundary, replacing the v1 rule where they only chose start nodes in a full-graph run. Confirm.
12.  Groups. Can a node belong to several groups? Are group IDs unique per workspace?
13.  CLI consistency. Bare workforce appears as both help and open-web-app. server open and space load, -name and --name, and server ps and space ps overlap. node edit name needs clarifying against node ID.
