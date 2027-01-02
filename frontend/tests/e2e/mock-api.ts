import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import {
  aFleetCare,
  aLibrarySelectionPage,
  aVaultConfig,
  aPrinter,
  aRevision,
  printerCares,
} from "../../src/test-support/factories";
import { NO_PREVIEWS } from "../../src/types/previews";
import type { CompatibilityRead, VaultConfigUpdate, PrinterUpdate } from "../../src/types";
import { aCaption } from "../../src/test-support/captions";
import { aFleetRow, aFleetSummary } from "../../src/test-support/fleet-summary";
import { searchPreferences, searchStatus } from "../../src/test-support/search";
import { createServer, type IncomingMessage, type Server, type ServerResponse } from "node:http";
import type { Duplex } from "node:stream";
import type { SubjectCaption } from "../../src/types/captions";
import type { SearchStatus } from "../../src/types/search";
import type { CardPrintOutcome } from "../../src/types/library-browse";
import type {
  ModelProvenancePatch,
  ModelProvenanceRead,
  ModelSourceCoverRead,
} from "../../src/types/provenance";
import type {
  DesignVersionPage,
  ManualPrintJobCreate,
  MetadataRead,
  ModelPrintJobRead,
} from "../../src/types/models";

const now = "2026-06-04T00:24:22.000000";
const collectionEdits = new Map<
  number,
  { tags: string[]; readme: string | null; edit_version: number }
>();

function mockCollection(id: number, name: string, path: string, modelCount: number) {
  return {
    id,
    name,
    slug: path,
    path,
    parent_id: null,
    model_count: modelCount,
    effective_role: "admin",
    tags: collectionEdits.get(id)?.tags ?? [],
    has_readme: Boolean(collectionEdits.get(id)?.readme),
    edit_epoch: "a".repeat(32),
    edit_version: collectionEdits.get(id)?.edit_version ?? 1,
  };
}

function mockCollections() {
  const rows = [mockCollection(1, "maraio", "maraio", 1)];
  if (inboxCollectionId !== null) {
    rows.push(mockCollection(42, "Capture bracket", "capture-bracket", 0));
  }
  return rows;
}

function mockNode(row: ReturnType<typeof mockCollection>) {
  return { ...row, child_count: 0, descendant_count: 0, display_path: row.name };
}

const metadata: MetadataRead = {
  slicer_name: "OrcaSlicer",
  slicer_version: "OrcaSlicer 2.3.1",
  printer_model: "Creality Ender-3 V3 SE",
  nozzle_diameter_mm: 0.4,
  layer_height_mm: 0.2,
  first_layer_height_mm: 0.24,
  infill_percent: 15,
  wall_loops: 3,
  top_shell_layers: 4,
  bottom_shell_layers: 3,
  support_material: false,
  nozzle_temperature_c: 215,
  bed_temperature_c: 60,
  layer_count: null,
  exposure_time_s: null,
  resin_volume_ml: null,
  estimated_time_s: 1812,
  filament_weight_g: 6.8,
  filament_length_mm: 2280,
  filament_cost: 0.14,
  material_type: "PLA",
  material_brand: "Generic PLA",
  bbox_x_mm: null,
  bbox_y_mm: null,
  bbox_z_mm: null,
  volume_mm3: null,
  volume_measurement: {
    state: "legacy_unassessed",
    unit: "mm3",
    method: null,
    value_mm3: null,
    cause: null,
  },
  triangle_count: null,
};

function designVersions(): DesignVersionPage {
  return {
    model_id: 1,
    active_design_version_id: 1,
    total: 1,
    next_before: null,
    items: [
      {
        id: 1,
        model_id: 1,
        number: 1,
        label: null,
        notes: null,
        origin: "migrated",
        created_at: "2026-05-31T10:46:55.658492",
        created_by: null,
        created_by_name: null,
        archived_at: null,
        is_active: true,
        parents: [],
        file_count: 2,
        gcode_count: 1,
        primary_file_id: 1,
        recommended_file_id: 2,
        prints: { completed: 0, failed: 0, last_printed_at: null },
        estimated_filament_g: null,
        estimated_time_s: null,
        dimensions: null,
      },
    ],
  };
}

const model = {
  edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  edit_version: 1,
  id: 1,
  name: "skadis_kitchen-roll_screw",
  starred: false,
  slug: "skadis-kitchen-roll-screw",
  hash: "59b3ca0dd226918a7e65c4417a6c2ea2314f821b77bed988fa9eb7fec86d3f30",
  collection: "maraio",
  collection_id: 1,
  collection_label: "maraio",
  description: null,
  source_url: "https://www.printables.com/model/123-skadis-kitchen-roll-screw",
  effective_role: "admin",
  tags: ["tete"],
  thumbnail_url: "/api/v1/files/1/thumbnail",
  // Cover only: specs that browse generated views supply their own set.
  previews: NO_PREVIEWS,
  active_design_version_id: 1,
  design_version_count: 1,
  created_at: "2026-05-31T10:46:55.658492",
  updated_at: now,
  files: [
    aRevision({
      id: 1,
      model_id: 1,
      original_filename: "skadis_kitchen-roll_screw.stl",
      file_type: "stl",
      version: 1,
      gcode_revision_number: null,
      size_bytes: 1570684,
      sha256: "59b3ca0dd226918a7e65c4417a6c2ea2314f821b77bed988fa9eb7fec86d3f30",
      revision_label: null,
      revision_status: null,
      revision_notes: null,
      is_recommended: false,
      tags: [],
      uploaded_at: "2026-05-31T10:46:55.705202",
      metadata: null,
    }),
    aRevision({
      id: 2,
      model_id: 1,
      original_filename: "skadis_kitchen-roll_screw_PLA_30m12s.gcode",
      file_type: "gcode",
      version: 2,
      gcode_revision_number: 1,
      size_bytes: 3115403,
      sha256: "ae1f6b635c772c0267e9249cbff6fdcef505e336ac3bcf58a996d42b3547d1c4",
      revision_label: null,
      revision_status: "known_good",
      revision_notes: null,
      is_recommended: true,
      tags: [],
      uploaded_at: "2026-05-31T10:46:56.705262",
      metadata,
    }),
  ],
};

const initialPrinter = aPrinter({
  edit_epoch: "a".repeat(32),
  edit_version: 1,
  provider_material_sync_enabled: true,
  operator_release_required: false,
  id: 3,
  name: "ender",
  provider: "moonraker",
  moonraker_url: "http://moonraker.local:7125",
  has_api_key: true,
  bambu_host: null,
  bambu_serial: null,
  has_bambu_access_code: false,
  capabilities: {
    can_start: true,
    can_pause: true,
    can_resume: true,
    can_cancel: true,
    can_live_status: true,
    can_upload: true,
    can_list_files: true,
    can_send_gcode: true,
    can_measure_consumption: true,
    can_import_history: true,
    controls: [],
    support_notes: [],
    unsupported_actions: [],
    accepted_print_formats: ["gcode_text"],
  },
  access: {
    role: "admin",
    can_view: true,
    can_print: true,
    can_control: true,
    can_admin: true,
  },
  notes: null,
  group: null,
  is_default: false,
  drain_mode: false,
  drain_reason: null,
  drain_updated_at: null,
  status: "ready",
  last_seen_at: now,
  last_error: null,
  created_at: "2026-05-31T18:51:39.627384",
  updated_at: now,
});
let printer = { ...initialPrinter };

const filamentProfiles = [
  {
    id: 1,
    name: "Generic PLA",
    material_type: "PLA",
    material_brand: "Generic",
    cost_per_kg: 21,
    notes: null,
    edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    edit_version: 1,
    usage_count: 0,
    spoolman_filament_id: null,
    density_g_cm3: null,
    diameter_mm: null,
    created_at: now,
    updated_at: now,
  },
];

const printerProfiles = [
  {
    id: 1,
    name: "Creality Ender-3 V3 SE",
    printer_model: "Creality Ender-3 V3 SE",
    slicer_name: "OrcaSlicer",
    nozzle_diameter_mm: 0.4,
    notes: null,
    edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    edit_version: 1,
    usage_count: 0,
    created_at: now,
    updated_at: now,
  },
];

const printerDiagnostics = {
  printer_id: printer.id,
  provider: printer.provider,
  capabilities: {
    can_start: true,
    can_pause: true,
    can_resume: true,
    can_cancel: true,
    can_live_status: true,
    can_upload: true,
    can_list_files: true,
    can_send_gcode: true,
    can_measure_consumption: true,
    can_import_history: true,
  },
  unsupported_actions: [],
  notes: [],
  checks: [
    { name: "configuration", ok: true },
    { name: "provider_info", ok: true },
    { name: "live_status", ok: true },
  ],
  ok: true,
};

const modelList = [
  {
    id: model.id,
    edit_epoch: model.edit_epoch,
    edit_version: model.edit_version,
    name: model.name,
    starred: model.starred,
    slug: model.slug,
    collection: model.collection,
    collection_id: model.collection_id,
    source_url: model.source_url,
    effective_role: model.effective_role,
    tags: model.tags,
    thumbnail_url: model.thumbnail_url,
    previews: model.previews,
    file_count: model.files.length,
    gcode_file_count: model.files.filter((file) => file.file_type === "gcode").length,
    bounding_box: null,
    printer_presence: [{ printer_id: printer.id, printer_name: printer.name, file_count: 1 }],
    updated_at: model.updated_at,
    mesh_file_id: 1,
    print_summary: {
      layer_height_mm: metadata.layer_height_mm,
      estimated_time_s: metadata.estimated_time_s,
      filament_weight_g: metadata.filament_weight_g,
      material_type: metadata.material_type,
      slicer_name: metadata.slicer_name,
    },
    recommended_revision_status: "known_good",
    recommended_revision_label: null,
  },
];

// Mutable server state a test can flip before navigating (workers: 1, serial).
let inboxCollectionId: number | null = null;
let creatorOverride: string | null = null;
let fleetJobState: "paused" | "failed" = "paused";
let manualPrintRecords: ModelPrintJobRead[] = [];
let nextManualPrintId = 4;
const state = {
  externalLibrariesEnabled: false,
  ingestJobQueued: false,
  thumbnailRebuildQueued: false,
  previewJobCancelled: false,
  apiKeySequence: 0,
  inboxCaptured: false,
  inboxImported: false,
  sourceEditVersion: 1,
  sourceCover: true,
  browserDeviceRevoked: false,
  s3LegacyCandidate: true,
  s3LegacyAdopted: false,
  // SAFETY: The mutable mock state is limited to the API's GC lifecycle values.
  gcPlanState: null as null | "preview" | "quarantined" | "aborted" | "completed",
};

/** A unified install: one process running every lane, one failed derivative. */
function workOverview() {
  return {
    lanes: [
      {
        name: "derive.native",
        concurrency: 2,
        default_concurrency: 1,
        overridden: true,
        scope: "worker",
        partitioned: false,
        queued: 4,
        running: state.previewJobCancelled ? 1 : 2,
      },
      {
        name: "ingest",
        concurrency: 2,
        default_concurrency: 2,
        overridden: false,
        scope: "worker",
        partitioned: false,
        queued: 0,
        running: 0,
      },
    ],
    definitions: [
      {
        name: "derivatives.mesh",
        label: "Mesh previews and geometry",
        lane: "derive.native",
        queued: 4,
        running: state.previewJobCancelled ? 1 : 2,
        interrupted: 0,
        failed: 1,
        completed: 120,
        derivative_kinds: ["metadata", "thumbnail"],
        next_due_at: null,
        last_finished_at: now,
      },
      {
        name: "sources.scan",
        label: "Library scans",
        lane: "maintenance",
        queued: 0,
        running: 0,
        interrupted: 0,
        failed: 0,
        completed: 3,
        derivative_kinds: [],
        next_due_at: "2026-06-04T01:00:00.000000",
        last_finished_at: now,
      },
    ],
    executors: [
      {
        executor_id: "all-mock-host-1",
        role: "all",
        hostname: "mock-host",
        app_version: "0.14.0",
        lanes: ["derive.native", "ingest", "maintenance"],
        started_at: now,
        heartbeat_at: now,
        stale: false,
      },
    ],
    failed_jobs: [
      {
        job_id: "failed-mesh-1",
        kind: "derivatives.mesh",
        state: "failed",
        label: "Mesh previews and geometry",
        model_id: null,
        file_id: 7,
        error: "render_failed",
        retryable: true,
        started_at: now,
        finished_at: now,
        updated_at: now,
      },
    ],
    failed_derivatives: 1,
    failed_files: 1,
    failed_file_details: [
      {
        file_id: 1,
        model_id: 1,
        model_name: "Bracket",
        filename: "bracket.stl",
        operations: [{ kind: "thumbnail", reason: "timeout" }],
      },
    ],
  };
}

