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
| Screenshot `03` | One card with an orange picture. Its facts can arrive a second later: read them in `05`. |
| Screenshot `05` | Rev 1, **Recommended**, `PETG`, 56m 12s, 9.7 g |
| `facts` → `model` | One entry in `files`, whose `metadata` has `material_type` PETG, `estimated_time_s` 3372, `filament_weight_g` 9.7 and `layer_height_mm` 0.2 |
| `facts` → `derivatives` | Their final state: `metadata` and `thumbnail` are `ready` |
| `library` → `models` | The Model, once |

The large **Model preview** in `04` and `05` is empty, because G-code has no mesh. That is
correct.

## Not healthy

| Sign | Look at |
| --- | --- |
| The upload step fails | The Job in `library` → `jobs`. If it is not `completed`, read the backend log, whose path `diagnose` prints. If there is none, an `/artifact-uploads` request was refused, and `problems` has it. |
| `thumbnail` is `skipped`, with [`failure_reason`](../../../../backend/app/modules/derivatives/records.py) `no_embedded_thumbnail` | `extract`, because this file does have a picture |
| `thumbnail` is `ready` but the picture has another colour, or its request is in `problems` | `publish_thumbnail` |
| `metadata` is `ready` but a value is missing | `parse`, then `MetadataRead` |
| The API is right and the page is not | [`ModelCard`](../../../../frontend/src/components/model-card.tsx) for the card, [`RevisionsTab`](../../../../frontend/src/components/model-detail/revisions-tab.tsx) for the facts |

## Prove

```bash
cd backend && ./scripts/test.sh fast tests/integration/modules/ingestion/ingestion/test_real_testdata_ingestion.py -k test_ingest_real_prusa_gcode_extracts_embedded_thumbnail -q -n 0
```
