# Workforce software architecture specification

Version 2.1 · Revised 15 December 2026

## 1. System overview

Workforce edits and executes workflows defined as directed graphs of shell commands. Workflows are executable YAML workfiles, may contain cycles, and can be edited and run by multiple clients connected to a live server.

The Workforce Server owns graph state, workspace management, scheduling, and shell execution. The React web editor and the CLI submit operations to the same server. Every web editor operation is available through the CLI. A request can run the full graph or a selected subgraph. A node can invoke another workfile as a shell command.

A server hosts multiple isolated workspaces. A workspace linked to a workfile uses the file’s resolved absolute path as its ID unless the caller supplies `--name`. Each direct execution of a workfile gets a separate, temporary workspace, including when the same file is open for editing.

### Deployment and trust model

Workforce supports a single user on one machine, multiple users on a shared login host, and clients on networked hosts. The server binds to `127.0.0.1:5049` by default. Network access requires an explicit choice of bind address. `WORKFORCE_URL` selects the endpoint the CLI connects to.

Anyone who can reach the endpoint can add or edit command nodes and execute them in any workspace. All subprocesses run under the server’s OS account, so every reachable client has that account’s execution permissions. Authentication and per-client OS identities are outside the architecture.

## 2. Architecture components

### 2.1 Workforce Server

The server uses Flask and Socket.IO. `workforce server up` starts it in the background, or in the foreground with `--foreground`. A run or `workforce open` can start a local server on demand. `workforce server down` requests shutdown at the configured endpoint. Only one server can listen on a given address and port. A persistent systemd service is planned.

An on-demand server stays up while runs or editing sessions are active and may exit once they finish. The workspace registry has no idle eviction while the server is running.

**Workspace registry.** The registry maps workspace IDs to `ServerContext` instances. Registration happens explicitly through `workforce open`, `workforce server load`, or `workforce space new`, and implicitly when a run needs a workspace. Opening a linked workspace reuses its existing registration. Explicitly loading a duplicate ID returns an error. A workspace can be removed through `workforce server unload`, eligible `--autounload` cleanup, or server shutdown. Temporary workspaces from direct execution are cleaned up after their execution and output finalization finish.

**Workspace context.** Each `ServerContext` owns its in-memory graph, mutation queue, serialized graph worker, event bus, output queue, client subscriptions, and subprocess and PID records. It also tracks the linked workfile and its link health when applicable. Contexts each own their mutable state.

**Workfile link health.** If a linked file is moved or deleted, the server detects the broken link on the next attempted write. The workspace stays usable in memory. The web editor shows a red indicator and `workforce status` reports the broken link. `workforce space save <workspace> <workfile>` saves and relinks it.

**REST API.** Workspace-scoped operations cover graph retrieval and editing, runs, wrappers, groups, status, output retrieval, and stop requests. A published OpenAPI specification describes the API. Mutations enter the owning workspace’s queue.

**Socket.IO and the output queue.** Clients join the workspace room `ws:<workspace_id>`. Each workspace’s output queue publishes execution events to all its matching subscribers. Node subscriptions filter status and output by node ID. Each subscriber gets its own copy of matching events, so one runner client’s reads cannot consume another client’s output. Run results are delivered to the caller awaiting that request. Connections are scoped to their workspace. After a disconnect, clients can reload current state through REST. The event stream has no replay.

**Graph worker.** The worker serializes graph mutations, wrapper changes, run registration, and subprocess results. It applies each change to the authoritative graph, evaluates scheduling, persists eligible state, and emits events. See Section 7 for subprocess concurrency.

### 2.2 Web editor

The editor uses React, TypeScript, React Flow, and Vite. Its index loads and unloads workfiles and opens workspace pages. Workspace pages support graph editing, live status and output, run controls, and the broken-link indicator. A JSON web bridge translates frontend actions into workspace-scoped REST calls. Socket.IO delivers live updates.

### 2.3 CLI

