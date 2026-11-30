"""Who is running an operator CLI, for audit records.

``USER``, ``USERNAME`` and ``SUDO_USER`` are environment variables the caller controls, so
they can't attribute an action: anyone can set ``USER=alice``. The identity recorded as
the operator comes from the operating system instead:

- **POSIX:** the account of the process's effective user id (``pwd.getpwuid(os.geteuid())``),
  which the environment can't change.
- **Windows:** ``GetUserNameW`` for the process token's account.

Whatever the environment *claims* is kept separately and labelled unverified, because it's
still useful context (for example ``SUDO_USER`` under ``sudo``, where the verified account
is root). If no verified identity can be obtained, ``operator`` is ``None``, never a claim.
"""

from __future__ import annotations

import os

__all__ = ["operator_identity"]


def _verified_account() -> tuple[str | None, int | None]:
    try:
        import pwd  # POSIX only

        uid = os.geteuid()
        return pwd.getpwuid(uid).pw_name, uid
    except (ImportError, AttributeError, KeyError):
        pass
    if os.name == "nt":  # pragma: no cover - exercised only on Windows
        try:
            import ctypes

            size = ctypes.c_ulong(257)
            buffer = ctypes.create_unicode_buffer(size.value)
            if ctypes.windll.advapi32.GetUserNameW(buffer, ctypes.byref(size)):
                return buffer.value, None
        except (AttributeError, OSError):
            pass
    return None, None


def operator_identity() -> dict:
    """Audit-ready identity: ``operator`` (OS-verified or None), ``operator_uid``, and
    ``operator_claimed`` (environment values, unverified; only when they differ)."""
    verified, uid = _verified_account()
    claims = {
        name: os.environ[name] for name in ("SUDO_USER", "USER", "USERNAME") if os.environ.get(name)
    }
    differing = {k: v[:120] for k, v in claims.items() if v != verified}
    return {
        "operator": verified[:120] if verified else None,
        "operator_uid": uid,
        "operator_claimed": differing or None,
    }
