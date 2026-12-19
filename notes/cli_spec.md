# Workforce CLI specification

This plan defines the CLI for Workforce. The browser and CLI use the same
workspace operations, and the server executes every workflow command.
[Workforce architecture specification](notes/newspec_claude.md)

## Entry points and workspace resolution

| Command | Behavior |
| --- | --- |
| `workforce` | Print help and exit. |
| `workforce open [<workspace>]` | Open the workspace in the browser, loading a linked workfile as needed. Open the server index if no workspace resolves. |
| `workforce space run [<workspace>]` | Run a registered workspace, or load a linked workfile and run it. `workforce run` is an alias. |
| `workforce <workspace-id> [<run-options>]` | Run an already registered workspace by ID. |
| `./workfile.wf [<run-options>] [-o <path>]` or `workforce <workfile-path> [<run-options>] [-o <path>]` | Execute the workfile in a fresh detached workspace and leave the source file untouched. |

`workforce open` and run commands can start a local server on demand when using
the implicit local default. For detached runs, `--name` takes precedence. With
`-o`, the default ID comes from the canonical server-side output path. Without
either option, the server generates a short temporary ID such as
`detached-8f2a91c4` and keeps results in memory until cleanup. Concurrent runs
get distinct IDs. The output snapshot preserves the YAML name. Bare workfile
execution accepts `.wf` paths and other recognizable YAML workfile paths, such
as `./Workfile`.
Subcommand names take precedence
over bare targets, and recognizable workfile paths select detached execution.
Use `workforce space run <workspace>` for a linked workspace identified by a file
path, an ID that resembles a file path, or a workspace URL. A bare target that
resolves to neither a subcommand, workfile path, nor workspace ID produces a
usage error.

`<workspace>` accepts a workfile path, a registered workspace ID, or a full
workspace URL. For linked operations, resolve a file by its canonical path on
the selected server and reuse its existing registration. `server load --name <id>`
assigns an explicit ID. Otherwise, the declared YAML name or a path-derived ID
identifies the workspace. For
commands that accept a default workspace, use `WORKFORCE_WORKSPACE`, its legacy
alias `WORKFORCE_WORKSESSION`, then `./Workfile` if present. Workspace commands
that require a target report an error when none resolves.

An explicit workspace URL identifies both the workspace and its server. A
conflicting `--server-url` is a usage error. For other targets, resolve the server
in this order.

1. `--server-url <url>`
2. `WORKFORCE_URL`
3. The legacy `WORKFORCE_SERVER_URL`
4. `http://127.0.0.1:5049`

If an explicitly selected endpoint is unavailable, report a connection error. The
server processes commands under its OS account, and endpoint reachability grants
access to execute commands in any workspace.

## Server and workspace commands

| Command | Behavior |
| --- | --- |
| `workforce server up [--foreground]` | Start the local server in the background by default. `server start` is an alias. |
| `workforce server down` | Request shutdown of the selected server. `server stop` is an alias. |
| `workforce status [<workspace>]` | Show the server URL and workspace status, including broken workfile links. With no resolved target, list loaded workspaces. |
| `workforce server ps [<workspace>]` | Show queued and running nodes by workspace and node ID. With no explicit target, show all loaded workspaces. |
| `workforce server top [<workspace>] [-n <seconds>]` | Refresh the same view as `server ps` at the given interval. |
| `workforce space ps [<workspace>]` | Show queued and running nodes for the resolved workspace. |
| `workforce space load <workfile> [--name <id>] [--autounload]` | Register a linked workfile and print its workspace ID. An explicit ID must be unique on that server. `--autounload` requests cleanup after execution. |
| `workforce space load -r <list-file>` | Load the workfiles listed in the file. Resolve relative entries from the directory containing the list. |
| `workforce space unload <workspace>` | Unload the workspace. Reject the request while it has active runs. |
| `workforce space new <name-or-path>` | Create an empty workspace. For a path, create the workfile and load it. `workforce new` is an alias. |
| `workforce space save <workspace> <workfile>` | Save the workspace to the workfile and link the workspace to that path. `workforce save` is an alias. |