function workJobs() {
  const base = {
    kind: "derivatives.mesh",
    priority: "interactive",
    attempts: 1,
    resubmits: 0,
    model_id: null,
    file_id: null,
    error: null,
    retryable: false,
    created_at: now,
    updated_at: now,
    started_at: null,
    finished_at: null,
    committed_at: now,
    step: null,
    total_steps: null,
    result: null,
    stage: null,
    current_item: null,
    processed: 0,
    total: null,
    succeeded: 0,
    deduplicated: 0,
    skipped: 0,
    failed: 0,
    completion: null,
    failed_items: [],
  };
  return [
    ...(!state.previewJobCancelled
      ? [
          {
            ...base,
            job_id: "mock-preview-1",
            label: "Preview of skadis kitchen roll screw",
            state: "running",
            model_id: model.id,
            file_id: 1,
            started_at: now,
            stage: "inspecting",
            current_item: "skadis_kitchen-roll_screw.stl",
            processed: 1,
            total: 2,
            progress: 45,
          },
        ]
      : []),
    {
      ...base,
      job_id: "mock-preview-2",
      label: "Another model preview",
      state: "running",
      started_at: now,
      progress: 20,
    },
    ...Array.from({ length: 4 }, (_, index) => ({
      ...base,
      job_id: `mock-preview-queued-${index}`,
      label: `Queued model preview ${index + 1}`,
      state: "queued",
      progress: null,
    })),
  ];
}

function artifactUploadStatus(uploadState: "created" | "uploading" | "ingesting") {
  return {
    id: "mock-upload-1",
    purpose: "gcode",
    target_role: "new_model",
    target_id: null,
    filename: "cube.gcode",
    media_type: "text/plain",
    size_bytes: 20,
    state: uploadState,
    mode: "simple",
    received_bytes: uploadState === "created" ? 0 : 20,
    verified_size: uploadState === "ingesting" ? 20 : null,
    verified_sha256: uploadState === "ingesting" ? "a".repeat(64) : null,
    job_id: uploadState === "ingesting" ? "gcode-job-1" : null,
    retryable: false,
    error_code: null,
    created_at: now,
    updated_at: now,
    expires_at: now,
    parts:
      uploadState === "created"
        ? []
        : [{ index: 0, offset: 0, size_bytes: 20, sha256: "a".repeat(64) }],
  };
}

/** Each test's own Statistics dashboards, as the server would store them. */
let dashboards: {
  id: number;
  name: string;
  panels: unknown[];
  created_at: string;
  updated_at: string;
}[] = [];

/** The user's overview panels, or null for the default arrangement. */
let overviewPanels: unknown[] | null = null;
const DEFAULT_OVERVIEW = [
  { id: "summary", kind: "summary", printer_id: null, width: 3 },
  {
    id: "completed",
    kind: "trend",
    measure: "completed_prints",
    step: "day",
    chart: "line",
    printer_id: null,
    width: 2,
  },
  { id: "causes", kind: "failure_causes", printer_id: null, width: 1 },
  { id: "printers", kind: "printers", width: 3 },
].map((panel) => ({ ...panel, collection_id: null, material_type: null }));

function overview() {
  return { panels: overviewPanels ?? DEFAULT_OVERVIEW, customized: overviewPanels !== null };
}

export function resetMockApiState(): void {
  dashboards = [];
  overviewPanels = null;
  collectionEdits.clear();
  printer = { ...initialPrinter };
  configuration = aVaultConfig({ storage_tier: "unguarded" });
  state.externalLibrariesEnabled = false;
  state.ingestJobQueued = false;
  state.thumbnailRebuildQueued = false;
  state.previewJobCancelled = false;
  state.apiKeySequence = 0;
  state.inboxCaptured = false;
  state.inboxImported = false;
  inboxCollectionId = null;
  creatorOverride = null;
  state.sourceEditVersion = 1;
  state.sourceCover = true;
  state.browserDeviceRevoked = false;
  state.s3LegacyCandidate = true;
  state.s3LegacyAdopted = false;
  fleetJobState = "paused";
  manualPrintRecords = [];
  nextManualPrintId = 4;
  state.gcPlanState = null;
}

function gcPlan() {
  const planState = state.gcPlanState ?? "preview";
  return {
    id: 7,
    state: planState,
    digest: "a".repeat(64),
    resource_count: 1,
    candidate_pool_count: 1,
    key_count: 4,
    size_bytes: 1572864,
    quarantine_until: planState === "quarantined" ? "2099-06-11T00:24:22Z" : null,
    backup_id: planState === "quarantined" ? "backup-verified" : null,
    last_error: null,
    items: [
      {
        id: 1,
        resource_kind: "model",
        resource_id: 91,
        key_count: 4,
        size_bytes: 1572864,
        deleted_at_snapshot: now,
      },
    ],
  };
}

function fleetJob() {
  return {
    id: 156,
    printer_id: printer.id,
    file_id: 2,
    model_id: model.id,
    display_name: "interrupted-part.gcode",
    remote_filename: "interrupted-part.gcode",
    state: fleetJobState,
    progress: 0.42,
    source: "vault",
    error: fleetJobState === "failed" ? "operator_marked_failed" : null,
    routing_strategy: "manual",
    queue_position: 1,
    priority: "normal",
    target_group: null,
    blocked_reason: null,
    operator_gate_state: null,
    retryable: false,
    batch_id: null,
    copy_index: null,
    created_at: now,
    updated_at: now,
  };
}

function inboxItem() {
  return {
    id: 41,
    owner_user_id: 1,
    source_kind: "url",
    source_url: "https://www.printables.com/model/41-capture-bracket",
    display_title: "Capture bracket",
    source_hostname: "www.printables.com",
    state: "review",
    manifest: {
      schema_version: 2,
      kind: "model_files",
      source: {
        provider: "printables",
        canonical_url: "https://www.printables.com/model/41-capture-bracket",
        source_item_id: "41",
        source_revision: "v2",
        adapter_version: "fixture-1",
        tags: [],
        fields: {},
      },
      files: [
        { id: "bracket-stl", name: "capture-bracket.stl", file_type: "stl", size: 1024 },
        { id: "bracket-3mf", name: "capture-bracket.3mf", file_type: "3mf", size: 2048 },
      ],
      selected_ids: ["bracket-stl", "bracket-3mf"],
    },
    target_collection_id: inboxCollectionId,
    requested_tags: ["fixture"],
    job_id: null,
    resulting_model_id: null,
    results: [],
    error_code: null,
    retryable: true,
    attempt_count: 0,
    created_at: now,
    updated_at: now,
    completed_at: null,
    completion: null,
  };
}

function importedInboxItem() {
  return {
    ...inboxItem(),
    state: "completed",
    resulting_model_id: 1,
    completion: "partial",
    completed_at: now,
    results: [
      {
        id: 1,
        source_selection_id: "bracket-stl",
        result_key: "one",
        original_filename: "capture-bracket.stl",
        state: "imported",
        model_id: 1,
        file_id: 1,
        provenance_source_id: 8,
        error_code: null,
        retryable: false,
        created_at: now,
        updated_at: now,
      },
      {
        id: 2,
        source_selection_id: "bracket-3mf",
        result_key: "two",
        original_filename: "capture-bracket.3mf",
        state: "failed",
        model_id: null,
        file_id: null,
        provenance_source_id: null,
        error_code: "download_failed",
        retryable: true,
        created_at: now,
        updated_at: now,
      },
    ],
  };
}

function sourceCoverMetadata(): ModelSourceCoverRead {
  return {
    id: 1,
    provenance_source_id: 8,
    content_type: "image/webp",
    size_bytes: 68,
    updated_at: new Date(Date.parse(now) + state.sourceEditVersion).toISOString(),
  };
}

function claimSourceEdit(req: IncomingMessage, res: ServerResponse): boolean {
  if (req.headers["x-printstash-edit-contract"] !== "conditional-v1" || !req.headers["if-match"]) {
    sendJson(res, { detail: "edit_precondition_required" }, 428);
    return false;
  }
  if (
    req.headers["if-match"] !==
    `"model-1-eaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-v${state.sourceEditVersion}"`
  ) {
    sendJson(res, { detail: "edit_conflict" }, 412);
    return false;
  }
  state.sourceEditVersion++;
  res.setHeader("ETag", `"model-1-eaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-v${state.sourceEditVersion}"`);
  return true;
}

function provenance(): ModelProvenanceRead & { schema_version: 2 } {
  return {
    schema_version: 2,
    edit_epoch: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    edit_version: state.sourceEditVersion,
    sources: [
      {
        id: 8,
        provider: "printables",
        source_item_id: "41",
        canonical_url: "https://www.printables.com/model/41-capture-bracket",
        source_revision: "v2",
        first_captured_at: now,
        last_checked_at: now,
        captures: [],
        cover: state.sourceCover ? sourceCoverMetadata() : null,
        fields: [
          {
            field_name: "description",
            captured_value:
              "New balloon-powered speedboat with an inflation adapter and twin nozzles for straight, long-lasting fun.",
            captured_origin: "confirmed",
            user_value: null,
            user_override_set: false,
            effective_value:
              "New balloon-powered speedboat with an inflation adapter and twin nozzles for straight, long-lasting fun.",
            effective_origin: "confirmed",
            captured_at: now,
            user_updated_at: null,
          },
          {
            field_name: "creator_name",
            captured_value: "Fixture maker",
            captured_origin: "confirmed",
            user_value: creatorOverride,
            user_override_set: creatorOverride !== null,
            effective_value: creatorOverride ?? "Fixture maker",
            effective_origin: creatorOverride !== null ? "user" : "confirmed",
            captured_at: now,
            user_updated_at: creatorOverride === null ? null : now,
          },
          {
            field_name: "license_text",
            captured_value: "CC BY 4.0",
            captured_origin: "confirmed",
            user_value: null,
            user_override_set: false,
            effective_value: "CC BY 4.0",
            effective_origin: "confirmed",
            captured_at: now,
            user_updated_at: null,
          },
          {
            field_name: "instructions",
            captured_value: "Print with supports.",
            captured_origin: "confirmed",
            user_value: null,
            user_override_set: false,
            effective_value: "Print with supports.",
            effective_origin: "confirmed",
            captured_at: now,
            user_updated_at: null,
          },
        ],
      },
    ],
  };
}

export function setExternalLibrariesEnabled(value: boolean): void {
  state.externalLibrariesEnabled = value;
  configuration = {
    ...configuration,
    external_libraries_enabled: value,
    edit_version: configuration.edit_version + 1,
  };
}

let configuration = aVaultConfig({ storage_tier: "unguarded" });
function vaultConfig() {
  return { ...configuration, external_libraries_enabled: state.externalLibrariesEnabled };
}

