"""Freefall v1 WebSocket wire protocol helpers and thread-safe async client."""

from __future__ import annotations

import asyncio
import json
import struct
import threading
import time
import uuid
from typing import Any, Callable

import websockets

MEDIA_HEADER = struct.Struct(">BdI")  # kind:uint8, ts:float64, seq:uint32
MEDIA_SCREEN_FRAME = 1
MEDIA_AUDIO_IN = 2
MEDIA_VOICE_OUT = 3


def encode_media_frame(kind: int, ts: float, seq: int, payload: bytes) -> bytes:
    return MEDIA_HEADER.pack(kind, float(ts), int(seq) & 0xFFFFFFFF) + payload


def decode_media_frame(raw: bytes) -> tuple[int, float, int, bytes] | None:
    if len(raw) < MEDIA_HEADER.size:
        return None
    kind, ts, seq = MEDIA_HEADER.unpack_from(raw, 0)
    return int(kind), float(ts), int(seq), raw[MEDIA_HEADER.size :]


def make_envelope(
    kind: str,
    data: dict[str, Any],
    msg_id: str | None = None,
    session_id: str | None = None,
    ts: float = 0.0,
) -> str:
    env: dict[str, Any] = {
        "type": kind,
        "ts": float(ts),
        "data": data,
    }
    if msg_id is not None:
        env["id"] = msg_id
    if session_id is not None:
        env["session"] = session_id
    return json.dumps(env, separators=(",", ":"))


class BrainWsClient:
    """Background-thread asyncio WebSocket connection to the Freefall brain."""

    def __init__(
        self,
        url: str,
        on_event: Callable[[dict[str, Any]], None],
        on_binary: Callable[[int, float, int, bytes], None],
        on_state: Callable[[str, str | None], None],
    ) -> None:
        self.url = url
        self.on_event = on_event
        self.on_binary = on_binary
        self.on_state = on_state

        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ws = None
        self._send_q: asyncio.Queue[str | bytes] | None = None
        self._stop_evt = threading.Event()
        self._connected = False
        self.session_t0 = time.monotonic()

    @property
    def connected(self) -> bool:
        return self._connected

    def clock_ts(self) -> float:
        return max(0.0, time.monotonic() - self.session_t0)

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop_evt.clear()
        self._thread = threading.Thread(target=self._thread_main, name="winflow-ws-client", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_evt.set()
        if self._loop and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._close_ws)
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None

    def _close_ws(self) -> None:
        if self._ws is not None:
            asyncio.create_task(self._ws.close())

    def send_json(
        self,
        kind: str,
        data: dict[str, Any],
        msg_id: str | None = None,
        session_id: str | None = None,
    ) -> str:
        eid = msg_id or uuid.uuid4().hex[:12]
        raw = make_envelope(kind, data, msg_id=eid, session_id=session_id, ts=self.clock_ts())
        self._enqueue(raw)
        return eid

    def send_binary(self, kind: int, seq: int, payload: bytes, ts: float | None = None) -> None:
        frame = encode_media_frame(kind, self.clock_ts() if ts is None else ts, seq, payload)
        self._enqueue(frame)

    def _enqueue(self, item: str | bytes) -> None:
        loop = self._loop
        q = self._send_q
        if loop and q and not loop.is_closed():
            loop.call_soon_threadsafe(q.put_nowait, item)

    def _thread_main(self) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._run())
        finally:
            self._loop.close()

    async def _run(self) -> None:
        self.on_state("connecting", None)
        try:
            import urllib.parse

            host = (urllib.parse.urlparse(self.url).hostname or "").lower()
            is_loopback = host in ("127.0.0.1", "localhost", "::1")
            kwargs = {"max_size": 16 * 1024 * 1024, "open_timeout": 5.0}
            if is_loopback:
                kwargs["proxy"] = None
            async with websockets.connect(self.url, **kwargs) as ws:
                self._ws = ws
                self._send_q = asyncio.Queue()
                self._connected = True
                self.session_t0 = time.monotonic()
                self.on_state("connected", None)

                sender = asyncio.create_task(self._sender(ws))
                try:
                    async for msg in ws:
                        if self._stop_evt.is_set():
                            break
                        if isinstance(msg, bytes):
                            parsed = decode_media_frame(msg)
                            if parsed:
                                self.on_binary(*parsed)
                        else:
                            try:
                                env = json.loads(msg)
                                if isinstance(env, dict):
                                    self.on_event(env)
                            except Exception:
                                pass
                finally:
                    sender.cancel()
        except Exception as exc:
            self.on_state("unreachable", str(exc))
        finally:
            self._connected = False
            self._ws = None
            if not self._stop_evt.is_set():
                self.on_state("off", None)

    async def _sender(self, ws) -> None:
        assert self._send_q is not None
        while not self._stop_evt.is_set():
            item = await self._send_q.get()
            await ws.send(item)
