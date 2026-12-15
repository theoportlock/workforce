Scope and direction
The spec is built around GraphML and a machine-wide server. Is this the target architecture, or are you moving toward executable YAML workfiles (shebang, -o to write run state back, in-memory runs by default)? If both, does the server become optional?
Moving to YAML and in-memory runs. If there is an active server running then don't need to start

Should ./workfile.wf run with no server at all, or does every run go through the server? If both modes exist, which components are shared (scheduler, wrapper logic) and which are server-only?
./workfile.wf needs a server to be running to run as it will add the yaml to the server, make nodes ready and then run. If a server does not exist then it will try to start.

Who is the intended user: you alone on one machine, a lab sharing a login node (e.g. NeSI), or arbitrary users? That decides the answers on auth, isolation and multi-user behaviour below.
All of those cases should be supported. Don't worry about auth.

Should workfiles be able to execute other workfiles? If so, is a nested workfile a node type, a separate workspace, or a subgraph? The spec doesn't mention it.
yes. a nested workfile would just be a ./workfile.wf in another workfile.wf script.

What is the main reason for a persistent server over a short-lived process per run? Is it live editing, monitoring long runs, or sharing state between the web UI and CLI?
Don't need persistent server on a short-lived run. Live editing should keep the server running as well if there are other runs/edits going. Eventually I want to make a service to run a persistant server from boot for some devices on the network (eg through tailscale) to automatically have workforce available.

Server lifecycle and security
Who starts the server, and when? Does the CLI auto-spawn it, or is it a systemd or user service?
cli starts the server either explicitly or when a run is called if one is not running already. systemd eventually will be rolled out.

What happens if the port is already in use, or two servers start at once?
two servers can't share the same port. Ideally there would only be one active server per machine. 

What does the server bind to? A REST endpoint that executes arbitrary shell commands needs a stated answer on localhost-only, auth tokens, CSRF and CORS.
localhost-only by default, with explicit opt-in for network access

On a multi-user machine, whose permissions do subprocesses run under? Can one user's CLI trigger another user's workspace?
yes

When the server restarts, what happens to nodes that were running? Are orphaned subprocesses killed, adopted via PID, or marked fail?
ideally marked fail.

How do you handle PID reuse and stale PIDs stored in the file?
Actually i want to migrate from PIDs being in the file to them being in the workspace only (on server)

Should idle workspaces be evicted from memory or unregistered? When does a context get destroyed?
Only when I remove them from the server using the cli or index (or if the server shuts down).

Workspace identity
The workspace ID is derived from the absolute path. How should it behave with symlinks, case-insensitive filesystems, moved or renamed files, and the same file reached via different mounts?
Just the absolute path (resolved symlink). Also I want to implement a --name system in the workforce open command that can set it's own ID.

If a workfile is moved while the server holds a context for it, what should happen?
if a workfile is registered with a workspace then nothing until something changes, then ideally some notification (like a red light in web) to note that communication with the workfile is broken (workfile should still exist in memory).

How are workspaces registered? Is it implicit on first CLI call, or explicit?
both. if the workspace name ID is already registered then there is an error on request

Data model
Are node IDs user-chosen or generated? What are the uniqueness and character rules, and what happens on rename?
can be both. If the node ID is already registered then there is an error on request

How do groups fit in? Are they run targets, visual only, or both? The spec doesn't mention them.
I have not implemented them yet. I want a list of groups that are collections of nodes that I can call. visual is only when i click on the group in web then those nodes are selected. should also be able to assign selected nodes to group.

How are workfile parameters passed in (--input test.tsv as env vars prefixed to the wrapper)? How are they declared, validated and documented?
Those parameters should be defined as env variables only with -o flag being the output destination of the workfile (can be the same name). The output workfile is the workfile but with the outputs of each of the nodes (like an executable output log).

What is the exact wrapper contract? Is {} substituted raw or quoted? How do you handle multi-line commands, quoting and injection?
raw. supports multi-line.

Are stdout and stderr stored in the workfile? What are the size limits, and how do you stop log bloat and noisy git diffs?
yes. Just need to be disceplined with the outputs (such as having tail in the wrapper)

Is there a schema version field and a migration policy for workfiles?
Not yet. Possibly just a single script to convert graphml to yaml. I'm the only user right now.

