"""Run the engine for each camera, and carry its output on a loopback port.

Home Assistant lets go2rtc execute the ffmpeg binary and nothing else, so an
`exec:` source is not available to us. An HTTP source is: go2rtc reads
MPEG-TS over HTTP, and so does the stream component.

The engine is a process of its own because it blocks on its socket. It needs
only the standard library and ffmpeg, so Home Assistant's interpreter runs it.
"""

import asyncio
import contextlib
import logging
import os
import sys
from functools import partial
from pathlib import Path
from typing import Any

from aiohttp import web
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import CONF_AUDIO, CONF_H264, DOMAIN

_LOGGER = logging.getLogger(__name__)

# A reader has to see a transport packet from its first byte, so only whole
# packets are handed on.
PACKET = 188
CHUNK = PACKET * 32
# What a reader may fall behind by before it loses a moment of the stream.
BACKLOG = 256
# The camera sends all the time. Finding it and opening the session takes a
# few seconds; a silence longer than this is a call that has died.
SILENCE = 30
# How long the engine has to hang up before it is killed. It gives ffmpeg
# five seconds of its own.
CLOSE_TIMEOUT = 7
# A new call costs a few packets on the LAN, so retry soon, and back off only
# as far as a camera that is switched off for the day deserves.
RETRY = 5
STEADY = 60
MAX_RETRY = 60


async def _log(stderr: asyncio.StreamReader) -> str:
    """Drain the engine's progress, and keep its last word.

    Draining is not optional: a full stderr pipe would stall the engine.
    """
    said = ""
    async for line in stderr:
        said = line.decode(errors="replace").rstrip()
        _LOGGER.debug("engine: %s", said)
    return said


async def _finish(process: asyncio.subprocess.Process, within: float) -> bool:
    """Wait for the engine to be gone; False if it is not in time.

    asyncio reports the end of a process only once its output has been read to
    the end, so what is left of the stream has to be read and dropped.
    """
    try:
        async with asyncio.timeout(within):
            while await process.stdout.read(CHUNK):
                pass
            await process.wait()
    except TimeoutError:
        return False
    return True


async def _close(process: asyncio.subprocess.Process) -> None:
    """Ask the engine to hang up the call, and insist if it does not."""
    with contextlib.suppress(ProcessLookupError):
        process.terminate()
    if not await _finish(process, CLOSE_TIMEOUT):
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        await _finish(process, CLOSE_TIMEOUT)


def signal(device_id: str) -> str:
    """The dispatcher signal that says a camera came or went."""
    return f"{DOMAIN}_{device_id}"