The CLI uses the same REST and Socket.IO interfaces as the web editor. Run commands block while the CLI subscribes to the selected nodes, prints results from the workspace output queue, and waits for the server’s result for that request. Commands and options are listed in Section 9.

| Variable | Meaning |
| --- | --- |
| `WORKFORCE_URL` | Server endpoint. Defaults to `http://127.0.0.1:5049`. |
| `WORKFORCE_WORKSPACE` | Default workspace path or ID when a command accepts an omitted workspace argument. |

## 3. Workfile format and persistence

### 3.1 Workfile

Workfiles use YAML and the `.wf` extension. With executable permissions and the `#!/usr/bin/env workforce` shebang, a workfile can be invoked directly. A conversion script migrates existing GraphML workfiles to YAML.

```yaml
#!/usr/bin/env workforce
name: species_correlation
wrapper: bash -c '{}'
nodes:
  filter:
    command: |
      tail -n +2 "$DATA" > filtered.tsv
    pos: {x: 100, y: 200}
  correlate:
    command: python correlate.py filtered.tsv "$OUT"
    pos: {x: 350, y: 200}
edges:
  e1:
    source: filter
    target: correlate
    type: blocking
groups:
  analysis: [filter, correlate]
```

The name defaults to the filename. Commands and canvas positions live in the same file and can be reviewed as YAML diffs. The format has no schema version field.

### 3.2 Nodes

A node is keyed by a unique ID, supplied with `--id` or generated by the server. It stores a shell command, canvas position, and status (`idle`, `ready`, `run`, `running`, `ran`, or `fail`). Its latest result can include `errcode`, `stdout`, and `stderr`. Editing its command clears its captured output. The PID lives in server memory for the lifetime of the subprocess.

### 3.3 Edges

Each directed edge has a unique ID, source, target, and type. A blocking edge is a prerequisite. A non-blocking edge can trigger a target once its enabled blocking prerequisites are satisfied. An edge’s `ready` flag is a pending activation. Flags are consumed at dispatch and scoped to the enabled edges of active selections. See Section 5 for activation and cycle rules.

### 3.4 Groups

Groups are named collections of nodes and the edges between those nodes. They can serve as run and stop targets. The planned editor interactions select a group’s nodes or assign the current selection to a group.

### 3.5 Wrappers and parameters

When the graph wrapper is omitted, Workforce passes the command to `bash -c` as a single argument, including multi-line commands. An explicit wrapper is a shell template whose `{}` placeholders are replaced verbatim. The wrapper author controls shell quoting. Wrappers can set the working directory, load an environment, or launch a container or batch scheduler.

A request may supply `--wrapper` as an outer template. The server substitutes the node command into the graph wrapper, then substitutes that result into the request wrapper. For example, `--wrapper 'cd /work && {}'` applies the requested working directory before running the graph’s wrapped command. Wrapper chaining is required. Both graph wrapper edits and the application of a request wrapper are ordered by the workspace mutation queue.

The CLI sends exported environment variables with names matching `[A-Z][A-Z0-9_]*`. Variables supplied inline before an invocation are included by the same rule. The server overlays the supplied values on the subprocess environment so the entire wrapper chain can read them. It passes values as environment entries and preserves spaces, quotes, and newlines in those values.

When a node is first enrolled for execution, the worker captures its effective wrapper and parameter values. An overlapping request joins the node’s existing execution with those settings. An execution already enrolled can therefore use different settings from newly enrolled nodes in the same request. Later wrapper edits apply to nodes enrolled after the edit.

### 3.6 Linked, detached, and output workfiles

**Linked workspaces.** The graph worker atomically rewrites the linked workfile after graph mutations and execution-state changes. It writes a temporary file, then renames it over the destination. A linked workspace treats in-memory state as authoritative. External file edits can be overwritten by the next server write. The workfile stores the latest node outputs with no size limit. Workforce has no undo, versioning, or stored run history.

