import pytest

from pcfetch import totp

# RFC 6238 Appendix B: the ASCII seed "12345678901234567890", base32-encoded.
RFC_SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # pragma: allowlist secret


class TestRfc6238:
    @pytest.mark.parametrize(
        ("at", "expected"),
        [
            (59, "94287082"),
            (1111111109, "07081804"),
            (1111111111, "14050471"),
            (1234567890, "89005924"),
            (2000000000, "69279037"),
            (20000000000, "65353130"),
        ],
    )
    def test_the_published_sha1_vectors(self, at, expected):
        assert totp.code(RFC_SECRET, at, digits=8) == expected

    def test_six_digits_is_the_same_truncation(self):
        assert totp.code(RFC_SECRET, 59) == "287082"


class TestSecretDecoding:
    def test_spaces_lowercase_and_missing_padding_are_tolerated(self):
        """Authenticator setup screens show the key grouped and lowercased."""
        grouped = "gezd gnbv gy3t qojq gezd gnbv gy3t qojq"  # pragma: allowlist secret
        assert totp.code(grouped, 59) == totp.code(RFC_SECRET, 59)
        assert totp.code("GEZDGNBVGY3TQOJQGE", 59) == totp.code("GEZDGNBVGY3TQOJQGE======", 59)

    def test_garbage_is_refused_without_echoing_it(self):
        with pytest.raises(ValueError) as caught:
            totp.decode_secret("not-base32!!")
        assert "not-base32" not in str(caught.value)

    def test_an_empty_secret_is_refused(self):
        with pytest.raises(ValueError):
            totp.decode_secret("   ")


class FakeClock:
    def __init__(self, now: float):
        self.now = now
        self.slept: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


class TestCodeSource:
    def test_a_code_with_time_to_use_it_is_handed_out_at_once(self):
        clock = FakeClock(1_000_000_005.0)  # 15 s left in the step
        source = totp.CodeSource(RFC_SECRET, clock=clock.time, sleep=clock.sleep)

        assert source.next() == totp.code(RFC_SECRET, 1_000_000_005.0)
        assert clock.slept == []

    def test_a_code_about_to_expire_is_waited_out(self):
        """Typing it, submitting it and Okta checking it all take time."""
        clock = FakeClock(1_000_000_018.0)  # 2 s left in the step
        source = totp.CodeSource(RFC_SECRET, clock=clock.time, sleep=clock.sleep)

        code = source.next()

        assert clock.slept and clock.now >= 1_000_000_020.0
        assert code == totp.code(RFC_SECRET, 1_000_000_020.0)

    def test_the_same_step_is_never_handed_out_twice(self):
        """Okta refuses a replayed code, and a refusal counts toward lockout."""
        clock = FakeClock(1_000_000_005.0)
        source = totp.CodeSource(RFC_SECRET, clock=clock.time, sleep=clock.sleep)

        source.next()
        second = source.next()

        assert clock.slept, "a second code was handed out without waiting for the next step"
        assert totp.time_step(clock.now) == totp.time_step(1_000_000_005.0) + 1
        assert second == totp.code(RFC_SECRET, clock.now)


class TestCodeSourceAcrossRuns:
    """A run started within a step of the last one must not replay its code."""

    def test_the_last_runs_step_is_waited_out(self):
        clock = FakeClock(1_000_000_005.0)
        step = totp.time_step(clock.now)
        source = totp.CodeSource(RFC_SECRET, clock=clock.time, sleep=clock.sleep, last_step=step)

        code = source.next()

        assert clock.slept, "the previous run's step was handed out again"
        assert totp.time_step(clock.now) == step + 1
        assert code == totp.code(RFC_SECRET, clock.now)

    def test_an_older_step_is_no_reason_to_wait(self):
        clock = FakeClock(1_000_000_005.0)
        last = totp.time_step(clock.now) - 3
        source = totp.CodeSource(RFC_SECRET, clock=clock.time, sleep=clock.sleep, last_step=last)

        source.next()

        assert clock.slept == []

    def test_every_step_handed_out_is_reported(self):
        clock = FakeClock(1_000_000_005.0)
        issued: list[int] = []
        source = totp.CodeSource(
            RFC_SECRET, clock=clock.time, sleep=clock.sleep, on_issue=issued.append
        )

        source.next()
        source.next()

        first = totp.time_step(1_000_000_005.0)
        assert issued == [first, first + 1]
