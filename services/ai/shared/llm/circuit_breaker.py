"""
Circuit Breaker - Prevents cascade failures when external services degrade.
States: CLOSED (normal) -> OPEN (failing) -> HALF_OPEN (testing recovery)

Promoted from admin_chat/app/core/circuit_breaker.py, which had zero
service-local coupling and was already the platform's most complete
implementation (the only one with metrics and a proper half-open recovery
test). admin_chat's private copy is left in place for now — see the
migration roadmap in /root/.claude/plans/splendid-conjuring-dream.md for
when callers switch to importing this shared copy instead.
"""
import time
import asyncio
import logging
from enum import Enum
from typing import Callable, Any, Optional

logger = logging.getLogger("hiva.circuit_breaker")


class CircuitState(Enum):
    CLOSED = "closed"       # Normal operation
    OPEN = "open"           # Failing, reject calls
    HALF_OPEN = "half_open"  # Testing recovery


class CircuitBreakerOpen(Exception):
    """Raised when circuit is open and calls are rejected"""
    def __init__(self, name: str, retry_after: float):
        self.name = name
        self.retry_after = retry_after
        super().__init__(
            f"Circuit '{name}' is OPEN. Retry after {retry_after:.1f}s"
        )


class CircuitBreaker:
    """
    Circuit breaker for external service calls.

    - CLOSED: Calls pass through. Track failures.
    - OPEN: All calls rejected immediately. Wait for recovery_timeout.
    - HALF_OPEN: Allow half_open_max_calls to test. If they succeed, close.
    """

    def __init__(
        self,
        name: str,
        failure_threshold: int = 5,
        recovery_timeout: float = 30.0,
        half_open_max_calls: int = 1,
    ):
        self.name = name
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self.half_open_max_calls = half_open_max_calls

        self._state = CircuitState.CLOSED
        self._failure_count = 0
        self._success_count = 0
        self._last_failure_time: Optional[float] = None
        self._half_open_calls = 0
        self._lock = asyncio.Lock()

        # Metrics
        self.total_calls = 0
        self.total_failures = 0
        self.total_rejections = 0
        self.times_opened = 0

    @property
    def state(self) -> CircuitState:
        return self._state

    @property
    def state_value(self) -> int:
        """Numeric state for metrics: 0=closed, 1=half_open, 2=open"""
        return {
            CircuitState.CLOSED: 0,
            CircuitState.HALF_OPEN: 1,
            CircuitState.OPEN: 2,
        }[self._state]

    def _time_until_reset(self) -> float:
        if self._last_failure_time is None:
            return 0.0
        elapsed = time.time() - self._last_failure_time
        return max(0.0, self.recovery_timeout - elapsed)

    def _should_attempt_reset(self) -> bool:
        if self._last_failure_time is None:
            return True
        return (time.time() - self._last_failure_time) >= self.recovery_timeout

    async def call(self, func: Callable, *args, **kwargs) -> Any:
        """Execute function with circuit breaker protection."""
        async with self._lock:
            self.total_calls += 1

            if self._state == CircuitState.OPEN:
                if self._should_attempt_reset():
                    self._state = CircuitState.HALF_OPEN
                    self._half_open_calls = 0
                    logger.info(f"Circuit '{self.name}' transitioning to HALF_OPEN")
                else:
                    self.total_rejections += 1
                    raise CircuitBreakerOpen(self.name, self._time_until_reset())

            if self._state == CircuitState.HALF_OPEN:
                if self._half_open_calls >= self.half_open_max_calls:
                    self.total_rejections += 1
                    raise CircuitBreakerOpen(self.name, self._time_until_reset())
                self._half_open_calls += 1

        # Execute outside lock to allow concurrent calls in CLOSED state
        try:
            result = await func(*args, **kwargs)
            await self._on_success()
            return result
        except Exception:
            await self._on_failure()
            raise

    async def _on_success(self):
        async with self._lock:
            self._success_count += 1
            if self._state == CircuitState.HALF_OPEN:
                self._state = CircuitState.CLOSED
                self._failure_count = 0
                logger.info(f"Circuit '{self.name}' CLOSED (recovered)")
            # Decay failure count on success
            self._failure_count = max(0, self._failure_count - 1)

    async def _on_failure(self):
        async with self._lock:
            self._failure_count += 1
            self.total_failures += 1
            self._last_failure_time = time.time()

            if self._state == CircuitState.HALF_OPEN:
                # Failed during recovery test, reopen
                self._state = CircuitState.OPEN
                self.times_opened += 1
                logger.warning(f"Circuit '{self.name}' re-OPENED (recovery failed)")
            elif self._failure_count >= self.failure_threshold:
                self._state = CircuitState.OPEN
                self.times_opened += 1
                logger.critical(
                    f"Circuit '{self.name}' OPENED after {self._failure_count} failures"
                )

    def reset(self):
        """Manually reset circuit to closed state."""
        self._state = CircuitState.CLOSED
        self._failure_count = 0
        self._half_open_calls = 0
        self._last_failure_time = None

    def get_stats(self) -> dict:
        """Get circuit breaker statistics."""
        return {
            "name": self.name,
            "state": self._state.value,
            "failure_count": self._failure_count,
            "total_calls": self.total_calls,
            "total_failures": self.total_failures,
            "total_rejections": self.total_rejections,
            "times_opened": self.times_opened,
            "time_until_reset": self._time_until_reset(),
        }


__all__ = ["CircuitBreaker", "CircuitBreakerOpen", "CircuitState"]