`status`, both forms of `ps`, and `server top` are read-only CLI client commands.
They connect to the selected server without starting it, creating files, or
registering workspaces. If the server is unavailable or an explicitly selected
workspace is unloaded, report the error on stderr and exit nonzero.

The architecture leaves details of `--autounload` open, including how to handle
failed executions and workspaces with other active requests or subscribers.

## Run selection

```text
workforce space run [<workspace>] [--wrapper <template>]
workforce space run [<workspace>] --nodes <node-id>...
workforce space run [<workspace>] --group <group-id>
workforce space run [<workspace>] --from <node-id>... --until <node-id>...
```

These selectors also apply to direct invocations and bare workspace IDs. The
selection forms are mutually exclusive, with `--from` and `--until` forming one
selection that accepts either or both flags. Each node list must contain at least
one ID.

| Selection | Nodes included |
| --- | --- |
| No selector | The full graph. |
| `--nodes` | Exactly the listed nodes. |
| `--group` | Exactly the group's member nodes. |
| `--from` | The named starts and every node reachable downstream. |
| `--until` | The named ends and every node reachable upstream. |
| `--from` and `--until` | The intersection of the downstream set from `--from` and the upstream set from `--until`. Each set includes its named endpoints. |

Reachability follows directed edges of either type. For `A → B → C`, `--nodes B`
includes only `B`, `--from B` includes `B` and `C`, and `--until B` includes `A`
and `B`. `--from A --until B` includes `A` and `B`. `--from C --until A` is invalid.

The CLI validates selector syntax before submitting the request. The server
resolves and validates the selection against the authoritative graph in its
mutation queue. Missing arguments, conflicting selectors, unknown IDs, empty
selections, and incompatible boundaries produce a diagnostic on stderr and a
nonzero exit. With both boundary flags, every specified start and end must
participate in at least one start-to-end path. A node can be both a start and an
end, which permits a one-node selection. Errors identify the offending flag or
ID when applicable.

Each selection enables the edges of its induced subgraph. Overlapping selections
share enrolled nodes and can propagate completion along the enabled edges. For
`A → B → C`, concurrent selections `--nodes A B` and `--nodes B C` share `B`.
Its completion can advance `C`, and each caller receives a result for its own
selection.

The server chooses starting nodes based on their current states. In an entirely
idle selection, nodes with zero in-degree start first, counting both edge
types. The server rejects a selection consisting only of an idle closed cycle.
Include a usable entry point to start a cycle. To retry a failed node, submit a
new request that includes it. For example, `--nodes B` retries `B` in isolation,
while `--from B` includes the descendants that can also be re-enrolled.

## Parameters, wrappers, and output workfiles

Pass workflow parameters with `--NAME VALUE` or `--NAME=VALUE`, where names
match `[A-Z][A-Z0-9_]*`. The server overlays these parameters on its own
subprocess environment throughout the wrapper chain.

Use `--wrapper '<template>'` with any selection to add an outer wrapper. The
server inserts the node command into the graph wrapper, then inserts the result
in place of `{}` in the requested outer template. It captures the effective
wrapper and environment when a node is first enrolled. A concurrent request that
joins that node shares the captured settings.

An executable workfile with the `#!/usr/bin/env workforce` shebang uses the
detached entry point when invoked as `./workfile.wf`. Direct execution accepts
`-o <path>`. The CLI sends the output path as a request field, and the server
exposes it to the wrapper chain as `OUTPUT`. Once the
selection reaches a terminal state, the server atomically writes an executable
YAML snapshot with the graph and each node's latest status, exit code, stdout,
and stderr. Failed executions can produce a snapshot. The destination must
resolve to a different file from the source, including through symlinks.
Direct workfile runs resolve relative source and output paths from the invoking
directory when using the implicit local server or when launched by a node on
the selected server. For other direct runs, the server resolves both paths from
its working directory. Linked runs resolve relative output paths from the
server's working directory. With no `-o`, execution results stay in memory until
the detached workspace is released.

```sh
./species_correlation.wf --DATA results/species.tsv \
  --OUT results/species_correlation.tsv -o results/species_correlation_out.wf
```