**Direct execution.** `./workfile.wf` and `workforce <workfile-path>` load the workflow definition into a temporary detached workspace with fresh execution state. They leave the source workfile untouched. Use `workforce open <workfile>` to edit the linked workflow in the browser and run it there.

**Output workfile.** A direct invocation can specify `-o <path>`. The CLI converts `-o` to an output-path field in the request alongside the parameter environment, and the server exposes the path to the wrapper chain as `OUTPUT`. The server resolves symlinks when checking that the destination differs from the source, both at admission and before writing. On completion, it atomically writes the graph and the latest status, exit code, stdout, and stderr per node to the destination as YAML, with the Workforce shebang and executable permission. A failed run can still produce this snapshot. The server reports a write failure as an unsuccessful result for the caller. Without `-o`, the detached workspace holds its state in memory until cleanup.

```sh
DATA=results/species.tsv OUT=results/species_correlation.tsv \
  ./species_correlation.wf -o results/species_correlation_out.wf
```

Here `OUT` is a workflow parameter used by the command in Section 3.1. `OUTPUT` is the destination of the execution workfile. The CLI resolves relative source and output paths from its invocation directory before submitting them. The server interprets the paths on its filesystem, including when the client connects remotely. PIDs and active scheduling state are never restored from workfile output.

## 4. Execution lifecycle and client results

1. **Resolve the workspace.** The CLI connects to the server and starts a local server on demand. `workforce space run` uses a workspace ID or loads a linked workfile. A direct workfile invocation creates a detached workspace as described in Section 3.6.
2. **Register the request.** The graph worker resolves and validates the selected node set, enrols nodes and edges, and associates the caller’s result subscription before any dispatch. It keeps the selection and completion state in memory for the duration of the request. Workforce has no run IDs or stored run objects.
3. **Dispatch and monitor.** The engine launches runnable nodes with the captured wrapper and parameters, tracks their PIDs, captures stdout and stderr, and queues their results for the worker.
4. **Publish node results.** The worker sets the node to `ran` on exit code zero or `fail` on a nonzero exit. It records the latest output and publishes a node event with the node ID, stdout, stderr, and process exit code. Both success and failure produce output events. A runner client prints the node identifier and sends each stream to the corresponding CLI output stream.
5. **Propagate and settle.** The worker applies dependency activations and failure effects before checking whether a selection is finished. A node that can dispatch again as a result of those changes remains part of the active selection.
6. **Return the request result.** The server sends the caller its terminal result once the selected nodes are settled and any requested output workfile is finalized. The CLI exits zero if every selected node completed successfully or was already `ran` when accepted and remained successful. It exits nonzero for a rejected request, a selected node failure, a node skipped after upstream failure, a selection blocked without any remaining way to progress, or an output workfile write error. A later retry by another caller does not erase a failure observed by the first request. A failed branch does not prevent an independent selected branch from finishing before the result is sent.

A node can invoke `./child.wf`. The default subprocess working directory is the linked or source workfile’s parent directory when available, or the server’s working directory. The server provides its reachable endpoint to subprocesses through `WORKFORCE_URL` so the child CLI connects to the same server. The child runs in its own detached workspace and returns its terminal exit code. The server observes that code as the parent node’s subprocess result.

## 5. Scheduler and dependency semantics

### 5.1 Node states

| State | Meaning |
| --- | --- |
| `idle` | Available for enrolment. |
| `ready` | Enrolled and waiting for an entry point or dependency activation. |
| `run` | Dispatched and awaiting subprocess launch. |
| `running` | Subprocess active. |
| `ran` | The last execution succeeded. An enrolled node can be reactivated. |
| `fail` | The last execution failed, or a persisted running process was lost on restart. |

The normal path is `idle` → `ready` → `run` → `running` → `ran`. A nonzero exit leads to `fail`. A selected failed node can retry under Section 5.2.

### 5.2 Run boundaries, overlap, and starting nodes

