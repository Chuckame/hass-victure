"""minimal ENet 1.3 client: one peer, reliable + unreliable receive, reliable send.

the vendor's "apeman reliable udp" is stock ENet (2 channels, no checksum, no
compression), so only the wire subset a single client needs lives here.
"""

from __future__ import annotations

import random
import socket
import struct
import time

ACK, CONNECT, VERIFY, DISCONNECT, PING, RELIABLE, UNRELIABLE, FRAGMENT = range(1, 9)
UNSEQUENCED, BANDWIDTH, THROTTLE, UNRELIABLE_FRAGMENT = range(9, 13)
SIZES = {ACK: 8, CONNECT: 48, VERIFY: 44, DISCONNECT: 8, PING: 4, RELIABLE: 6,
         UNRELIABLE: 8, FRAGMENT: 24, UNSEQUENCED: 8, BANDWIDTH: 12, THROTTLE: 16,
         UNRELIABLE_FRAGMENT: 24}
F_ACK = 0x80
F_SENT_TIME = 0x8000
MTU = 1400
WINDOW = 65536
MAX_PACKET = 4 << 20
RTO = 0.4
TIMEOUT = 12.0


class EnetError(ConnectionError):
    pass


class _Channel:
    def __init__(self) -> None:
        self.next_in = 1          # next reliable sequence number to deliver
        self.out_seq = 0
        self.pending: dict[int, tuple[int, bytes]] = {}  # seq -> (seqs consumed, data)
        self.frags: dict[int, list] = {}  # start seq -> [remaining, buffer, seen]


