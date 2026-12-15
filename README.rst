=========
workforce
=========

.. image:: https://img.shields.io/pypi/v/workforce.svg
   :target: https://pypi.python.org/pypi/workforce

.. image:: https://readthedocs.org/projects/workforce/badge/?version=latest
   :target: https://workforce.readthedocs.io/en/latest/?badge=latest
   :alt: Documentation Status

Workforce creates and runs shell commands in the order of a directed GraphML
graph. It supports multiuser editing and running through a Flask + Socket.IO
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

With an existing ``./Workfile``, ``open`` loads it in the browser. Otherwise
it opens the server index. Use ``workforce`` for help and
``workforce server up`` or ``workforce server down`` to manage the server.
Set ``WORKFORCE_URL`` for the endpoint and ``WORKFORCE_WORKSPACE`` for the
default workspace.

Running a graph
---------------

Load and run a linked GraphML workspace from the CLI.

.. code-block:: bash

   workforce server up
   workforce server load ./Workfile --name analysis
   workforce space run analysis
   workforce run analysis --nodes node1
   workforce status analysis

The workspace ID, linked workfile path, and workspace URL can each select
the same graph. ``--nodes`` runs an induced subgraph. In this release, CLI
runs use the existing runner on the invoking machine.

Editing
-------

In the web editor, double-click empty canvas to add a node and double-click a
node to edit it. Drag from a right handle to a left handle to create a blocking
edge. Shift-right-drag creates a non-blocking edge. Press ``r`` to run, ``d``
to delete selected nodes, ``w`` to edit the wrapper, ``e`` to edit a node,
``c`` to clear, and ``o`` to open a ``.wf`` workfile named in a selected
command.

Use the CLI to create, load, inspect, save and relink, or unload workspaces.
Use the browser for graph editing.

.. image:: docs/images/complex.png
   :alt: Complex pipeline editor view
   :align: center
   :width: 800px

Architecture
------------

The server is authoritative. Every graph mutation goes through
``ServerContext.enqueue()`` and the serialized queue in ``server/queue.py``;
clients are projections of that state. Node statuses use the state machine
``""`` → ``run`` → ``running`` → ``ran``, with ``running`` → ``fail`` and
``fail`` → ``run`` as the failure and retry transitions. A wrapper is applied
deterministically with ``wrapper.replace("{}", cmd)`` or, without a placeholder,
by concatenation.
