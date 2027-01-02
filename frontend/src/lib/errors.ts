import { knownUiText, uiText, isMessageKey } from "./locale";

/**
 * Structured API error with server-detail extraction.
 *
 * Each instance carries:
 *   - status: HTTP status code (401, 409, 500, …)
 *   - code:   machine-readable detail string (e.g. "model_not_found")
 *   - detail: human-readable fallback (the raw body text if JSON parsing fails)
 *   - requestId: the server's X-Request-ID, which finds the failure in its log
 *
 * Use ``parseApiError`` to convert a caught value into an ``ApiError``.
 */

export class ApiError extends Error {
  status: number;
  code: string;
  detail: string;
  requestId: string | null;

  constructor(status: number, code: string, detail: string, requestId: string | null = null) {
    super(`[${status}] ${code}`);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.detail = detail;
    this.requestId = requestId;
  }

  get isAuthError(): boolean {
    return this.status === 401;
  }

  get isUnconfigured(): boolean {
    return this.status === 409 && this.code === "already_configured";
  }
}

/**
 * Read the message out of a caught value: an Error carries one, and code (or a
 * rejected promise) may hand over a bare string instead.
 */
function thrownMessage(cause: unknown): string {
  if (cause instanceof Error) return cause.message;
  // oxlint-disable-next-line anti-slop/no-runtime-typeof -- this helper is the boundary: `throw`/`reject` accept any JS value, so there is no earlier point at which a bare string message could have been decoded.
  if (typeof cause === "string") return cause;
  return "Unknown error";
}

/**
 * Whether a write may have been applied although it failed here: the answer was
 * lost, timed out, or was a server fault. A 4xx is the server's own refusal.
 */
export function isUnknownOutcome(cause: unknown): boolean {
  return (
    !(cause instanceof ApiError) ||
    cause.status === 0 ||
    cause.status === 408 ||
    cause.status >= 500
  );
}

/** What a failed write tells its author: refused for a reason, or not confirmed. */
export function writeFailure(cause: unknown): string | ApiError {
  return isUnknownOutcome(cause) ? uiText("library.saveUnconfirmed") : parseApiError(cause);
}

const BARE_DETAIL_CODE = /^[a-z][a-z0-9_]*$/;
const HTTP_ERROR = /^HTTP\s+(\d{3}):\s*([\s\S]+)$/;

/** The string overload of toast.error also accepts messages authored by the UI. */
export function isAuthoredErrorMessage(message: string): boolean {
  const text = message.trim();
  const isDetailCode =
    BARE_DETAIL_CODE.test(text) && (text.includes("_") || isKnownErrorCode(text));
  return text !== "" && !isDetailCode && !HTTP_ERROR.test(text);
}

/** `fetch` rejection messages: Chromium, Firefox, WebKit, then Node/undici. */
const FETCH_FAILURE =
  /^(Failed to fetch|network error|NetworkError when attempting to fetch resource\.?|Error in input stream|Load failed|The network connection was lost\.|The Internet connection appears to be offline\.|The request timed out\.|fetch failed)$/;

const PROXY_FAILURE_STATUSES = new Set([502, 503, 504]);

/** Whether PrintStash itself never answered: the network failed or a proxy replied in its place. */
export function isConnectionFailure(cause: unknown): boolean {
  if (cause instanceof ApiError)
    return PROXY_FAILURE_STATUSES.has(cause.status) && cause.code === String(cause.status);
  return cause instanceof TypeError && FETCH_FAILURE.test(cause.message);
}

/**
 * Parse a caught error value into an ApiError.
 * Handles the message format produced by ``handleResponse`` and ``expectOk``:
 * ``"HTTP <status>: <body>"`` where ``<body>`` is a JSON string from FastAPI.
 */