class Client:
    def __init__(self, sock: socket.socket, addr: tuple[str, int], channels: int = 2) -> None:
        self.sock, self.addr = sock, addr
        self.channels = [_Channel() for _ in range(channels)]
        self.peer_id, self.session = 0xFFF, 0
        self.connected = False
        self._ctl_seq = 0
        # (channel, seq) -> [command bytes, next resend, rto, first sent]
        self._unacked: dict[tuple[int, int], list] = {}
        self._acks: list[bytes] = []
        self._ready: list[bytes] = []
        self._last_rx = self._last_ping = time.monotonic()
        self._buf = bytearray(65536)

    # -- sending -------------------------------------------------------------

    def _ms(self) -> int:
        return int(time.monotonic() * 1000) & 0xFFFF

    def _sendto(self, body: bytes) -> None:
        pid = self.peer_id | self.session << 12 | F_SENT_TIME
        try:
            self.sock.sendto(struct.pack(">HH", pid, self._ms()) + body, self.addr)
        except (BlockingIOError, InterruptedError):
            pass  # reliable commands are resent; acks are re-elicited

    def _queue(self, channel: int, seq: int, cmd: bytes) -> None:
        now = time.monotonic()
        self._unacked[channel, seq] = [cmd, now + RTO, RTO, now]
        self._sendto(cmd)

    def _control(self, kind: int, body: bytes = b"") -> None:
        self._ctl_seq = (self._ctl_seq + 1) & 0xFFFF
        self._queue(0xFF, self._ctl_seq, struct.pack(">BBH", kind | F_ACK, 0xFF, self._ctl_seq) + body)

    def send(self, data: bytes, channel: int = 1) -> None:
        if len(data) > MTU - 32:
            raise ValueError("fragmented sends are not implemented")
        ch = self.channels[channel]
        ch.out_seq = (ch.out_seq + 1) & 0xFFFF
        self._queue(channel, ch.out_seq,
                    struct.pack(">BBHH", RELIABLE | F_ACK, channel, ch.out_seq, len(data)) + data)

    def connect(self, timeout: float = 6.0) -> None:
        self._control(CONNECT, struct.pack(
            ">HBBIIIIIIIIII", 0, 0xFF, 0xFF, MTU, WINDOW, len(self.channels), 0, 0,
            5000, 2, 2, random.getrandbits(32), 0))
        end = time.monotonic() + timeout
        while not self.connected:
            if time.monotonic() > end:
                raise EnetError("no answer to the ENet connect")
            self.service(0.1)

    def close(self) -> None:
        if self.connected:
            self._ctl_seq = (self._ctl_seq + 1) & 0xFFFF
            for _ in range(2):
                self._sendto(struct.pack(">BBHI", DISCONNECT | F_ACK, 0xFF, self._ctl_seq, 0))
            self.connected = False

    # -- receiving -----------------------------------------------------------

    def service(self, timeout: float = 0.05) -> list[bytes]:
        """pump the socket once (draining it); returns packets in delivery order."""
        self.sock.settimeout(timeout)
        try:
            for _ in range(256):
                n, src = self.sock.recvfrom_into(self._buf)
                if src[0] == self.addr[0]:
                    self._datagram(bytes(self._buf[:n]))
                self.sock.settimeout(0)
        except (BlockingIOError, TimeoutError):
            pass
        except ConnectionRefusedError:
            pass
        self._flush_acks()
        self._timers()
        out, self._ready = self._ready, []
        return out

    def _flush_acks(self) -> None:
        for i in range(0, len(self._acks), 150):
            self._sendto(b"".join(self._acks[i:i + 150]))
        self._acks.clear()

    def _timers(self) -> None:
        now = time.monotonic()
        for item in self._unacked.values():
            if now - item[3] > TIMEOUT:
                raise EnetError("peer stopped acknowledging")
            if now >= item[1]:
                item[2] = min(item[2] * 1.6, 3.0)
                item[1] = now + item[2]
                self._sendto(item[0])
        if self.connected:
            if now - self._last_rx > TIMEOUT:
                raise EnetError("peer went silent")
            if now - self._last_ping > 0.5:
                self._last_ping = now
                self._control(PING)

    def _datagram(self, d: bytes) -> None:
        if len(d) < 6:
            return
        pid = struct.unpack_from(">H", d)[0]
        if pid & 0x4000:
            return  # compressed: never negotiated
        sent, i = 0, 2
        if pid & F_SENT_TIME:
            sent, i = struct.unpack_from(">H", d, 2)[0], 4
        while i + 4 <= len(d):
            kind, channel, seq = struct.unpack_from(">BBH", d, i)
            op = kind & 0x0F
            size = SIZES.get(op)
            if not size or i + size > len(d):
                return
            body = d[i + 4:i + size]
            i += size
            data = b""
            if op in (RELIABLE, UNRELIABLE, FRAGMENT, UNSEQUENCED, UNRELIABLE_FRAGMENT):
                n = struct.unpack_from(">H", body, 0 if op == RELIABLE else 2)[0]
                data = d[i:i + n]
                i += n
                if len(data) != n:
                    return
            accepted = self._command(op, channel, seq, body, data)
            if kind & F_ACK and accepted:
                self._acks.append(struct.pack(">BBHHH", ACK, channel, seq, seq, sent))
            self._last_rx = time.monotonic()

    def _command(self, op: int, channel: int, seq: int, body: bytes, data: bytes) -> bool:
        if op == ACK:
            self._unacked.pop((channel, struct.unpack_from(">H", body)[0]), None)
        elif op == VERIFY:
            if not self.connected:
                self.peer_id, _in, out = struct.unpack_from(">HBB", body)
                self.session = out & 3
                self.connected = True
                self._unacked.pop((0xFF, 1), None)
        elif op == DISCONNECT:
            self.connected = False
            raise EnetError("camera closed the connection")
        elif op in (RELIABLE, FRAGMENT):
            if channel >= len(self.channels):
                return False
            return self._reliable(self.channels[channel], op, seq, body, data)
        elif op in (UNRELIABLE, UNSEQUENCED):
            self._ready.append(data)
        return True

    def _reliable(self, ch: _Channel, op: int, seq: int, body: bytes, data: bytes) -> bool:
        ahead = (seq - ch.next_in) & 0xFFFF
        if ahead >= 0x8000:
            return True  # duplicate of something already delivered
        if op == RELIABLE:
            ch.pending.setdefault(seq, (1, data))
        else:
            start, _n, count, number, total, offset = struct.unpack(">HHIIII", body)
            if total > MAX_PACKET or number >= count or offset + len(data) > total:
                return False
            if (start - ch.next_in) & 0xFFFF >= 0x8000 or start in ch.pending:
                return True
            f = ch.frags.setdefault(start, [count, bytearray(total), set()])
            if number not in f[2] and offset + len(data) <= len(f[1]):
                f[2].add(number)
                f[1][offset:offset + len(data)] = data
                f[0] -= 1
                if not f[0]:
                    del ch.frags[start]
                    ch.pending[start] = (count, bytes(f[1]))
        while (item := ch.pending.pop(ch.next_in, None)) is not None:
            ch.next_in = (ch.next_in + item[0]) & 0xFFFF
            self._ready.append(item[1])
        return True
