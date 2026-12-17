from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from dataclasses import dataclass, replace
from typing import Callable, Protocol


class EmailSender(Protocol):
    def send(self, recipient: str, subject: str, body: str) -> None: ...


@dataclass(frozen=True)
class StoredChallenge:
    recipient: str
    purpose: str
    code_digest: str
    expires_at: float
    attempts: int = 0


class ChallengeStore(Protocol):
    def create(self, challenge_id: str, challenge: StoredChallenge) -> None: ...

    def get(self, challenge_id: str) -> StoredChallenge | None: ...

    def increment_attempts(self, challenge_id: str) -> int | None: ...

    def consume(self, challenge_id: str) -> StoredChallenge | None: ...

    def delete(self, challenge_id: str) -> None: ...


@dataclass(frozen=True)
class OTPChallenge:
    challenge_id: str
    expires_in: int


class OTPError(Exception):
    """Base class for expected OTP verification failures."""


class OTPExpired(OTPError):
    pass


class OTPInvalid(OTPError):
    pass


class OTPAttemptLimit(OTPError):
    pass


class OTPNotFound(OTPError):
    pass


class OTPDeliveryError(OTPError):
    pass


class InMemoryChallengeStore:
    """Thread-safe, single-process storage suitable for development and tests."""

    def __init__(self) -> None:
        self._items: dict[str, StoredChallenge] = {}
        self._lock = threading.Lock()

    def create(self, challenge_id: str, challenge: StoredChallenge) -> None:
        with self._lock:
            self._items[challenge_id] = challenge

    def get(self, challenge_id: str) -> StoredChallenge | None:
        with self._lock:
            return self._items.get(challenge_id)

    def increment_attempts(self, challenge_id: str) -> int | None:
        with self._lock:
            challenge = self._items.get(challenge_id)
            if challenge is None:
                return None
            challenge = replace(challenge, attempts=challenge.attempts + 1)
            self._items[challenge_id] = challenge
            return challenge.attempts

    def consume(self, challenge_id: str) -> StoredChallenge | None:
        with self._lock:
            return self._items.pop(challenge_id, None)

    def delete(self, challenge_id: str) -> None:
        with self._lock:
            self._items.pop(challenge_id, None)


class OTPService:
    def __init__(
        self,
        sender: EmailSender,
        store: ChallengeStore,
        secret: str | bytes,
        *,
        ttl_seconds: int = 600,
        code_length: int = 6,
        max_attempts: int = 5,
        clock: Callable[[], float] = time.time,
    ) -> None:
        secret_bytes = secret.encode("utf-8") if isinstance(secret, str) else secret
        if len(secret_bytes) < 32:
            raise ValueError("secret must contain at least 32 bytes")
        if ttl_seconds <= 0 or max_attempts <= 0:
            raise ValueError("ttl_seconds and max_attempts must be positive")
        if not 4 <= code_length <= 10:
            raise ValueError("code_length must be between 4 and 10")

        self._sender = sender
        self._store = store
        self._secret = secret_bytes
        self._ttl_seconds = ttl_seconds
        self._code_length = code_length
        self._max_attempts = max_attempts
        self._clock = clock

    def request_code(
        self,
        recipient: str,
        *,
        purpose: str = "email verification",
        subject: str = "Your verification code",
        brand: str = "",
    ) -> OTPChallenge:
        recipient = recipient.strip()
        if "@" not in recipient or not purpose.strip():
            raise ValueError("A valid recipient and non-empty purpose are required")

        code = "".join(str(secrets.randbelow(10)) for _ in range(self._code_length))
        challenge_id = secrets.token_urlsafe(32)
        expires_at = self._clock() + self._ttl_seconds
        challenge = StoredChallenge(
            recipient=recipient,
            purpose=purpose,
            code_digest=self._digest(challenge_id, purpose, code),
            expires_at=expires_at,
        )
        self._store.create(challenge_id, challenge)

        brand_line = f" for {brand}" if brand else ""
        body = (
            f"Your{brand_line} {purpose} code is: {code}\n\n"
            f"It expires in {self._ttl_seconds // 60} minute(s). "
            "If you did not request this code, you can ignore this email."
        )
        try:
            self._sender.send(recipient, subject, body)
        except Exception as error:
            self._store.delete(challenge_id)
            raise OTPDeliveryError("Could not deliver the verification email") from error

        return OTPChallenge(challenge_id, self._ttl_seconds)

    def verify_code(
        self,
        challenge_id: str,
        code: str,
        *,
        purpose: str = "email verification",
    ) -> bool:
        challenge = self._store.get(challenge_id)
        if challenge is None:
            raise OTPNotFound("Verification challenge was not found")
        if challenge.expires_at <= self._clock():
            self._store.delete(challenge_id)
            raise OTPExpired("Verification code has expired")
        if challenge.purpose != purpose:
            raise OTPInvalid("Verification code is invalid")

        expected = self._digest(challenge_id, purpose, str(code).strip())
        if not hmac.compare_digest(challenge.code_digest, expected):
            attempts = self._store.increment_attempts(challenge_id)
            if attempts is None:
                raise OTPNotFound("Verification challenge was not found")
            if attempts >= self._max_attempts:
                self._store.delete(challenge_id)
                raise OTPAttemptLimit("Maximum verification attempts exceeded")
            raise OTPInvalid("Verification code is invalid")

        if self._store.consume(challenge_id) is None:
            raise OTPNotFound("Verification challenge was already used")
        return True

    def _digest(self, challenge_id: str, purpose: str, code: str) -> str:
        message = f"{challenge_id}:{purpose}:{code}".encode("utf-8")
        return hmac.new(self._secret, message, hashlib.sha256).hexdigest()