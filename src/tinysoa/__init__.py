"""tinySOA declarative API facade.

``Service`` is the declarative class decorator; the domain model lives in
:mod:`tinysoa.core.model`.
"""

from .declarative import Service, rpc, service

__all__ = ["Service", "rpc", "service"]
