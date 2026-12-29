#!/usr/bin/env python3
"""onboard the throwaway home assistant and add the victure integration.

usage: onboard.py cameras.json. the config flow is answered by a stand-in for
the victure cloud, so no real account signs in.
"""

import hashlib
import json
import os
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

BASE = os.environ.get("HA_BASE", "http://127.0.0.1:8123")
CLIENT = f"{BASE}/"
RIG = Path(os.environ.get("RIG", "/tmp/ha-victure"))
CLOUD = ("127.0.0.1", 8199)
USER, PASSWORD = "rig", "victure-rig"
CAMERAS = json.loads(Path(sys.argv[1]).read_text())


class Cloud(BaseHTTPRequestHandler):
    """the three calls the integration makes, as the real cloud answers."""

    def answer(self, data, code=1000):
        body = json.dumps({"code": code, "msg": "", "data": data}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/account/country"):
            return self.answer({"web": f"http://{CLOUD[0]}:{CLOUD[1]}"})
        items = [
            {k: c[k] for k in ("uuid", "name", "secret")} | {"type": c["model"]}
            for c in CAMERAS
        ]
        return self.answer({"data": items})

    def do_POST(self):
        sent = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if sent["password"] != hashlib.md5(PASSWORD.encode()).hexdigest():
            return self.answer(None, 1053)
        return self.answer({"uid": 1, "api_token": "rig"})

    def log_message(self, *args):
        pass


def call(path, payload=None, token=None, form=False):
    data, headers = None, {}
    if payload is not None:
        kind = "x-www-form-urlencoded" if form else "json"
        data = (urllib.parse.urlencode if form else json.dumps)(payload)
        headers["Content-Type"] = f"application/{kind}"
        data = data.encode()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(BASE + path, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            body = response.read().decode()
            return response.status, json.loads(body) if body else None
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()


status, result = call(
    "/api/onboarding/users",
    {
        "client_id": CLIENT,
        "name": "Rig",
        "username": USER,
        "password": PASSWORD,
        "language": "en",
    },
)
if status != 200:
    sys.exit(f"onboarding refused the user: {status} {result}")
status, tokens = call(
    "/auth/token",
    {
        "grant_type": "authorization_code",
        "code": result["auth_code"],
        "client_id": CLIENT,
    },
    form=True,
)
token = tokens["access_token"]
(RIG / "token").write_text(token)
for path, payload in (
    ("/api/onboarding/core_config", {}),
    ("/api/onboarding/analytics", {}),
    ("/api/onboarding/integration", {"client_id": CLIENT, "redirect_uri": CLIENT}),
):
    print(f"onboard {path.rsplit('/', 1)[-1]}:", call(path, payload, token=token)[0])

threading.Thread(target=HTTPServer(CLOUD, Cloud).serve_forever, daemon=True).start()
status, flow = call(
    "/api/config/config_entries/flow", {"handler": "victure"}, token=token
)
if status != 200:
    sys.exit(f"the flow did not start: {status} {flow}")
for password in ("wrong", PASSWORD):
    status, done = call(
        f"/api/config/config_entries/flow/{flow['flow_id']}",
        {"username": "rig@example.com", "password": password, "country_code": "33"},
        token=token,
    )
    if isinstance(done, dict):
        # never the whole answer: the entry's data holds the secrets.
        done = {k: done.get(k) for k in ("type", "title", "errors", "reason")}
    print(f"submit flow ({'wrong' if password == 'wrong' else 'right'} password):", status, done)
print(f"\nlog in at {BASE} as {USER} / {PASSWORD}")