export function parseApiError(cause: unknown): ApiError {
  if (cause instanceof ApiError) return cause;

  if (
    (cause instanceof TypeError && FETCH_FAILURE.test(cause.message)) ||
    (cause instanceof Error && cause.name === "AbortError")
  ) {
    return new ApiError(0, "network_unreachable", cause.message);
  }
  // Any other TypeError is a fault in this page, not the network: calling it
  // "Couldn't reach the server" sends people to restart a healthy container.
  if (cause instanceof TypeError) {
    return new ApiError(0, "browser_error", cause.message);
  }

  const message = thrownMessage(cause);

  const match = message.trim().match(HTTP_ERROR);
  if (!match) {
    // No HTTP envelope. Background-job failures surface a bare server detail
    // code (e.g. "unsupported_file_type") with no status, so treat a
    // snake_case token as the code and let it map to friendly copy. Free-form
    // text (exception strings, etc.) stays "unknown".
    const code = BARE_DETAIL_CODE.test(message.trim()) ? message.trim() : "unknown";
    return new ApiError(0, code, message);
  }

  const status = Number(match[1]);
  const body = match[2];

  try {
    const parsed = JSON.parse(body);
    // FastAPI also returns a structured code for guarded storage operations.
    // Keep 422 validation lists distinct from those coded conflict objects.
    /* oxlint-disable anti-slop/no-runtime-typeof -- HTTP JSON is untyped at this boundary. */
    const code =
      typeof parsed?.detail === "string"
        ? parsed.detail
        : parsed?.detail && !Array.isArray(parsed.detail) && typeof parsed.detail.code === "string"
          ? parsed.detail.code
          : String(status);
    const requestId = typeof parsed?.request_id === "string" ? parsed.request_id : null;
    /* oxlint-enable anti-slop/no-runtime-typeof */
    return new ApiError(status, code, body, requestId);
  } catch {
    return new ApiError(status, String(status), body);
  }
}

