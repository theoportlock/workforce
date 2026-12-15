# Workforce CLI specification

This document defines the CLI for the workspaces and workflow graphs described in
[spec.md](spec.md). The browser and CLI use the same workspace operations.

## Entry points and workspace resolution

| Command | Behavior |
| --- | --- |
| `workforce` | Print help and exit. |
| `workforce open [<workspace>]` | Open the workspace in the browser. Open the server index if there is no workspace target or default. |
| `workforce space run [<workspace>]` | Run a workflow. `workforce run` is an alias. |
| `workforce <workfile> [args...]` | Run a workfile using the same behavior as `workforce space run`. |

`workforce open` may start the local server and load a workfile. It is the entry
point for opening the browser. Bare execution accepts recognizable workfile paths
such as `Workfile`, paths ending in `.wf` or `.graphml`, and existing file paths.
Subcommand names take precedence. Unrecognized bare words produce a usage error.
Use an explicit run command for a workspace name, ID, or URL.

`<workspace>` accepts a workfile path, the ID or unique name of a loaded
workspace, or its full workspace URL. Resolve a file by its canonical path on
the selected server and reuse its existing registration. If the command permits
an omitted target, use `WORKFORCE_WORKSPACE`, then `./Workfile` if present.
`WORKFORCE_WORKSESSION` is a compatibility alias for `WORKFORCE_WORKSPACE`.
Workspace commands that require a target report an error when none resolves.

An explicit workspace URL identifies both the workspace and its server. A
conflicting `--server-url` is a usage error. For other targets, resolve the server
in this order.

1. `--server-url <url>`
2. `WORKFORCE_SERVER_URL`, with `WORKFORCE_URL` as a compatibility alias
3. `http://127.0.0.1:5049`

## Server and workspace commands

| Command | Behavior |
| --- | --- |
| `workforce server up [--foreground]` | Start the local server in the background by default. `server start` is an alias. |
| `workforce server down` | Request shutdown of the selected server. `server stop` is an alias. |
| `workforce status [<workspace>]` | Show the server URL and workspace status. With no resolved target, list loaded workspaces. |
| `workforce server ps [<workspace>]` | Show queued and running nodes, including their workspace and run IDs. With no explicit target, show all loaded workspaces. |
| `workforce server top [<workspace>] [-n <seconds>]` | Refresh the same view as `server ps` at the given interval. |
| `workforce space ps [<workspace>]` | Show queued and running nodes for the resolved workspace. |
| `workforce space load <workfile> [--name <name>] [--autounload]` | Load a workfile and print its workspace ID. The optional name must be unique on that server. |
| `workforce space load -r <list-file>` | Load the workfiles listed in the file. Resolve relative entries from the directory containing the list. |
| `workforce space unload <workspace>` | Unload the workspace. Reject the request while it has active runs. |
| `workforce space new <name-or-path>` | Create an empty workspace. For a path, create the workfile and load it. `workforce new` is an alias. |
| `workforce space save <workspace> <workfile>` | Save the workspace to the workfile and link the workspace to that path. `workforce save` is an alias. |

`status`, both forms of `ps`, and `server top` are read-only CLI client commands.
They connect to the selected server without starting it, creating files, or
registering workspaces. If the server is unavailable or an explicitly selected
workspace is unloaded, report the error on stderr and exit nonzero.

## Run selection

```text
workforce space run [<workspace>] [--wrapper <command>]
workforce space run [<workspace>] --nodes <node-id>...
workforce space run [<workspace>] --group <group-id>
workforce space run [<workspace>] --from <node-id>... --until <node-id>...
workforce space run [<workspace>] --retry <run-id>
```

Use `--wrapper` with any selection to override the workspace wrapper for that run.
The selection forms are mutually exclusive, with `--from` and `--until` forming
one selection that accepts either or both flags. Each node list must contain at
least one ID.

