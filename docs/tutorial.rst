.. _tutorial:

========
Tutorial
========

This tutorial creates a small workflow, runs it, and shows how to use a loop.

Create and connect nodes
------------------------

Create a YAML workfile and open it in the editor.

.. code-block:: bash

   workforce server up
   workforce space new ./Workfile.wf
   workforce open ./Workfile.wf

In the workspace editor, double-click empty canvas space and add these commands
as nodes:

.. code-block:: bash

   echo download > data.txt
   tr a-z A-Z < data.txt > result.txt
   cat result.txt

Drag from the right handle of the first node to the left handle of the second,
then from the second to the third. These are blocking edges by default, so the
nodes run in order. Double-click a node later to change its command.

Press ``r`` with no selection to start the root node. Press ``r`` with nodes
selected to run their induced subgraph. The node statuses progress through
``idle``, ``ready``, ``run``, ``running``, and ``ran``. Workforce captures stdout, stderr,
and exit code and tracks the PID while a node runs.

Run from the CLI
----------------

The same work can be inspected and run from the CLI:

.. code-block:: bash

   workforce status ./Workfile.wf
   workforce space run ./Workfile.wf
   workforce space run ./Workfile.wf --nodes <node-id>
   workforce space run ./Workfile.wf --wrapper $'time (\n{}\n)'

Use ``./Workfile.wf`` to execute a fresh detached copy and ``-o results.wf``
to save that copy’s node results.

Create a loop
-------------

Workforce graphs can contain loops. For example, add a node that increments a
counter and connect a non-blocking edge back to a prior node using
Shift-right-drag. A non-blocking loop can re-trigger that node after each
completion. Use ``workforce space stop --space ./Workfile.wf`` when the loop has
produced enough results. A nonzero
exit from a node also stops that branch.

Blocking edges still express prerequisites: a target waits for all incoming
blocking edges to be ready. Non-blocking edges do not add another prerequisite,
which is what makes them useful for event-like triggers and loops.

Run a subset safely
-------------------

``workforce space run ./Workfile.wf --nodes node1`` executes only the induced subgraph of
the specified selection. An edge is enabled when an active selection contains both endpoints.
Overlapping selections can share the execution of a node.
