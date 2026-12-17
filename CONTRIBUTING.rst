Contributing
============

Thanks for your interest in contributing to **workforce**!

This document outlines how you can help improve the project — whether through bug reports, code contributions, documentation, or ideas.

Getting Started
---------------

1. Fork the repository on GitHub.
2. Clone your fork to your local machine:

   .. code-block:: bash

      git clone https://github.com/your-username/workforce.git
      cd workforce

3. Create a new virtual environment and activate it:

   .. code-block:: bash

      python3 -m venv .venv
      source .venv/bin/activate

4. Install the package in editable mode with development dependencies:

   .. code-block:: bash

      python -m pip install -e '.[dev]'

Reporting Issues
----------------

If you encounter a bug or have a feature request:

- Search the existing `issues <https://github.com/theoportlock/workforce/issues>`_.
- When opening a new issue, include a minimal example, the error message or
  traceback, and your operating system and Python version.

Making Changes
--------------

- Run ``ruff check workforce tests`` to check Python code.
- Add or update tests for new functionality.
- Document new features in ``README.rst`` or the relevant guide.
- Use clear commit messages.
- Test your changes locally.

Running Tests
-------------

Run the test suite with pytest.

.. code-block:: bash

   pytest

To run tests with coverage:

.. code-block:: bash

   pytest --cov=workforce


Frontend Release Artifacts
--------------------------

The web frontend build output is treated as a release artifact and is **not**
built as part of normal package installation.

Edit the homepage in ``frontend/src/pages/HomePage.tsx`` and the workspace
editor in ``frontend/src/App.tsx``. Both use the same Vite build.

Use Node.js 20.19 or later in the 20.x series, or Node.js 22.12 or later.
Install dependencies with ``npm ci`` in ``frontend/``, then run
``bash build-frontend.sh`` from the repository root. This builds both pages
and copies the generated files into ``workforce/web/static/``. Include those
files with frontend changes so the Python package works without Node.js.

Documentation
-------------

Install the package as above, then build the Sphinx documentation from the
repository root.

.. code-block:: bash

   python -m pip install -r docs/requirements.txt
   python -m sphinx -b html -W docs docs/_build/html

Open ``docs/_build/html/index.html`` in your browser to preview.

Submitting a Pull Request
-------------------------

Once you’ve tested your changes:

1. Push to your fork:

   .. code-block:: bash

      git push origin your-branch-name

2. Open a pull request on GitHub.
3. Reference the issue being addressed (if any).
4. Explain what your changes do and why they’re needed.

Code of Conduct
---------------

Be respectful and constructive. We're building a community that encourages curiosity, collaboration, and learning.


