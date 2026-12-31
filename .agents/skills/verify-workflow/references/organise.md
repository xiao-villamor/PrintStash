# Organise the Library

The user creates a collection, tags a Model, moves it there, sends it to Trash and restores
it. [The workflow](../../../../frontend/tests/e2e-real/workflows/organise.spec.ts) requires
that the Model returns to its collection with its tag.

## Locate

APP-MAP: [Browse, organize and find](../../../../APP-MAP.md#browse-organize-and-find) for
collections and tags, and [Settings and vault operations](../../../../APP-MAP.md#settings-and-vault-operations),
row "Trash".

| Layer | Code |
| --- | --- |
| Browser | [`useTaxonomyCommands`](../../../../frontend/src/features/library/taxonomy.ts) for collections, [`moveLibraryModels`](../../../../frontend/src/features/library/batch-edits.ts) for moves, [`ModelTagsField`](../../../../frontend/src/components/model-detail/model-tags-field.tsx) for tags, [`useSettingsTrashCommand`](../../../../frontend/src/lib/queries/settings-trash.ts) for Trash |
| Route | [`batch_move_models`, `batch_tag_models`](../../../../backend/app/api/v1/model_batches.py), [`delete_model`, `restore_model`](../../../../backend/app/api/v1/models.py) |
| Move and tag | [`batch_move_models`, `batch_tag_models`](../../../../backend/app/modules/library/commands.py) |
| Trash | [`soft_delete_model`, `restore_model`, `restore_resource`](../../../../backend/app/modules/library/trash.py) |

## Healthy

| Where | Value |
| --- | --- |
| Screenshot `05` | The card inside the collection. A card does not show tags: read them in `facts`. |
| Screenshot `06` | The same collection without the card |
| Screenshot `08` | The card again, as in `05` |
| `facts` → `model after the move` | The collection `shelf-…` and one tag `spare-…` |
| `facts` → `model after the restore` | Exactly the same |
| `library` → `models` and `trashed` | The Model is in the first and not in the second |

## Not healthy

| Sign | Look at |
| --- | --- |
| The two facts differ | `restore_resource`, then `soft_delete_model`: one of them changed more than the deletion mark |
| The tag or move step fails | The `/batch/` request in `problems`. If there is none, it answered 200 with the Model in `failed`: `_claim_batch_models` found a stale version. |
| The API is right, but the card is missing or stays | [`page_items`](../../../../backend/app/modules/library/model_views/browse.py): it answers the page, not `facts`. Then [`useLibraryBrowse`](../../../../frontend/src/features/library/browse.ts). |
| The Model is in `models` and in `trashed` | [`live`](../../../../backend/app/db/scopes.py), the filter that every read must apply |

## Prove

```bash
cd backend && ./scripts/test.sh fast tests/integration/api/v1/models/test_batch_actions.py::TestBatchMove tests/integration/api/v1/models/test_trash.py::TestRestoreModel -q -n 0
```
