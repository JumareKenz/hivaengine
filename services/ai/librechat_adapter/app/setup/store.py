"""In-memory records this service must keep between setup calls — same single-container,
no-new-infra posture as otp.py. Only holds what's needed to complete HivaTrace's two-step
flow (agency password → JWT login) later in the same process lifetime; nothing here is a
long-term credential store (the real one is each backend's own database)."""

_chatbot_platform_agency_passwords: dict[str, str] = {}


def remember_agency_password(org_id: str, password: str) -> None:
    _chatbot_platform_agency_passwords[org_id] = password


def get_agency_password(org_id: str) -> str | None:
    return _chatbot_platform_agency_passwords.get(org_id)
