"""LAN session with one camera: handshake, DCS commands, media reassembly.

LocalTrans (udp rpc) -> P2pConn punch (udp rpc) -> ENet -> DCS commands and
`aa 55` media packets multiplexed on one byte stream.
"""

from __future__ import annotations

import os
import socket
import struct
import sys
import time
from dataclasses import dataclass

from . import apeman, enet
from .lan import Found

MAGIC = bytes.fromhex("89abcdef113c2b1a")
OP_HEARTBEAT = 0x0E
# PC530 is a standalone camera, so it answers the *direct* live commands, not the
# Cam* (hub-routed) family: those return status 0x11 ("unsupported").
START_LIVE_AV = 0x3E          # ASDP2pCmdStartLiveAV, empty payload
STOP_LIVE_VIDEO, STOP_LIVE_AUDIO = 0x11, 0x13
# media `type` byte in the aa55 header. both streams are cleartext Annex-B / PCM.
VIDEO_TYPE, AUDIO_TYPE = 0x05, 0x02    # HEVC(H.265), G.711 A-law 8kHz mono
HEARTBEAT = 5.0
PTZ_CONTROL = 0x14            # {0, direction, 0, 0}: runs until HALT. never answered
HALT, DIRECTIONS = 100, {"up": 101, "down": 103, "left": 105, "right": 107}


@dataclass
class Frame:
    video: bool      # True = HEVC video, False = A-law audio
    keyframe: bool   # video only: starts with VPS/SPS (an IDR)
    timestamp: int   # ms, from the camera
    data: bytes


@dataclass
class Response:
    op: int
    trans_id: int
    status: int
    data: bytes


def log(*a) -> None:
    print("[victure]", *a, file=sys.stderr, flush=True)