function storageProviders() {
  return [
    {
      id: "local",
      label: "This machine",
      category: "this_machine",
      description: "Folders on this server.",
      expected_tier: "verified",
      expected_tier_note: "PrintStash can confirm that every file it saves here is complete.",
      consequences: [],
      documentation_url: "/docs/storage-providers.md#local",
      available: true,
      selectable: true,
      support_level: "stable",
      fields: [
        {
          name: "data_dir",
          label: "Your files",
          help: "Where uploaded models are saved. With Docker, enter the path inside the container.",
          input_type: "path",
          required: true,
          secret: false,
        },
        {
          name: "thumb_dir",
          label: "Previews",
          help: "Where generated thumbnails and previews are saved.",
          input_type: "path",
          required: true,
          secret: false,
        },
        {
          name: "root",
          label: "Root",
          help: "Ownership namespace",
          input_type: "text",
          required: true,
          secret: false,
          default: "vault-data",
        },
      ],
    },
    {
      id: "sftp",
      label: "SFTP",
      category: "nas_sftp",
      description: "NAS storage over SSH File Transfer Protocol.",
      expected_tier: "guarded",
      expected_tier_note: "SFTP cannot prove conditional ownership.",
      consequences: [
        "Manual permanent deletion requires one-shot confirmation; scheduled storage purge is skipped.",
      ],
      documentation_url: "/docs/storage-providers.md#sftp",
      available: false,
      selectable: false,
      support_level: "beta",
      disabled_reason: "storage_dependency_missing",
      fields: [
        {
          name: "host",
          label: "Host",
          help: "SFTP hostname",
          input_type: "text",
          required: true,
          secret: false,
        },
        {
          name: "host_key",
          label: "Host key",
          help: "OpenSSH known-host entry",
          input_type: "text",
          required: true,
          secret: false,
        },
      ],
    },
  ];
}

const externalLibrary = {
  id: 1,
  name: "nas-main",
  root_path: "/mnt/nas/models",
  enabled: true,
  scan_interval_minutes: 60,
  scan_schedule: "0 * * * *",
  watch_mode: "auto",
  fs_kind: "network",
  watch_active: false,
  writeback_enabled: true,
  binding_state: "bound",
  binding_reason: null,
  root_enrollable: false,
  pending_removal_count: null,
  approved_removal_count: null,
  collection_mode: "mirror",
  target_collection_id: null,
  last_scanned_at: now,
  last_scan_status: "ok",
  last_scan_summary: {
    added: 3,
    updated: 0,
    removed: 0,
    skipped: 1,
    errors: [],
    error: null,
    aborted: false,
  },
};

const printerFiles = [
  {
    id: 1,
    printer_id: printer.id,
    printer_name: printer.name,
    file_id: 2,
    model_id: model.id,
    model_name: model.name,
    original_filename: "skadis_kitchen-roll_screw_PLA_30m12s.gcode",
    remote_filename: "skadis_kitchen-roll_screw_PLA_30m12s.gcode",
    size_bytes: 3115403,
    sha256: "ae1f6b635c772c0267e9249cbff6fdcef505e336ac3bcf58a996d42b3547d1c4",
    matched_by: "sha256",
    modified_at: now,
    last_seen_at: now,
    missing_since: null,
    created_at: now,
    updated_at: now,
  },
];

const snapshot = {
  print_stats: {
    state: "complete",
    filename: "skadis_kitchen-roll_screw_PLA_30m12s.gcode",
    print_duration: 3097,
    total_duration: 3400,
  },
  virtual_sdcard: { progress: 1, file_position: 100, file_size: 100 },
  extruder: { temperature: 170.8, target: 0 },
  heater_bed: { temperature: 58.6, target: 0 },
  toolhead: { position: [0, 0, 0], homed_axes: "xyz" },
  webhooks: { state: "ready", state_message: "Printer is ready" },
};

function sendJson<T>(res: ServerResponse, body: T, status = 200): void {
  res.writeHead(status, {
    "content-type": "application/json",
    "access-control-allow-origin": "*",
  });
  res.end(JSON.stringify(body));
}

function sendPng(res: ServerResponse): void {
  const pixel = Buffer.from(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAFgwJ/lx2h4wAAAABJRU5ErkJggg==",
    "base64",
  );
  res.writeHead(200, {
    "content-type": "image/png",
    "access-control-allow-origin": "*",
  });
  res.end(pixel);
}

function drainRequest(req: IncomingMessage, done: () => void): void {
  req.resume();
  req.on("end", done);
}

