"""apeman rpc: cipher, wire framing and the LAN message bodies.

ported from ltrgoddard/nooie-proxy (MIT, see LICENSE.nooie-proxy). one frame is
a 4-byte big-endian total length (counting itself) + a cleartext protobuf
ReqHeader; the body rides in field 11, enciphered when field 8 is 1.
"""

from __future__ import annotations

import hashlib
import random
import struct
from dataclasses import dataclass

from .twofish import Twofish

SALT = "ApEMaNSNoOiE"
VERSION = b"5.0.0"


def md5_key(text: str) -> bytes:
    """every apeman key: the 32 ascii hex chars of an md5, as twofish-256."""
    return hashlib.md5(text.encode()).hexdigest().encode()


def sail_key(method: str, trans_id: int) -> bytes:
    return md5_key(f"{method}{trans_id}{SALT}")


def pad(data: bytes) -> bytes:
    n = 16 - len(data) % 16
    return data + bytes([n]) * n


def unpad(data: bytes) -> bytes:
    n = data[-1] if data else 0
    if not 1 <= n <= 16 or data[-n:] != bytes([n]) * n:
        raise ValueError("bad padding")
    return data[:-n]


def encrypt(data: bytes, key: bytes) -> bytes:
    tf, p = Twofish(key), pad(data)
    return b"".join(tf.encrypt(p[i:i + 16]) for i in range(0, len(p), 16))


def decrypt(data: bytes, key: bytes) -> bytes:
    tf = Twofish(key)
    return unpad(b"".join(tf.decrypt(data[i:i + 16]) for i in range(0, len(data) & ~15, 16)))


# --- protobuf ---------------------------------------------------------------

def uv(n: int) -> bytes:
    n &= (1 << 64) - 1
    out = b""
    while True:
        b, n = n & 0x7F, n >> 7
        out += bytes([b | 0x80 if n else b])
        if not n:
            return out


def v(tag: int, val: int) -> bytes:
    return uv(tag << 3) + uv(val)


def s(tag: int, val: bytes | str) -> bytes:
    val = val.encode() if isinstance(val, str) else val
    return uv(tag << 3 | 2) + uv(len(val)) + val


def _rv(buf: bytes, i: int) -> tuple[int, int]:
    value = shift = 0
    while i < len(buf):
        value |= (buf[i] & 0x7F) << shift
        i += 1
        if not buf[i - 1] & 0x80:
            return value, i
        shift += 7
    raise ValueError("truncated varint")


def parse(buf: bytes) -> dict:
    """flat protobuf -> {tag: int | bytes}; last wins, a corrupt tail is dropped."""
    i, out = 0, {}
    try:
        while i < len(buf):
            key, i = _rv(buf, i)
            if key & 7 == 0:
                out[key >> 3], i = _rv(buf, i)
            elif key & 7 == 2:
                n, i = _rv(buf, i)
                if i + n > len(buf):
                    break
                out[key >> 3] = buf[i:i + n]
                i += n
            else:
                break
    except ValueError:
        pass
    return out


# --- rpc --------------------------------------------------------------------

@dataclass
class Rpc:
    method: str
    trans_id: int
    rpc_type: int  # 1 request, 2 response
    encrypted: bool
    body: dict
    raw: bytes
    code: int = 0


def trans_id() -> int:
    return random.randint(1, 0x7FFE)


def build(method: str, body: bytes, *, tid: int | None = None, rpc_type: int = 1,
          encrypted: bool = True) -> bytes:
    tid = trans_id() if tid is None else tid
    if encrypted:
        body = encrypt(body, sail_key(method, tid))
    hdr = (v(1, 23) + s(3, VERSION) + s(4, method) + v(5, tid) + v(8, int(encrypted))
           + v(9, rpc_type) + s(11, body) + v(14, 0))
    return struct.pack(">I", 4 + len(hdr)) + hdr


def decode(frame: bytes) -> Rpc | None:
    """one datagram/frame -> Rpc, or None when it is not an apeman rpc."""
    if len(frame) < 5 or struct.unpack(">I", frame[:4])[0] != len(frame):
        return None
    h = parse(frame[4:])
    if not isinstance(h.get(4), bytes):
        return None
    method, tid, raw = h[4].decode(errors="replace"), h.get(5, 0), h.get(11, b"")
    if h.get(8) == 1 and raw:
        try:
            raw = decrypt(raw, sail_key(method, tid))
        except ValueError:
            return None
    return Rpc(method, tid, h.get(9, 0), h.get(8) == 1, parse(raw), raw, h.get(6, 0))
