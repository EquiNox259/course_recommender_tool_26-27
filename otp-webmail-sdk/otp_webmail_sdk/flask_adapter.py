from collections.abc import Callable

from flask import Blueprint, jsonify, request

from .core import OTPAttemptLimit, OTPDeliveryError, OTPError, OTPService


def create_otp_blueprint(
    service: OTPService,
    resolve_recipient: Callable[[str], str],
    *,
    url_prefix: str = "/auth/otp",
    purpose: str = "email verification",
) -> Blueprint:
    """Create request/verify endpoints; the host app owns identity lookup and sessions."""
    blueprint = Blueprint("otp_webmail", __name__, url_prefix=url_prefix)

    @blueprint.post("/request")
    def request_otp():
        data = request.get_json(silent=True) or {}
        identity = str(data.get("identity") or "").strip()
        if not identity:
            return jsonify({"error": "identity is required"}), 400

        try:
            recipient = resolve_recipient(identity)
            challenge = service.request_code(recipient, purpose=purpose)
        except OTPDeliveryError:
            return jsonify({"error": "Unable to send verification code"}), 503
        except (ValueError, LookupError):
            return jsonify({"error": "Unable to send verification code"}), 400

        return jsonify({
            "status": "ok",
            "challenge_id": challenge.challenge_id,
            "expires_in": challenge.expires_in,
        }), 202

    @blueprint.post("/verify")
    def verify_otp():
        data = request.get_json(silent=True) or {}
        challenge_id = str(data.get("challenge_id") or "")
        code = str(data.get("code") or "")
        if not challenge_id or not code:
            return jsonify({"error": "challenge_id and code are required"}), 400

        try:
            service.verify_code(challenge_id, code, purpose=purpose)
        except OTPAttemptLimit:
            return jsonify({"error": "Code is invalid, expired, or no longer available"}), 400
        except OTPError:
            return jsonify({"error": "Code is invalid, expired, or no longer available"}), 400

        return jsonify({"status": "ok", "verified": True}), 200

    return blueprint