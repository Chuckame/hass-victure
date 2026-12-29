"""One Victure camera's LAN live stream, as MPEG-TS on stdout.

The camera is found on the LAN, a local P2P session is opened, and its cleartext
HEVC (H.265) video and G.711 A-law audio are fed to ffmpeg, which muxes them. No
cloud is involved: the camera's `secret` is all a session needs.
"""

from __future__ import annotations

import os
import queue
import signal
import subprocess
import sys
import threading
import time

from . import lan
from .session import DIRECTIONS, Frame, Session

MAX_STEP = 1.0   # seconds. the motors cross half the picture in less


def log(*a) -> None:
    print("[stream]", *a, file=sys.stderr, flush=True)


def _find(uuid: str, timeout: float = 4.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        for f in lan.search(want=uuid, timeout=1.0):
            if f.uuid == uuid:
                return f
    raise ConnectionError("camera not found on the local network")


class _Feed(threading.Thread):
    """Writes one stream to its ffmpeg pipe. ffmpeg pauses whichever input is ahead
    until the other catches up, so each pipe needs its own writer: a single one would
    block on the paused pipe and never deliver what ffmpeg is waiting for."""

    def __init__(self, fd: int) -> None:
        super().__init__(daemon=True)
        self.fd = fd
        self.q: queue.Queue[bytes | None] = queue.Queue(maxsize=300)

    def put(self, data: bytes) -> None:
        try:
            self.q.put_nowait(data)
        except queue.Full:
            raise BrokenPipeError("ffmpeg stopped reading") from None

    def finish(self) -> None:
        """Close the pipe once what is queued has been written."""
        try:
            self.q.put_nowait(None)
        except queue.Full:
            pass  # ffmpeg is stuck: the caller terminates it, which ends run()

    def run(self) -> None:
        try:
            while (data := self.q.get()) is not None:
                while data:
                    data = data[os.write(self.fd, data):]
        except OSError:
            pass  # ffmpeg is gone: the main loop notices
        finally:
            os.close(self.fd)


class _Mover:
    """Turns the camera as stdin asks, in lines of `<direction> <seconds>`. The stop is
    timed here, beside the camera's socket, so that nothing upstream can delay it."""

    def __init__(self, sess: Session) -> None:
        self.sess = sess
        self.asked: queue.Queue[tuple[str, float]] = queue.Queue()
        self.until: float | None = None
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        # unbuffered: a thread blocked in a buffered read makes python abort on exit
        with open(0, "rb", buffering=0, closefd=False) as stdin:
            for line in stdin:
                try:
                    direction, seconds = line.decode().split()
                    step = min(max(float(seconds), 0.0), MAX_STEP)
                except ValueError:
                    continue
                if direction in DIRECTIONS:
                    self.asked.put((direction, step))

    def service(self) -> float:
        """Start or stop what is due; returns how long the caller may wait."""
        now = time.monotonic()
        if self.until is not None and now >= self.until:
            self.halt()
        if self.until is None:
            try:
                direction, step = self.asked.get_nowait()
            except queue.Empty:
                return 0.05
            self.until = now + step      # first, so that halt() covers a failed send
            self.sess.turn(direction)
        return min(0.05, max(0.001, self.until - now))

    def halt(self) -> None:
        if self.until is not None:
            self.until = None
            self.sess.turn(None)


def _ffmpeg(vfd: int, afd: int, audio: bool, fps: int, h264: bool) -> subprocess.Popen:
    # low-latency input: the stream always starts on a keyframe (VPS/SPS/PPS/IDR),
    # so ffmpeg can emit at once. probesize is a *max*, but on a low-bitrate pipe a
    # large one makes ffmpeg wait to read that many bytes first, so keep it small.
    # stamp both live pipes by arrival time so ffmpeg interleaves them in real time
    # (two live sources with independent clocks otherwise stall each other). -copyts
    # keeps both on that clock: ffmpeg would otherwise shift only the video to zero,
    # see the audio as decades ahead, and stop reading it. For the same reason no
    # input rate is forced: the camera's varies (10 fps at night).
    wall = ["-use_wallclock_as_timestamps", "1"]
    vlow = ["-flags", "low_delay", "-probesize", "32768", "-analyzeduration", "0",
            "-fpsprobesize", "0", *wall]
    alow = ["-probesize", "2048", "-analyzeduration", "0", *wall]
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-copyts", *vlow,
           "-f", "hevc", "-i", f"/dev/fd/{vfd}"]
    pass_fds = [vfd]
    maps = ["-map", "0:v"]
    if audio:
        cmd += [*alow, "-f", "alaw", "-ar", "8000", "-ac", "1", "-i", f"/dev/fd/{afd}"]
        pass_fds.append(afd)
        # 16 kHz: at 8 kHz an AAC frame lasts 128 ms, more than the 100 ms ffmpeg lets
        # one input run ahead, so it would keep pausing the video.
        # the camera sends audio in bursts, so arrival times bunch up, and mp4 refuses
        # two packets on one instant. async lays the samples out evenly, and follows
        # the arrival clock by stretching them a little.
        maps += ["-map", "1:a", "-af", "aresample=16000:async=1000",
                 "-c:a", "aac", "-b:a", "48k"]
    if h264:
        # browsers (Chrome) can't play H.265; transcode to H.264. ultrafast /
        # zerolatency keeps it light and low-latency for a live view. the fine time
        # base keeps frames that arrive close together from being dropped.
        cmd += maps + ["-fps_mode", "vfr", "-enc_time_base:v", "1:90000",
                       "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
                       "-pix_fmt", "yuv420p", "-g", str(fps * 2)]
    else:
        cmd += maps + ["-c:v", "copy"]
    cmd += ["-muxdelay", "0", "-muxpreload", "0", "-flush_packets", "1",
            "-f", "mpegts", "pipe:1"]
    return subprocess.Popen(cmd, pass_fds=pass_fds, stdin=subprocess.DEVNULL,
                            stdout=sys.stdout.fileno())


def run(uuid: str, secret: str, audio: bool = True, fps: int = 10,
        h264: bool = True, verbose: bool = False) -> None:
    """Stream until the camera, the network, or a signal ends it."""
    found = _find(uuid)
    sess = Session(found, secret, verbose=verbose)
    sess.open()
    log(f"session open to {found.ip}:{found.port}; starting live")

    vr, vw = os.pipe()
    ar, aw = os.pipe()
    ff = _ffmpeg(vr, ar, audio, fps, h264)
    os.close(vr)
    os.close(ar)
    video_feed, audio_feed = _Feed(vw), _Feed(aw)
    video_feed.start()
    audio_feed.start()
    if not audio:
        audio_feed.finish()

    stop = False

    def _sig(*_):
        nonlocal stop
        stop = True
    signal.signal(signal.SIGTERM, _sig)
    signal.signal(signal.SIGINT, _sig)

    sess.start_live()
    mover = _Mover(sess)
    got_key = False
    try:
        while not stop and ff.poll() is None:
            for ev in sess.poll(mover.service()):
                if not isinstance(ev, Frame):
                    continue
                if ev.video:
                    got_key = got_key or ev.keyframe
                    if got_key:                       # start video on a keyframe
                        video_feed.put(ev.data)
                elif audio:                           # audio needs no keyframe
                    audio_feed.put(ev.data)
    except (BrokenPipeError, OSError) as exc:
        log("the call ended:", exc)
    finally:
        video_feed.finish()
        audio_feed.finish()
        try:
            mover.halt()
            sess.close()
        except OSError:
            pass
        try:
            ff.wait(timeout=5)
        except subprocess.TimeoutExpired:
            ff.terminate()