Each request selects a node set `D`. An explicit `--nodes`, `--group`, or editor selection defines `D` directly. `--until X` includes `X` and its ancestors. `--from X Y` includes `X`, `Y`, and their descendants. With no selection, `D` is the whole graph. The induced subgraph contains every edge with both endpoints in `D`.

An accepted request enables the edges in its induced subgraph while the selection is active. The scheduler uses the union of those enabled edges. This allows shared nodes to connect overlapping selections while preserving the boundary of each accepted request. An edge with endpoints enrolled by separate requests remains disabled unless at least one active selection includes both endpoints. A node can have at most one active subprocess.

The worker checks existing states before changing them. Newly enrolled `idle` nodes become `ready`, and existing `ready`, `run`, and `running` nodes retain their state. The worker applies these start rules in order.

1. **Already active.** If the selection includes an existing `ready`, `run`, or `running` node, registration only enrols the additional work. It dispatches no additional starting nodes at registration. Enabled edges can carry completion into the added nodes. After processing completions and their resulting activations, if no further subprocess or queued dispatch can advance this selection, the worker applies the next applicable start rule to its deferred entry points. It does this before reporting that the selection is blocked.
2. **Retry.** If the selection included failed nodes at registration and is ready to start, retry the first still-failed nodes in dependency order. These are failed nodes with no other selected failed node upstream in the induced subgraph. A retry seed dispatches directly. Its selected downstream nodes return to `ready` if they have no pending dispatch or active subprocess. This includes previously completed descendants, which can then run again as dependencies are satisfied. A failure that occurs after registration is not automatically retried by that request.
3. **Fresh or partially complete.** In a wholly idle selection, dispatch the nodes with in-degree zero. Both edge types count toward in-degree. If some selected nodes were already `ran`, keep those nodes in `ran` and calculate starting-node in-degree among the newly ready nodes. For newly enrolled nodes, treat an enabled incoming blocking edge from a selected, previously successful node as satisfied once. This also applies when another prerequisite still has to finish. A previously successful node outside the selection supplies no initial activation.

If a selection has pending work but cannot start because it has neither a valid entry point nor existing active work that can advance it, reject it with a client error before committing enrolment. A selection consisting entirely of successful nodes can complete immediately. After admission, if work becomes blocked with no active subprocess, dispatch, or pending activation that can advance it through enabled edges, the server returns a nonzero result for the affected selection.

**Overlap example.** With `A → B → C` initially idle, the first request selects `A` and `B`. It enrols both and dispatches `A`. The next request selects `B` and `C`. It enrols `C`, joins the already ready `B`, and starts no new node. Completion of `A` enables `B` to dispatch, and completion of `B` can then trigger `C`. The first caller can finish when `A` and `B` settle. The second waits for `B` and `C`.

| Selection and initial state | Expected scheduling |
| --- | --- |
| `A → B → C`, with `A` already `ran` and `B` and `C` idle. | `B` dispatches, then its success activates `C`. `A` keeps its prior result. |
| `A → B → C`, with `A` and `C` failed and `B` previously successful. | `A` retries first. `B` and `C` return to `ready` and wait for upstream completion. |
| `A → B` exists, and two requests select only `A` and only `B`, respectively. | Both nodes can dispatch independently. Neither selection enables `A → B`. |

### 5.3 Dependency readiness and propagation

A successful node completion activates its enabled outgoing edges. A target can dispatch when it has an incoming activation and every enabled incoming blocking edge is satisfied. A non-blocking activation can trigger the target under the same blocking prerequisite rule. An edge flag is Boolean. Arrivals before a dispatch can coalesce. Dispatch consumes the target’s pending incoming activations. An activation that arrives during a subprocess is eligible for evaluation when that subprocess settles.

The scheduler evaluates enrolled targets in `ready` or `ran`. A target in `run` or `running` cannot dispatch a second subprocess concurrently. When a selection ends, edge flags whose edges no longer belong to any active selection are cleared.

