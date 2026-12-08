class TinySOAError(Exception):
    """Base exception for tinySOA."""


class ValidationError(TinySOAError):
    """Raised when model validation fails."""


class StateError(TinySOAError):
    """Raised on invalid state transitions or operations."""


class NotFoundError(TinySOAError):
    """Raised when an entity is not found."""


class DuplicateError(TinySOAError):
    """Raised when duplicate identifiers are detected."""


class DependencyError(TinySOAError):
    """Raised when service dependencies are invalid or unsatisfied."""


class UnavailableError(TinySOAError):
    """Raised when a service or transport is not available."""


class DecodeError(TinySOAError):
    """Raised when request/response encoding or decoding fails."""


class RemoteError(TinySOAError):
    """Raised when a remote service reports a failure."""


class BusinessError(TinySOAError):
    """Marker for expected business rejections.

    Framework policies must not retry it or count it as an infrastructure
    failure.  Applications may raise it instead of returning a rejection dict,
    but should not mix both styles for the same outcome.
    """


class RateLimitExceededError(BusinessError):
    """An invocation was rejected by a rate limiter.

    This is an expected rejection: ``RetryPolicy`` must not retry it and
    ``CircuitBreaker`` must not count it as an infrastructure failure.
    """


class InvalidMethodIdentityError(BusinessError):
    """A Method's id and name resolve to different canonical methods.

    Rate limiting rejects such an invocation instead of charging an
    ambiguous bucket; the invocation is malformed and not retryable.
    """