Here `OUT` is a parameter the workflow can use for its TSV output. `OUTPUT` is
the server's destination for the executable workfile snapshot.

## Run lifetime and cancellation

Run commands block while subscribed to the selected node IDs in the workspace
output queue. With no selector, the subscription covers the full graph. The
server associates the subscription with the request before dispatch and sends
each matching subscriber a copy of each completed node's output event. The CLI
reports the node ID and exit code and routes stdout and stderr to their
corresponding streams. The workspace stores the latest result by node ID.

The CLI waits for the server's terminal result for its selection, including any
requested output write. It exits zero when all selected nodes succeeded or were
already successful and stayed successful. It exits nonzero for an unsuccessful
selection, including node failures, stopped or skipped nodes, and blocked nodes
with no remaining way to progress. Request rejection and output-write errors
also produce a nonzero exit. The server sets `WORKFORCE_URL` for subprocesses
so nested workfiles connect to the same endpoint. When a node command directly
invokes a child workfile, the child CLI's exit code becomes that node's result.

If the subscription disconnects before the terminal result, the CLI reports
that it could not confirm the result and exits nonzero. Execution continues on
the server. Later inspection commands can fetch a linked workspace's latest
state, and a detached execution can still write its requested output workfile.

```text
workforce space stop [<workspace>]
workforce space stop [<workspace>] --nodes <node-id>...
workforce space stop [<workspace>] --group <group-id>
```

Without a node or group filter, `stop` kills all running subprocesses in the
workspace. With a filter, it kills the matching running subprocesses. `--node`
is an alias for `--nodes`. Stopping a shared node affects every selection
waiting on that execution.

The server releases a detached workspace after execution and output finalization,
including when its caller disconnects. A linked workspace remains available for
later commands until it is unloaded, eligible for `--autounload`, or the server
shuts down.

## Graph editing

| Command | Behavior |
| --- | --- |
| `workforce wrapper cat <workspace>` | Print the workspace wrapper. |
| `workforce wrapper edit <workspace> <command>` | Update the workspace wrapper. |
| `workforce node add <workspace> <command> [--id <id>] [-x <x>] [-y <y>] [--after <node-id>]` | Add a node and print its ID. A supplied ID must be unique. `--after` adds a blocking edge from the referenced node and defaults to positioning the new node 100 units to its right. |
| `workforce node edit status <workspace> <id> <status>` | Set the node status. |
| `workforce node edit command <workspace> <id> <command>` | Replace the command and clear its displayed execution log. |
| `workforce node edit name <workspace> <id> <name>` | Rename the node. Whether this changes the node ID or a separate name is open. |
| `workforce node ls <workspace>` | List nodes and IDs. |
| `workforce node status <workspace> --id <id>` | Show the node's current status, PID when running, and latest captured result. |
| `workforce node clear <workspace> [<id>...]` | Clear captured output for the listed nodes, or all nodes when no IDs are supplied. |
| `workforce node rm <workspace> <id>...` | Delete the specified nodes and their incident edges and group memberships. |
| `workforce node open <workspace> --id <id>` | Resolve `.wf` references in the node command and open them using the same behavior as `workforce open`. |
| `workforce edge add <workspace> <source-id> <target-id> [--blocking \| --nonblocking]` | Add an edge. The default is blocking. |
| `workforce edge edit type <workspace> <id> (--blocking \| --nonblocking)` | Change the edge type. |
| `workforce edge ls <workspace>` | List edges and IDs. |
| `workforce edge rm <workspace> <id>...` | Delete the specified edges. |
| `workforce group add <workspace> <node-id>...` | Create a group from the specified nodes and print its ID. Its subgraph includes edges between group members. |
| `workforce group ls <workspace>` | List groups and IDs. |
| `workforce group rm <workspace> <group-id>` | Delete the group definition. Its member nodes and edges remain in the workspace. |

`<command>` is a single string. Where a workspace command accepts a workfile
path, `open`, `run`, and graph edits can register an unloaded file. Inspection
commands return an error if the workspace is unloaded.

With `node add --after <node-id>`, a signed coordinate such as `-x +100` is an
offset from the referenced node. An unsigned coordinate sets an absolute position.