### 5.4 Cycles and repeated triggers

A cyclic graph requires a usable entry point. A fresh selection consisting only of a closed cycle has no node with in-degree zero and returns a client error. One way to start a cycle is to select an entry node outside the cycle that sends a non-blocking activation to a cycle node whose blocking prerequisites can be satisfied. For example, `start → A → B → A` can use a non-blocking edge from `start` to `A` and a non-blocking feedback edge from `B` to `A`. Making the feedback edge blocking would leave `A` waiting for `B` at startup.

A successful node stays `ran` until a fresh activation dispatches it again or it is explicitly re-enrolled for retry. While the selection remains active, repeated activations can continue without an iteration limit. The workflow’s commands and dependencies, or a stop request, determine when the cycle ends.

### 5.5 Failure and stopping

On failure, the worker follows enabled edges and returns waiting downstream nodes to `idle`, clearing their pending activations and reporting them as skipped to affected callers. Independent branches continue. Downstream subprocesses that are already active retain their state until they finish or are stopped. A new request that selects failed nodes can retry them.

`workforce space stop` kills the running subprocesses for the selected nodes, a group, or the whole workspace. The resulting nonzero exits follow the same failure and result rules. Stopping uses the recorded PIDs. Graceful stopping and signal escalation are outside the design.

### 5.6 Execution limits

Eligible nodes can run concurrently. Workforce imposes no concurrency cap, per-node timeout, or iteration limit. The wrapper handles resource management, including SLURM submission, containers, and working directories. A wrapper waiting in an external queue remains `running` until its subprocess exits.

## 6. Communication and consistency

| Direction | Protocol | Purpose |
| --- | --- | --- |
| Web editor or CLI → server | HTTP REST | Workspace operations, graph edits, run and stop requests. |
| Server → web editor or CLI | Socket.IO | Workspace-scoped status, subscribed node output, and caller results. |
| Server → subprocess | Operating system process API | Launch the wrapped command with its environment. |
| Subprocess → server | Process monitoring and I/O | Report stdout, stderr, and exit code to the owning context. |

Client mutations travel from REST to the workspace queue, then to the graph worker, in-memory graph, and applicable workfile. Concurrent client edits are ordered by the queue. Execution results use the same queue. Workspace state and events are isolated from other workspaces.

## 7. Execution and concurrency model

Subprocess launch and monitoring do not block the workspace’s graph worker. Each subprocess belongs to one workspace and one node. The engine queues results with the subprocess identity so the worker can distinguish successive executions of the same node. A late result cannot update a deleted node or a replacement created with the same node ID.

## 8. Failure and recovery

- After a restart, the server does not adopt former subprocesses. Persisted `running` nodes are marked `fail` when their linked workfile is loaded. Active subscriptions, edge readiness, and enrolment are held in memory.
- A broken linked workfile leaves the workspace available in memory. Saving to a new path restores the link.
- A disconnected client can reload current graph state and results through REST. The workspace continues execution.
- Duplicate workspace or node IDs are rejected. A second server trying to bind the same address and port fails to start.

## 9. CLI reference

Workspace arguments accept a workfile path or a workspace ID. The server executes every run command. Bare `workforce` prints help. Use `workforce open` to open the browser and `workforce <workfile-path>` to execute a detached workfile.

### Server commands

Server commands manage what the server hosts and executes.

| Command | Behavior |
| --- | --- |
| `workforce server up [--foreground] [--host <address>] [--port <port>]` | Start the local server. |
| `workforce server down` | Request shutdown at `WORKFORCE_URL`. |
| `workforce server ps [<workspace>]` | List running nodes in one workspace or across the server. |
| `workforce server top <workspace> -n 2` | Refresh the running-node view every two seconds. |
| `workforce server load <workfile> [--name <id>] [--autounload]` | Register a linked workfile. `--autounload` requests cleanup on run completion. |
| `workforce server load -r <workfiles>` | Load workfiles listed in a file. |
| `workforce server unload <workspace>` | Remove the workspace from the registry. |

