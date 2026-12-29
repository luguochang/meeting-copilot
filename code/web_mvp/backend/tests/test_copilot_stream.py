"""Exercise the actual ASGI meeting stream without a network listener or model."""

import asyncio
import json
import threading
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from meeting_copilot_web_mvp.app import create_app
from meeting_copilot_web_mvp.services import copilot_stream

PATH = "/v2/meetings/a/events"


def delta(text, job_id="job"):
    return {
        "job_id": job_id, "kind": "deep_answer", "headline": "幂等",
        "delta": text, "user_request": "怎样重试？", "time_range_ms": {"start_ms": 0, "end_ms": 21},
    }


def unpack(frame):
    return json.loads(frame.split("data: ", 1)[1])


def append_status(db, body):
    with db._write_transaction():
        return db._append_event_locked(
            meeting_id="a", event_type="copilot_v2.status", aggregate_type="meeting_intelligence",
            aggregate_id="job", occurred_at_ms=1100, idempotency_key="job:delivered",
            payload={"status": "delivered", "job_id": "job", "card": {"body": body}},
        )


class Stream:
    def __init__(self, app, path=PATH):
        self.app = app
        self.path = path
        self.disconnected = asyncio.Event()
        self.frames = asyncio.Queue()

    async def receive(self):
        await self.disconnected.wait()
        return {"type": "http.disconnect"}

    async def send(self, message):
        if message["type"] == "http.response.start":
            assert message["status"] == 200
            assert dict(message["headers"])[b"content-type"].startswith(b"text/event-stream")
        if message.get("body"):
            self.frames.put_nowait(message["body"].decode())

    async def next_frame(self):
        return await asyncio.wait_for(self.frames.get(), timeout=2)

    async def __aenter__(self):
        scope = {
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1", "method": "GET", "scheme": "http", "path": self.path,
            "query_string": b"after_seq=1", "headers": [(b"accept", b"text/event-stream")],
        }
        self.task = asyncio.create_task(self.app(scope, self.receive, self.send))
        assert (await self.next_frame()).startswith(": heartbeat after_seq=1")
        return self

    async def __aexit__(self, *args):
        self.disconnected.set()
        await asyncio.wait_for(self.task, timeout=2)


@pytest.fixture
def host(tmp_path):
    app = create_app(data_dir=tmp_path, prewarm_funasr=False)
    db = app.state.v2_persistence
    for meeting_id in ["a", "b"]:
        db.create_meeting(meeting_id=meeting_id, title=None, now_ms=1000)
    try:
        yield SimpleNamespace(app=app)
    finally:
        db.close()


def test_stream_broadcast_is_meeting_local_and_does_not_advance_replay_cursor(host):
    db = host.app.state.v2_persistence
    chunks = ["**先识别请求**", "\n- 再重试"]

    async def check():
        async with Stream(host.app) as one, Stream(host.app) as two, Stream(host.app, PATH.replace("/a/", "/b/")) as other:
            for text in chunks:
                copilot_stream.publish_delta(host, "a", delta(text))
            copilot_stream.publish_delta(host, "b", delta("独立"))
            assert unpack(await other.next_frame())["payload"] == delta("独立")
            assert [e["type"] for e in db.list_events("a")] == ["meeting.started"]
            assert append_status(db, "".join(chunks)) == 2
            for subscriber in [one, two]:
                for text in chunks:
                    frame = await subscriber.next_frame()
                    assert frame.startswith("event: copilot_v2.delta\n") and "\nid:" not in frame
                    assert unpack(frame) == {"meeting_id": "a", "type": "copilot_v2.delta", "payload": delta(text)}
                terminal = await subscriber.next_frame()
                assert terminal.startswith("id: 2\nevent: copilot_v2.status\n")
                assert unpack(terminal)["payload"]["card"]["body"] == "".join(chunks)
        assert not host.app.state.copilot_delta_subscribers

    asyncio.run(check())
    copilot_stream.publish_delta(host, "a", delta("无订阅"))
    client = TestClient(host.app)
    page = client.get(PATH + "?after_seq=1").json()
    assert [e["type"] for e in page["events"]] == ["copilot_v2.status"]
    assert page["last_seq"] == 2
    once = client.get(PATH + "?once=true&after_seq=1", headers={"Accept": "text/event-stream"})
    assert "copilot_v2.delta" not in once.text and "id: 2" in once.text


def test_deltas_wake_subscribers_without_polling_sqlite_per_token(host, monkeypatch):
    monkeypatch.setattr(copilot_stream, "POLL_SECONDS", 10.0)
    db = host.app.state.v2_persistence
    reads = []
    original = db.list_event_page

    def read_page(*args, **kwargs):
        reads.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(db, "list_event_page", read_page)

    async def check():
        async with Stream(host.app) as stream:
            for index in range(20):
                item = delta(str(index), job_id=f"job-{index % 2}")
                copilot_stream.publish_delta(host, "a", item)
                assert unpack(await stream.next_frame())["payload"] == item
        assert not host.app.state.copilot_delta_subscribers
        assert len(reads) == 1

    asyncio.run(check())


def test_final_chunk_precedes_terminal_even_when_it_arrives_during_outbox_poll(host, monkeypatch):
    db = host.app.state.v2_persistence
    original = db.list_event_page
    release_read = threading.Event()

    async def check():
        started = asyncio.Event()
        loop = asyncio.get_running_loop()

        def delayed(*args, **kwargs):
            loop.call_soon_threadsafe(started.set)
            assert release_read.wait(timeout=3)
            return original(*args, **kwargs)

        async with Stream(host.app) as subscriber:
            monkeypatch.setattr(db, "list_event_page", delayed)
            try:
                await asyncio.wait_for(started.wait(), timeout=2)
                copilot_stream.publish_delta(host, "a", delta("最后一个字"))
                append_status(db, "最后一个字")
            finally:
                release_read.set()
            assert unpack(await subscriber.next_frame())["payload"] == delta("最后一个字")
            assert (await subscriber.next_frame()).startswith("id: 2\nevent: copilot_v2.status\n")

    asyncio.run(check())


def test_slow_reader_and_one_shot_replay_do_not_block_other_subscribers(host, monkeypatch):
    monkeypatch.setattr(copilot_stream, "MAX_PENDING", 1)
    with copilot_stream.subscribe(host, "a", replay_only=True) as replay:
        with copilot_stream.subscribe(host, "a") as slow, copilot_stream.subscribe(host, "a") as fast:
            for text in ("前", "后"):
                copilot_stream.publish_delta(host, "a", delta(text))
                assert [unpack(part)["payload"] for part in fast.drain()] == [delta(text)]
            assert slow.lagged and not fast.lagged
            assert [unpack(part)["payload"] for part in slow.drain()] == [delta("前")]
            assert not list(replay.drain())
    assert not host.app.state.copilot_delta_subscribers
