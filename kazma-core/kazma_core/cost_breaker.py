"""Cost Circuit Breaker — Halts agent if cost exceeds threshold without user interaction.

Prevents runaway spending by enforcing a hard cost ceiling. The agent is
halted if total cost exceeds the threshold AND no user interaction has
occurred for the configured timeout window.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from contextvars import copy_context
from dataclasses import dataclass, field
from threading import Lock, Thread
from time import monotonic
from typing import cast

from kazma_core.db.pg_helpers import store_errors

# No load_dotenv() here. It ran at import time, and kazma_core/__init__ imports
# this module, so it loaded a package-relative .env into every process —
# including the document sandbox (audit 2026-09-22). See kazma_core.env_files.

__all__ = ["CostCircuitBreaker", "DEFAULT_HARD_MAX_COST", "DEFAULT_MAX_COST", "DEFAULT_SILENCE_WINDOW_SECONDS", "create_cost_breaker"]

logger = logging.getLogger(__name__)

# Default: $5.00 max cost, 15 minute user silence window
DEFAULT_MAX_COST = 5.00
DEFAULT_SILENCE_WINDOW_SECONDS = 900  # 15 minutes
# Hard ceiling (default 3x the soft max): trips IMMEDIATELY regardless of the
# silence window. Closes the audit gap where an autonomous loop could burn the
# entire soft budget within the 15-minute silence grace period.
DEFAULT_HARD_MAX_COST = 15.00


_UNSET = cast(float, object())
_LIMITS = (
    ("max_cost", "KAZMA_MAX_COST", "safety.max_cost", DEFAULT_MAX_COST),
    ("silence_window_seconds", "KAZMA_SILENCE_WINDOW", "safety.silence_window", DEFAULT_SILENCE_WINDOW_SECONDS),
    ("hard_max_cost", "KAZMA_HARD_MAX_COST", "safety.hard_max_cost", DEFAULT_HARD_MAX_COST),
)


def _cost_breaker_enabled_setting() -> bool:
    """Live ``cost.breaker_enabled``. Missing key means the breaker stays on."""
    try:
        from kazma_core.config_store import get_config_store

        val = get_config_store().get("cost.breaker_enabled")
    except Exception:
        return True
    if val is None:
        return True
    if isinstance(val, str):
        return val.strip().lower() not in {"0", "false", "no", "off", ""}
    return bool(val)


@dataclass
class CostCircuitBreaker:
    """Halts agent if cost exceeds threshold without user interaction.

    The breaker trips when:
    1. Total accumulated cost >= max_cost, AND
    2. No user interaction for >= silence_window_seconds

    This prevents the agent from burning through budget autonomously
    without any human engagement.

    Attributes:
        max_cost: Maximum allowed cost in USD before the breaker can trip.
        silence_window_seconds: How long (seconds) without user interaction
            before the breaker trips.
        current_cost: Running total of accumulated cost.
        last_user_interaction: Timestamp of the last user message.
        _halted: Whether the breaker has tripped.
    """

    max_cost: float = _UNSET
    silence_window_seconds: float = _UNSET
    hard_max_cost: float = _UNSET
    current_cost: float = 0.0
    last_user_interaction: float = field(default_factory=time.time)
    _halted: bool = field(default=False, init=False, repr=False)
    _at_interaction: float = field(default=0, init=False, repr=False)

    def __post_init__(self) -> None:
        self._pending: dict[str, str] = {}
        self._retry_at: float | None = None
        self._reader_thread: Thread | None = None
        self._reader = Lock()
        for name, env, key, default in _LIMITS:
            if getattr(self, name) is _UNSET:
                try:
                    setattr(self, name, float(os.getenv(env, "")))
                except ValueError:
                    setattr(self, name, default)
                    self._pending[name] = key
        self._refresh_limits()

    def _refresh_limits(self) -> None:
        if not self._pending or not self._reader.acquire(blocking=False):
            return
        if self._retry_at is not None and monotonic() < self._retry_at:
            self._reader.release()
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            self._read_limits()
            return
        # Synchronous checks also run inside a turn. Never wait for the store there.
        try:
            self._reader_thread = Thread(target=copy_context().run, args=(self._read_limits,),
                                         name="cost-limits", daemon=True)
            self._reader_thread.start()
        except (RuntimeError, OSError):
            self._retry_at = monotonic() + 5
            self._reader.release()
            logger.warning("Cannot start cost limit reader, will retry")

    def _read_limits(self) -> None:
        from kazma_core.config_store import get_config_store

        try:
            for name, key in list(self._pending.items()):
                try:
                    value = get_config_store().get(key)
                except store_errors() as exc:
                    if self._retry_at is None:
                        logger.warning("Cannot read %s (%s), will retry", key, type(exc).__name__)
                    continue
                del self._pending[name]
                try:
                    limit = float(value)
                except (TypeError, ValueError, OverflowError):
                    continue
                if limit != getattr(self, name):
                    setattr(self, name, limit)
                    self._halted = False  # Recheck a halt under provisional limits, keeping spend.
        finally:
            self._retry_at = monotonic() + 5
            self._reader.release()

    def record_cost(self, amount: float) -> None:
        """Record LLM API cost.

        Args:
            amount: Dollar cost of this API call (must be >= 0).
        """
        if amount < 0:
            raise ValueError(f"Cost amount must be non-negative, got {amount}")
        self.current_cost += amount
        self._refresh_limits()
        logger.debug(
            "Cost recorded: $%.4f (total: $%.4f / $%.2f)",
            amount,
            self.current_cost,
            self.max_cost,
        )
        if self.current_cost >= self.max_cost:
            logger.warning(
                "Cost threshold reached: $%.4f >= $%.2f",
                self.current_cost,
                self.max_cost,
            )

    def record_user_interaction(self) -> None:
        """Reset the silence timer on user message.

        Call this whenever a user sends a message to the agent.
        This prevents the breaker from tripping while the user is
        actively engaged.
        """
        self.last_user_interaction = time.time()
        # If user interacts while halted, un-halt and refresh budget
        if self._halted:
            logger.info("User interaction while halted — resetting cost breaker")
            self._halted = False
            self.current_cost = 0.0
        self._at_interaction = self.current_cost

    def hard_limit_reached(self) -> bool:
        return 0 < self.hard_max_cost <= self.current_cost

    def worker_should_halt(self) -> bool:
        # Chat can latch a halt from spending before the last interaction.
        return self.should_halt(worker=True)

    def should_halt(self, *, worker: bool = False) -> bool:
        """Return True if cost exceeded AND no user interaction for silence window.

        The breaker trips only when BOTH conditions are met:
        1. current_cost >= max_cost
        2. time since last_user_interaction >= silence_window_seconds

        If max_cost <= 0 or KAZMA_DISABLE_COST_BREAKER=1, the cost breaker is disabled.
        """
        self._refresh_limits()
        # Precedence: the env kill switch wins, then the settings flag the
        # TUI writes (``cost.breaker_enabled``). An unset flag keeps the
        # historical breaker on. ``max_cost <= 0`` remains an off switch.
        if os.getenv("KAZMA_DISABLE_COST_BREAKER", "0") == "1":
            return False
        if not _cost_breaker_enabled_setting():
            return False
        if self.max_cost <= 0:
            return False

        if self._halted and not worker:
            return True

        # Hard ceiling: absolute runaway protection — trips immediately,
        # regardless of how recent the last user interaction was. This bounds
        # unattended burn (the soft path waits out the silence window first).
        if self.hard_limit_reached():
            self._halted = True
            logger.warning(
                "Circuit breaker HARD-TRIPPED: $%.4f >= hard ceiling $%.2f",
                self.current_cost,
                self.hard_max_cost,
            )
            return True

        if self.current_cost - (self._at_interaction if worker else 0) < self.max_cost:
            return False

        silence_duration = time.time() - self.last_user_interaction
        if silence_duration >= self.silence_window_seconds:
            self._halted = True
            logger.warning(
                "Circuit breaker TRIPPED: $%.4f spent, %.0fs since last user interaction",
                self.current_cost,
                silence_duration,
            )
            return True

        return False

    def reset(self) -> None:
        """Reset the breaker to initial state.

        Call this at session start or when the user explicitly resets.
        """
        self.current_cost = self._at_interaction = 0.0
        self.last_user_interaction = time.time()
        self._halted = False
        logger.info("Circuit breaker reset")

    @property
    def is_halted(self) -> bool:
        """Whether the breaker has tripped."""
        return self._halted

    @property
    def cost_headroom(self) -> float:
        """Remaining budget before the breaker can trip (USD)."""
        return max(0.0, self.max_cost - self.current_cost)

    @property
    def silence_remaining(self) -> float:
        """Seconds of silence remaining before the breaker trips (if over budget)."""
        if self.current_cost < self.max_cost:
            return float("inf")
        elapsed = time.time() - self.last_user_interaction
        return max(0.0, self.silence_window_seconds - elapsed)

    def status(self) -> dict[str, float | bool]:
        """Return current breaker status for observability / dashboard.

        Returns a dict with:
            - current_cost: Accumulated cost in USD
            - max_cost: Cost threshold in USD
            - cost_headroom: Remaining budget in USD
            - is_halted: Whether the breaker has tripped
            - seconds_since_user: Time since last user interaction
            - silence_remaining: Seconds until breaker trips (inf if under budget)
        """
        self._refresh_limits()
        return {
            "current_cost": self.current_cost,
            "max_cost": self.max_cost,
            "hard_max_cost": self.hard_max_cost,
            "cost_headroom": self.cost_headroom,
            "is_halted": self._halted,
            "seconds_since_user": time.time() - self.last_user_interaction,
            "silence_remaining": self.silence_remaining,
        }


def create_cost_breaker(
    max_cost: float | None = None,
    silence_window: float | None = None,
) -> CostCircuitBreaker:
    """Factory to create a CostCircuitBreaker with configured thresholds.

    Args:
        max_cost: Maximum cost in USD. Checks KAZMA_MAX_COST, then
            safety.max_cost, then DEFAULT_MAX_COST.
        silence_window: Silence window in seconds. Checks KAZMA_SILENCE_WINDOW,
            then safety.silence_window, then DEFAULT_SILENCE_WINDOW_SECONDS.
    """
    kwargs: dict[str, float] = {}
    if max_cost is not None:
        kwargs["max_cost"] = max_cost
    if silence_window is not None:
        kwargs["silence_window_seconds"] = silence_window
    return CostCircuitBreaker(**kwargs)


def note_person_acted() -> None:
    """A person started, retried or approved work: swarm workers may spend again."""
    worker_breaker().record_user_interaction()


# One per server: a swarm started without a chat (/swarm) needs it too.
_runner_breaker: CostCircuitBreaker | None = None
_runner_lock = Lock()


def register_runner_breaker(breaker: CostCircuitBreaker) -> None:
    global _runner_breaker
    with _runner_lock:
        _runner_breaker = breaker


def worker_breaker() -> CostCircuitBreaker:
    """Standalone swarms also share one budget. May read settings."""
    global _runner_breaker
    with _runner_lock:
        if _runner_breaker is None:
            _runner_breaker = create_cost_breaker()
        return _runner_breaker
