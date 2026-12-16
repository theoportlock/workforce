=======
History
=======

Unreleased
----------

* Use the React Flow browser editor and CLI with the same workspace server.
* Store executable workflows, workspace names, and CLI help in YAML workfiles.
  Convert legacy GraphML workfiles with ``wf convert``.
* Register, list, open, and unload linked workspaces. Run named workspaces
  locally or on a remote server and save results with ``-o``.
* Organize nodes into groups and apply ordered Bash wrappers to group members.
  Select a group to run or stop it from the browser or CLI.

1.1.4 (2025-08-12)
------------------

* Improved documentation with comprehensive guides
* Enhanced architecture documentation
* Added ReadTheDocs configuration
* Updated dependencies and Python version support

1.1.0 (2025-07-28)
------------------

* Added multiuser support with event system
* Implemented unified subset execution model
* Enhanced server-client architecture
* Added resume functionality for failed nodes
* Improved GUI with better status visualization

1.0.0
-----

* Major architecture refactor
* Introduced server-based workflow execution
* Added Flask API for workflow management
* Implemented WebSocket for real-time updates
* Added Registry system for server discovery
* Enhanced CLI with subcommands

0.5.0
-----

* Added Tkinter GUI for visual workflow editing
* Implemented graph-based workflow structure
* Improved command execution with subprocess
* Added basic multiprocessing support

0.1.0 (2021-01-16)
------------------

* First release on PyPI
* Basic command execution functionality
* Initial workflow management capabilities
