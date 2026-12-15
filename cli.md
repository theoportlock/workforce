alias wf='workforce' # if in bashrc
<ws> is a workspace ID or a workfile (loaded first). Set a default with WORKFORCE_WORKSPACE.

# Server
wf server up [--foreground]
wf server down
wf server load <file> [--name ID] [--autounload]
wf server load -r <list>          # load every file in a list
wf server unload <ws>
wf server ps [<ws>]               # running and queued nodes
wf server top [<ws>] [-n 2]       # live ps
wf status                         # loaded workspaces and URL
wf open <file> [--name ID]        # load and edit in browser

# Workspace
wf space run <ws>                 # short: wf <ws>
    [--nodes ID...] [--group ID]
    [--from ID...]                       # from these nodes to the end
    [--until ID]                         # from the start to this node
    [--wrapper TEMPLATE]
wf space stop [<ws>] [--nodes ID...] [--group ID]
wf space new <ws>                 # short: wf new
wf space save <ws> <file>         # short: wf save

# Nodes and edges
wf node add <ws> <cmd> [--id ID] [--after ID] [-x N] [-y N]
wf node ls <ws>
wf node status <ws> <id>          # status, edges, logs
wf node edit status|command|name <ws> <id> <value>
wf node open <ws> <id>            # load workfiles it calls
wf edge add <ws> <src> <tgt> [--nonblocking]
wf edge ls <ws>
wf edge edit type <ws> <id> --blocking|--nonblocking

# Groups and wrapper
wf group add <ws> <node-id>...    # includes edges between them
wf group ls <ws>
wf group rm <ws> <group-id>
wf wrapper cat <ws>
wf wrapper edit <ws> <template>
