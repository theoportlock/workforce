====================
Architecture diagram
====================

The CLI and React Flow editor use the same workspace API. Each workspace has
a serialized graph worker for edits and process results, and an output queue
for subscriber updates.

.. image:: figures/workforce_architecture.svg
   :alt: Workforce architecture showing clients, isolated workspaces, shell execution, and executable YAML workfiles
   :align: center

Solid arrows show requests, process operations, and file access. Dashed
arrows show Socket.IO updates. Workers enable the edges induced by active
selections. The linked example shows a partial selection and the detached
example shows an entry node and a non-blocking feedback edge.
