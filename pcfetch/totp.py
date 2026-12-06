"""RFC 6238 time-based one-time passwords, from the standard library.

Twenty lines of HMAC are not worth a dependency, and the RFC's own test vectors
pin them (tests/test_totp.py). SHA-1, six digits and a 30-second step are what
every authenticator app enrolls by default, and what USPTO's Okta issues.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import struct
import time
from collections.abc import Callable

PERIOD = 30
DIGITS = 6

#: A code with less life left than this is waited out rather than submitted.
#: Filling the field, submitting and Okta checking it all take time, and a code
#: that expires in flight is a refused sign-in — which counts toward lockout.
MIN_REMAINING_SECONDS = 5.0


def decode_secret(secret: str) -> bytes:
    """The key an authenticator app was enrolled with, as bytes.

    Tolerates what a setup screen shows: groups of four, lower case, and the
    padding left off. Never repeats the input in an error — it is a credential.
    """
    cleaned = "".join(secret.split()).upper().rstrip("=")
    if not cleaned:
        raise ValueError("the TOTP secret is empty")
    padded = cleaned + "=" * (-len(cleaned) % 8)
    try:
        return base64.b32decode(padded, casefold=False)
    except (binascii.Error, ValueError):
        raise ValueError("the TOTP secret is not valid base32") from None


def time_step(at: float, period: int = PERIOD) -> int:
    return int(at // period)


def seconds_remaining(at: float, period: int = PERIOD) -> float:
    return period - (at % period)


def code(secret: str, at: float, *, digits: int = DIGITS, period: int = PERIOD) -> str:
    """The code an authenticator shows at time `at` (seconds since the epoch)."""
    key = decode_secret(secret)
    counter = struct.pack(">Q", time_step(at, period))
    digest = hmac.new(key, counter, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    truncated = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(truncated % (10**digits)).zfill(digits)


class CodeSource:
    """Hands out codes that have time to be used and were never used before.

    Okta refuses a code it has already accepted in the same step. One sign-in
    needs one code, but a run that signs in twice (or a retry after a refused
    code) must wait for the next step rather than submit a replay.
    """

    def __init__(
        self,
        secret: str,
        *,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        min_remaining: float = MIN_REMAINING_SECONDS,
        last_step: int | None = None,
        on_issue: Callable[[int], None] | None = None,
    ):
        """`last_step` is the step the previous run used, and `on_issue` is told
        each step handed out, so a run that starts inside its predecessor's step
        waits rather than replaying that run's code.
        """
        decode_secret(secret)  # refuse a bad secret now, not mid-sign-in
        self._secret = secret
        self._clock = clock
        self._sleep = sleep
        self._min_remaining = min_remaining
        self._last_step = last_step
        self._on_issue = on_issue

    def next(self) -> str:
        now = self._clock()
        if seconds_remaining(now) < self._min_remaining or time_step(now) == self._last_step:
            # Into the next step, with a margin so we do not land on its edge.
            self._sleep(seconds_remaining(now) + 0.5)
            now = self._clock()
        self._last_step = time_step(now)
        if self._on_issue is not None:
            self._on_issue(self._last_step)
        return code(self._secret, now)

    __call__ = next