class Feed:
    """One camera's call, held open and fanned out to its readers."""

    def __init__(
        self,
        hass: HomeAssistant,
        device_id: str,
        device: dict[str, str],
        options: dict[str, Any],
    ) -> None:
        self._hass = hass
        self._device_id = device_id
        self._name = device["name"] or device_id
        # Every entity gives all of it: whichever is added first names the
        # device, and a nameless one would take the account's email instead.
        self.device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            manufacturer="Victure",
            model=device["model"],
            name=device["name"] or device["model"] or "Victure",
        )
        self._env = {
            "VICTURE_UUID": device_id,
            "VICTURE_SECRET": device["secret"],
            "VICTURE_H264": "1" if options[CONF_H264] else "0",
            "VICTURE_AUDIO": "1" if options[CONF_AUDIO] else "0",
        }
        self._readers: set[asyncio.Queue[bytes]] = set()
        self._task: asyncio.Task[None] | None = None
        self._process: asyncio.subprocess.Process | None = None
        self.streaming = False

    def start(self) -> None:
        """Place the call, and hold it until the feed is closed."""
        self._task = asyncio.create_task(
            self._call(), name=f"victure {self._device_id}"
        )

    async def async_close(self) -> None:
        """Hang up. The engine is gone when this returns."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def async_move(self, direction: str, seconds: float) -> None:
        """Turn the camera for a moment, on the call that is running."""
        if self._process is None or not self.streaming:
            raise HomeAssistantError(f"{self._name} is not connected")
        try:
            self._process.stdin.write(f"{direction} {seconds}\n".encode())
            await self._process.stdin.drain()
        except ConnectionError as error:
            raise HomeAssistantError(f"{self._name} is gone") from error

    @contextlib.asynccontextmanager
    async def reader(self):
        """A queue of packet-aligned chunks, for as long as it is read."""
        queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=BACKLOG)
        self._readers.add(queue)
        try:
            yield queue
        finally:
            self._readers.discard(queue)

    def _set_streaming(self, streaming: bool) -> None:
        if streaming != self.streaming:
            self.streaming = streaming
            async_dispatcher_send(self._hass, signal(self._device_id))

    async def _call(self) -> None:
        """Place the call, and place it again whenever it ends."""
        wait = RETRY
        warned = False
        while True:
            started = self._hass.loop.time()
            said, carried = "", False
            try:
                carried, said = await self._once()
            except Exception:
                # One camera's failure must not take the others with it.
                _LOGGER.exception("%s: could not run the engine", self._name)
            if carried:
                _LOGGER.info("%s: the call ended: %s", self._name, said)
                warned = False
            else:
                # Say it once: a camera that is off is asked every minute.
                level = logging.DEBUG if warned else logging.WARNING
                _LOGGER.log(level, "%s did not stream: %s", self._name, said)
                warned = True
            lived = self._hass.loop.time() - started
            steady = carried and lived > STEADY
            wait = RETRY if steady else min(wait * 2, MAX_RETRY)
            await asyncio.sleep(wait)

    async def _once(self) -> tuple[bool, str]:
        """One call: whether it carried a stream, and the engine's last word."""
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "engine",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=Path(__file__).parent,
            env=os.environ | self._env,
        )
        self._process = process
        logger = asyncio.create_task(_log(process.stderr))
        carried = False
        held = b""
        try:
            while True:
                async with asyncio.timeout(SILENCE):
                    data = await process.stdout.read(CHUNK)
                if not data:
                    break
                held += data
                whole = len(held) - len(held) % PACKET
                if whole:
                    self._publish(held[:whole])
                    held = held[whole:]
                    carried = True
                    self._set_streaming(True)
        except TimeoutError:
            _LOGGER.debug("%s: silent for %s s", self._name, SILENCE)
        finally:
            self._process = None
            self._set_streaming(False)
            await _close(process)
            said = await logger
        return carried, said

    def _publish(self, chunk: bytes) -> None:
        """Hand the chunk to every reader, and never wait for a slow one."""
        for queue in self._readers:
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(chunk)


async def async_serve(
    hass: HomeAssistant, entry: ConfigEntry, feeds: dict[str, Feed]
) -> int:
    """Hold a call to each camera, serve them all, and return the port."""
    app = web.Application()
    app.router.add_get("/{device_id}", partial(_handle, feeds))
    # A reader never leaves on its own, so do not wait for one at shutdown.
    runner = web.AppRunner(app, shutdown_timeout=1)

    async def async_stop(*_: Any) -> None:
        await asyncio.gather(*(feed.async_close() for feed in feeds.values()))
        await runner.cleanup()

    entry.async_on_unload(async_stop)
    # Entries are not unloaded when Home Assistant stops, only on a reload.
    entry.async_on_unload(
        hass.bus.async_listen("homeassistant_stop", async_stop)
    )
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    for feed in feeds.values():
        feed.start()
    return int(runner.addresses[0][1])


async def _handle(
    feeds: dict[str, Feed], request: web.Request
) -> web.StreamResponse:
    """Read one camera's feed until the reader goes away."""
    feed = feeds.get(request.match_info["device_id"])
    if feed is None:
        raise web.HTTPNotFound
    response = web.StreamResponse(headers={"Content-Type": "video/mp2t"})
    await response.prepare(request)
    with contextlib.suppress(ConnectionError):
        async with feed.reader() as queue:
            while True:
                await response.write(await queue.get())
    return response
