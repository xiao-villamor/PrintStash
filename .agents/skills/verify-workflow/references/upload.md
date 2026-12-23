# Upload a sliced file

The user uploads one G-code file and finds a Model with one Revision. Its facts and
thumbnail come from the file. [The workflow](../../../../frontend/tests/e2e-real/workflows/upload.spec.ts)
writes a file as PrusaSlicer does, with an orange picture inside.

## Locate

APP-MAP: [Bring files into the library](../../../../APP-MAP.md#bring-files-into-the-library),
row "transfer large files in parts". The browser always uploads this way.

| Layer | Code |
| --- | --- |
| Browser | [`runModelUpload`](../../../../frontend/src/lib/model-upload-workflow.ts) → [`uploadArtifact`](../../../../frontend/src/lib/artifact-upload.ts) |
| Route | [`finalize_artifact_upload`](../../../../backend/app/api/v1/artifact_uploads.py), which answers with a Job |
| Facts | [`parse`](../../../../backend/packages/printstash-core/src/printstash_core/gcode/parser.py), read back as [`MetadataRead`](../../../../backend/app/schemas/models.py) |
| Thumbnail | [`extract`](../../../../backend/app/modules/media/thumbnail.py), read by [`_publish_cover`](../../../../backend/app/modules/derivatives/producers/gcode.py), published by [`publish_thumbnail`](../../../../backend/app/modules/derivatives/producers/covers.py) |

## Healthy

| Where | Value |
| --- | --- |
| Screenshot `03` | One card with an orange picture and 56m 12s, 9.7 g, 0.20 mm |
| Screenshot `05` | Rev 1, **Recommended**, `PETG` |
| `facts` → `model` | One entry in `files`, whose `metadata` has `material_type` PETG, `estimated_time_s` 3372, `filament_weight_g` 9.7 and `layer_height_mm` 0.2 |
| `facts` → `derivatives` | Their final state: `metadata` and `thumbnail` are `ready` |
| `library` → `models` | The Model, once |

The large **Model preview** in `04` and `05` is empty, because G-code has no mesh. That is
correct.

A G-code file without a picture of its own has none here either: its `thumbnail` is
`skipped`, and the card says **Preview not generated · Open details**. That is correct.

## Not healthy

| Sign | Look at |
| --- | --- |
| The upload step fails | The Job in `library` → `jobs`. If it is not `completed`, read the backend log, whose path `diagnose` prints. If there is none, `finalize_artifact_upload` refused, and `problems` has its status. |
| `thumbnail` is `skipped`, with [`failure_reason`](../../../../backend/app/modules/derivatives/records.py) `no_embedded_thumbnail` | `extract`, because this file does have a picture |
| `thumbnail` is `ready` but the card is empty or another colour | `publish_thumbnail`, then the `/thumbnail` request in `problems` |
| `metadata` is `ready` but a value is missing | `parse`, then `MetadataRead` |
| The API is right and the page is not | [`ModelBrowser`](../../../../frontend/src/components/model-grid.tsx) for the card, [`RevisionsTab`](../../../../frontend/src/components/model-detail/revisions-tab.tsx) for the facts |

## Prove

```bash
cd backend && ./scripts/test.sh fast tests/unit/modules/media/test_thumbnail.py::TestExtract tests/unit/modules/media/test_gcode_parser.py -q -n 0
```
