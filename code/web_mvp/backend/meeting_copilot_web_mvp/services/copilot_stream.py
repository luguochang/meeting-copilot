"""Ephemeral, meeting-scoped SSE fan-out on the application's asyncio loop."""

from __future__ import annotations

import asyncio
import json
from contextlib import contextmanager

POLL_SECONDS = 0.25
MAX_PENDING = 256
DELTA_TYPE = "copilot_v2.delta"


class DeltaInbox:
    """A slow reader must not stall generation or delay readers in other tabs."""

    def __init__(self):
        self.queue: asyncio.Queue[str] = asyncio.Queue(MAX_PENDING)
        self.lagged = False

    def offer(self, frame: str):
        if self.queue.full():
            # Close this stream and let EventSource resume from the durable
            # cursor. Never splice a partial sentence across a dropped chunk.
            self.lagged = True
        elif not self.lagged:
            self.queue.put_nowait(frame)

    def drain(self):
        for _ in range(self.queue.qsize()):
            yield self.queue.get_nowait()

    async def until_next_poll(self):
        # New deltas wake this subscriber immediately, without a SQLite read
        # per chunk or postponing durable event polling on a busy stream.
        loop = asyncio.get_running_loop()
        deadline = loop.time() + POLL_SECONDS
        while not self.lagged and (remaining := deadline - loop.time()) > 0:
            try:
                async with asyncio.timeout(remaining):
                    frame = await self.queue.get()
            except TimeoutError:
                return
            yield frame


@contextmanager
def subscribe(host, meeting_id: str, *, replay_only: bool = False):
    inbox = DeltaInbox()
    if replay_only:
        yield inbox
        return
    state = host.app.state
    if not hasattr(state, "copilot_delta_subscribers"):
        state.copilot_delta_subscribers = {}
    groups = state.copilot_delta_subscribers
    readers = groups.setdefault(meeting_id, set())
    readers.add(inbox)
    try:
        yield inbox
    finally:
        readers.remove(inbox)
        if not readers:
            del groups[meeting_id]


def publish_delta(host, meeting_id: str, payload: dict):
    readers = getattr(host.app.state, "copilot_delta_subscribers", {}).get(meeting_id)
    if not readers:
        return
    event = {"meeting_id": meeting_id, "type": DELTA_TYPE, "payload": payload}
    encoded = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
    # No id or seq: transient frames never advance the durable replay cursor.
    frame = f"event: {DELTA_TYPE}\ndata: {encoded}\n\n"
    for inbox in readers:
        inbox.offer(frame)
