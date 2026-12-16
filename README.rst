=========
workforce
=========

.. image:: https://img.shields.io/pypi/v/workforce.svg
   :target: https://pypi.python.org/pypi/workforce

.. image:: https://readthedocs.org/projects/workforce/badge/?version=latest
   :target: https://workforce.readthedocs.io/en/latest/?badge=latest
   :alt: Documentation Status

Workforce creates and runs shell commands in the order of a directed graph in an executable
YAML workfile. It supports multiuser editing and running through a Flask + Socket.IO
server, a React Flow web frontend, and an equivalent CLI. Like Galaxy, QIIME
plugin workflows, AnADAMA2, Snakemake, Nextflow, and Make, it represents work
as connected commands; unlike a DAG-only workflow engine, Workforce also
supports loops.

.. image:: docs/images/small.png
   :alt: Small pipeline example
   :align: center
   :width: 800px

* Free software: MIT license
* Documentation: https://workforce-documentation.readthedocs.io

Quick start
-----------

Install Workforce and open the browser editor.

.. code-block:: bash

   pip install workforce
   workforce open

Use ``wf server open ./Workfile.wf`` to load an existing workfile in the browser.
Without a workspace default or a sole loaded workspace, ``open`` opens the
server index. Use ``workforce`` for help and
``workforce server up`` or ``workforce server down`` to manage the server.
Set ``WORKFORCE_URL`` for the endpoint and ``WORKFORCE_WORKSPACE`` for the
default workspace.

Running a graph
---------------

Load and run a linked YAML workspace from the CLI.

.. code-block:: bash

   workforce server up
   workforce server load ./Workfile.wf --name analysis
   wf server ls
   wf space run --space analysis
   wf run --space analysis --nodes node1
   wf server status --space analysis

The server executes both CLI and browser requests. ``--nodes`` runs the
subgraph induced by the selected nodes. Use ``./Workfile.wf -o snapshot.wf``
for a fresh temporary execution with a separate result workfile.

An optional YAML ``name`` identifies the workspace, and optional ``help`` text
appears in ``wf FILE --help``. Edit both in the browser's **Info** dialog or
with ``wf space info``. Use ``--name`` to choose a different ID for a direct run.

Editing
-------

In the web editor, double-click empty canvas to add a node and double-click a
node to edit it. Drag from a right handle to a left handle to create a blocking
edge. Shift-right-drag creates a non-blocking edge. Press ``r`` to run or
``s`` to stop selected nodes. With no selection, they target the whole
workspace. Press ``d`` to delete selected nodes, ``w`` to open the Wrappers editor,
``e`` to edit a node,
``c`` to reset selected nodes to idle (all nodes when none are selected), and
``o`` to open a ``.wf`` workfile named in a selected command.

Use the ``workforce node``, ``edge``, ``group``, and ``wrapper`` commands to edit
the same workspace from the CLI.

.. image:: docs/images/complex.png
   :alt: Complex pipeline editor view
   :align: center
   :width: 800px

Architecture
------------

Each workspace applies edits, enrolments, and subprocess results through a
serialized queue. Active selections share executions and enable dependencies
within their selected subgraphs. The server stores linked workflows and
optional execution snapshots as YAML. It delivers live status and output
through Socket.IO.