/** Human-readable error messages keyed by server detail codes. */
const ERROR_MESSAGES = {
  pricing_template_name_exists: "A pricing template with that name already exists.",
  pricing_template_not_found: "This pricing template was deleted.",
  pricing_template_changed:
    "This template changed while you were editing it. Close it and open it again.",
  artifact_costing_unsupported: "Production costing is available for STL and G-code files.",
  edit_conflict: "This record changed before your changes were saved.",
  spool_selection_target_changed: "spoolman.selection.required",

  // Auth
  invalid_api_key_or_token: "Authentication failed. Sign in again.",
  storage_connection_target_in_use:
    "This target is used by Library sources or backups. Keep its location and account unchanged.",
  invalid_credentials: "Invalid username or password.",
  provider_not_configured:
    "MyMiniFactory is not configured on this PrintStash server. Ask the administrator to set its OAuth credentials.",
  provider_auth_failed: "inbox.error.providerAuth",
  provider_retry_exhausted: "The provider is temporarily unavailable. Try again later.",
  provider_transport_failed: "PrintStash could not reach the provider. Try again later.",
  provider_request_failed: "The provider rejected the request. Try again later.",
  provider_response_invalid: "The provider sent an invalid response. Try again later.",
  not_authenticated: "You must sign in to perform this action.",
  invalid_or_expired_token: "Your session has expired. Please sign in again.",
  // Models
  model_not_found: "This model no longer exists.",
  storage_ownership_unverified:
    "This item was not deleted because storage ownership could not be verified. Check Storage health before retrying.",
  storage_write_unverified: "storageWrites.uploadRefused",
  storage_root_unavailable: "storageWrites.rootUnavailable",
  audit_finding_details_unreadable: "settings.auditDetailsUnreadable",
  storage_risk_confirmation_required:
    "Permanent deletion needs storage-risk confirmation. Refresh this page and review the confirmation before retrying.",
  // Background work
  mesh_workers_exceed_memory:
    "This machine's memory does not fit that many models at once. Choose a smaller number.",
  slicer_upload_missing: "slicer.refused.uploadMissing",
  slicer_key_not_allowed: "slicer.refused.keyNotAllowed",
  slicer_print_cancelled: "slicer.refused.cancelled",
  slicer_print_interrupted: "slicer.refused.interrupted",
  slicer_print_restored: "slicer.refused.restored",
  // Printers
  printer_not_found: "This printer no longer exists.",
  printer_offline: "The printer is offline.",
  discovery_off: "printerDiscovery.error.off",
  discovery_probe_disabled: "printerDiscovery.probeOff",
  discovery_ranges_full: "printerDiscovery.error.full",
  discovery_range_invalid: "printerDiscovery.error.invalid",
  discovery_range_not_private: "printerDiscovery.error.notPrivate",
  discovery_range_too_large: "printerDiscovery.error.tooLarge",
  discovered_printer_not_found: "printerDiscovery.error.gone",
  octoprint_key_request_not_found: "octoprintKey.expired",
  octoprint_key_request_unusable: "octoprintKey.expired",
  operator_release_required: "Release the printer bed before you retry this print.",
  start_time_past: "fleet.start.past",
  start_time_too_late: "fleet.start.tooLate",
  cheapest_start_needs_printer: "fleet.start.needsPrinter",
  cheapest_start_no_tariff: "fleet.start.noTariff",
  cheapest_start_fixed_tariff: "fleet.start.fixedTariff",
  cheapest_start_no_estimate: "fleet.start.noEstimate",
  dispatch_outcome_unknown: "Print outcome unknown. Check the printer before resolving this job.",
  revision_unavailable: "This revision is no longer available. Choose another revision.",
  dispatch_interrupted_before_start: "The transfer expired before printing started. Try again.",
  start_unanswered:
    "The printer has not answered the start command yet. Check the printer. If no answer arrives within 30 minutes, choose “Resolve print outcome” in the queue’s Recent view.",
  queue_job_not_resolvable:
    "This job has already changed state. Refresh the queue before trying again.",
  printer_still_active:
    "The printer still reports an active print. Wait for it to finish or cancel it before closing this job.",
  feed_assignment_required: "Assign a feed for each filament.",
  feed_assignment_incomplete: "Assign a feed for each filament.",
  feed_slot_empty: "An assigned feed is empty.",
  feed_spool_mapping_conflict: "fleet.reservations.feedSpoolConflict",
  feed_material_changed: "An assigned feed has a different material.",
  feed_color_changed: "An assigned feed has a different color.",
  feed_unit_missing: "An assigned AMS unit is missing.",
  feed_state_unknown: "Current feed information is unavailable.",
  feed_mapping_unsupported: "feed_mapping_unsupported",
  enqueue_request_conflict:
    "This request was already used for another job. Check the queue before adding it again.",
  bambu_several_nozzles_unsupported: "bambu_several_nozzles_unsupported",
  bambu_model_unknown: "bambu_model_unknown",
  bambu_commands_unauthorized: "bambu_commands_unauthorized",
  bambu_command_not_accepted: "bambu_command_not_accepted",
  bambu_ftps_storage_full: "bambu_ftps_storage_full",
  bambu_ftps_storage_unavailable: "bambu_ftps_storage_unavailable",
  bambu_ftps_timeout: "bambu_ftps_connection_lost",
  bambu_ftps_connection_reset: "bambu_ftps_connection_lost",
  bambu_ftps_eof: "bambu_ftps_connection_lost",
  bambu_ftps_transport_error: "bambu_ftps_connection_lost",
  bambu_ftps_tls_error: "bambu_ftps_connection_lost",
  bambu_ftps_server_rejected: "bambu_ftps_server_rejected",
  bambu_ftps_size_mismatch: "bambu_ftps_server_rejected",
  bambu_ftps_authentication_failed: "bambu_ftps_authentication_failed",
  bambu_command_outcome_unknown: "bambu_command_outcome_unknown",
  printer_command_in_progress: "printer_command_in_progress",
  printer_command_unconfirmed: "printer_command_unconfirmed",
  printer_file_not_visible: "printer_file_not_visible",
  printer_file_list_too_large: "printer_file_list_too_large",
  printer_file_list_timeout: "printer_file_list_timeout",
  bambu_state_unknown: "bambu_state_unknown",
  bambu_developer_mode_off: "bambu_developer_mode_off",
  bambu_not_printing: "bambu_not_printing",
  bambu_printing: "bambu_printing",
  bambu_light_not_reported: "bambu_light_not_reported",
  bambu_file_deletion_unknown: "bambu_file_deletion_unknown",
  printer_not_printing: "printer_not_printing",
  print_changed: "print_changed",
  print_object_not_found: "print_object_not_found",
  print_object_last: "print_object_last",
  print_object_name_unsafe: "print_object_name_unsafe",
  print_object_skip_unproven: "print_object_skip_unproven",
  printer_command_outcome_unknown: "printer_command_outcome_unknown",
  start_option_unsupported: "start_option_unsupported",
  printer_not_ready: "The printer is not ready. Check its live status.",
  printer_setup_start_open:
    "A print start on this printer is not settled yet. Wait for it or resolve it in the queue, then change the integration.",
  printer_busy:
    "This printer is busy with a print or needs attention. Finish or clear that before starting another.",
  bed_release_required: "printer.releaseBedBeforeStart",
  printer_did_not_answer:
    "The printer did not answer, so nothing was started. Check its connection, then try again.",
  printer_not_idle: "Wait until the printer is idle to use this control.",
  axis_not_homed: "Home this axis before moving it.",
  move_out_of_bounds: "The move would go outside the printer's travel limits.",
  extruder_too_cold: "Heat the hotend before moving filament.",
  machine_control_unavailable: "The printer did not report the state needed for this command.",
  bed_measurement_axes_not_homed: "Home X, Y and Z before measuring the bed.",
  bed_measurement_unsupported: "This printer does not report an automatic bed mesh probe.",
  bed_measurement_unknown:
    "The measurement outcome is unknown. Wait for the printer to stop, then refresh the bed mesh.",
  bed_measurement_mesh_unavailable:
    "The printer finished measuring, but the new grid could not be read. Refresh the bed mesh.",
  part_cooling_fan_unavailable: "The printer did not report a controllable part cooling fan.",
  operation_not_supported_for_provider: "This action is unavailable for the printer integration.",
  provider_invalid_response: "The provider sent an invalid response. Try again later.",
  dispatch_model_unsupported: "dispatchGrant.refused.unsupported",
  dispatch_model_unknown: "dispatchGrant.refused.unknown",
  dispatch_connection_changed: "dispatchGrant.refused.changed",
  dispatch_not_allowed: "dispatchGrant.refused.withdrawn",
  dispatch_grant_not_applicable: "dispatchGrant.refused.notApplicable",
  dispatch_needs_server_pairing: "dispatchGrant.needsServer",
  provider_transport_error:
    "Could not connect to the printer. Check its address and network connection, then retry.",
  printer_permission_denied: "Your role does not allow this printer action.",
  print_job_not_found: "This print is no longer in the history.",
  review_requires_ended_print: "Only a print that started and has ended can be answered.",
  review_belongs_to_build: "The pieces confirmed in the build already answer this.",
  // Ingest
  unsupported_file_type: "Unsupported file type.",
  file_too_large: "File exceeds the upload size limit.",
  empty_file: "uploads.error.empty",
  upload_in_trash: "uploads.error.inTrash",
  archive_set_incomplete: "archive.setIncomplete",
  upload_destination_changed: "uploads.error.destinationChanged",
  artifact_duplicate: "uploads.error.duplicate",
  slicing_unavailable: "slicing_unavailable",
  slicing_profile_changed: "slicing_profile_changed",
  slicing_incompatible: "slicing_incompatible",
  slicing_project_review: "slicing_project_review",
  slicing_import_limit: "slicing_import_limit",
  slicing_import_unavailable: "slicing_import_unavailable",
  slicing_import_unsupported: "slicing_import_unsupported",
  slicing_registry_invalid: "slicing_registry_invalid",
  slicing_policy_invalid: "slicing_policy_invalid",
  slicing_browser_invalid: "slicing_browser_invalid",
  slicing_browser_output: "slicing_browser_output",
  slicing_browser_spacing: "slicing_browser_spacing",
  slicing_trial_path_in_use: "slicing_trial_path_in_use",
  slicing_layer_mismatch: "slicing_layer_mismatch",
  slicing_invalid_source: "slicing_invalid_source",
  slicing_unsupported_color: "slicing_unsupported_color",
  slicing_invalid_plate: "slicing_invalid_plate",
  slicing_needs_support: "slicing_needs_support",
  slicing_spool_changed: "slicing_spool_changed",
  slicing_stale: "slicing_stale",
  slicing_expired: "slicing_expired",
  slicing_failed: "slicing_failed",
  slicing_busy: "slicing_busy",
  slicing_timeout: "slicing_timeout",
  slicing_not_found: "slicing_not_found",
  slicing_cancelled: "slicing_cancelled",
  slicing_mixed_sources: "slicing_mixed_sources",
  storage_capacity_exceeded: "storage_capacity_exceeded",
  upload_too_large: "File exceeds the upload size limit.",
  artifact_upload_file_mismatch: "Choose the same file that started this upload.",
  artifact_upload_expired: "This upload expired. Start it again.",
  artifact_upload_state_conflict: "This upload changed elsewhere. Refresh and try again.",
  artifact_upload_chunk_conflict: "An uploaded part conflicts with this file. Start again.",
  artifact_upload_incomplete: "Some upload parts are missing. Resume the upload.",
  artifact_upload_hash_mismatch: "The uploaded bytes failed verification. Start again.",
  artifact_upload_part_failed: "A direct upload part failed. Check the connection and retry.",
  artifact_upload_receipt_missing: "The storage service did not confirm the uploaded part.",
  artifact_upload_ingestion_interrupted: "Processing was interrupted. Retry this upload.",
  artifact_ingestion_failed: "The upload was verified but could not be processed.",
  native_upload_capability_unavailable:
    "Direct upload is unavailable. Refresh to request a fallback plan.",
  staging_ownership_uncertain:
    "Staged input ownership could not be verified. Its capacity remains reserved.",
  staging_job_not_terminal: "Wait for this import to finish before discarding its staged input.",
  staging_capacity_exceeded:
    "Too many uploads are in progress, or staging is out of space. Wait for current uploads to finish.",
  // The backstop, not the upload limit: `BodyLimitMiddleware` bounds the whole
  // request — which sits above the per-file cap — so a merely-large file gets the
  // specific `upload_too_large` above and only a runaway body lands here.
  request_too_large: "Request exceeds the size limit.",
  no_importable_files: "No importable 3D files were found.",
  no_entries_selected: "Select at least one file to import.",
  // URL import
  url_required: "Enter a URL to import from.",
  url_invalid: "Enter a valid http(s) URL for a model page or file.",
  url_not_a_direct_file:
    "That link isn't a direct file. Paste a direct .stl/.3mf/.obj/.glb/.gltf/.ply/.3dm/.fbx/.dxf/.gcode or .zip download link.",
  url_scheme_not_allowed: "Only http(s) URLs can be imported.",
  url_host_missing: "That URL has no host.",
  url_dns_resolution_failed: "Couldn't resolve that host.",
  url_target_not_public: "inbox.error.privateAddress",
  staging_expired: "inbox.error.stagingExpired",
  pending_import_grouping_failed: "inbox.error.grouping",
  multipart_part_limit: "inbox.error.partLimit",
  multipart_export_unavailable: "multipart.export.error.unavailable",
  multipart_export_part_repeated: "multipart.export.error.changed",
  multipart_export_too_many_copies: "multipart.export.error.copies",
  multipart_export_sources_too_large: "multipart.export.error.tooLarge",
  multipart_export_too_large_for_server: "multipart.export.error.tooLarge",
  multipart_export_file_unavailable: "multipart.export.error.changed",
  multipart_export_nothing_fits: "multipart.export.nothingFits",
  multipart_export_failed: "multipart.export.error.failed",
  multipart_export_not_found: "multipart.export.error.expired",
  multipart_export_expired: "multipart.export.error.expired",
  pending_import_data_unreadable: "inbox.error.dataUnreadable",
  resolve_failed: "inbox.error.resolve",
  browser_device_name_in_use: "inbox.error.browserName",
  files_need_review: "inbox.error.reviewFiles",
  destination_not_editable: "inbox.error.destination",
  already_imported: "inbox.error.duplicate",
  capture_already_pending: "inbox.error.alreadyPending",
  capture_upload_slots_incomplete: "inbox.error.partialTransfer",
  url_too_many_redirects: "The URL redirected too many times.",
  url_redirect_without_location: "The server redirected without a destination.",
  download_too_large: "The download exceeds the size limit.",
  // Model-page resolution (Printables / MakerWorld / Thingiverse)
  printables_resolve_failed:
    "Couldn't find a download for that Printables page. Try a direct download link.",
  makerworld_resolve_failed:
    "Couldn't find a download for that MakerWorld page. Try a direct download link.",
  thingiverse_resolve_failed:
    "Couldn't find a download for that Thingiverse page. Try a direct download link.",
  printables_blocked:
    "Printables blocked the request. Try again later or use a direct download link.",
  makerworld_blocked:
    "MakerWorld blocked the browser request. Sign in on the model page and try the extension again.",
  makerworld_login_required:
    "MakerWorld requires you to be signed in on the model page before using the extension.",
  makerworld_extension_required:
    "MakerWorld imports must be sent from the PrintStash browser extension.",
  thingiverse_extension_required:
    "Thingiverse imports must be sent from the PrintStash browser extension.",
  makerworld_model_page_required:
    "Open an individual MakerWorld model page before using the browser extension.",
  // MakerWorld login (Settings → Imports)
  missing_credentials: "Enter your MakerWorld email and password.",
  invalid_code: "That verification code wasn't accepted. Try again.",
  missing_code: "Enter the verification code.",
  login_expired: "The login attempt expired. Start again.",
  login_failed: "MakerWorld login failed. Try again later.",
  network_error: "Couldn't reach MakerWorld. Check your connection and try again.",
  // Portable archive / ZIP import
  archive_invalid: "That file isn't a valid archive.",
  archive_not_found: "This archive is no longer available — re-upload it.",
  archive_too_many_entries: "The archive has too many files.",
  archive_entry_too_large: "A file inside the archive is too large.",
  archive_too_large: "The archive's contents exceed the size limit.",
  archive_blob_hash_mismatch:
    "An Artifact changed or failed its integrity check. Run a Vault audit, then try again.",
  archive_unsafe_entry: "The archive contains an unsafe file path.",
  archive_format_unavailable: "This archive is compressed in a way this server can't extract.",
  archive_encrypted: "This archive is password-protected. Remove the password and upload it again.",
  source_archive_missing:
    "This archive is no longer in its source folder. Scan the source to refresh the list.",
  source_archive_changed:
    "This archive changed since the last scan. Scan the source, then download it again.",
  library_source_unavailable:
    "The source holding this archive cannot be read right now. Check that it is mounted or reachable.",
  archive_review_stale:
    "The archive limits changed since this review. Upload the archive again to review it.",
  document_import_result_missing:
    "A saved guide was removed. Review or restore it before retrying.",
  document_request_conflict:
    "This request already created a document. Check your documents before saving again.",
  document_import_intent_mismatch:
    "A saved guide was moved or assigned elsewhere. Review that change before retrying.",
  multipart_model_slug_exists:
    "A Multipart with this name already exists. Rename it or review a new import with another name.",
  source_cover_invalid:
    "The selected cover is not a valid JPEG, PNG or WebP image within the size limits.",
  archive_document_missing:
    "A selected guide is missing from the archive. Prepare and review the archive again.",
  archive_cover_missing:
    "The selected cover is missing from the archive. Prepare and review the archive again.",
  // Collection import
  collection_import_failed:
    "None of the collection's models could be imported. Check that the source is reachable. For MakerWorld, open each model and save it with the browser extension.",
  collection_resolve_failed:
    "Couldn't read that collection. Check the URL, or try importing models individually.",
  makerworld_collection_resolve_failed:
    "Couldn't read that MakerWorld collection. Open each model and save it with the browser extension.",
  printables_collection_resolve_failed:
    "Couldn't read that Printables collection. Check the URL, or import models individually.",
  // Taxonomy
  collection_not_found: "Collection not found.",
  collection_not_empty: "Cannot delete: collection still has models assigned.",
  collection_already_exists:
    "A collection with that name is already in this folder. Choose another name or destination.",
  collection_name_in_trash:
    "A collection in the Trash still holds that name in this folder. Restore or permanently delete it in Settings → Trash, or choose another name or destination.",
  root_collection_admin_required:
    "Only an administrator can use the Library root. If the item's folder is in the Trash, restore the folder first. Otherwise, choose a folder you can edit.",
  collection_has_children: "This collection still has subfolders. Move or delete them first.",
  collection_has_models:
    "This collection still contains models or multipart sets. Move or delete them first.",
  collection_has_documents: "This collection still contains documents. Move or delete them first.",
  collection_has_active_imports:
    "A Pending Import still targets this collection. Finish, retarget or dismiss it first.",
  collection_used_by_external_library:
    "An External Library still files into this collection. Change its destination first.",
  collection_parent_in_trash:
    "This collection's parent folder is in the Trash. Restore the parent first.",
  collection_not_in_trash: "This collection is not in the Trash.",
  collection_path_conflict:
    "A subfolder of this collection would clash with another collection at the destination. Choose another name or destination.",
  collection_busy: "Another change to this folder is in progress. Try again.",
  tag_not_found: "Tag not found.",
  tag_delete_forbidden:
    "Only someone who can edit everything that uses this tag can delete it. Ask an administrator.",
  tag_create_forbidden: "You need edit access to at least one collection to create a tag.",
  // Setup
  already_configured: "This vault has already been set up.",
  users_already_exist: "A user account already exists in this vault.",
  data_dir_not_writable: "Cannot write to the data directory. Check filesystem permissions.",
  thumb_dir_not_writable: "Cannot write to the thumbnail directory. Check filesystem permissions.",
  gdrive_transport_unavailable:
    "Google Drive isn't available in this server image. Upgrade or rebuild the full image, then try again.",
  storage_connection_probe_failed:
    "Couldn't reach the remote storage. Check its credentials and connection settings, then try again.",
  backup_filename_invalid: "settings.backupFilenameInvalid",
  backup_archive_invalid: "settings.backupArchiveInvalid",
  backup_manifest_invalid: "settings.backupArchiveInvalid",
  backup_member_missing: "settings.backupArchiveInvalid",
  backup_member_size_mismatch: "settings.backupArchiveInvalid",
  backup_member_hash_mismatch: "settings.backupArchiveInvalid",
  backup_telemetry_invalid: "settings.backupArchiveInvalid",
  backup_restore_key_outside_storage: "settings.backupOtherLocation",
  backup_storage_namespace_mismatch: "settings.backupOtherLocation",
  backup_already_exists: "settings.backupAlreadyExists",
  backup_destination_required: "Select at least one available destination for this backup.",
  backup_all_destinations_failed:
    "The backup couldn't be saved to any selected destination. Check each destination and try again.",
  backup_retry_new_backup_required: "No verified backup copy survives. Create a new backup.",
  backup_source_changed: "source.reviewChanged",
  backup_source_unavailable: "settings.backupSourceUnavailable",
  backup_adoption_unavailable: "settings.backupLegacySourceUnavailable",
  backup_retry_target_changed:
    "The destination changed. Restore its original configuration or create a new backup.",
  backup_retry_target_unverified:
    "The original destination cannot be verified. Create a new backup.",
  backup_retry_target_unavailable:
    "The original destination is unavailable. Check its connection settings.",
  backup_retry_publication_conflict:
    "A copy already exists at this location and could not be verified. Create a new backup.",
  backup_retry_publication_failed:
    "The backup copy could not be published. Check the destination and try again.",
  backup_retry_not_failed: "This destination no longer needs a retry. Refresh the backup runs.",
  backup_retry_in_progress: "A retry is already in progress for this destination.",
  backup_retry_backup_running:
    "This backup is still publishing its other destinations. Retry once it finishes.",
  derivative_group_disabled: "Derivative processing is disabled by the administrator.",
  canonical_3mf_unavailable:
    "This PrintStash server was built without the compact 3MF writer. Download the original instead.",
  conversion_acknowledgement_required:
    "The conversion report must be reviewed again before opening or downloading this project.",
  project_conversion_unavailable:
    "This PrintStash server was built without the slicer project converter. Download the original instead.",
  backup_retry_cancelled: "The retry was cancelled before it published a copy.",
  backup_deletion_evidence_missing: "maintenance.backupDeletionEvidenceMissing",
  backup_deletion_target_unavailable: "maintenance.backupDeletionTargetUnavailable",
  backup_deletion_pending: "maintenance.backupDeletionPending",
  backup_remote_delete_unverified:
    "This remote backup changed or couldn't be verified, so it was not deleted.",
  subcollection_share_denied: "requests.error.subcollections",
  requests_disabled: "requests.error.disabled",
  too_many_open_requests: "requests.error.tooMany",
  rate_limited: "requests.error.rateLimited",
  print_request_not_found: "requests.error.gone",
  print_request_already_decided: "requests.error.decided",
  print_request_not_accepted: "requests.error.unlinked",
  print_job_not_for_request: "requests.error.unlinked",
  print_job_already_linked: "requests.error.unlinked",
  // General
  duplicate_slug: "An item with that name already exists.",
  network_unreachable: "Couldn't reach the server. Check that PrintStash is running and try again.",
  emergency_stop_unanswered: "No answer arrived in time.",
  browser_error: "Something went wrong in this browser tab. Reload the page and try again.",
  unknown: "This request could not be completed. Try again.",
  insight_changed: "This insight changed. Reload the evidence before confirming.",
  insight_not_found: "This insight is no longer available.",
  insight_maintenance_exists: "This insight already has a maintenance window.",
  maintenance_window_invalid: "Choose a future start and an end after it.",
  server_error: "The server had a problem. Try again in a moment.",
  mcp_address_invalid:
    "Use an address that starts with https:// and has nothing after the host name.",
} satisfies Record<string, string>;

