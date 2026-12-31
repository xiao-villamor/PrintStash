# Keep installation checks read-only

The API and worker can start while the owner is still choosing storage.
Checking whether scheduled work may start must leave a fresh installation
untouched. Creating an empty configuration row during that check could leave
it behind if the remote storage root cannot be provisioned.

[The shared setup check](../../backend/app/db/setup_state.py) reads the
completion timestamp and checks for a user. An installation with only a
configuration row still needs an owner. The worker and scheduled work use
this check without importing the administrative code that writes settings.

[First-run tests](../../backend/tests/integration/db/test_setup_state.py)
cover an empty database, missing users and completed setup.
The [setup API tests](../../backend/tests/integration/api/v1/test_setup.py)
also check that a failed SFTP provisioning attempt leaves both accounts and
configuration untouched.