function handle(req: IncomingMessage, res: ServerResponse): void {
  const url = new URL(req.url ?? "/", "http://127.0.0.1");
  if (req.method === "OPTIONS") {
    res.writeHead(204, {
      "access-control-allow-origin": "*",
      "access-control-allow-methods": "GET,POST,PUT,PATCH,DELETE,OPTIONS",
      "access-control-allow-headers": "*",
    });
    res.end();
    return;
  }

  // Server-rendered MCP OAuth hops, shaped like the API's /authorize and consent pages.
  if (url.pathname === "/authorize") {
    res.writeHead(302, { Location: "/mcp/consent/pwa-consent" });
    res.end();
    return;
  }
  if (url.pathname === "/mcp/consent/pwa-consent") {
    res.writeHead(303, { Location: "/login?mcp_request=pwa-consent" });
    res.end();
    return;
  }
  if (url.pathname === "/mcp/consent/expired") {
    res.writeHead(400, { "Content-Type": "text/html; charset=utf-8" });
    res.end("<!doctype html><title>Authorization request expired</title><h1>Request expired</h1>");
    return;
  }
  if (url.pathname === "/api/v1/pwa-old-worker.js") {
    res.writeHead(200, { "Content-Type": "application/javascript", "Service-Worker-Allowed": "/" });
    res.end(
      'self.addEventListener("install", () => self.skipWaiting()); self.addEventListener("activate", event => event.waitUntil(self.clients.claim()));',
    );
    return;
  }
  if (url.pathname === "/api/v1/setup/status") {
    sendJson(res, { configured: true, has_users: true });
    return;
  }
  if (url.pathname === "/api/v1/auth/me") {
    sendJson(res, {
      id: 1,
      username: "tester",
      email: null,
      is_superuser: true,
      created_at: now,
      updated_at: now,
    });
    return;
  }
  if (url.pathname === "/api/v1/auth/api-keys") {
    if (req.method === "POST") {
      drainRequest(req, () => {
        state.apiKeySequence += 1;
        sendJson(res, {
          id: state.apiKeySequence,
          name: "Browser extension",
          prefix: "psk_browser",
          created_at: now,
          last_used_at: null,
          api_key: "psk_browser_setup_secret",
        });
      });
      return;
    }
    sendJson(res, []);
    return;
  }
  if (url.pathname === "/api/v1/admin/user-access") {
    sendJson(res, { printer_count: 0, users: [] });
    return;
  }
  if (url.pathname === "/api/v1/browser-pairings") {
    if (req.method === "POST") {
      drainRequest(req, () =>
        sendJson(
          res,
          { code: "PAIR-1234", expires_at: new Date(Date.now() + 600_000).toISOString() },
          201,
        ),
      );
      return;
    }
    sendJson(res, [
      {
        id: 9,
        name: "Fixture Firefox",
        created_at: now,
        last_used_at: null,
        revoked_at: state.browserDeviceRevoked ? now : null,
      },
    ]);
    return;
  }
  if (url.pathname === "/api/v1/browser-pairings/9") {
    if (req.method === "DELETE") {
      state.browserDeviceRevoked = true;
      res.writeHead(204, { "access-control-allow-origin": "*" });
      res.end();
      return;
    }
    if (req.method === "PATCH") {
      drainRequest(req, () =>
        sendJson(res, {
          id: 9,
          name: "Renamed fixture browser",
          created_at: now,
          last_used_at: null,
          revoked_at: null,
        }),
      );
      return;
    }
  }
  if (url.pathname === "/api/v1/admin/users") {
    sendJson(res, [
      {
        id: 1,
        username: "tester",
        email: null,
        is_superuser: true,
        is_active: true,
        created_at: now,
        updated_at: now,
      },
    ]);
    return;
  }
  if (url.pathname === "/api/v1/admin/gc") {
    if (req.method === "POST") {
      drainRequest(req, () => {
        state.gcPlanState = "preview";
        sendJson(res, gcPlan());
      });
      return;
    }
    sendJson(res, state.gcPlanState === null ? null : gcPlan());
    return;
  }
  if (url.pathname === "/api/v1/admin/gc/7/approve" && req.method === "POST") {
    drainRequest(req, () => {
      state.gcPlanState = "quarantined";
      sendJson(res, gcPlan());
    });
    return;
  }
  if (url.pathname === "/api/v1/admin/gc/7/abort" && req.method === "POST") {
    drainRequest(req, () => {
      state.gcPlanState = "aborted";
      sendJson(res, gcPlan());
    });
    return;
  }
  if (url.pathname === "/api/v1/admin/gc/7/finalize" && req.method === "POST") {
    drainRequest(req, () => {
      state.gcPlanState = "completed";
      sendJson(res, gcPlan());
    });
    return;
  }
  if (url.pathname === "/api/v1/collections") {
    if (req.method === "POST") {
      drainRequest(req, () => {
        inboxCollectionId = 42;
        sendJson(
          res,
          {
            id: 42,
            name: "Capture bracket",
            slug: "capture-bracket",
            path: "capture-bracket",
            parent_id: null,
            model_count: 0,
            effective_role: "admin",
            tags: [],
            has_readme: false,
          },
          201,
        );
      });
      return;
    }
    sendJson(res, mockCollections());
    return;
  }
  // The tree a level, a lookup or a search at a time. Every mock collection is
  // a top-level folder with nothing below it.
  if (url.pathname.startsWith("/api/v1/outliner/")) {
    const leaves = modelList.map(
      ({ id, name, edit_epoch, edit_version, collection, collection_id }) => ({
        kind: "model",
        edit_epoch,
        edit_version,
        id,
        name,
        collection,
        collection_id,
        collection_label: mockCollections().find((row) => row.id === collection_id)?.name ?? null,
      }),
    );
    const page = <T extends { name: string; id: number }>(items: T[]) => {
      const offset = Number(url.searchParams.get("cursor") ?? 0);
      const limit = Number(url.searchParams.get("limit") ?? 50);
      const sorted = [...items].sort((a, b) => a.name.localeCompare(b.name) || a.id - b.id);
      return {
        items: sorted.slice(offset, offset + limit),
        next_cursor: sorted.length > offset + limit ? String(offset + limit) : null,
      };
    };
    if (url.pathname.endsWith("/restore")) {
      let body = "";
      req.on("data", (chunk) => {
        body += chunk.toString();
      });
      req.on("end", () => {
        const request: { expanded_paths: string[] } = JSON.parse(body);
        const rows = mockCollections().map((row) => ({
          ...mockNode(row),
          direct_entry_count: leaves.filter((item) => item.collection_id === row.id).length,
          subtree_entry_count: leaves.filter((item) => item.collection_id === row.id).length,
          visible_child_count: 0,
        }));
        const ids = [
          null,
          ...rows.filter((row) => request.expanded_paths.includes(row.path)).map((row) => row.id),
        ];
        sendJson(res, {
          collections: ids.map((id) => ({
            parent_id: id,
            page: {
              ...page(id === null ? rows : []),
              parent_direct_entry_count: leaves.filter((row) => row.collection_id === id).length,
              revealed: null,
            },
          })),
          entries: ids.map((id) => ({
            collection_id: id,
            page: page(leaves.filter((row) => row.collection_id === id)),
          })),
        });
      });
    } else if (url.pathname.endsWith("/collections")) {
      const rows = mockCollections().map((row) => ({
        ...mockNode(row),
        direct_entry_count: leaves.filter((item) => item.collection_id === row.id).length,
        subtree_entry_count: leaves.filter((item) => item.collection_id === row.id).length,
        visible_child_count: 0,
      }));
      sendJson(res, {
        ...page(url.searchParams.has("parent_id") ? [] : rows),
        parent_direct_entry_count: leaves.filter((item) => item.collection_id === null).length,
        revealed: rows.find((row) => row.id === Number(url.searchParams.get("reveal_id"))) ?? null,
      });
    } else if (url.pathname.endsWith("/entries")) {
      const id = url.searchParams.get("collection_id");
      sendJson(
        res,
        page(leaves.filter((row) => row.collection_id === (id === null ? null : Number(id)))),
      );
    } else {
      const q = (url.searchParams.get("q") ?? "").toLowerCase();
      const folders = mockCollections().map((row) => ({
        kind: "collection",
        id: row.id,
        name: row.name,
        collection: row.path,
        collection_id: row.id,
        collection_label: row.name,
      }));
      sendJson(
        res,
        page([...leaves, ...folders].filter((row) => row.name.toLowerCase().includes(q))),
      );
    }
    return;
  }
  const collectionEdit = url.pathname.match(/^\/api\/v1\/collections\/(\d+)\/(tags|readme)$/);
  if (collectionEdit) {
    const id = Number(collectionEdit[1]);
    const row = mockCollections().find((collection) => collection.id === id);
    if (!row) {
      sendJson(res, { detail: "collection_not_found" }, 404);
      return;
    }
    const current = collectionEdits.get(id) ?? { tags: [], readme: null, edit_version: 1 };
    const saved = { edit_epoch: row.edit_epoch, edit_version: current.edit_version + 1 };
    if (req.method === "GET" && collectionEdit[2] === "readme") {
      sendJson(res, {
        readme: current.readme,
        edit_epoch: row.edit_epoch,
        edit_version: current.edit_version,
      });
      return;
    }
    if (req.method !== "PUT") {
      sendJson(res, { detail: "method_not_allowed" }, 405);
      return;
    }
    let body = "";
    req.on("data", (chunk) => {
      body += chunk.toString();
    });
    req.on("end", () => {
      if (collectionEdit[2] === "tags") {
        const update: { tags: string[] } = JSON.parse(body);
        collectionEdits.set(id, { ...current, ...saved, tags: update.tags });
        sendJson(res, { ...row, ...saved, tags: update.tags });
      } else {
        const update: { readme: string | null } = JSON.parse(body);
        collectionEdits.set(id, { ...current, ...saved, readme: update.readme });
        sendJson(res, { readme: update.readme, ...saved });
      }
    });
    return;
  }
  if (url.pathname === "/api/v1/collections/trash") {
    sendJson(res, []);
    return;
  }
  if (url.pathname === "/api/v1/collections/children") {
    const top = url.searchParams.get("parent_id") === null;
    sendJson(res, { items: top ? mockCollections().map(mockNode) : [], next_cursor: null });
    return;
  }
  if (url.pathname === "/api/v1/collections/lookup") {
    const path = url.searchParams.get("path");
    const id = url.searchParams.get("id");
    const found = mockCollections().find((row) =>
      path !== null ? row.path === path : id !== null && row.id === Number(id),
    );
    if (found === undefined) sendJson(res, { detail: "collection_not_found" }, 404);
    else sendJson(res, { collection: mockNode(found), ancestors: [] });
    return;
  }
  if (url.pathname === "/api/v1/collections/search") {
    const query = (url.searchParams.get("q") ?? "").toLowerCase();
    sendJson(res, {
      items: mockCollections()
        .filter((row) => row.name.toLowerCase().includes(query))
        .map(mockNode),
      next_cursor: null,
    });
    return;
  }
  if (url.pathname === "/api/v1/collections/1/permissions") {
    sendJson(res, []);
    return;
  }
  if (url.pathname === "/api/v1/tags") {
    sendJson(res, []);
    return;
  }
  if (url.pathname === "/api/v1/analytics/dashboards/overview") {
    if (req.method === "GET") {
      sendJson(res, overview());
      return;
    }
    if (req.method === "DELETE") {
      overviewPanels = null;
      sendJson(res, overview());
      return;
    }
    let body = "";
    req.on("data", (chunk) => {
      body += chunk.toString();
    });
    req.on("end", () => {
      const change: { panels: unknown[] } = JSON.parse(body);
      overviewPanels = change.panels;
      sendJson(res, overview());
    });
    return;
  }
  const dashboardPath = /^\/api\/v1\/analytics\/dashboards(?:\/(\d+))?$/.exec(url.pathname);
  if (dashboardPath) {
    const id = dashboardPath[1] === undefined ? null : Number(dashboardPath[1]);
    if (req.method === "GET" && id === null) {
      sendJson(res, dashboards);
      return;
    }
    if (req.method === "DELETE" && id !== null) {
      dashboards = dashboards.filter((entry) => entry.id !== id);
      res.writeHead(204);
      res.end();
      return;
    }
    let body = "";
    req.on("data", (chunk) => {
      body += chunk.toString();
    });
    req.on("end", () => {
      const change: { name?: string; panels?: unknown[] } = JSON.parse(body);
      const now = new Date().toISOString();
      if (id === null) {
        const created = {
          id: dashboards.length + 1,
          name: change.name ?? "",
          panels: change.panels ?? [],
          created_at: now,
          updated_at: now,
        };
        dashboards = [...dashboards, created];
        sendJson(res, created, 201);
        return;
      }
      dashboards = dashboards.map((entry) =>
        entry.id === id ? { ...entry, ...change, updated_at: now } : entry,
      );
      sendJson(
        res,
        dashboards.find((entry) => entry.id === id),
      );
    });
    return;
  }
  // The Statistics page's period totals: an empty month.
  if (url.pathname === "/api/v1/models/stats/prints") {
    sendJson(res, {
      period: url.searchParams.get("period") ?? "30d",
      start_at: null,
      end_at: now,
      total_prints: 0,
      outcomes: { failed: 0, cancelled: 0 },
      printer_failures: [],
      data_coverage: {
        recorded_time: 0,
        slicer_time: 0,
        recorded_filament: 0,
        slicer_filament: 0,
        known_cost: 0,
      },
      printer_filaments: [],
      total_cost: 0,
      total_filament_g: 0,
      avg_filament_g: 0,
      total_print_time_s: 0,
      top_collections: [],
      top_filaments: [],
      top_models: [],
      top_printers: [],
      cost_over_time: [],
      left_out: [],
      prints_without_model: 0,
    });
    return;
  }
  if (url.pathname === "/api/v1/fleet/failed-destination") {
    sendJson(res, null);
    return;
  }
  // Statistics reads: two failure causes, and no dated prints.
  if (url.pathname === "/api/v1/analytics/metrics/failures_by_printer") {
    sendJson(res, {
      rows: [
        {
          keys: { printer_id: 3, failure_category: "adhesion" },
          n: 4,
          values: { failed: { value: 4, n: 4 } },
        },
        {
          keys: { printer_id: 3, failure_category: "clog" },
          n: 2,
          values: { failed: { value: 2, n: 2 } },
        },
      ],
      labels: { printers: { "3": printer.name }, models: {}, collections: {} },
    });
    return;
  }
  if (url.pathname === "/api/v1/analytics/metrics/failures_by_category") {
    sendJson(res, {
      rows: [
        { keys: { failure_category: "adhesion" }, n: 4, values: { failed: { value: 4, n: 4 } } },
        { keys: { failure_category: "clog" }, n: 2, values: { failed: { value: 2, n: 2 } } },
      ],
      labels: { printers: {}, models: {}, collections: {} },
    });
    return;
  }
  if (url.pathname.startsWith("/api/v1/analytics/metrics/")) {
    sendJson(res, { rows: [], labels: { printers: {}, models: {}, collections: {} } });
    return;
  }
  if (url.pathname === "/api/v1/saved-views") {
    sendJson(res, []);
    return;
  }
  if (url.pathname === "/api/v1/print-requests/summary") {
    sendJson(res, { visible: false, open: 0 });
    return;
  }
  if (url.pathname === "/api/v1/inbox/count") {
    sendJson(res, state.inboxCaptured && !state.inboxImported ? 1 : 0);
    return;
  }
  if (url.pathname === "/api/v1/inbox") {
    if (req.method === "POST") {
      drainRequest(req, () => {
        state.inboxCaptured = true;
        state.inboxImported = false;
        sendJson(res, inboxItem(), 201);
      });
      return;
    }
    sendJson(
      res,
      state.inboxCaptured ? [state.inboxImported ? importedInboxItem() : inboxItem()] : [],
    );
    return;
  }
  if (url.pathname === "/api/v1/models/batch/trash-impact" && req.method === "POST") {
    drainRequest(req, () => sendJson(res, { multipart_models: [] }));
    return;
  }
  if (url.pathname === "/api/v1/inbox/batch" && req.method === "POST") {
    let body = "";
    req.on("data", (chunk) => (body += chunk));
    req.on("end", () => {
      const payload = JSON.parse(body);
      if (payload.action === "import" && payload.use_default_destination === true) {
        state.inboxImported = true;
        sendJson(res, [importedInboxItem()]);
      } else {
        state.inboxCaptured = false;
        state.inboxImported = false;
        sendJson(res, []);
      }
    });
    return;
  }
  if (url.pathname === "/api/v1/inbox/41") {
    if (req.method === "DELETE") {
      state.inboxCaptured = false;
      state.inboxImported = false;
      inboxCollectionId = null;
      res.writeHead(204, { "access-control-allow-origin": "*" });
      res.end();
      return;
    }
    if (req.method === "PATCH") {
      drainRequest(req, () => sendJson(res, inboxItem()));
      return;
    }
    sendJson(
      res,
      state.inboxCaptured
        ? state.inboxImported
          ? importedInboxItem()
          : inboxItem()
        : { detail: "not_found" },
      state.inboxCaptured ? 200 : 404,
    );
    return;
  }
  if (url.pathname === "/api/v1/inbox/41/import" && req.method === "POST") {
    if (inboxCollectionId === null) {
      drainRequest(req, () => sendJson(res, { detail: "collection_required" }, 409));
      return;
    }
    drainRequest(req, () => {
      state.inboxImported = true;
      sendJson(res, importedInboxItem());
    });
    return;
  }
  if (url.pathname === "/api/v1/inbox/41/retry" && req.method === "POST") {
    drainRequest(req, () => sendJson(res, importedInboxItem()));
    return;
  }
  if (url.pathname === "/api/v1/models/1/design-versions") {
    sendJson(res, designVersions());
    return;
  }
  if (/^\/api\/v1\/models\/\d+\/related-profiles$/.test(url.pathname)) {
    sendJson(res, { items: [], has_more: false });
    return;
  }
  if (url.pathname === "/api/v1/models/1/provenance") {
    res.setHeader(
      "ETag",
      `"model-1-eaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-v${state.sourceEditVersion}"`,
    );
    sendJson(res, provenance());
    return;
  }
  if (url.pathname === "/api/v1/models/1/provenance/8" && req.method === "PATCH") {
    let body = "";
    req.on("data", (chunk) => (body += chunk));
    req.on("end", () => {
      if (!claimSourceEdit(req, res)) return;
      const patch: ModelProvenancePatch = JSON.parse(body);
      if (patch.clear_overrides.includes("creator_name")) creatorOverride = null;
      else if (patch.overrides.creator_name !== undefined)
        creatorOverride = patch.overrides.creator_name;
      sendJson(res, provenance());
    });
    return;
  }
  if (url.pathname === "/api/v1/models/1/provenance/8/cover") {
    if (req.method === "GET") {
      if (!state.sourceCover) {
        sendJson(res, { detail: "source_cover_not_found" }, 404);
      } else {
        sendJson(res, sourceCoverMetadata());
      }
      return;
    }
    if (req.method === "PUT") {
      drainRequest(req, () => {
        if (!claimSourceEdit(req, res)) return;
        state.sourceCover = true;
        sendJson(res, sourceCoverMetadata());
      });
      return;
    }
    if (req.method === "DELETE") {
      if (!claimSourceEdit(req, res)) return;
      state.sourceCover = false;
      res.writeHead(204);
      res.end();
      return;
    }
  }
  if (url.pathname === "/api/v1/models/1/provenance/8/cover/content") {
    if (!state.sourceCover) {
      sendJson(res, { detail: "source_cover_not_found" }, 404);
    } else {
      sendPng(res);
    }
    return;
  }
  if (url.pathname === "/api/v1/models/trash") {
    sendJson(res, [
      {
        id: 91,
        name: "Retired bracket",
        slug: "retired-bracket",
        collection: null,
        tags: [],
        thumbnail_url: null,
        file_count: 2,
        size_bytes: 1572864,
        deleted_at: now,
        expires_at: now,
      },
    ]);
    return;
  }
  if (url.pathname === "/api/v1/models/trash/expired" && req.method === "DELETE") {
    sendJson(res, {
      purged_model_ids: [91],
      purged_count: 1,
      storage_completed: 1,
      storage_pending: 0,
      storage_blocked: 0,
      storage_cleanup_status: "completed",
    });
    return;
  }
  if (url.pathname === "/api/v1/models/stats") {
    sendJson(res, {
      model_count: modelList.length,
      file_count: 1,
      source_file_count: 1,
      gcode_file_count: 0,
      collection_count: 1,
      tag_count: 0,
      printer_count: 1,
      indexed_size_bytes: 3115403,
      storage: {
        backend: "local",
        prefix: null,
        bucket: null,
        object_count: 1,
        total_size_bytes: 3115403,
        ok: true,
        error: null,
      },
    });
    return;
  }
  if (url.pathname === "/api/v1/models") {
    sendJson(res, modelList);
    return;
  }
  if (url.pathname === "/api/v1/multipart-models/trash") {
    sendJson(res, []);
    return;
  }
  if (url.pathname === "/api/v1/multipart-models") {
    sendJson(res, []);
    return;
  }
  if (url.pathname === "/api/v1/models/browse/thumbnails") {
    const ids = new Set(url.searchParams.getAll("model_id").map(Number));
    sendJson(res, {
      items: modelList
        .filter((model) => ids.has(model.id))
        .map((model) => ({
          model_id: model.id,
          thumbnail_url: model.thumbnail_url,
          previews: model.previews,
        })),
      authorization_revision: "a1",
    });
    return;
  }
  if (url.pathname === "/api/v1/models/browse/card-revisions") {
    const file = model.files.find((item) => item.file_type === "gcode");
    const asked = url.searchParams.getAll("model_id").map(Number).includes(model.id);
    const outcomes: CardPrintOutcome[] = [
      ...manualPrintRecords
        .filter((record) => record.file_id === file?.id)
        .map(({ state: result, printer_name }) => ({ state: result, printer_name, count: 1 })),
      { state: "completed", printer_name: printer.name, count: 2 },
    ];
    sendJson(res, {
      items:
        asked && file
          ? [
              {
                model_id: model.id,
                file_id: file.id,
                original_filename: file.original_filename,
                revision_number: 1,
                revision_label: file.revision_label ?? null,
                revision_status: file.revision_status,
                is_recommended: file.is_recommended,
                outcomes,
              },
            ]
          : [],
    });
    return;
  }
  if (url.pathname === "/api/v1/source-archives") {
    // No mocked Library source lists archive files.
    sendJson(res, { items: [], total: 0 });
    return;
  }
  if (url.pathname === "/api/v1/models/browse/revision") {
    sendJson(res, { browse_revision: "r1", authorization_revision: "a1", geometry_revision: "g1" });
    return;
  }
  if (url.pathname === "/api/v1/models/browse/collection-preview") {
    const collection = url.searchParams.get("collection");
    sendJson(res, {
      items: modelList
        .filter(
          (model) =>
            model.collection === collection || model.collection?.startsWith(`${collection}/`),
        )
        .toSorted((a, b) => b.updated_at.localeCompare(a.updated_at) || a.id - b.id)
        .slice(0, 4)
        .map((model) => ({ kind: "model", id: model.id, thumbnail_url: model.thumbnail_url })),
      authorization_revision: "a1",
    });
    return;
  }
  if (url.pathname === "/api/v1/models/browse/selection") {
    const listed = url.searchParams.get("view") === "multipart" ? [] : modelList;
    sendJson(res, aLibrarySelectionPage(listed));
    return;
  }
  if (url.pathname === "/api/v1/models/browse") {
    const items =
      url.searchParams.get("view") === "multipart"
        ? []
        : modelList.map((model) => ({ kind: "model", model }));
    sendJson(res, {
      items,
      next_cursor: null,
      total: items.length,
      browse_revision: "r1",
      authorization_revision: "a1",
      geometry_revision: null,
    });
    return;
  }
  if (url.pathname === "/api/v1/models/page") {
    sendJson(res, {
      items: modelList,
      next_cursor: null,
      total: modelList.length,
    });
    return;
  }
  if (url.pathname === "/api/v1/models/outliner") {
    sendJson(
      res,
      modelList.map(({ id, name, edit_epoch, edit_version, collection, collection_id }) => ({
        edit_epoch,
        edit_version,
        id,
        name,
        collection,
        collection_id,
      })),
    );
    return;
  }
  if (url.pathname === "/api/v1/models/facets") {
    sendJson(res, {
      file_type: [],
      material_type: [],
      slicer_name: [],
      printer_model: [],
      revision_status: [],
      print_outcome: [],
      storage: [],
      printed: [],
    });
    return;
  }
  if (url.pathname === "/api/v1/search/status" && req.method === "GET") {
    sendJson(res, {
      enabled: false,
      semantic_ready: false,
      legs: ["lexical"],
      generations: [],
      degraded: [],
      backlog: false,
      remote_hosts: [],
    } satisfies SearchStatus);
    return;
  }
  if (url.pathname === "/api/v1/subjects/model/1/caption" && req.method === "GET") {
    sendJson(res, {
      state: null,
      phase: null,
      text: "",
      version_token: null,
      can_edit: true,
      can_generate: false,
      unavailable_reason: "caption_disabled",
      model: null,
      model_revision: null,
      recipe: null,
      edited_by: null,
      updated_at: null,
      error_code: null,
    } satisfies SubjectCaption);
    return;
  }
  if (url.pathname === "/api/v1/models/1") {
    sendJson(res, { ...model, edit_version: state.sourceEditVersion });
    return;
  }
  if (url.pathname === "/api/v1/models/1/printer-files") {
    sendJson(res, [
      {
        file_id: 2,
        printer_id: printer.id,
        printer_name: printer.name,
        remote_filename: "skadis_kitchen-roll_screw_PLA_30m12s.gcode",
        matched_by: "sha256",
        last_seen_at: now,
        missing_since: null,
      },
    ]);
    return;
  }
  if (url.pathname === "/api/v1/models/1/artifact-outcomes" && req.method === "GET") {
    sendJson(res, []);
    return;
  }
  if (url.pathname === "/api/v1/models/1/print-jobs") {
    if (req.method === "POST") {
      let body = "";
      req.on("data", (chunk: string) => {
        body += chunk;
      });
      req.on("end", () => {
        let payload: ManualPrintJobCreate;
        try {
          payload = JSON.parse(body);
        } catch {
          sendJson(res, { detail: "invalid_json" }, 422);
          return;
        }
        const file = model.files.find((item) => item.id === payload.file_id);
        if (!file) {
          sendJson(res, { detail: { code: "file_not_found" } }, 404);
          return;
        }
        if (payload.printer_id != null && payload.printer_id !== printer.id) {
          sendJson(res, { detail: { code: "printer_not_found" } }, 404);
          return;
        }
        const printerName =
          payload.printer_id != null ? printer.name : payload.printer_name?.trim();
        if (!printerName) {
          sendJson(res, { detail: { code: "printer_required" } }, 422);
          return;
        }
        const jobState = payload.state ?? "completed";
        if (
          ![
            "queued",
            "uploading",
            "started",
            "printing",
            "paused",
            "completed",
            "cancelled",
            "failed",
          ].includes(jobState)
        ) {
          sendJson(res, { detail: "invalid_print_state" }, 422);
          return;
        }
        const createdAt = new Date().toISOString();
        const identity = {
          display_name: null,
          task_id: null,
          subtask_id: null,
          project_id: null,
          profile_id: null,
          gcode_file: null,
          plate_index: null,
        };
        const reported = { current_layer: null, total_layers: null, nozzle_diameter: null };
        const downloadUrl = `/api/v1/files/${file.id}/download`;
        const record: ModelPrintJobRead = {
          id: nextManualPrintId++,
          printer_id: payload.printer_id ?? null,
          printer_name: printerName,
          file_id: file.id,
          remote_filename: file.original_filename,
          source: "manual",
          is_print: true,
          external_display_name: null,
          artifact_evidence: "vault",
          reproducibility_level: "exact",
          identity,
          metadata: reported,
          reproducibility: {
            level: "exact",
            identity,
            metadata: reported,
            error: null,
            download_url: downloadUrl,
          },
          download_url: downloadUrl,
          toolpath_preview_url: null,
          gcode_revision_number: file.gcode_revision_number ?? null,
          revision_label: file.revision_label ?? null,
          state:
            jobState === "queued"
              ? "queued"
              : jobState === "uploading"
                ? "uploading"
                : jobState === "started"
                  ? "started"
                  : jobState === "printing"
                    ? "printing"
                    : jobState === "paused"
                      ? "paused"
                      : jobState === "failed"
                        ? "failed"
                        : jobState === "cancelled"
                          ? "cancelled"
                          : "completed",
          finish_photo_id: null,
          review: null,
          can_review: jobState === "completed",
          material_type: null,
          error: payload.error ?? null,
          failure_category: jobState === "failed" ? (payload.failure_category ?? "unknown") : null,
          fault: null,
          filament_used_g: null,
          actual_duration_s: null,
          filament_cost: null,
          spool_id: payload.spool_id ?? null,
          spool_name: payload.spool_name ?? null,
          planned_spools:
            payload.spool_id == null
              ? []
              : [
                  {
                    tool_index: null,
                    spool_id: payload.spool_id,
                    spool_name: payload.spool_name ?? null,
                    spool_filament_id: payload.spool_filament_id ?? null,
                  },
                ],
          reported_spools: [],
          plate_index: null,
          batch_id: null,
          started_at: payload.started_at ?? null,
          finished_at: payload.finished_at ?? null,
          created_at: createdAt,
        };
        manualPrintRecords.unshift(record);
        sendJson(res, record);
      });
      return;
    }
    if (req.method !== "GET") {
      sendJson(res, { detail: "method_not_allowed" }, 405);
      return;
    }
    sendJson(res, [
      ...manualPrintRecords,
      {
        id: 1,
        printer_id: printer.id,
        printer_name: printer.name,
        file_id: 2,
        remote_filename: "subtask-9",
        source: "external",
        is_print: true,
        external_display_name: "Bambu project label",
        artifact_evidence: "project_archived",
        reproducibility_level: "exact",
        identity: {
          display_name: "Bambu project label",
          task_id: "task-42",
          subtask_id: "subtask-9",
          project_id: "project-7",
          profile_id: "profile-4",
          gcode_file: null,
          plate_index: 2,
        },
        metadata: { current_layer: 80, total_layers: 80, nozzle_diameter: 0.4 },
        reproducibility: {
          level: "exact",
          identity: {
            display_name: "Bambu project label",
            task_id: "task-42",
            subtask_id: "subtask-9",
            project_id: "project-7",
            profile_id: "profile-4",
            gcode_file: null,
            plate_index: 2,
          },
          metadata: { current_layer: 80, total_layers: 80, nozzle_diameter: 0.4 },
          error: null,
          download_url: "/api/v1/files/2/download",
          toolpath_preview_url: "/api/v1/files/2/toolpath-preview",
        },
        download_url: "/api/v1/files/2/download",
        toolpath_preview_url: "/api/v1/files/2/toolpath-preview",
        gcode_revision_number: 1,
        revision_label: null,
        state: "completed",
        material_type: "PLA",
        error: null,
        started_at: "2026-06-04T00:00:00.000000",
        finished_at: now,
        planned_spools: [],
        reported_spools: [],
        created_at: "2026-06-04T00:00:00.000000",
      },
      {
        id: 2,
        printer_id: printer.id,
        printer_name: printer.name,
        file_id: 2,
        remote_filename: "cache/partial.gcode",
        source: "external",
        is_print: true,
        external_display_name: "Partial Bambu plate",
        artifact_evidence: "capture_failed",
        reproducibility_level: "metadata",
        identity: {
          display_name: "Partial Bambu plate",
          task_id: "task-43",
          subtask_id: "subtask-10",
          project_id: "project-8",
          profile_id: "profile-5",
          gcode_file: "cache/partial.gcode",
          plate_index: 1,
        },
        metadata: { current_layer: 20, total_layers: 100, nozzle_diameter: 0.4 },
        reproducibility: {
          level: "metadata",
          identity: {
            display_name: "Partial Bambu plate",
            task_id: "task-43",
            subtask_id: "subtask-10",
            project_id: "project-8",
            profile_id: "profile-5",
            gcode_file: "cache/partial.gcode",
            plate_index: 1,
          },
          metadata: { current_layer: 20, total_layers: 100, nozzle_diameter: 0.4 },
          error: { code: "bambu_ftps_unavailable", message: "The printer cache is unavailable." },
          download_url: null,
        },
        download_url: null,
        gcode_revision_number: null,
        revision_label: null,
        state: "failed",
        material_type: "PLA",
        error: null,
        started_at: null,
        finished_at: now,
        planned_spools: [],
        reported_spools: [],
        created_at: "2026-06-03T00:00:00.000000",
      },
      {
        id: 3,
        printer_id: printer.id,
        printer_name: printer.name,
        file_id: 2,
        remote_filename: "cache/basic.gcode",
        source: "external",
        is_print: true,
        external_display_name: "Basic external print",
        artifact_evidence: "metadata_only",
        reproducibility_level: "basic",
        identity: {
          display_name: "Basic external print",
          task_id: null,
          subtask_id: null,
          project_id: null,
          profile_id: null,
          gcode_file: null,
          plate_index: null,
        },
        metadata: { current_layer: null, total_layers: null, nozzle_diameter: null },
        reproducibility: {
          level: "basic",
          identity: {
            display_name: "Basic external print",
            task_id: null,
            subtask_id: null,
            project_id: null,
            profile_id: null,
            gcode_file: null,
            plate_index: null,
          },
          metadata: { current_layer: null, total_layers: null, nozzle_diameter: null },
          error: null,
          download_url: null,
        },
        download_url: null,
        gcode_revision_number: null,
        revision_label: null,
        state: "completed",
        material_type: null,
        error: null,
        started_at: null,
        finished_at: now,
        planned_spools: [],
        reported_spools: [],
        created_at: "2026-06-02T00:00:00.000000",
      },
    ]);
    return;
  }
  if (/^\/api\/v1\/slicer-profiles\/(filament|printer)\/\d+$/.test(url.pathname)) {
    sendJson(res, { items: [], next_before_id: null });
    return;
  }

  if (url.pathname === "/api/v1/filament-profiles") {
    sendJson(res, filamentProfiles);
    return;
  }
  if (url.pathname === "/api/v1/printer-profiles") {
    sendJson(res, printerProfiles);
    return;
  }
  // Printer and Model pages ask for print insights; the mock vault has none.
  if (
    url.pathname === "/api/v1/analytics/insights" ||
    url.pathname === "/api/v1/analytics/insights/duration"
  ) {
    sendJson(res, []);
    return;
  }
  if (
    url.pathname === "/api/v1/printer-camera-access" ||
    url.pathname.endsWith("/camera-permissions")
  ) {
    return sendJson(res, []);
  }
  if (url.pathname === "/api/v1/failure-detector") {
    return sendJson(res, { detector: null, model: null, public_url: null });
  }
  if (/^\/api\/v1\/printers\/\d+\/dispatch-grant$/.test(url.pathname)) {
    return sendJson(res, {
      state: "off",
      address: "http://192.168.1.50:8898",
      machines: ["Flashforge Adventurer 5M", "Flashforge Adventurer 5M Pro"],
      evidence: ["live_status", "upload", "start", "pause", "resume", "cancel"].map((action) => ({
        action,
        level: "emulator_only",
      })),
    });
  }
  if (/^\/api\/v1\/printers\/\d+\/failure-alerts$/.test(url.pathname)) {
    return sendJson(res, {
      enabled: false,
      sensitivity: "normal",
      status: "not_configured",
      checked_at: null,
      alert: null,
    });
  }
  if (/^\/api\/v1\/printers\/\d+\/cameras$/.test(url.pathname)) {
    return sendJson(res, {
      printer_name: "Test printer",
      role: null,
      can_configure_source: false,
      gateway_configured: false,
      chamber_available: false,
      sources_enabled: true,
      photo_on_finish: true,
      cameras: [],
    });
  }

  if (url.pathname === "/api/v1/printers") {
    sendJson(res, [printer]);
    return;
  }
  if (url.pathname === "/api/v1/fleet/summary") {
    sendJson(res, {
      ...aFleetSummary([aFleetRow(printer)]),
      active_jobs: fleetJobState === "paused" ? 1 : 0,
    });
    return;
  }
  if (url.pathname === "/api/v1/telegram/bot") {
    sendJson(res, { bot: null });
    return;
  }
  if (url.pathname === "/api/v1/telegram/me") {
    sendJson(res, { bot_username: null, linked_at: null });
    return;
  }
  if (/^\/api\/v1\/fleet\/printers\/\d+\/maintenance-(log|windows)$/.test(url.pathname)) {
    sendJson(res, []);
    return;
  }
  if (url.pathname === "/api/v1/fleet/maintenance") {
    sendJson(res, aFleetCare({ printers: [printerCares(printer.id, {})] }));
    return;
  }
  if (url.pathname === "/api/v1/fleet/maintenance/services") {
    sendJson(res, { items: [], total: 0 });
    return;
  }
  if (url.pathname === "/api/v1/fleet/compatibility" && req.method === "POST") {
    let body = "";
    req.on("data", (chunk: string) => {
      body += chunk;
    });
    req.on("end", () => {
      const asked: { file_id: number; printer_ids: number[] } = JSON.parse(body);
      const report: CompatibilityRead = {
        file_id: asked.file_id,
        requirements: [{ tool_index: 0, material_type: "PLA", color_hex: null }],
        nozzle_diameter_mm: 0.4,
        printers: asked.printer_ids.map((printer_id) => ({
          printer_id,
          verdict: "compatible",
          reasons: [],
          missing_materials: [],
          color_advisories: [],
        })),
      };
      sendJson(res, report);
    });
    return;
  }
  if (url.pathname === "/api/v1/fleet/queue") {
    sendJson(res, [fleetJob()]);
    return;
  }
  if (url.pathname === "/api/v1/fleet/queue/156/resolve" && req.method === "POST") {
    drainRequest(req, () => {
      fleetJobState = "failed";
      sendJson(res, fleetJob());
    });
    return;
  }
  if (url.pathname === "/api/v1/printer-discovery" && req.method === "GET") {
    sendJson(res, {
      network_mode: "off",
      own_range: null,
      suggested_range: null,
      settings: {
        background_enabled: true,
        cadence: "hourly",
        probe_mode: "on_demand",
        ranges: [],
      },
      detectors: [],
      active_job_id: null,
      printers: [],
    });
    return;
  }
  if (url.pathname === "/api/v1/printers/dashboard") {
    sendJson(res, {
      total_printers: 1,
      status_counts: { ready: 1 },
      active_jobs: 0,
      groups: [{ name: "__ungrouped", count: 1, status_counts: { ready: 1 } }],
    });
    return;
  }
  if (url.pathname === "/api/v1/printers/3") {
    if (req.method === "PATCH") {
      let body = "";
      req.on("data", (chunk: string) => {
        body += chunk;
      });
      req.on("end", () => {
        const expected = `"printer-${printer.id}-e${printer.edit_epoch}-v${printer.edit_version}"`;
        if (req.headers["x-printstash-edit-contract"] && !req.headers["if-match"]) {
          sendJson(res, { detail: "edit_precondition_required" }, 428);
          return;
        }
        if (req.headers["if-match"] && req.headers["if-match"] !== expected) {
          sendJson(res, { detail: "edit_conflict" }, 412);
          return;
        }
        const update: PrinterUpdate = JSON.parse(body);
        if (update.name !== undefined) printer.name = update.name;
        if (update.model_name !== undefined) printer.model_name = update.model_name || null;
        if (update.group !== undefined) printer.group = update.group || null;
        if (update.notes !== undefined) printer.notes = update.notes;
        if (update.provider_material_sync_enabled !== undefined)
          printer.provider_material_sync_enabled = update.provider_material_sync_enabled;
        if (update.operator_release_required !== undefined)
          printer.operator_release_required = update.operator_release_required;
        printer.edit_version += 1;
        sendJson(res, printer);
      });
      return;
    }
    sendJson(res, printer);
    return;
  }
  if (url.pathname === "/api/v1/printers/3/heater-history") {
    sendJson(res, { sample_interval_ms: 1000, extruder: [], heater_bed: [] });
    return;
  }
  if (
    req.method === "GET" &&
    (url.pathname === "/api/v1/printers/3/console" || url.pathname === "/api/v1/printers/3/macros")
  ) {
    sendJson(res, []);
    return;
  }
  if (url.pathname === "/api/v1/printers/3/bed-mesh/measurement" && req.method === "GET") {
    sendJson(res, { supported: false });
    return;
  }
  if (url.pathname === "/api/v1/printers/3/bed-label") {
    sendJson(res, null);
    return;
  }
  if (url.pathname === "/api/v1/printers/3/bed-mesh") {
    sendJson(res, { state: "unconfigured" });
    return;
  }
  if (url.pathname === "/api/v1/printers/3/material-state") {
    sendJson(res, {
      printer_id: printer.id,
      updated_at: printer.updated_at,
      provider_sync_enabled: printer.provider_material_sync_enabled,
      tools: [],
      slots: [],
    });
    return;
  }
  if (url.pathname === "/api/v1/printers/3/config") {
    sendJson(res, {
      printer_id: printer.id,
      server_info: {},
      printer_info: {},
      moonraker_config: {},
      klipper_config: {},
    });
    return;
  }
  if (url.pathname === "/api/v1/printers/3/config/files" && req.method === "GET") {
    sendJson(res, {
      files: [{ path: "printer.cfg", size_bytes: 32, modified: 1700000000, writable: false }],
    });
    return;
  }
  if (url.pathname === "/api/v1/printers/3/config/file" && req.method === "GET") {
    sendJson(res, {
      path: "printer.cfg",
      content: "[printer]\nkinematics: cartesian\n",
      revision: "70c8eea2a5f90a6d5abd8b8329deb76f45fc898cec5c3a11f628f21aee0dedcb",
      writable: false,
    });
    return;
  }
  if (url.pathname === "/api/v1/printers/3/ws-ticket" && req.method === "POST") {
    drainRequest(req, () => sendJson(res, { ticket: "mock-ticket", expires_in: 30 }));
    return;
  }
  if (url.pathname === "/api/v1/printers/3/diagnostics") {
    sendJson(res, printerDiagnostics);
    return;
  }
  if (url.pathname === "/api/v1/printers/3/status") {
    sendJson(res, { printer, snapshot });
    return;
  }
  if (url.pathname === "/api/v1/printers/3/files") {
    sendJson(res, printerFiles);
    return;
  }
  if (url.pathname === "/api/v1/printers/3/jobs/1/photos") {
    sendJson(res, []);
    return;
  }
  if (url.pathname === "/api/v1/printers/3/jobs") {
    sendJson(res, [
      {
        id: 1,
        printer_id: printer.id,
        file_id: 2,
        model_id: model.id,
        display_name: "skadis_kitchen-roll_screw_PLA_30m12s.gcode",
        remote_filename: "skadis_kitchen-roll_screw_PLA_30m12s.gcode",
        state: "completed",
        progress: 100,
        source: "vault",
        is_print: true,
        external_display_name: null,
        artifact_evidence: "vault",
        reproducibility_level: "exact",
        identity: {
          display_name: null,
          task_id: null,
          subtask_id: null,
          project_id: null,
          profile_id: null,
          gcode_file: null,
          plate_index: null,
        },
        metadata: { current_layer: null, total_layers: null, nozzle_diameter: null },
        reproducibility: {
          level: "exact",
          identity: {
            display_name: null,
            task_id: null,
            subtask_id: null,
            project_id: null,
            profile_id: null,
            gcode_file: null,
            plate_index: null,
          },
          metadata: { current_layer: null, total_layers: null, nozzle_diameter: null },
          error: null,
          download_url: "/api/v1/files/2/download",
        },
        download_url: "/api/v1/files/2/download",
        error: null,
        started_at: "2026-06-04T00:00:00.000000",
        finished_at: now,
        created_at: "2026-06-04T00:00:00.000000",
        updated_at: now,
      },
      {
        id: 2,
        printer_id: printer.id,
        file_id: 2,
        model_id: model.id,
        display_name: "cache/partial.gcode",
        remote_filename: "cache/partial.gcode",
        state: "failed",
        progress: 0.2,
        source: "external",
        is_print: true,
        external_display_name: "Partial Bambu plate",
        external_task_id: "task-43",
        external_subtask_id: "subtask-10",
        external_project_id: "project-8",
        external_profile_id: "profile-5",
        external_gcode_file: "cache/partial.gcode",
        external_plate_index: 1,
        external_current_layer: 20,
        external_total_layers: 100,
        external_nozzle_diameter: 0.4,
        artifact_evidence: "capture_failed",
        reproducibility_level: "metadata",
        identity: {
          display_name: "Partial Bambu plate",
          task_id: "task-43",
          subtask_id: "subtask-10",
          project_id: "project-8",
          profile_id: "profile-5",
          gcode_file: "cache/partial.gcode",
          plate_index: 1,
        },
        metadata: { current_layer: 20, total_layers: 100, nozzle_diameter: 0.4 },
        reproducibility: {
          level: "metadata",
          identity: {
            display_name: "Partial Bambu plate",
            task_id: "task-43",
            subtask_id: "subtask-10",
            project_id: "project-8",
            profile_id: "profile-5",
            gcode_file: "cache/partial.gcode",
            plate_index: 1,
          },
          metadata: { current_layer: 20, total_layers: 100, nozzle_diameter: 0.4 },
          error: { code: "bambu_ftps_unavailable", message: "The printer cache is unavailable." },
          download_url: null,
        },
        download_url: null,
        error: null,
        started_at: null,
        finished_at: now,
        created_at: "2026-06-03T00:00:00.000000",
        updated_at: now,
      },
      {
        id: 3,
        printer_id: printer.id,
        file_id: 2,
        model_id: model.id,
        display_name: "cache/basic.gcode",
        remote_filename: "cache/basic.gcode",
        state: "completed",
        progress: 1,
        source: "external",
        is_print: true,
        external_display_name: "Basic external print",
        artifact_evidence: "metadata_only",
        reproducibility_level: "basic",
        identity: {
          display_name: "Basic external print",
          task_id: null,
          subtask_id: null,
          project_id: null,
          profile_id: null,
          gcode_file: null,
          plate_index: null,
        },
        metadata: { current_layer: null, total_layers: null, nozzle_diameter: null },
        reproducibility: {
          level: "basic",
          identity: {
            display_name: "Basic external print",
            task_id: null,
            subtask_id: null,
            project_id: null,
            profile_id: null,
            gcode_file: null,
            plate_index: null,
          },
          metadata: { current_layer: null, total_layers: null, nozzle_diameter: null },
          error: null,
          download_url: null,
        },
        download_url: null,
        error: null,
        started_at: null,
        finished_at: now,
        created_at: "2026-06-02T00:00:00.000000",
        updated_at: now,
      },
    ]);
    return;
  }
  if (url.pathname.startsWith("/api/v1/files/") && url.pathname.endsWith("/toolpath-preview")) {
    res.writeHead(200, { "Content-Type": "text/plain" });
    res.end("G90\nM82\nG1 Z0.2\nG1 X10 Y0 E0.1\nG1 X20 Y0 E0.2\n");
    return;
  }
  if (url.pathname === "/api/v1/files/2/toolpath") {
    res.writeHead(200, { "Content-Type": "text/plain" });
    res.end(
      readFileSync(
        new URL("../../../backend/tests/fixtures/real_orca_ender3_benchy.gcode", import.meta.url),
      ),
    );
    return;
  }
  if (url.pathname.startsWith("/api/v1/files/") && url.pathname.endsWith("/download")) {
    res.writeHead(200, {
      "Content-Type": "application/octet-stream",
      "Content-Disposition": 'attachment; filename="benchy.gcode"',
    });
    res.end("G1 X1 Y1 E1\n");
    return;
  }
  if (req.method === "POST" && url.pathname === "/api/v1/ingest/known-files") {
    drainRequest(req, () => sendJson(res, { matches: [] }));
    return;
  }
  if (req.method === "POST" && url.pathname === "/api/v1/artifact-uploads") {
    drainRequest(req, () => sendJson(res, artifactUploadStatus("created"), 201));
    return;
  }
  if (req.method === "GET" && url.pathname === "/api/v1/artifact-uploads/mock-upload-1/plan") {
    sendJson(res, {
      session_id: "mock-upload-1",
      mode: "simple",
      chunk_size: 8 * 1024 * 1024,
      max_parallel: 1,
      upload_path: "/api/v1/artifact-uploads/mock-upload-1/chunks/{index}",
      uploaded_parts: [],
      expires_at: now,
    });
    return;
  }
  if (req.method === "PUT" && url.pathname === "/api/v1/artifact-uploads/mock-upload-1/chunks/0") {
    drainRequest(req, () =>
      sendJson(res, {
        session: artifactUploadStatus("uploading"),
        part: { index: 0, offset: 0, size_bytes: 20, sha256: "a".repeat(64) },
      }),
    );
    return;
  }
  if (req.method === "POST" && url.pathname === "/api/v1/artifact-uploads/mock-upload-1/finalize") {
    state.ingestJobQueued = true;
    sendJson(res, artifactUploadStatus("ingesting"));
    return;
  }
  if (req.method === "GET" && url.pathname === "/api/v1/artifact-uploads/mock-upload-1") {
    sendJson(res, artifactUploadStatus(state.ingestJobQueued ? "ingesting" : "uploading"));
    return;
  }
  if (req.method === "POST" && url.pathname === "/api/v1/ingest/orca") {
    drainRequest(req, () => {
      state.ingestJobQueued = true;
      sendJson(res, { job_id: "gcode-job-1", state: "queued", message: "ingestion queued" }, 202);
    });
    return;
  }
  if (
    req.method === "POST" &&
    url.pathname === "/api/v1/admin/work/derivatives/thumbnail/regenerate"
  ) {
    drainRequest(req, () => {
      state.thumbnailRebuildQueued = true;
      sendJson(res, { kind: "thumbnail", mode: "all" }, 202);
    });
    return;
  }
  if (req.method === "POST" && url.pathname === "/api/v1/events/ticket") {
    drainRequest(req, () => sendJson(res, { ticket: "mock-events-ticket", expires_in: 30 }));
    return;
  }
  if (req.method === "POST" && url.pathname === "/api/v1/admin/work/cancel-queued") {
    drainRequest(req, () => sendJson(res, { cancelled: 4 }));
    return;
  }
  if (url.pathname === "/api/v1/admin/work/preview-activity") {
    sendJson(res, { total: 0, completed: 0, remaining: 0, skipped: 0, failed: 0 });
    return;
  }
  if (url.pathname === "/api/v1/admin/work") {
    sendJson(res, workOverview());
    return;
  }
  if (url.pathname === "/api/v1/jobs") {
    if (url.searchParams.get("include_system") === "true") {
      sendJson(res, workJobs());
      return;
    }
    sendJson(
      res,
      state.ingestJobQueued
        ? [
            {
              job_id: "gcode-job-1",
              kind: "ingest.orca",
              state: "completed",
              stage: "completed",
              completion: "complete",
              progress: 100,
              processed: 1,
              total: 1,
              succeeded: 1,
              deduplicated: 0,
              skipped: 0,
              failed: 0,
              model_id: model.id,
              file_id: 2,
              error: null,
              retryable: false,
              committed_at: now,
              started_at: now,
              finished_at: now,
              updated_at: now,
            },
          ]
        : [],
    );
    return;
  }

  if (req.method === "POST" && url.pathname === "/api/v1/jobs/archive-job-1/discard-staging") {
    drainRequest(req, () => {
      res.writeHead(204, { "access-control-allow-origin": "*" });
      res.end();
    });
    return;
  }

  if (req.method === "POST" && url.pathname === "/api/v1/jobs/mock-preview-1/cancel") {
    state.previewJobCancelled = true;
    drainRequest(req, () => sendJson(res, { job_id: "mock-preview-1", state: "cancelled" }));
    return;
  }

  if (url.pathname === "/api/v1/jobs/gcode-job-1") {
    sendJson(res, {
      job_id: "gcode-job-1",
      state: "completed",
      model_id: model.id,
      file_id: 2,
      error: null,
      started_at: now,
      finished_at: now,
    });
    return;
  }
  if (url.pathname === "/api/v1/storage-connections" && req.method === "GET") {
    sendJson(res, []);
    return;
  }
  if (url.pathname === "/api/v1/config/mcp" && req.method === "GET") {
    sendJson(res, { url: null });
    return;
  }
  if (url.pathname === "/api/v1/slicing/engines" && req.method === "GET") {
    sendJson(res, { enabled: false, engines: [] });
    return;
  }
  if (url.pathname === "/api/v1/slicing/settings" && req.method === "GET") {
    sendJson(res, { engines: [], edit_epoch: "d".repeat(32), edit_version: 1 });
    return;
  }
  if (url.pathname === "/api/v1/config/mcp/access" && req.method === "GET") {
    sendJson(res, {
      enabled: false,
      address: null,
      edit_epoch: "a".repeat(32),
      edit_version: 1,
    });
    return;
  }

  if (url.pathname === "/api/v1/config/preview-look" && req.method === "GET") {
    sendJson(res, { preview_look: configuration.preview_look });
    return;
  }
  if (url.pathname === "/api/v1/config") {
    if (req.method === "PUT") {
      let body = "";
      req.setEncoding("utf8");
      req.on("data", (chunk: string) => {
        body += chunk;
      });
      req.on("end", () => {
        const base = `"vault-config-e${configuration.edit_epoch}-v${configuration.edit_version}"`;
        if (
          req.headers["x-printstash-edit-contract"] === "conditional-v1" &&
          !req.headers["if-match"]
        ) {
          sendJson(res, { detail: "edit_precondition_required" }, 428);
          return;
        }
        if (req.headers["if-match"] && req.headers["if-match"] !== base) {
          sendJson(res, { detail: "edit_conflict" }, 412);
          return;
        }
        const update: VaultConfigUpdate = JSON.parse(body);
        const {
          oidc_client_secret,
          s3_access_key,
          s3_secret_key,
          backup_s3_access_key,
          backup_s3_secret_key,
          derivatives_mesh_enabled,
          derivatives_gcode_enabled,
          derivatives_toolpath_enabled,
          derivatives_previews_enabled,
          derivatives_previews_include_poles,
          prefer_rendered_3mf_preview,
          ...publicFields
        } = update;
        configuration = {
          ...configuration,
          ...publicFields,
          edit_version: configuration.edit_version + 1,
          derivatives_mesh_enabled:
            derivatives_mesh_enabled === undefined
              ? configuration.derivatives_mesh_enabled
              : (derivatives_mesh_enabled ?? true),
          derivatives_gcode_enabled:
            derivatives_gcode_enabled === undefined
              ? configuration.derivatives_gcode_enabled
              : (derivatives_gcode_enabled ?? true),
          derivatives_toolpath_enabled:
            derivatives_toolpath_enabled === undefined
              ? configuration.derivatives_toolpath_enabled
              : (derivatives_toolpath_enabled ?? true),
          derivatives_previews_enabled:
            derivatives_previews_enabled === undefined
              ? configuration.derivatives_previews_enabled
              : (derivatives_previews_enabled ?? false),
          derivatives_previews_include_poles:
            derivatives_previews_include_poles === undefined
              ? configuration.derivatives_previews_include_poles
              : (derivatives_previews_include_poles ?? false),
          prefer_rendered_3mf_preview:
            prefer_rendered_3mf_preview === undefined
              ? configuration.prefer_rendered_3mf_preview
              : (prefer_rendered_3mf_preview ?? false),
          has_oidc_client_secret:
            oidc_client_secret === undefined
              ? configuration.has_oidc_client_secret
              : !!oidc_client_secret,
          has_s3_access_key:
            s3_access_key === undefined ? configuration.has_s3_access_key : !!s3_access_key,
          has_s3_secret_key:
            s3_secret_key === undefined ? configuration.has_s3_secret_key : !!s3_secret_key,
          has_backup_s3_access_key:
            backup_s3_access_key === undefined
              ? configuration.has_backup_s3_access_key
              : !!backup_s3_access_key,
          has_backup_s3_secret_key:
            backup_s3_secret_key === undefined
              ? configuration.has_backup_s3_secret_key
              : !!backup_s3_secret_key,
        };
        state.externalLibrariesEnabled = configuration.external_libraries_enabled;
        sendJson(res, vaultConfig());
      });
      return;
    }
    sendJson(res, vaultConfig());
    return;
  }
  if (url.pathname === "/api/v1/backups/unowned-local" && req.method === "GET") {
    sendJson(res, []);
    return;
  }
  if (url.pathname === "/api/v1/backups/unowned-s3" && req.method === "GET") {
    sendJson(
      res,
      state.s3LegacyCandidate
        ? [
            {
              key: "nexus3d-backups/legacy-2025.tar.gz",
              prefix: "nexus3d-backups/",
              backup_id: "legacy-2025",
              created_at: "2025-01-01T00:00:00Z",
              size_bytes: 4096,
              file_count: 12,
              storage_backend: "s3",
              app_version: "0.12.1",
              location: "s3",
              source_ref: "s3-legacy-source",
              provider_ref: "provider-legacy-s3",
              namespace: "printstash-bucket/nexus3d-backups",
              candidate_kind: "unowned_archive",
              archive_sha256: "a".repeat(64),
            },
          ]
        : [],
    );
    return;
  }
  if (url.pathname === "/api/v1/backups/unowned-remote" && req.method === "GET") {
    sendJson(res, []);
    return;
  }
  if (url.pathname === "/api/v1/backups" && req.method === "GET") {
    sendJson(res, []);
    return;
  }
  if (url.pathname === "/api/v1/backups/sources" && req.method === "GET") {
    sendJson(
      res,
      state.s3LegacyAdopted
        ? [
            {
              backup_id: "legacy-2025",
              created_at: "2025-01-01T00:00:00Z",
              size_bytes: 4096,
              file_count: 12,
              storage_backend: "s3",
              app_version: "0.12.1",
              location: "s3",
              source_ref: "s3-legacy-source",
              provider_ref: "provider-legacy-s3",
              namespace: "printstash-bucket/nexus3d-backups",
              key: "nexus3d-backups/legacy-2025.tar.gz",
              prefix: "nexus3d-backups/",
              archive_sha256: "a".repeat(64),
              canonical: true,
              precedence: 2,
            },
          ]
        : [],
    );
    return;
  }
  if (url.pathname === "/api/v1/backups/adopt-local" && req.method === "POST") {
    drainRequest(req, () => sendJson(res, { backup_id: "legacy-backup" }));
    return;
  }
  if (url.pathname === "/api/v1/backups/adopt-s3" && req.method === "POST") {
    state.s3LegacyCandidate = false;
    state.s3LegacyAdopted = true;
    drainRequest(req, () =>
      sendJson(res, {
        backup_id: "legacy-2025",
        source_ref: "s3-legacy-source",
        provider_ref: "provider-legacy-s3",
        created_at: "2025-01-01T00:00:00Z",
        size_bytes: 4096,
        file_count: 12,
        storage_backend: "s3",
        app_version: "0.12.1",
        location: "s3",
        namespace: "printstash-bucket/nexus3d-backups",
        key: "nexus3d-backups/legacy-2025.tar.gz",
        prefix: "nexus3d-backups/",
        canonical: true,
        precedence: 2,
        archive_sha256: "a".repeat(64),
      }),
    );
    return;
  }
  if (url.pathname === "/api/v1/config/storage-roots/enroll" && req.method === "POST") {
    drainRequest(req, () =>
      sendJson(res, { enrolled: true, role: "data", restart_required: true }),
    );
    return;
  }
  if (url.pathname === "/api/v1/health/details") {
    sendJson(res, {
      status: "ok",
      name: "PrintStash",
      version: "0.14.0",
      components: {
        database: { ok: true },
        storage: {
          ok: true,
          backend: "local",
          provider: "local",
          tier: "verified",
          warnings: [],
          diagnostics: { roots_ready: true, root_bindings: {} },
        },
      },
    });
    return;
  }
  if (url.pathname === "/api/v1/storage/migrations") {
    sendJson(res, []);
    return;
  }
  if (url.pathname === "/api/v1/storage/providers") {
    sendJson(res, storageProviders());
    return;
  }
  if (url.pathname === "/api/v1/health/releases/latest") {
    sendJson(res, {
      status: "update_available",
      current_version: "0.10.0",
      latest_version: "0.10.1",
      update_available: true,
      release_url: "https://github.com/xiao-villamor/PrintStash/releases/tag/v0.10.1",
      published_at: "2026-07-14T10:00:00Z",
      checked_at: "2026-07-14T11:00:00Z",
    });
    return;
  }
  if (url.pathname === "/api/v1/search/status" && req.method === "GET") {
    sendJson(res, searchStatus());
    return;
  }
  if (url.pathname === "/api/v1/search/preferences" && req.method === "GET") {
    sendJson(res, searchPreferences());
    return;
  }
  if (
    /^\/api\/v1\/subjects\/(model|multipart_model)\/\d+\/caption$/.test(url.pathname) &&
    req.method === "GET"
  ) {
    sendJson(
      res,
      aCaption({
        state: null,
        phase: null,
        text: "",
        can_generate: false,
        unavailable_reason: "caption_disabled",
      }),
    );
    return;
  }
  if (url.pathname === "/api/v1/libraries") {
    sendJson(res, state.externalLibrariesEnabled ? [externalLibrary] : []);
    return;
  }
  if (req.method === "POST" && url.pathname === "/api/v1/libraries/1/scan") {
    drainRequest(req, () => {
      sendJson(res, { job_id: "scan-job-1", state: "queued", message: "library scan queued" }, 202);
    });
    return;
  }
  if (url.pathname === "/api/v1/jobs/scan-job-1") {
    sendJson(res, {
      job_id: "scan-job-1",
      state: "completed",
      model_id: null,
      file_id: null,
      error: null,
      started_at: now,
      finished_at: now,
    });
    return;
  }
  // Spoolman settings list consumption receipts that need review; none are pending here.
  if (url.pathname === "/api/v1/spoolman/consumption-receipts" && req.method === "GET") {
    sendJson(res, { items: [], next_cursor: null });
    return;
  }
  if (url.pathname === "/api/v1/spoolman") {
    if (req.method === "PUT") {
      drainRequest(req, () =>
        sendJson(res, {
          enabled: false,
          base_url: null,
          has_api_key: false,
          write_enabled: true,
          connected: false,
          version: null,
          error: null,
          native_hook_detected: false,
        }),
      );
      return;
    }
    sendJson(res, {
      enabled: false,
      base_url: null,
      has_api_key: false,
      write_enabled: true,
      connected: false,
      version: null,
      error: null,
      native_hook_detected: false,
    });
    return;
  }
  if (url.pathname === "/api/v1/spoolman/spools") {
    sendJson(res, []);
    return;
  }
  if (req.method === "POST" && url.pathname === "/api/v1/spoolman/sync-filaments") {
    drainRequest(req, () => sendJson(res, { created: 0, updated: 0, adopted: 0, unlinked: 0 }));
    return;
  }
  if (/^\/api\/v1\/files\/\d+\/derivatives$/.test(url.pathname)) {
    // Every mock Artifact is fully derived.
    sendJson(res, [
      {
        kind: "metadata",
        recipe_version: 1,
        state: "ready",
        attempts: 1,
        failure_reason: null,
        updated_at: now,
        retryable: false,
      },
      {
        kind: "thumbnail",
        recipe_version: 1,
        state: "ready",
        attempts: 1,
        failure_reason: null,
        updated_at: now,
        retryable: false,
      },
    ]);
    return;
  }
  if (url.pathname === "/api/v1/files/1/thumbnail") {
    sendPng(res);
    return;
  }
  if (url.pathname === "/api/v1/files/1/stl") {
    res.writeHead(200, {
      "content-type": "application/sla",
      "access-control-allow-origin": "*",
    });
    res.end(
      "solid triangle\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 1 0 0\nvertex 0 1 0\nendloop\nendfacet\nendsolid triangle\n",
    );
    return;
  }

  sendJson(res, { detail: "not_found", path: url.pathname }, 404);
}

