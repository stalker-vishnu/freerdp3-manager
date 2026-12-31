"""Passwords in the desktop secret store (KWallet via Secret Service on Plasma 6)."""

from __future__ import annotations

SERVICE = "freerdp3-manager"

try:
    import keyring
    from keyring.errors import KeyringError
except ImportError:  # python-keyring not installed
    keyring = None
    KeyringError = Exception


def available() -> bool:
    if keyring is None:
        return False
    try:
        backend = keyring.get_keyring()
    except Exception:  # noqa: BLE001
        return False
    return "fail" not in type(backend).__module__.lower()


def get(profile_id: str) -> str | None:
    if keyring is None:
        return None
    try:
        return keyring.get_password(SERVICE, profile_id)
    except KeyringError:
        return None


def set(profile_id: str, password: str) -> bool:  # noqa: A001 - module-level API
    if keyring is None:
        return False
    try:
        keyring.set_password(SERVICE, profile_id, password)
        return True
    except KeyringError:
        return False


def delete(profile_id: str) -> None:
    if keyring is None:
        return
    try:
        keyring.delete_password(SERVICE, profile_id)
    except KeyringError:
        pass
