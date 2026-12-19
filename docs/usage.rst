=====
Usage
=====

Workforce stores workflow graphs in executable YAML workfiles. The browser editor and
CLI share the server's workspace registry. Run ``workforce`` to see the commands.

Starting and loading work
-------------------------

.. code-block:: bash

   workforce server up
   workforce server load ./Workfile.wf --name analysis
   wf server open --space analysis
   wf server ls

With the default endpoint, ``workforce open`` can start a local server and load
the workfile for you. When no workspace resolves, it opens the server index.
The Workforce server runs each command with Python's default subprocess shell,
typically ``cmd.exe`` on Windows and ``/bin/sh`` on POSIX. Write commands and
wrappers for that shell or invoke another interpreter explicitly.
Use ``workforce server up --foreground`` to keep the server attached to the
terminal and ``workforce server down`` to request shutdown. ``server start``
and ``server stop`` are aliases.

Use ``workforce server up --host <address>`` to bind explicitly to a network
interface. Every client that can reach that interface can edit and execute
workflows under the server account.

Workspace arguments accept a workfile path, an ID printed by ``server load``, or
a workspace URL. The server canonicalizes paths on its filesystem. On
registration, the explicit ``--name`` takes precedence over the workfile's
``name``. An unnamed workfile gets a path-derived ID. Use ``wf server ls`` to
find registered IDs and URLs.

The default endpoint is ``http://127.0.0.1:5049``. Select another endpoint
with ``--server-url``, ``WORKFORCE_URL``, or its legacy alias
``WORKFORCE_SERVER_URL``, in that order. A workspace URL selects its own
endpoint. A client that cannot reach an explicitly selected endpoint reports a
connection error. Workspace commands use ``--space``, then ``WORKFORCE_WORKSPACE`` or
``WORKFORCE_WORKSESSION``, then the sole loaded workspace. Detached runs are
excluded from default selection. Use ``wf server ls`` to see every loaded
workspace.

Server management
-----------------

.. code-block:: bash

   wf server load --list workfiles.txt
   wf server unload --space analysis
   wf server ps
   wf server top --space analysis --interval 2

A load list contains one workfile path per line. Relative paths are relative
to the list file. Blank lines and comment lines beginning with ``#`` are ignored.
``server load --autounload`` releases the workspace after execution once all
runs and connected clients have finished. ``server unload`` rejects active runs.

Workspace management
--------------------

.. code-block:: bash

   wf space new draft --file ./draft.wf
   wf space save ./saved.wf --space draft
   wf space ps --space draft

``space new`` also accepts an ID for an unlinked workspace. ``space save``
writes and relinks an existing workspace while preserving its ID. Use
``--force`` to replace an existing destination other than the current link.
``new`` and ``save`` are top-level aliases. Server status and process views
connect to the selected server without starting it.

Running and editing workflows
-----------------------------

.. code-block:: bash

   wf space run --space ./Workfile.wf
   wf space run analysis --DATA inputs.tsv -o results.wf
   wf run --space analysis --nodes node1 node2
   wf analysis

``run`` aliases ``space run``. Use ``--nodes`` for an explicit subgraph,
``--group`` for a named selection, ``--until`` for nodes and their ancestors, or
``--from`` for nodes and their descendants. Combine the boundaries to run their
intersection. Use ``space stop --space analysis --group quality`` to cancel
queued work and stop running nodes in a group. The CLI prints node output and
exits with the result of its selection.

To run a workspace from another environment, use a URL that reaches its server
and the workspace ID shown by ``server ls``. This works in either direction
between Windows and WSL. The server runs the commands in its own environment.

.. code-block:: bash

   wf --server-url http://server.example:5049 space run analysis -o results.wf

With an explicit endpoint, input workfile paths resolve on the server, with
relative paths based on the server's working directory. With the implicit
local default or a nested invocation on the server, relative input paths use
the invoking process's working directory. To pass a workflow parameter, use
``--NAME VALUE`` or ``--NAME=VALUE``. The server overlays those values on its
environment. Replace client-side inline assignments such as ``DATA=inputs.tsv``
with ``--DATA inputs.tsv``.

Use ``-o`` to save a run's results in a separate YAML workfile on the server.
Relative output paths resolve from the server's working directory, including
with a loopback connection. Workspace runs also persist state to their linked
workfile as usual. Run an executable workfile directly to start with fresh
execution state.

.. code-block:: bash

   ./Workfile.wf --DATA inputs.tsv -o results.wf
   workforce ./Workfile.wf --wrapper $'cd /work && (\n{}\n)'

YAML workfiles can be reviewed and edited as text before loading. An optional ``name`` sets
the linked workspace ID by default, and optional multiline ``help`` appears in
``workforce ./Workfile.wf --help`` and ``./Workfile.wf --help``. Edit either field
with the browser's **Info** button or with ``workforce space info``.

To migrate a legacy GraphML workflow, use
``wf convert old.graphml ./Workfile.wf`` before loading the new workfile.

Each direct run without ``--output`` or ``--name`` gets a short temporary ID
such as ``detached-8f2a91c4``. Concurrent copies of the same workfile get distinct
IDs, even when the workfile is already loaded as a linked workspace. These runs
appear in ``wf server ls`` while active and keep their results in memory until
cleanup. ``--output`` derives the ID from the resolved output path. Supply
``--name ID`` to set the ID explicitly. A run fails if its explicit or
output-derived ID is already loaded.

Editing a linked workspace
--------------------------

Double-click the canvas to add a node, double-click a node to edit its command,
and drag between handles to connect nodes. Press ``r`` to run or ``s`` to stop
selected nodes. With no selection, they target the whole workspace. Press
``w`` to open the Wrappers editor or ``c`` to set the selected nodes to idle. With no
selection, ``c`` resets every node. CLI operations use the same workspace.

.. code-block:: bash

   wf node add 'echo first' --id first -x 100 -y 100 --space analysis
   wf node add 'echo second' --id second --after first --space analysis
   wf group add first second --id quality --space analysis
   wf space run --group quality --space analysis
   wf node status second --space analysis
   wf node edit status first second --to idle --space analysis
   wf node reset --space analysis

Use **Groups** in the editor to edit group membership and select a group
for running or stopping. Use **Wrappers** to define reusable shell templates
and assign them to groups in the **Groups** editor. You can also define and
assign wrappers from the CLI. To apply a wrapper to every node in a workfile,
assign it to the ``all`` group. If the workfile lacks that group, create it
with ``wf group add --id all --space Workfile.wf`` first.

.. code-block:: bash

   wf wrapper add setup 'env MODE=analysis {}' --space Workfile.wf
   wf group edit all --wrappers setup --space Workfile.wf

``group edit --wrappers`` replaces the group's entire wrapper list. List IDs
from inner to outer, or pass ``--wrappers`` without IDs to clear the list.
Every literal ``{}`` in a template receives the inner command. CLI runs can
use ``--wrapper`` to add an outer template for that run.