/** One unmasked server-to-client text frame (RFC 6455 §5.2), payload under 126 bytes. */
function textFrame(text: string): Buffer {
  const payload = Buffer.from(text);
  return Buffer.concat([Buffer.from([0x81, payload.length]), payload]);
}

/**
 * Accept the events socket the way the real server does: complete the
 * handshake and send the `resync` every new connection starts with. Nothing
 * else is sent; the mock backend has no background work to report.
 */
function acceptEventsSocket(req: IncomingMessage, socket: Duplex): void {
  const url = new URL(req.url ?? "/", "http://127.0.0.1");
  const key = req.headers["sec-websocket-key"];
  if (url.pathname !== "/api/v1/events/ws" || !key) {
    socket.end("HTTP/1.1 404 Not Found\r\n\r\n");
    return;
  }
  const accept = createHash("sha1")
    .update(`${key}258EAFA5-E914-47DA-95CA-C5AB0DC85B11`)
    .digest("base64");
  socket.write(
    "HTTP/1.1 101 Switching Protocols\r\n" +
      "Upgrade: websocket\r\n" +
      "Connection: Upgrade\r\n" +
      `Sec-WebSocket-Accept: ${accept}\r\n\r\n`,
  );
  socket.write(textFrame(JSON.stringify({ type: "resync" })));
  // Client frames (subscriptions, the close handshake) need no answer here.
  socket.on("data", () => {});
  socket.on("error", () => socket.destroy());
}

export async function startMockApi(port: number): Promise<Server> {
  const server = createServer(handle);
  const sockets = new Set<Duplex>();
  server.on("upgrade", (req, socket) => {
    sockets.add(socket);
    socket.on("close", () => sockets.delete(socket));
    acceptEventsSocket(req, socket);
  });
  // `server.close` waits for upgraded sockets, which the page keeps open.
  server.on("close", () => sockets.forEach((socket) => socket.destroy()));
  const close = server.close.bind(server);
  server.close = (callback) => {
    sockets.forEach((socket) => socket.destroy());
    return close(callback);
  };
  await new Promise<void>((resolve, reject) => {
    server.once("error", reject);
    server.listen(port, "127.0.0.1", () => resolve());
  });
  return server;
}
