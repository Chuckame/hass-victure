"""account api: only used once, to learn the camera's `secret`.

that secret keys the LAN session. home assistant keeps it in the config entry,
so streaming needs no cloud afterwards.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass

GLOBAL = "https://global.govicture.com/v2"
APP_ID = "e95fb28bdf38b904"
APP_SECRET = "d144130fe95fb28bdf38b90432fd8253"
USER_AGENT = "VICTURE_ANDROID_1.3.12"


# what the api answers to a wrong password, and to an account it does not know.
REJECTED = (1053, 1055)


class LoginError(RuntimeError):
    """the account and password do not go together."""


@dataclass(frozen=True)
class Camera:
    uuid: str
    name: str
    model: str
    secret: str

    def __repr__(self) -> str:  # never let the secret reach a log
        return f"Camera({self.name!r}, {self.model}, {self.uuid})"


def _call(base: str, path: str, *, uid: str = "", token: str = "", params=None, body=None):
    ts = str(int(time.time()))
    signed = APP_ID + ts + (uid + token if token else "")
    digest = hmac.new(APP_SECRET.encode(), signed.encode(), hashlib.sha256).hexdigest()
    headers = {"Accept": "application/json", "Content-Type": "application/json",
               "User-Agent": USER_AGENT, "appid": APP_ID, "uuid": uuid.uuid4().hex,
               "timestamp": ts, "sign": base64.b64encode(digest.encode()).decode()}
    if token:
        headers |= {"uid": uid, "api-token": token}
    url = base + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, headers=headers,
                                 data=None if body is None else json.dumps(body).encode())
    with urllib.request.urlopen(req, timeout=20) as r:
        reply = json.load(r)
    if reply.get("code") in REJECTED:
        raise LoginError(f"{path}: code={reply['code']}")
    if reply.get("code") != 1000:
        raise RuntimeError(f"{path}: code={reply.get('code')} msg={reply.get('msg')!r}")
    return reply.get("data")


def cameras(user: str, password: str, country: str) -> list[Camera]:
    """sign in, and list the account's cameras. blocking: run it in a thread.

    a sign-in ends the account's other sessions, the phone app's included, so
    this is called when the account is set up and never again.
    """
    web = _call(os.environ.get("VICTURE_GLOBAL", GLOBAL), "/account/country",
                params={"account": user, "country": country})["web"]
    login = _call(web, "/login/login", body={
        "account": user, "country": country, "phone_brand": "Google Pixel 6a",
        "password": hashlib.md5(password.encode()).hexdigest(),
        "phone_code": str(uuid.uuid4()).upper(), "zone": 1})
    items = _call(web, "/device/list", uid=str(login["uid"]), token=str(login["api_token"]),
                  params={"page": 1, "per_page": 100})["data"]
    return [Camera(d["uuid"], d.get("name", ""), d.get("type", ""), d["secret"])
            for d in items if d.get("uuid") and d.get("secret")]
