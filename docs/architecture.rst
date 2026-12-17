.. _architecture:

============
Architecture
============

The Flask and Socket.IO server hosts multiple isolated workspaces. The React
Flow editor and CLI share its workspace API. The default bind address is
``127.0.0.1:5049``. Clients that can reach the server can edit workflows and
execute commands with the server account's privileges.

Workspace state
---------------

A workspace owns its in-memory graph, mutation queue, graph worker, event bus,
output queue, subscriptions, and subprocess records. Graph edits, execution
enrolment, and subprocess results are processed in queue order. Clients can
reload the current graph through REST.

Linked workspaces atomically save edits and execution changes to their YAML
workfile. If the link breaks, clients can keep editing and save to a new path.
A direct workfile invocation starts in a temporary workspace with fresh state.
Its optional ``-o`` workfile saves a separate executable snapshot.

Execution and scheduling
------------------------

A selection enables the edges between its nodes. Overlapping selections share
the union of enabled edges and can join a node already enrolled or executing.
An incoming activation can dispatch the target once all enabled blocking edges
are satisfied. Dispatch consumes pending incoming activations. Feedback edges
can reactivate a node after it settles.

The usual node lifecycle is ``idle``, ``ready``, ``run``, ``running``, and
``ran``. A nonzero exit moves the node to ``fail`` and skips waiting nodes
downstream. Independent branches can finish. A caller receives its own
terminal result once its selected nodes have settled.

Subprocesses
------------

The engine launches and monitors processes outside the graph worker. The
worker checks each returned process identity against its current node before
applying the result. The server records active PIDs in memory and returns node
output through scoped Socket.IO subscriptions.

At dispatch, the worker resolves the current saved node command and the ordered
wrapper assignments of its groups. The server passes the rendered command to
``subprocess.Popen`` with ``shell=True``, using the server environment and the
requested parameter overrides. Each wrapper receives the inner command
verbatim at each literal ``{}`` placeholder.
The wrapper template supplies any shell quotes.
The node log shows the rendered shell text and saves it alongside the result. On first enrollment the worker records the request environment,
working directory, and any transient outer wrapper. A nested workfile uses
the server endpoint supplied through ``WORKFORCE_URL``.
