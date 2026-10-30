"""Append-only event store with idempotent appends and optional JSONL persistence."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator

from .events import Event, from_dict, to_dict
from .trace import trace


class DuplicateEventError(Exception):
    """Same event_id appended again with a different payload."""


def _payload(event: Event) -> dict:
    data = to_dict(event)
    data.pop("seq")
    data.pop("recorded_at")
    return data


class EventStore:
    def __init__(
        self,
        path: str | Path | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ):
        self._events: list[Event] = []
        self._by_id: dict[str, Event] = {}
        self._clock = clock
        self._path = Path(path) if path else None
        if self._path and self._path.exists():
            for line in self._path.read_text().splitlines():
                if line.strip():
                    event = from_dict(json.loads(line))
                    self._events.append(event)
                    self._by_id[event.event_id] = event

    def append(self, *events: Event) -> list[Event]:
        """Append events atomically. Re-sending an identical event is a no-op
        (messages arrive twice); re-using an id for a different payload fails."""
        new: list[Event] = []
        for event in events:
            existing = self._by_id.get(event.event_id)
            if existing is not None:
                if _payload(existing) != _payload(event):
                    trace("EventStore", f"{event.event_id}: CONFLICT, same id, different payload")
                    raise DuplicateEventError(event.event_id)
                trace("EventStore", f"{event.event_id}: duplicate of seq {existing.seq}, skipped")
                continue
            if any(e.event_id == event.event_id for e in new):
                raise DuplicateEventError(event.event_id)
            new.append(event)

        recorded_at = self._clock()
        stamped = [
            replace(e, seq=len(self._events) + i + 1, recorded_at=recorded_at)
            for i, e in enumerate(new)
        ]
        if self._path and stamped:
            with self._path.open("a") as f:
                for e in stamped:
                    f.write(json.dumps(to_dict(e)) + "\n")
            trace("EventStore", f"wrote {len(stamped)} line(s) to {self._path.name}")
        self._events.extend(stamped)
        self._by_id.update((e.event_id, e) for e in stamped)
        for e in stamped:
            trace("EventStore", f"appended seq {e.seq} {e.event_id} (recorded_at {recorded_at:%a %H:%M})")
        if len(stamped) > 1:
            trace("EventStore", f"{len(stamped)} events appended atomically")
        return stamped

    def get(self, event_id: str) -> Event | None:
        return self._by_id.get(event_id)

    def events(self, known_at: datetime | int | None = None) -> Iterator[Event]:
        """Events as known at a point in knowledge time: a timestamp or a seq."""
        for e in self._events:
            if known_at is None:
                yield e
            elif isinstance(known_at, int):
                if e.seq > known_at:
                    return
                yield e
            elif e.recorded_at <= known_at:
                yield e
            else:
                return

    @property
    def head(self) -> int:
        return len(self._events)
