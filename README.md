# Victure for Home Assistant

Streams Victure (osaio) cameras over the local network. Developed against a
PC530. There is no add-on, no container, and nothing to install beside Home
Assistant: the engine in `engine/` needs only Python and the ffmpeg that Home
Assistant ships.

## Setup

1. In HACS, go to ⋯ → Custom repositories and add
   `https://github.com/Chuckame/hass-victure` as an Integration. You can also
   copy `custom_components/victure` into `config/custom_components/`. Restart
   Home Assistant.
2. Add the Victure integration and sign in.

The sign-in happens once, to learn each camera's secret. The password is not
stored; the secrets are, in the config entry. The Victure app may ask you to
sign in again afterwards. To pick up a new camera, use Reconfigure.

Home Assistant has to be on the same network as the cameras, because they are
found by broadcast. A container needs host networking.

## Options

- **Convert video to H.264** (on): the cameras send H.265, which many browsers
  cannot play. Converting costs processor time for as long as the integration
  is loaded. Turn it off if everything you watch on plays H.265.
- **Sound** (on).

## How it works

One engine process for each camera holds a session open and writes MPEG-TS,
which the integration serves on a loopback port for go2rtc and the stream
component. The camera is unavailable while it is not sending, and is called
again within a minute.

Not there yet: motion and sound sensors, and pan and tilt.

## Credits

Victure and Nooie cameras come from the same platform. The integration derives
from [hass-nooie](https://github.com/ltrgoddard/hass-nooie), and the engine's
cipher and control messages from
[nooie-proxy](https://github.com/ltrgoddard/nooie-proxy), both MIT, by Louis
Goddard. Those stream over WebRTC through the Nooie cloud, which the PC530
does not have; the LAN session here is new.

This project is not affiliated with Victure.
