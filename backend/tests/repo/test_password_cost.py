"""The suite hashes passwords cheaply, and the application does not.

The lower cost is a speed-up for accounts that die with their test. If it reached
an installation, stolen password hashes would be thousands of times faster to
guess, so the application's own policy is pinned here.
"""

from __future__ import annotations

import subprocess
import sys

from argon2 import extract_parameters
from argon2.low_level import Type

from app.modules.identity.auth import hash_password, verify_password
from tests._password_cost import APPLICATION_POLICY
from tests.paths import BACKEND_DIR

PASSWORD = "Password123"
OWASP_MINIMUM_KIB = 19 * 1024


class TestPasswordCost:
    def test_the_suite_hashes_with_the_least_memory(self):
        assert extract_parameters(hash_password(PASSWORD)).memory_cost == 8

    def test_the_suite_keeps_the_applications_algorithm(self):
        assert extract_parameters(hash_password(PASSWORD)).type is Type.ID

    def test_the_suite_verifies_a_hash_of_the_application(self):
        assert verify_password(PASSWORD, APPLICATION_POLICY.hash(PASSWORD)) is True

    def test_the_application_policy_resists_guessing(self):
        policy = extract_parameters(APPLICATION_POLICY.hash(PASSWORD))

        assert (policy.type, policy.time_cost) == (Type.ID, 3)
        assert policy.memory_cost >= OWASP_MINIMUM_KIB

    def test_a_process_of_its_own_keeps_the_application_policy(self):
        """A server started by an e2e test hashes like an installation."""
        hashed = subprocess.run(
            [
                sys.executable,
                "-c",
                "from app.modules.identity.auth import hash_password;"
                f"print(hash_password({PASSWORD!r}))",
            ],
            cwd=BACKEND_DIR,
            capture_output=True,
            text=True,
            check=True,
            timeout=120,
        ).stdout.strip()

        assert extract_parameters(hashed).memory_cost >= OWASP_MINIMUM_KIB
