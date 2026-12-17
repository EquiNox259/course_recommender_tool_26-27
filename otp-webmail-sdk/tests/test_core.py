import re

import pytest

from otp_webmail_sdk import (
    InMemoryChallengeStore,
    OTPAttemptLimit,
    OTPExpired,
    OTPInvalid,
    OTPNotFound,
    OTPService,
)


class FakeSender:
    def __init__(self):
        self.body = ""

    def send(self, recipient, subject, body):
        self.body = body

    @property
    def code(self):
        return re.search(r"code is: (\d+)", self.body).group(1)


def make_service(*, clock=lambda: 1000, max_attempts=3):
    sender = FakeSender()
    service = OTPService(
        sender,
        InMemoryChallengeStore(),
        "s" * 32,
        ttl_seconds=60,
        max_attempts=max_attempts,
        clock=clock,
    )
    return service, sender


def test_successful_verification_is_one_time():
    service, sender = make_service()
    challenge = service.request_code("person@example.com")

    assert service.verify_code(challenge.challenge_id, sender.code)
    with pytest.raises(OTPNotFound):
        service.verify_code(challenge.challenge_id, sender.code)


def test_wrong_code_counts_toward_attempt_limit():
    service, _ = make_service(max_attempts=2)
    challenge = service.request_code("person@example.com")

    with pytest.raises(OTPInvalid):
        service.verify_code(challenge.challenge_id, "000000")
    with pytest.raises(OTPAttemptLimit):
        service.verify_code(challenge.challenge_id, "000000")


def test_expired_challenge_is_rejected():
    now = [1000]
    service, sender = make_service(clock=lambda: now[0])
    challenge = service.request_code("person@example.com")
    now[0] += 60

    with pytest.raises(OTPExpired):
        service.verify_code(challenge.challenge_id, sender.code)


def test_challenge_is_bound_to_purpose():
    service, sender = make_service()
    challenge = service.request_code("person@example.com", purpose="signup")

    with pytest.raises(OTPInvalid):
        service.verify_code(challenge.challenge_id, sender.code, purpose="password reset")
