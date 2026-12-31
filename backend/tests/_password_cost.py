"""Let a test hash a password without paying what an attacker should pay.

Argon2 is slow on purpose: the application's policy spends 64 MiB and a quarter
of a second of processor time on each hash. Almost every router test creates a
user, so the suite paid that thousands of times, on every core at once, and
proved nothing with it.

Only the cost changes. The algorithm, the encoding and the verification of older
hashes stay the application's. A server a test starts as its own process does not
import this, so it keeps the application's policy.
"""

from __future__ import annotations

from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher
from pwdlib.hashers.bcrypt import BcryptHasher

from app.modules.identity import auth

APPLICATION_POLICY = auth._PASSWORD_HASH  # noqa: SLF001 - the policy tests replace

_SUITE_POLICY = PasswordHash(
    (Argon2Hasher(time_cost=1, memory_cost=8, parallelism=1), BcryptHasher())
)


def install() -> None:
    """Cover every password this process hashes from now on."""
    auth._PASSWORD_HASH = _SUITE_POLICY  # noqa: SLF001 - see the module docstring
