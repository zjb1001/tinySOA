"""TinyMart — a developer-facing tinySOA application case.

The package is intentionally a normal application (not part of the framework):
business services use the public tinySOA API, while ``common.runtime`` wires the
framework pieces together.  See ``app/README.md`` for the DX evaluation,
``app/VALIDATION.md`` for the validation baseline, and ``app.main`` for the
runnable entry point.
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "0.1.1"