What is the stable, canonical serialisation, for diffing and reproducibility? Do positions live in the same file as commands?
yes positions live in teh same file as  commands. diffs work normally as YAML.

Scheduler semantics
Define "ready" precisely. For a blocking edge, is it satisfied when the source has ran at least once, or in this run only?
I now want idle - ready (removes the need for run_ids) - run  - running - ran in the nodes. All incoming blocking edges need to be ran that are ready before the target node runs.

Is edge activation state per run or persistent? What resets it when a node reruns?
per run.

In a cycle, how does a join node with two blocking inputs behave on the second iteration? Do activations count, or are they consumed?
Answered above. activations are consumed but node remains ready.

What does non-blocking actually mean? If the target has no blocking prerequisites, does one non-blocking trigger start it? What if there are also blocking edges that aren't satisfied?
non-blocking edges will trigger the target node to run if there are no incoming blocking edges that are yet to complete.

When a node fails, what happens to its downstream nodes: they stay idle, the run aborts, or sibling branches continue? Is fail → run retry manual only, or can it be automatic with a count and backoff?
When a node fails, downstream nodes go back to idle. output stream from that workspace gives error code and err message.

What are the rules for stopping a run? Is there a graceful stop, a kill, and a distinction between stopping new work and killing running processes?
stop server command can either support selected nodes or all nodes. Just kills the PIDs.

How are stopping conditions for cycles enforced? Your spec leaves it to the commands. Should the server have a safety limit such as a max iterations or max total executions per run?
no max iterations. this is suitable for continuous programs (loops).

Can multiple runs be active in one workspace at once? What if a node is triggered while it is already running: queue, skip or reject?
yes. when a run is registered, all the nodes that are defined/selected are either convered to ready if idle or if they are already running, then the running nodes are still running. if there are failed nodes that are defined/selected, then they are ran. If there are ran nodes then they are unchanged. This supports multiple runs on the same workspace.

Does a node that is ran from an earlier run count as satisfying a blocking prerequisite in a subset run, or only nodes within the induced subgraph?
only nodes within the included subgraph.

Starting-node precedence picks failed nodes when none are selected. What if the failed nodes aren't zero in-degree, or if there are both failed nodes and fresh upstream nodes?
in-degree of zero is only for when all of the selected/defined nodes are idle.

Are execution limits global, per workspace or per run? How do you handle resource-aware execution (SLURM, srun, containers) when the wrapper itself queues for a long time?
no execution limits.

Execution details
What are the working directory and environment for each subprocess? Is it the workfile's directory, the server's, or configurable?
Defined in the wrapper for now (e.g. cd ~/work; bash -c '{}')

How is stdout/stderr captured and streamed? Is it line-buffered, size-capped or truncated? What about binary output?
output stream for each client. for the cli, if nodes are selected then only those that are are subscribed to.

How do you kill a node: process group, signal escalation, timeout? Is there a per-node timeout?
no

What exit-code semantics apply? Does non-zero always mean fail, and can nodes declare allowed codes?
non-zero means fail.

How do you ensure a subprocess completion callback can't race with a graph mutation that deletes or edits that node mid-run?
All in queues on the server.

Persistence and consistency
How often does the worker write to GraphML during a run? If every status or log chunk triggers an atomic rewrite, large graphs will be slow. Should logs be batched or stored separately?
every status triggers an atomic rewrite.

What happens if someone edits the .wf file externally while the server holds it? Do you use a file watcher, mtime or hash checks, or refuse?
gets overwritten by server.

Where does run history live? Does run_id persist, and can you view past runs or only the latest state?
Is there undo/redo, or any versioning of graph edits?
no run_ids. no undo/redo yet or versioning.

How are concurrent edits from two browser tabs, or the CLI and web together, resolved? Is it last-write-wins, or are there base-version checks and conflict responses?
All goes through modification queue.

API and events
Is there a defined event schema (names, payloads, ordering guarantees)? What do clients do after a disconnect: full resync, event replay or sequence numbers?
yes. just disconnect.

How are REST errors, idempotency and API versioning handled? Do you plan to publish an OpenAPI spec?
Do CLI calls block until a run finishes, stream events, or return immediately? How does the CLI expose log following?
queues. and yes on openAPI spec. CLI calls block using the client as it subscribes to the nodes that are selected (or all nodes if non selected by default).

