# Workforce CLI

Install `wf` as a second console entry point alongside `workforce`. Until it is
installed, Bash users can put `alias wf='workforce'` in `~/.bashrc`.

## Workspace selection

`--space WORKSPACE` accepts a workspace ID, a workfile path, or a workspace URL.
Workspace commands use the explicit target first, then `WORKFORCE_WORKSPACE`
(or its legacy alias `WORKFORCE_WORKSESSION`), then the sole loaded workspace.
Temporary workspaces created by direct workfile runs are excluded from that
last step. If a command needs a workspace and there are zero or multiple
candidates, suggest `wf server ls` and `--space`. An explicit or configured target
that fails to resolve produces an error. Keep unambiguous legacy forms, including
`wf node ls Workfile.wf` and `wf node status --id NODE_ID Workfile.wf`.

Workfile paths resolve to their existing registration by canonical path.
`open`, linked `run`, and graph commands can load a selected workfile on demand.
When default selection has zero or multiple candidates, `wf open` opens the
server index.

## Server

```text
wf server up [--foreground]
wf server down
wf server ls
wf server status [--space WORKSPACE]
wf server load FILE [--name ID] [--autounload]
wf server load --list LIST_FILE
wf server unload [--space WORKSPACE]
wf server ps [--space WORKSPACE]
wf server top [--space WORKSPACE] [--interval SECONDS]
```

- `server ls` lists every loaded workspace on the selected server. Show the
  workspace ID, link state, workfile path when available, and workspace URL.
  Label workspaces created by direct workfile runs as detached.
- `server status` shows the server URL and workspace details. Keep `wf status`
  and `wf status WORKSPACE` as aliases for the full and filtered views.
- `server ps` lists queued and running nodes. `server top` refreshes that view
  every two seconds by default. These two commands and `server status` are
  server-wide by default, regardless of `WORKFORCE_WORKSPACE`.
- A load list contains one workfile path per line. Resolve relative entries
  from the list file's directory and skip blank lines and `#` comments. Keep
  `-r` for `--list` and `-n` for `--interval`.
- `--autounload` releases the workspace after execution and clients finish.
  `server unload` rejects a workspace with active runs.

## Workspace lifecycle and execution

```text
wf server open [WORKSPACE | --space WORKSPACE] [--name ID] # alias to wf open also
wf space new ID [--file FILE]
wf space save FILE [--space WORKSPACE] [--force]
wf space info [--space WORKSPACE] [--name NAME] [--help-text TEXT]
wf space run [--space WORKSPACE] [--wrapper TEMPLATE] [--NAME VALUE ...] [SELECTION]
wf space stop [--space WORKSPACE] [--nodes NODE_ID ... | --group GROUP_ID]
wf space ps [--space WORKSPACE]
wf ./WORKFILE.wf [--name ID] [--wrapper TEMPLATE] [--NAME VALUE ...] [SELECTION] [-o FILE]
```

- Keep `wf new`, `wf save`, and `wf run` as aliases for the corresponding `space`
  commands. `wf WORKSPACE_ID` is a shortcut for running a registered workspace.
  Use `wf run --space WORKSPACE_ID` when the ID resembles a path or command name.
- `open` opens the linked workspace in the browser and prints its URL. `--name`
  sets the ID when registering a workfile for the first time. For an already
  linked file, reuse the registration and report a conflicting requested name.
- `new ID` creates an unlinked workspace. `new ID --file FILE` creates and links
  a workfile with the name `ID`. `new ./draft.wf` creates an unnamed workfile and
  uses a path-derived ID. `save` writes and relinks the workspace, preserving its ID. Require
  `--force` to replace an existing file other than its currently linked file.
- `space info` shows the workspace ID, URL, stored name, and workflow help.
  Set the name or help with `--name` and `--help-text`. Pass `''` to clear
  either field. Clearing a linked name restores its path-derived ID. A name
  change takes effect immediately and fails if the destination ID is in use.
- Linked runs use the registered workspace. `wf ./WORKFILE.wf` and executable
  workfiles start in a fresh detached workspace. Both registration and direct
  execution choose `--name` first, then the YAML `name`. Unnamed registrations
  use a path-derived ID, and unnamed direct runs each get a temporary ID.
  The server rejects an ID already in use. `wf FILE --help` and `./FILE --help`
  show the local workfile's YAML `help` alongside the command-line options.
  `-o FILE` saves a separate
  results workfile for a detached run. `--wrapper` adds an outermost shell
  template with one or more literal `{}` placeholders. Each receives the same
  inner command verbatim. Put any shell quotes the template needs around the
  placeholder, as in `bash -c '{}'` for a command without single quotes.
