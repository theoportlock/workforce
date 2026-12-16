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

``workforce open`` can start a local server and load the workfile for you. When no
workspace resolves, it opens the server index. Use ``workforce server up
--foreground`` to keep the server attached to the terminal and ``workforce
server down`` to request shutdown. ``server start`` and ``server stop`` are
aliases.

Use ``workforce server up --host <address>`` to bind explicitly to a network
interface. Every client that can reach that interface can edit and execute
workflows under the server account.

Workspace arguments accept a workfile path, an ID printed by ``server load``, or
a workspace URL. Paths resolve from the invocation directory on the selected
server's filesystem. The server canonicalizes each linked path. A linked
workspace gets that canonical path as its ID unless you supply ``--name``.

The default endpoint is ``http://127.0.0.1:5049``. Select another endpoint
with ``--server-url``, ``WORKFORCE_URL``, or its legacy alias
``WORKFORCE_SERVER_URL``, in that order. A workspace URL selects its own
endpoint. Workspace commands use ``--space``, then ``WORKFORCE_WORKSPACE`` or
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

Use ``-o`` to save a run's results in a separate YAML workfile on the server.
Relative output paths resolve from the server's working directory, including
with a loopback connection. Workspace runs also persist state to their linked
workfile as usual. Run an executable workfile directly to start with fresh
execution state.

.. code-block:: bash

   ./Workfile.wf --DATA inputs.tsv -o results.wf
   workforce ./Workfile.wf --wrapper $'cd /work && (\n{}\n)'

YAML workfiles can be reviewed and edited as text. An optional ``name`` sets
the workspace ID, and optional multiline ``help`` appears in
``workforce ./Workfile.wf --help`` and ``./Workfile.wf --help``. Edit either field
with the browser's **Info** button or with ``workforce space info``.

A direct run can take a different ID with ``--name ID``. A named run fails
if its ID is already loaded. Leave a workfile unnamed to run concurrent
copies with independently generated temporary IDs.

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
