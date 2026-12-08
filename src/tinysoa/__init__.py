"""tinySOA declarative API facade.

``Service`` is the declarative class decorator; the domain model lives in
:mod:`tinysoa.core.model`.
"""

from .declarative import (
    BoundEventGroup,
    EventGroup,
    Service,
    SomeIPBind,
    eventgroup,
    rpc,
    service,
    start_services,
    stop_services,
)

__all__ = [
    "BoundEventGroup",
    "EventGroup",
    "Service",
    "SomeIPBind",
    "eventgroup",
    "rpc",
    "service",
    "start_services",
    "stop_services",
]