| Selection | Nodes included |
| --- | --- |
| No selector | The full graph. Start at nodes with no incoming blocking edges. |
| `--nodes` | Exactly the listed nodes. |
| `--group` | Exactly the group's member nodes. |
| `--from` | The named starts and every node reachable downstream. |
| `--until` | The named ends and every node reachable upstream. |
| `--from` and `--until` | The intersection of the downstream set from `--from` and the upstream set from `--until`. Each set includes its named endpoints. |
| `--retry` | Nodes recorded as failed in the specified run of this workspace. |

Reachability follows directed edges of either type. For `A → B → C`, `--nodes B`
includes only `B`, `--from B` includes `B` and `C`, and `--until B` includes `A`
and `B`. `--from A --until B` includes `A` and `B`. `--from C --until A` is invalid.

The CLI client validates selectors against the workspace graph before submitting
a run. Missing arguments, conflicting selectors, unknown IDs, empty selections,
and incompatible boundaries produce a diagnostic on stderr and a nonzero exit.
With both boundary flags, every specified start and end must participate in at
least one start-to-end path. A node can be both a start and an end, which permits
a one-node selection. Errors identify the offending flag or ID.

The scheduler uses the induced subgraph. A node waits only for its incoming
blocking edges inside the selection. Incoming blocking edges from outside the
selection do not prevent it from running. Non-blocking edges can trigger nodes
inside the selection without adding a prerequisite. Readiness and trigger events
stay within the selected subgraph and are scoped to the run ID.

Executable `.wf` files using `#!/usr/bin/env workforce` use the same run path.
Workfile arguments can follow `--` to keep them distinct from run flags.

```sh
./species_correlation.wf -- -i results/species.tsv -o results/species_correlation
```

## Run lifetime and cancellation

`run` prints a run ID when accepted and waits for the result. It exits zero on
success and nonzero on workflow failure, cancellation, or a client error. The
server records each node's stdout, stderr, and exit code against its run and
node IDs so concurrent runs can be inspected separately.

```text
workforce space stop [<workspace>] [--run-id <run-id>]
workforce space stop [<workspace>] [--run-id <run-id>] --nodes <node-id>...
workforce space stop [<workspace>] [--run-id <run-id>] --group <group-id>
```

Without a node or group filter, `stop` cancels the selected run. With a filter,
it targets only matching queued or running nodes within that run. When multiple
runs are active in the workspace, require `--run-id`.

When `run` registers a workfile for temporary use, release the registration
after its last active run reaches a terminal state, including failure or
cancellation. A run reusing an existing persistent registration leaves it loaded.
`space load --autounload` explicitly marks a registration for the same cleanup
after it has been used by a run. Cleanup is based on server-side run state even
if the CLI disconnects.

## Graph editing

| Command | Behavior |
| --- | --- |
| `workforce wrapper cat <workspace>` | Print the workspace wrapper. |
| `workforce wrapper edit <workspace> <command>` | Update the workspace wrapper. |
| `workforce node add <workspace> <command> [--id <id>] [-x <x>] [-y <y>] [--after <node-id>]` | Add a node and print its ID. A supplied ID must be unique. `--after` adds a blocking edge from the referenced node and defaults to positioning the new node 100 units to its right. |
| `workforce node edit status <workspace> <id> <status>` | Set the node status. |
| `workforce node edit command <workspace> <id> <command>` | Replace the command and clear its displayed execution log. |
| `workforce node edit name <workspace> <id> <name>` | Change the node's display name. |
| `workforce node ls <workspace>` | List nodes and IDs. |
| `workforce node status <workspace> --id <id> [--run-id <run-id>]` | Show the node's status and execution logs. |
| `workforce node clear <workspace> [<id>...]` | Clear statuses and logs for the listed nodes, or all nodes when no IDs are supplied. |
| `workforce node rm <workspace> <id>...` | Delete the specified nodes and their incident edges and group memberships. |
| `workforce node open <workspace> --id <id>` | Resolve `.wf` references in the node command and open them using the same behavior as `workforce open`. |
| `workforce edge add <workspace> <source-id> <target-id> [--blocking OR --nonblocking]` | Add an edge. The default is blocking. |
| `workforce edge edit type <workspace> <id> (--blocking OR --nonblocking)` | Change the edge type. |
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
