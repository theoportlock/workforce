.. _api:

=============
API Reference
=============

The server is authoritative for graph state. Programmatic clients must submit
graph mutations through the server queue rather than modifying YAML or the
in-memory graph directly. The browser and CLI share the workspace management
operations. A running server publishes their OpenAPI description at
``/openapi.json``.

Execution requests carry a run identity and operate only on their active,
run-induced subgraph. Node completion records PID, exit code, stdout, and stderr
and emits its status change for that run. Internal edges are marked ``ready`` to
drive dependency checks; edges outside the active run never propagate work.

Core module
-----------

.. automodule:: workforce
   :members:
   :undoc-members:
   :show-inheritance:

Editing
-------

.. automodule:: workforce.edit.graph
   :members:
   :undoc-members:
   :show-inheritance:

.. automodule:: workforce.workfile
   :members:
   :undoc-members:
   :show-inheritance:

Running
-------

.. automodule:: workforce.run.client
   :members:
   :undoc-members:
   :show-inheritance:

.. automodule:: workforce.__main__
   :members:
   :undoc-members:
   :show-inheritance:

Server
------

.. automodule:: workforce.server.context
   :members:
   :undoc-members:
   :show-inheritance:

.. automodule:: workforce.server.queue
   :members:
   :undoc-members:
   :show-inheritance:

.. automodule:: workforce.server.routes
   :members:
   :undoc-members:
   :show-inheritance:

.. automodule:: workforce.server.workspaces
   :members:
   :undoc-members:
   :show-inheritance:

.. automodule:: workforce.server.sockets
   :members:
   :undoc-members:
   :show-inheritance:

Web bridge
----------

.. automodule:: workforce.web.bridge
   :members:
   :undoc-members:
   :show-inheritance:
