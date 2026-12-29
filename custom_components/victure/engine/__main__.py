"""Stream one camera to stdout, as the integration asks through the environment.

The secret comes in the environment because a command line is readable by every
user of the machine.
"""

import os

from .stream import run


def _on(name: str) -> bool:
    return os.environ.get(name, "1") == "1"


try:
    run(
        os.environ["VICTURE_UUID"],
        os.environ["VICTURE_SECRET"],
        audio=_on("VICTURE_AUDIO"),
        h264=_on("VICTURE_H264"),
        verbose=os.environ.get("VICTURE_VERBOSE") == "1",
    )
except OSError as error:
    # whoever reads this keeps the last line; make it the reason.
    raise SystemExit(str(error)) from None