- Pass workflow parameters with `--NAME VALUE` or `--NAME=VALUE`. Names match
  `[A-Z][A-Z0-9_]*` and explicit values override exported variables of the same
  name. The server exposes the values to wrapper templates and node commands.
- With a loopback server, relative workfile paths and `-o` resolve from the
  invocation directory. With other endpoints, they resolve from the server
  working directory. Parameter values are sent as provided.
- With no selection, run the entire graph. `--nodes NODE_ID ...` runs the listed
  nodes, and `--group GROUP_ID` runs the group's members. `--from NODE_ID ...`
  includes the given nodes and their descendants. `--until NODE_ID ...` includes
  the given nodes and their ancestors. Together, `--from` and `--until` select
  their intersection. `--nodes` and `--group` each stand alone.
- `space stop` cancels queued work and stops running nodes in the selection.
  With no filter it applies to the entire workspace. Report the queued and
  running counts separately. Stopping a shared node affects every run using it.

## Nodes and edges

```text
wf node add COMMAND [--id ID] [--after NODE_ID] [-x N] [-y N] [--space WORKSPACE]
wf node ls [--space WORKSPACE]
wf node status [NODE_ID ...] [--space WORKSPACE]
wf node edit status [NODE_ID ...] --to STATUS [--space WORKSPACE]
wf node edit command [NODE_ID ...] --to COMMAND [--space WORKSPACE]
wf node edit name [NODE_ID ...] --to NAME [--space WORKSPACE]
wf node edit position [NODE_ID ...] --to X Y [--space WORKSPACE]
wf node clear [NODE_ID ...] [--space WORKSPACE]
wf node reset [NODE_ID ...] [--space WORKSPACE]
wf node open [NODE_ID ...] [--space WORKSPACE]
wf node rm (NODE_ID ... | --all) [--space WORKSPACE]
wf edge add SOURCE TARGET [--blocking | --nonblocking] [--space WORKSPACE]
wf edge ls [--space WORKSPACE]
wf edge edit type EDGE_ID (--blocking | --nonblocking) [--space WORKSPACE]
wf edge rm EDGE_ID [--space WORKSPACE]
```

- `[NODE_ID ...]` means zero or more positional node IDs. Omitting them selects
  every node in the resolved workspace. `node rm` requires IDs or `--all`.
- `node status` shows status, incident edges, and the latest captured result
  for each selected node. `node open` opens the workfiles referenced by the
  selected node commands, once per distinct path.
- A `node edit` applies the same value to the selected nodes. Quote shell
  commands as a single argument. Editing a command clears its captured output.
  Editing a name changes the display name and preserves the node ID. Status
  values are `idle`, `ran`, and `fail`. The `run` override starts the selected
  nodes directly.
- `node edit status --to idle` resets the selected statuses. `node clear`
  clears captured output and exit codes. `node reset` does both in one edit.
  Submit each batch as one server operation and validate all IDs and values
  before applying any edits.
- `node add --after NODE_ID` adds a blocking edge from that node. `edge add`
  defaults to a blocking dependency.

```sh
wf node status node-1797369171457-8hjj1 --space Workfile.wf
wf node edit status prepare report --to idle --space analysis
wf node edit command prepare report --to 'echo ready' --space analysis
wf node reset --space Workfile.wf  # reset every node's status and captured output
```

## Groups and wrappers

```text
wf group add [NODE_ID ...] [--id GROUP_ID] [--space WORKSPACE]
wf group ls [--space WORKSPACE]
wf group rm GROUP_ID [--space WORKSPACE]
wf wrapper ls [--space WORKSPACE]
wf wrapper add ID TEMPLATE [--space WORKSPACE]
wf wrapper edit ID TEMPLATE [--space WORKSPACE]
wf wrapper rm ID [--space WORKSPACE]
```

`group add` prints the group ID. Group IDs cannot contain whitespace. The group includes the selected nodes and the
edges between them. Omitting node IDs creates an empty group. To create a
dynamic selection for every current node, use `wf group add --id all`.
`group rm` removes the group definition and keeps its nodes and edges.

Assign wrappers and change their order in the **Groups** editor or in the
workfile. Remove assignments before deleting a wrapper definition.

```sh
./analysis.wf --INPUT results/test.tsv --WORK results/work -o results/work/analysis.out.wf
```
