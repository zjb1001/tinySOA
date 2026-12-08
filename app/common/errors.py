"""Application-level errors.

Framework failures keep using :mod:`tinysoa.core.errors`; this module only adds
the business errors the demo needs.  ``TransientPaymentError`` is deliberately a
:class:`~tinysoa.core.errors.TinySOAError` so it stays inside the framework's
error hierarchy while remaining selectively retryable.
"""

from __future__ import annotations

from tinysoa.core.errors import TinySOAError


class TransientPaymentError(TinySOAError):
    """A payment attempt failed for a reason that is worth retrying."""