### Top-level commands

| Command | Behavior |
| --- | --- |
| `workforce status` | Show the endpoint and registered workspaces, including broken links. |
| `workforce open [<workspace>]` | Open a workspace in the browser, loading a linked workfile as needed. Use the index when there is no explicit or default workspace. |

### Space commands

Space commands manage individual workspace contents and state.

| Command | Behavior |
| --- | --- |
| `workforce space new <workspace>` | Create a blank workspace. A path also creates a linked workfile. Alias `workforce new`. |
| `workforce space save <workspace> <workfile>` | Save and relink a workspace. Alias `workforce save`. |
| `workforce space ps [<workspace>]` | List running nodes in the selected or default workspace. |

### Running and stopping

| Command or option | Behavior |
| --- | --- |
| `workforce space run <workspace>` | Run a registered workspace or load a linked workfile and run it. |
| `workforce <workspace-id>` | Run a registered workspace. |
| `./workfile.wf` or `workforce <workfile-path>` | Run a temporary detached workspace created from the workfile. |
| `--nodes n1 n2` | Select exactly these nodes. |
| `--group <group-id>` | Select the group’s nodes. |
| `--until n1` | Select `n1` and its ancestors. |
| `--from n1 n2` | Select `n1`, `n2`, and their descendants. |
| `--wrapper '<template>'` | Apply an outer wrapper template to the new execution. |
| `-o <path>` | Write the executable output workfile for a direct invocation. |
| `workforce space stop [<workspace>] [--nodes n1 n2 \| --group g1]` | Kill running subprocesses for the specified nodes or group, or all running nodes in the workspace when no filter is given. `--node` is an alias for `--nodes`. |

### Wrapper and graph operations

| Command | Behavior |
| --- | --- |
| `workforce wrapper cat <workspace>` | View the graph wrapper. |
| `workforce wrapper edit <workspace> '<template>'` | Change the graph wrapper through the mutation queue. |
| `workforce node add <workspace> <cmd> [--id ID] [--after ID] -x X -y Y` | Add a node and print its ID. `--after` draws an edge from an existing node and defaults to a horizontal offset of 100. |
| `workforce node edit status <workspace> <id> <status>` | Change node status. |
| `workforce node edit command <workspace> <id> <cmd>` | Change a node command and clear its output. |
| `workforce node edit name <workspace> <id> <name>` | Set the display name while preserving the node ID. |
| `workforce node ls <workspace>` | List nodes and IDs. |
| `workforce node status --id <id> <workspace>` | Show node and edge details, including output. |
| `workforce node clear <workspace> <id>...` | Clear the specified nodes’ captured output. |
| `workforce node rm <workspace> <id>...` | Remove nodes and their incident edges and group memberships. |
| `workforce node open <workspace> --id <id>` | Open `.wf` files referenced in the node command through the linked workspace flow. |
| `workforce edge add <workspace> <src> <tgt> [--blocking \| --nonblocking]` | Add an edge. Defaults to blocking. |
| `workforce edge edit type <workspace> <id> --blocking \| --nonblocking` | Change an edge’s type. |
| `workforce edge ls <workspace>` | List edges and IDs. |
| `workforce group add <workspace> <node-id>... [--id <group-id>]` | Create a group containing the nodes and their interconnecting edges. |
| `workforce group ls <workspace>` | List groups. |
| `workforce group rm <workspace> <group-id>` | Remove a group. |

## 10. Web editor interaction reference

