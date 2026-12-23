# Give and withdraw access

An administrator creates a second user, grants View on one collection and withdraws it.
[The workflow](../../../../frontend/tests/e2e-real/workflows/access.spec.ts) uses two
browsers. The second user must see that collection exactly while the grant lasts, and never
the other one.

## Locate

APP-MAP: [Settings and vault operations](../../../../APP-MAP.md#settings-and-vault-operations),
row "Access", and [Authentication and permissions](../../../../APP-MAP.md#8-authentication-and-permissions).

| Layer | Code |
| --- | --- |
| Browser | [`useCollectionAccessCommand`](../../../../frontend/src/lib/queries/settings-access.ts) |
| Route | [`upsert_collection_permission`, `delete_collection_permission`](../../../../backend/app/api/v1/taxonomy.py), [`create_user`](../../../../backend/app/api/v1/admin.py) |
| Decision | [`accessible_collection_ids_stmt`, `apply_model_access`](../../../../backend/app/modules/identity/rbac.py) for lists, [`detail`](../../../../backend/app/modules/library/model_views/detail.py) for one Model |

## Healthy

| Where | Value |
| --- | --- |
| Screenshots `04` and `08` | The second user's Library is empty |
| Screenshot `06` | Only the collection `shared-…` |
| `facts` → `models of the guest before the grant` | Empty |
| `facts` → `models of the guest with the grant` | Only `shared-…-part` |
| `facts` → `models of the guest after the withdrawal` | Empty |
| `facts` → `status of a direct read after the withdrawal` | 404. The address that worked before is refused too. |

## Not healthy

Compare what the API returned to the second user, in `facts`, with their screenshot.

| Sign | Look at |
| --- | --- |
| The grant or its withdrawal has no effect: two consecutive lists are equal | `upsert_collection_permission` or `delete_collection_permission`, and the `/permissions/` request in `problems` |
| The list shows too much otherwise | `accessible_collection_ids_stmt` and `apply_model_access` |
| The list is right but the direct read answers 200 | `detail`, which must check the role |
| The API is right and the page is not | [`page_items`](../../../../backend/app/modules/library/model_views/browse.py): it answers the page, not `facts`. Then [`useLibraryBrowse`](../../../../frontend/src/features/library/browse.ts). |

A leak is a security defect. Report it privately, as [SECURITY.md](../../../../SECURITY.md) says.

## Prove

```bash
cd backend && ./scripts/test.sh fast tests/integration/modules/identity/rbac/test_collection_rbac.py -k test_role_revocation_takes_effect_immediately -q -n 0
```
