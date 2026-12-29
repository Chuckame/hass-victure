---
name: victure-rig
description: Stand up a throwaway Home Assistant that loads custom_components/victure, add a real camera to it without signing in to Victure, and watch what it does. Use this to try a change to the victure integration or its engine.
---

# a throwaway home assistant for victure

```sh
.claude/skills/victure-rig/rig.sh                     # build and start
.claude/skills/victure-rig/onboard.py cameras.json    # onboard, add victure
tail -f /tmp/ha-victure/ha.log                        # what the integration says
pkill -f 'ha-victure/venv/bin'                        # stop both
```

`cameras.json` is a list of `{"uuid", "name", "model", "secret"}`. never commit
it: the secret opens the camera.

the rig does not sign in to Victure. a sign-in logs the phone app out, and a
wrong password counts towards a lockout. `onboard.py` answers the config flow
from a stand-in cloud on loopback, which `rig.sh` points `VICTURE_GLOBAL` at,
and tries the refused login first. everything after that is real: the engine
finds the camera on the LAN and streams it.

`go2rtc.yaml` has the restrictions of the go2rtc a real install runs. set `GO2RTC_BIN` to use a binary you have.

the rig listens on loopback only. Home Assistant asks at the first login to
confirm that setting, and goes back to every interface if nobody does.
