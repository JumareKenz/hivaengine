"""
`VaultTransitSigner.create_access_token`'s `extra_roles` param (ADR-011 fast-follow, dedicated
phi_reidentify role) — appends to the `roles` claim alongside `org_role` without disturbing any
existing caller that never passes it.

Doesn't hit real Vault: constructs the signer via `object.__new__` (skipping `__init__`'s AppRole
`_connect()` call, which needs real credentials this test shouldn't need to carry) and monkeypatches
`_sign_jwt` to capture the payload it was asked to sign — proves the actual payload-building logic
this change touched, not Vault's signing mechanics (already exercised for real elsewhere, e.g.
production chatbot_platform login, and PHI's own `test_phi_crypto_vault.py` for Transit encrypt/decrypt).
"""

from shared.auth.vault_transit_signer import VaultTransitSigner


def _bare_signer() -> VaultTransitSigner:
    signer = object.__new__(VaultTransitSigner)
    signer.issuer = "hiva-auth"
    signer.ACCESS_TOKEN_EXPIRE_MINUTES = VaultTransitSigner.ACCESS_TOKEN_EXPIRE_MINUTES
    return signer


def test_no_extra_roles_matches_original_behavior():
    signer = _bare_signer()
    captured = {}
    signer._sign_jwt = lambda header, payload: captured.update(payload) or "signed"

    signer.create_access_token(user_id="u1", org_id="o1", org_role="org_admin")

    assert captured["roles"] == ["org_admin"]


def test_extra_roles_appended_alongside_org_role():
    signer = _bare_signer()
    captured = {}
    signer._sign_jwt = lambda header, payload: captured.update(payload) or "signed"

    signer.create_access_token(
        user_id="u1", org_id="o1", org_role="org_admin", extra_roles=["phi_reidentify"]
    )

    assert captured["roles"] == ["org_admin", "phi_reidentify"]


def test_extra_roles_none_is_the_same_as_omitting_it():
    signer = _bare_signer()
    captured = {}
    signer._sign_jwt = lambda header, payload: captured.update(payload) or "signed"

    signer.create_access_token(user_id="u1", org_id="o1", org_role="org_viewer", extra_roles=None)

    assert captured["roles"] == ["org_viewer"]