class Session:
    def __init__(self, cam: Found, secret: str, verbose: bool = False) -> None:
        self.cam, self.secret, self.verbose = cam, secret, verbose
        # the cipher keys only *outgoing* commands, and only for a camera that asks for
        # it. media (video+audio) and command replies arrive in cleartext.
        self.cipher = apeman.Twofish(apeman.md5_key(secret))
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
        self.net: enet.Client | None = None
        self.skey = ""
        self.seq = 1
        self.rx = bytearray()
        # per media type: [buffer, expected next packet-seq, timestamp]
        self.parts: dict[int, list] = {}
        self.lost = 0
        self._beat = 0.0

    # -- handshake -----------------------------------------------------------

    def _dbg(self, *a) -> None:
        if self.verbose:
            log(*a)

    def _rpc_recv(self, timeout: float):
        self.sock.settimeout(max(0.01, timeout))
        try:
            data, src = self.sock.recvfrom(4096)
        except (TimeoutError, ConnectionRefusedError):
            return None, None
        r = apeman.decode(data)
        self._dbg("<-", src, r.method if r else data[:24].hex(), r and (r.rpc_type, r.code))
        return r, src

    def _local_trans(self) -> tuple[str, int]:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        with probe:
            probe.connect((self.cam.ip, self.cam.port))
            ip = probe.getsockname()[0]
        self.sock.bind((ip, 0))
        # the handshake nonce (security_key) is our own random 32-hex string; it
        # is distinct from `secret`, which only keys the cipher. the camera
        # returns the authoritative key in the reply, so we adopt that.
        self.skey = os.urandom(16).hex()
        info = (apeman.s(1, self.cam.uuid) + apeman.s(2, ip)
                + apeman.v(4, self.sock.getsockname()[1]) + apeman.s(5, self.skey))
        body = apeman.s(1, self.cam.uuid) + apeman.s(3, info)
        # note: the camera echoes the uuid in reply field 1 and leaves the
        # security_key (field 5) empty; the P2pConn match keys on an empty key, so
        # we do not adopt anything from the reply.
        for _ in range(4):
            self.sock.sendto(apeman.build("LocalTrans", body), (self.cam.ip, self.cam.port))
            end = time.monotonic() + 1.0
            while (left := end - time.monotonic()) > 0:
                r, src = self._rpc_recv(left)
                if r and r.method == "LocalTrans" and r.rpc_type == 2:
                    if r.code:
                        raise ConnectionError(f"LocalTrans refused: code {r.code}")
                    peer = apeman.parse(r.body.get(3, b""))  # reply reuses the request layout
                    if 4 not in peer:
                        raise ConnectionError("LocalTrans: reply without a port")
                    self._dbg("LocalTrans ok, peer", peer.get(2, b""), peer[4])
                    return peer.get(2, b"").decode() or src[0], peer[4]
        raise ConnectionError("no LocalTrans reply")

    def _punch(self, peer: tuple[str, int], seconds: float = 4.0) -> bool:
        """mutual P2pConn hole-punch: answer the camera's requests, send ours.
        The camera keys the match on an empty security_key, so both our request
        and our answer carry a present-but-empty field 1."""
        req = apeman.build("P2pConn", apeman.s(1, ""))
        end = time.monotonic() + seconds
        got_resp = False
        while time.monotonic() < end:
            self.sock.sendto(req, peer)
            r, src = self._rpc_recv(0.2)
            while r:
                if r.method == "P2pConn" and r.rpc_type == 1:
                    ack = apeman.build("P2pConn", b"", tid=r.trans_id, rpc_type=2,
                                       encrypted=r.encrypted)
                    self.sock.sendto(ack, src)
                elif r.method == "P2pConn" and r.rpc_type == 2:
                    got_resp = True
                r, src = self._rpc_recv(0.05)
            if got_resp:
                break
        return got_resp

    def open(self) -> None:
        peer = self._local_trans()
        self._dbg("peer endpoint", peer)
        if not self._punch(peer):
            raise ConnectionError("P2pConn handshake not acknowledged")
        self._dbg("P2pConn ok (mutual)")
        self.net = enet.Client(self.sock, peer)
        self.net.connect(timeout=8.0)
        self._dbg("ENet connected, peer id", self.net.peer_id)

    def close(self) -> None:
        try:
            if self.net and self.net.connected:
                self.send(STOP_LIVE_VIDEO, b"")
                self.send(STOP_LIVE_AUDIO, b"")
                self.net.service(0.1)
                self.net.close()
        except OSError:
            pass
        self.sock.close()

    # -- dcs commands --------------------------------------------------------

    def _target(self) -> bytes:
        return self.cam.uuid.encode().ljust(36, b"\0")

    def send(self, op: int, payload: bytes) -> int:
        # a camera that announces encflag 0 (the PC530) reads commands in cleartext.
        # it runs an enciphered one too, but takes the ciphertext for the payload.
        enc = payload
        if self.cam.encflag:
            p = apeman.pad(payload)
            enc = b"".join(self.cipher.encrypt(p[i:i + 16]) for i in range(0, len(p), 16))
        seq, self.seq = self.seq, self.seq + 1
        self.net.send(struct.pack(">I", 20 + len(enc)) + MAGIC
                      + struct.pack("<BBH", 0x50, 0, op) + struct.pack(">I", seq) + enc)
        return seq

    def _heartbeat(self) -> None:
        now = time.monotonic()
        if now - self._beat >= HEARTBEAT:
            self._beat = now
            self.net.send(struct.pack(">I", 20) + MAGIC + struct.pack("<BBHI", 0x50, 0, OP_HEARTBEAT, 0))

    def start_live(self) -> int:
        """ask for the combined A/V live stream (direct command, empty payload)."""
        return self.send(START_LIVE_AV, b"")

    def turn(self, direction: str | None) -> int:
        """start turning the camera, or stop it with None."""
        code = HALT if direction is None else DIRECTIONS[direction]
        return self.send(PTZ_CONTROL, struct.pack("<IIQ", 0, code, 0))

    def query(self, op: int, payload: bytes | None = None, timeout: float = 5.0) -> Response:
        seq = self.send(op, self._target() if payload is None else payload)
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            for ev in self.poll(0.1):
                if isinstance(ev, Response) and ev.trans_id == seq:
                    return ev
        raise TimeoutError(f"no answer to command {op:#x}")

    # -- demultiplexing ------------------------------------------------------

    def poll(self, timeout: float = 0.05) -> list[Frame | Response]:
        self._heartbeat()
        for pkt in self.net.service(timeout):
            self.rx += pkt
        out: list[Frame | Response] = []
        rx, i = self.rx, 0
        while len(rx) - i >= 16:
            if rx[i + 4] == 0xAA and rx[i + 5] == 0x55:
                size = 16 + int.from_bytes(rx[i + 10:i + 12], "big")
                handler = self._media
            elif rx[i + 4:i + 12] == MAGIC:
                size = int.from_bytes(rx[i:i + 4], "big")
                handler = self._dcs
                if not 20 <= size <= 1 << 16:
                    raise ConnectionError("corrupt command length")
            else:  # lost sync: scan for the next header
                self._dbg("resync at", rx[i:i + 24].hex())
                i += 1
                continue
            if len(rx) - i < size:
                break
            ev = handler(bytes(rx[i:i + size]))
            if ev:
                out.append(ev)
            i += size
        del rx[:i]
        return out

    def _dcs(self, p: bytes) -> Response | None:
        # command reply: [0x0c]=flags [0x0d]=status [0x0e:0x10]=op(le) [0x10:0x14]=seq(be).
        # replies carry their body in cleartext, so there is nothing to decrypt.
        status, op = p[13], int.from_bytes(p[14:16], "little")
        if op == OP_HEARTBEAT:
            return None
        return Response(op, int.from_bytes(p[16:20], "big"), status, p[20:])

    def _media(self, p: bytes) -> Frame | None:
        """16-byte header: ?[4] aa 55 type flags seq[2] len[2] timestamp[4].
        A frame is split into fragments carrying the same `type`; the final
        fragment has flag bit0 set. Both streams are cleartext (HEVC Annex-B,
        G.711 A-law), so no deciphering is needed."""
        typ, flags = p[6], p[7]
        seq, _n, ts = struct.unpack(">HHI", p[8:16])
        st = self.parts.setdefault(typ, [bytearray(), None, 0])  # buffer, next seq, ts
        if st[1] is not None and seq != st[1]:   # a packet was lost: drop the frame
            self.lost += 1
            st[0] = bytearray()
            if not flags & 0x80:                 # mid-stream of a frame we can't finish
                st[1] = (seq + 1) & 0xFFFF
                return None
        st[1] = (seq + 1) & 0xFFFF
        if not st[0]:
            st[2] = ts                           # keep the first fragment's timestamp
        st[0] += p[16:]
        if not flags & 1:                        # more fragments to come
            return None
        data, self.parts[typ] = bytes(st[0]), [bytearray(), st[1], 0]
        if typ == VIDEO_TYPE:
            key = len(data) >= 5 and ((data[4] >> 1) & 0x3F) >= 32  # VPS/SPS => IDR
            return Frame(True, key, st[2], data)
        return Frame(False, False, st[2], data)
