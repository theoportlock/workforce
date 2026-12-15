=====
Usage
=====

Workforce stores workflow graphs in GraphML workfiles. The browser editor and
CLI share the server's workspace registry. Run ``workforce`` to see the commands.

Starting and loading work
-------------------------

.. code-block:: bash

   workforce server up
   workforce server load ./Workfile --name analysis
   workforce open analysis
   workforce status analysis

``workforce open`` can start a local server and load the workfile for you. When no
workspace resolves, it opens the server index. Use ``workforce server up
--foreground`` to keep the server attached to the terminal and ``workforce
server down`` to request shutdown. ``server start`` and ``server stop`` are
aliases.

Workspace arguments accept a workfile path, an ID printed by ``server load``, or
a workspace URL. Paths resolve from the invocation directory on the selected
server's filesystem. The server canonicalizes each linked path. A linked
workspace gets that canonical path as its ID unless you supply ``--name``.

The default endpoint is ``http://127.0.0.1:5049``. Select another endpoint
with ``--server-url``, ``WORKFORCE_URL``, or its legacy alias
``WORKFORCE_SERVER_URL``, in that order. A workspace URL selects its own
endpoint. Commands with an optional workspace use ``WORKFORCE_WORKSPACE``,
``WORKFORCE_WORKSESSION``, then an existing ``./Workfile``.

Server management
-----------------

.. code-block:: bash

   workforce server load -r workfiles.txt
   workforce server unload analysis
   workforce server ps
   workforce server top -n 2

A load list contains one workfile path per line. Relative paths are relative
to the list file. Blank lines and comment lines beginning with ``#`` are ignored.
``server load --autounload`` releases the workspace after execution once all
runs and connected clients have finished. ``server unload`` rejects active runs.

Workspace management
--------------------

.. code-block:: bash

   workforce space new ./draft.graphml
   workforce space save ./draft.graphml ./saved.graphml
   workforce space ps ./saved.graphml

``space new`` also accepts an ID for an unlinked workspace. ``space save``
writes and relinks an existing workspace while preserving its ID. Use it to
repair a broken workfile link. ``new`` and ``save`` are top-level aliases.
The inspection commands connect to the selected server without starting it.

Running and editing workflows
-----------------------------

.. code-block:: bash

   workforce space run ./Workfile
   workforce run analysis --nodes node1 node2
   workforce analysis

``run`` aliases ``space run``. The bare shorthand accepts an already registered
ID. Use ``--nodes`` for an induced subgraph and ``--wrapper`` for a legacy
wrapper override. In this release, browser runs launch the legacy runner on
the server and CLI runs launch it on the invoking machine.

Use ``open`` in place of the former ``web`` command. Edit nodes and edges in the
browser editor. Double-click the canvas to add a node, double-click a node to
edit its command, and drag between handles to connect nodes. YAML workfiles,
direct workfile execution, and graph-editing CLI commands are planned for
later milestones.
