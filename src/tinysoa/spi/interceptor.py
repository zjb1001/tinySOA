from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional

from tinysoa.core.model import Message, Method, Service


@dataclass
class InvocationContext:
    """Context for a service invocation, passed through the interceptor chain."""

    service: Service
    method: Method
    request: Message
    response: Optional[Message] = None
    error: Optional[Exception] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    start_time: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    end_time: Optional[datetime] = None

    def set_response(self, response: Message) -> None:
        """Set the response and mark end time."""
        self.response = response
        self.end_time = datetime.now(timezone.utc)

    def set_error(self, error: Exception) -> None:
        """Set an error and mark end time."""
        self.error = error
        self.end_time = datetime.now(timezone.utc)

    @property
    def duration_ms(self) -> Optional[float]:
        """Return duration in milliseconds if completed."""
        if self.end_time:
            delta = self.end_time - self.start_time
            return delta.total_seconds() * 1000
        return None


Invoker = Callable[[InvocationContext], Awaitable[None]]


class Interceptor(ABC):
    """Base interceptor interface for request/response interception.

    Interceptors can:
    - Inspect and modify request/response
    - Short-circuit the chain by setting response/error
    - Add metadata for observability
    - Implement cross-cutting concerns (auth, logging, metrics, etc.)
    """

    @abstractmethod
    async def intercept(
        self, context: InvocationContext, next_invoker: Invoker
    ) -> None:
        """Intercept the invocation.

        Args:
            context: The invocation context
            next_invoker: Call this to proceed to the next interceptor/actual invocation

        Implementation should call await next_invoker(context) to continue the chain,
        or set context.response/context.error to short-circuit.
        """
        raise NotImplementedError

    @property
    def priority(self) -> int:
        """Priority for ordering (lower value = earlier in chain). Default is 100."""
        return 100


class InterceptorChain:
    """Manages a chain of interceptors and invokes them in priority order."""

    def __init__(self, actual_invoker: Invoker):
        """
        Args:
            actual_invoker: The final invoker that performs the actual service call
        """
        self._interceptors: List[Interceptor] = []
        self._actual_invoker = actual_invoker

    def add_interceptor(self, interceptor: Interceptor) -> None:
        """Add an interceptor to the chain."""
        self._interceptors.append(interceptor)
        # Sort by priority (lower first)
        self._interceptors.sort(key=lambda i: i.priority)

    def remove_interceptor(self, interceptor: Interceptor) -> None:
        """Remove an interceptor from the chain."""
        if interceptor in self._interceptors:
            self._interceptors.remove(interceptor)

    async def invoke(self, context: InvocationContext) -> None:
        """Execute the interceptor chain."""
        if not self._interceptors:
            # No interceptors, call actual invoker directly
            await self._actual_invoker(context)
            return

        # Build the chain from end to beginning
        def build_chain(index: int) -> Invoker:
            if index >= len(self._interceptors):
                # End of chain, return actual invoker
                return self._actual_invoker

            interceptor = self._interceptors[index]
            next_invoker = build_chain(index + 1)

            async def invoker(ctx: InvocationContext) -> None:
                await interceptor.intercept(ctx, next_invoker)

            return invoker

        # Start the chain
        chain_head = build_chain(0)
        await chain_head(context)


# Built-in implementations live in ``tinysoa.obs.interceptors`` so this SPI
# module has no dependency on the observability layer.