/** A server detail code the vault ships copy for. */
type KnownErrorCode = keyof typeof ERROR_MESSAGES;

function isKnownErrorCode(code: string): code is KnownErrorCode {
  return Object.hasOwn(ERROR_MESSAGES, code);
}

function hasCopy(code: string): boolean {
  return isKnownErrorCode(code) || isMessageKey(code);
}

/**
 * The recorded reason, quoted. A failure the app has no sentence for still has
 * to say what failed, or nobody can report it.
 */
function quotedReason(reason: string): string | null {
  const trimmed = reason.trim();
  if (trimmed === "" || trimmed === "unknown" || trimmed === "internal_server_error") return null;
  return uiText("Error: {reason}", {
    reason: /^\d{3}$/.test(trimmed) ? `HTTP ${trimmed}` : trimmed,
  });
}

/** A machine code or bare HTTP status, the only server details safe to repeat. */
const SERVER_CODE = /^(?:[a-z][a-z0-9_]*|\d{3})$/;

function withDetails(message: string, details: readonly (string | null)[]): string {
  const present = details.filter((detail) => detail !== null);
  return present.length === 0 ? message : `${message} ${present.join(" ")}`;
}

/** Return a user-presentable message for a server detail code or recorded failure reason. */
export function getErrorMessage(code: string): string {
  if (isKnownErrorCode(code)) return knownUiText(ERROR_MESSAGES[code]);
  if (isMessageKey(code)) return uiText(code);
  return withDetails(knownUiText(ERROR_MESSAGES.unknown), [quotedReason(code)]);
}

/**
 * Return a user-presentable message for any caught error. A server failure
 * carries its request reference, which finds the cause in the server log.
 */
export function userMessage(cause: unknown): string {
  const api = parseApiError(cause);
  const reference =
    api.status >= 500 && api.requestId !== null
      ? uiText("Reference: {reference}", { reference: api.requestId })
      : null;
  if (api.status < 500 || hasCopy(api.code)) {
    return withDetails(getErrorMessage(api.code), [reference]);
  }
  // A server failure's detail is repeated only when it is a code: free text from
  // a 5xx can carry internals (paths, provider responses) a user must not see.
  const code = SERVER_CODE.test(api.code.trim()) ? quotedReason(api.code) : null;
  return withDetails(knownUiText(ERROR_MESSAGES.server_error), [code, reference]);
}
