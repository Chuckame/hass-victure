"""cloud-free LAN discovery (`ApemanEnumDevices`)."""

from __future__ import annotations

import socket
import sys
import time
from dataclasses import dataclass

from . import apeman

SEARCH_PORTS = (32345, 22910)


@dataclass(frozen=True)
class Found:
    uuid: str
    ip: str
    port: int
    encflag: int


def search(targets=("255.255.255.255",), ports=SEARCH_PORTS, timeout: float = 3.0,
           verbose: bool = False, want: str = "") -> list[Found]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    found: dict[str, Found] = {}
    end = time.monotonic() + timeout
    resend = 0.0
    with sock:
        while (now := time.monotonic()) < end:
            if now >= resend:
                resend = now + 0.7
                for enc in (False, True):  # sdk: string is the salt iff encrypted
                    pkt = apeman.build("Search", apeman.s(1, apeman.SALT if enc else ""),
                                       encrypted=enc)
                    for t in targets:
                        for p in ports:
                            try:
                                sock.sendto(pkt, (t, p))
                            except OSError as e:
                                if verbose:
                                    print(f"send {t}:{p}: {e}", file=sys.stderr)
            sock.settimeout(max(0.01, min(resend, end) - time.monotonic()))
            try:
                data, src = sock.recvfrom(4096)
            except TimeoutError:
                continue
            r = apeman.decode(data)
            if verbose:
                print(f"<- {src} {data.hex()}\n   {r}", file=sys.stderr)
            if r and r.method == "Search" and r.rpc_type == 2 and 1 in r.body:
                b = r.body
                f = Found(b[1].decode(), b.get(2, b"").decode() or src[0], b.get(3, 0), b.get(5, 0))
                found[f.uuid] = f
                if want and f.uuid == want:
                    break
    return list(found.values())


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "-v"]
    hits = search(tuple(args) or ("255.255.255.255",), verbose="-v" in sys.argv)
    for f in hits:
        print(f)
    sys.exit(not hits)