| Interaction | Action |
| --- | --- |
| Index page | Load, open, or unload linked workspaces. |
| Double-click a node | Edit its command. |
| Double-click empty canvas | Add a node. |
| Drag from source handle to target handle | Draw a blocking edge. |
| Shift + right-click drag | Draw a non-blocking edge. |
| Double-click or right-click an edge | Change its type. |
| `r` | Run the selected subgraph, or the whole graph when nothing is selected. |
| `s` | Stop running subprocesses for the selected nodes, or all running subprocesses in the workspace when nothing is selected. |
| `d` | Delete selected nodes. |
| `w` | Edit the graph wrapper. |
| `e` | Edit the selected node. |
| `c` | Set selected nodes to `idle`, or all nodes when none are selected. |
| `o` | Open `.wf` files referenced in the selected node’s command. |
| Click a group | Select its nodes. Planned. |
| Assign selected nodes to a group | Add them to a named group. Planned. |
| Log shortcut | View a node’s PID, exit code, stdout, and stderr. |

## 11. Architectural constraints

- The server owns graph state and subprocess execution. The web editor and CLI use REST and Socket.IO.
- Each workspace has a serialized mutation worker, isolated state, and an output queue shared by its subscribers.
- YAML is the durable storage. Linked writes and explicit output workfiles use atomic replacement. Direct execution leaves its source untouched.
- Execution state uses node and edge states plus temporary selection and subscription state. PIDs and active selections live only in memory.
- Full and partial selections use induced subgraphs. Overlapping requests share enrolled nodes through enabled edges. Cycles and repeated triggers are supported.
- Every web operation is available from the CLI. The server listens on localhost by default.

## 12. Architecture diagram requirements

Use a left-to-right landscape composition showing users, web editor and CLI, Workforce Server, and shell subprocesses. Place YAML workfiles below the server and connect them to their workspace contexts.

Show the React Flow editor and web bridge, the CLI’s on-demand startup, the REST API and Socket.IO layer, and the workspace registry. Show multiple `ServerContext` instances, each with a graph worker, mutation queue, output queue, and in-memory PID table. Show the enabled edge boundary of a full graph and a selected subgraph, a cycle with an entry node, and a node that invokes a nested workfile.

Distinguish a linked workfile with a broken-link indicator, a direct invocation that reads its source into memory, and a separate `-o` output workfile. Include live feedback to clients and a compact node-state legend.

| Visual | Meaning |
| --- | --- |
| Solid arrows | REST requests and responses. |
| Dashed arrows | Socket.IO events. |
| Distinct execution color | Server-launched subprocesses. |
| Separate colored containers | Workspace isolation. |
| File icons | YAML workfiles. |
| Numbered arrows | Execution lifecycle. |

## 13. Architecture exclusions

- Cloud-distributed microservices, a database server, GraphML storage, and a separate runner or external execution service.
- Client-owned graph mutations or client writes to workfiles.
- Shared mutable graph state across workspaces.
- Run IDs, stored run objects, and dependency propagation on edges outside all active selections.
- A DAG-only scheduler or subprocess execution that blocks the graph mutation worker.
- Server authentication, execution limits, and timeouts.

## 14. Changes from the previous specifications

Version 2.0 introduced executable YAML workfiles, workspace-local scheduling, on-demand server startup, node states in place of durable run records, nested workflows, and in-memory PID tracking.

Version 2.1 specifies the endpoint trust model, merged subgraph enrolment, start and retry rules, cyclic entry points, workspace output delivery, and terminal CLI results. It also separates linked editing from detached execution and defines environment forwarding, wrapper chaining, and the `-o` output contract.

## 15. Implementation defaults

1. A linked `--autounload` workspace is eligible for cleanup after either execution outcome, once work and subscribers have drained.
2. On reload, persisted `ready` and `run` nodes become `idle`.
3. Group IDs are unique per workspace, and a node can belong to multiple groups. Each directed node pair has at most one edge.
4. Node display names are optional and independent of node IDs.
5. The worker applies valid live edits in queue order. A selection keeps its admitted node identities and uses the updated edges between them. Retyping an edge preserves its pending activation. New edges begin without an activation, and removing an edge clears its flag. Removing an enrolled node marks affected requests unsuccessful while independent branches continue. The server reaps any active subprocess for the deleted node and discards its late result.
