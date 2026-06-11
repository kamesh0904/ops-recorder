"""In-memory WorkSignal store.

Acts as the single source of truth for all detected signals during a session.
Everything in the app reads and writes through this interface so that swapping
to a persistent backend (Supabase, Postgres, etc.) only requires changing this
file — the rest of the codebase stays untouched.

Usage:
    from storage.workSignalStore import store

    store.save(signal)
    all_signals = store.get_all()
    signal = store.get("abc123")
    store.update_resolved("abc123", resolved=True)
    store.clear()
"""

from __future__ import annotations

from typing import Optional

from models.workSignal import WorkSignal


class WorkSignalStore:
    """Thread-safe(ish) in-memory store backed by a plain dict.

    For the MVP, the store lives in process memory. There is no persistence
    between restarts — that is intentional. When persistence is needed, replace
    the dict with a Supabase / Postgres client and keep the same public interface.
    """

    def __init__(self) -> None:
        self._signals: dict[str, WorkSignal] = {}

    # ------------------------------------------------------------------
    # Write operations
    # ------------------------------------------------------------------

    def save(self, signal: WorkSignal) -> None:
        """Persist (or overwrite) a WorkSignal.

        If a signal with the same ``id`` already exists it will be replaced,
        so re-syncing the same item is idempotent.

        Args:
            signal: The ``WorkSignal`` to store.
        """
        self._signals[signal.id] = signal

    def save_many(self, signals: list[WorkSignal]) -> None:
        """Convenience method to save a batch of signals at once.

        Args:
            signals: List of ``WorkSignal`` instances.
        """
        for signal in signals:
            self.save(signal)

    def update_resolved(self, signal_id: str, resolved: bool) -> bool:
        """Mark a signal as resolved or re-open it.

        ``WorkSignal`` is a Pydantic model (immutable by default), so we
        rebuild the instance with the updated field.

        Args:
            signal_id: The ``id`` of the signal to update.
            resolved:  ``True`` to mark resolved, ``False`` to re-open.

        Returns:
            ``True`` if the signal was found and updated, ``False`` otherwise.
        """
        signal = self._signals.get(signal_id)
        if signal is None:
            return False
        updated = signal.model_copy(update={"resolved": resolved})
        self._signals[signal_id] = updated
        return True

    def clear(self) -> None:
        """Remove all signals from the store.

        Useful for tests and manual resets between syncs.
        """
        self._signals.clear()

    # ------------------------------------------------------------------
    # Read operations
    # ------------------------------------------------------------------

    def get(self, signal_id: str) -> Optional[WorkSignal]:
        """Retrieve a single signal by its ID.

        Args:
            signal_id: The deterministic signal ID (SHA-1 hash).

        Returns:
            The ``WorkSignal`` if found, ``None`` otherwise.
        """
        return self._signals.get(signal_id)

    def get_all(self) -> list[WorkSignal]:
        """Return all stored signals, sorted by priority then detection time.

        Priority order: high → medium → low.

        Returns:
            Sorted list of all ``WorkSignal`` instances.
        """
        priority_order = {"high": 0, "medium": 1, "low": 2}
        return sorted(
            self._signals.values(),
            key=lambda s: (priority_order.get(s.priority, 99), s.detected_at),
        )

    def count(self) -> int:
        """Return the total number of signals currently in the store."""
        return len(self._signals)


# ---------------------------------------------------------------------------
# Singleton — import this everywhere instead of instantiating WorkSignalStore
# ---------------------------------------------------------------------------
store = WorkSignalStore()
