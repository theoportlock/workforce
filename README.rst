=========
workforce
=========

.. image:: https://img.shields.io/pypi/v/workforce.svg
   :target: https://pypi.org/project/workforce/
   :alt: PyPI version

Workforce builds and runs graphs of shell commands stored in executable YAML
workfiles. Use the browser editor or CLI to edit and run a shared workspace.
Blocking edges express prerequisites. Non-blocking edges support triggers and
loops.

* Free software: MIT license
* Documentation: https://github.com/theoportlock/workforce/tree/master/docs

Quick start
-----------

Use Python 3.10 or later. The Python package includes the browser
editor. Install Workforce, then create a workfile in a fresh directory and
open it in the editor.

.. code-block:: bash

   python -m pip install workforce
   wf server up
   wf space new ./Workfile.wf
   wf open ./Workfile.wf

``wf`` and ``workforce`` are interchangeable. Use ``wf open ./Workfile.wf`` to
load an existing workfile or use ``wf open`` to open the server index when
there is no default or sole loaded workspace. Use ``wf --help`` for commands
and ``wf server down`` to stop the server.

Running a graph
---------------

In your new workspace, add two nodes and run them from the CLI.

.. code-block:: bash

   wf node add 'echo first' --id first --space ./Workfile.wf
   wf node add 'echo second' --id second --after first --space ./Workfile.wf
   wf space info --space ./Workfile.wf --name analysis
   wf space run analysis -o results.wf
   wf space run analysis --nodes first

The server executes both CLI and browser requests. ``--nodes`` runs only the
selected nodes and their internal edges. ``-o`` writes a separate result
workfile on the server. Use ``./Workfile.wf -o snapshot.wf`` to run a
temporary copy with fresh execution state.

Use ``wf server ls`` to find workspace IDs and URLs. Set ``WORKFORCE_URL``
to select a server and ``WORKFORCE_WORKSPACE`` to set the default workspace.
The workfile's optional ``help`` text appears in ``wf FILE --help``. Edit its
name and help in the browser's **Info** dialog or with ``wf space info``.

Editing
-------

In the web editor, double-click empty canvas to add a node and double-click a
node to edit it. Drag from a right handle to a left handle to create a blocking
edge. Shift-right-drag creates a non-blocking edge. Press ``r`` to run or
``s`` to stop selected nodes. With no selection, they target the whole
workspace. Use **Groups** to select a named set of nodes and assign wrappers.
Press ``w`` to edit wrapper templates. Press ``d`` to delete selected nodes,
``e`` to edit a node, ``c`` to set nodes to idle, or
``o`` to open the ``.wf`` workfiles referenced by selected nodes. From the CLI,
use ``wf node open NODE_ID ... --space WORKSPACE``. Lookup starts beside the
current workfile and applies the ``all`` group's wrappers when configured.
The resulting directory and ``PATH`` are used to find relative paths and bare
executable ``.wf`` names.

Use the ``workforce node``, ``edge``, ``group``, and ``wrapper`` commands to edit
the same workspace from the CLI.

Architecture
------------

Each workspace applies edits, enrolments, and subprocess results through a
serialized queue. Active selections share executions and enable dependencies
within their selected subgraphs. The server stores linked workflows and
optional execution snapshots as YAML. It delivers live status and output
through Socket.IO.
