"""Persisted enums shared by domain tables and their public representations."""

from enum import Enum, StrEnum

from app.core.work_priority import WorkPriority as WorkPriority


class FileType(str, Enum):
    STL = "stl"
    THREE_MF = "3mf"
    GCODE = "gcode"
    RESIN = "resin"
    OBJ = "obj"
    STEP = "step"
    DXF = "dxf"
    GLB = "glb"
    PLY = "ply"
    GLTF = "gltf"
    THREE_DM = "3dm"
    FBX = "fbx"


class FileRevisionStatus(str, Enum):
    KNOWN_GOOD = "known_good"
    NEEDS_TEST = "needs_test"
    FAILED = "failed"
    ARCHIVED = "archived"


# Mapping from filesystem suffix to ``FileType``. Used by ingest routers.
SUFFIX_TO_FILE_TYPE: dict[str, FileType] = {
    ".ctb": FileType.RESIN,
    ".goo": FileType.RESIN,
    ".stl": FileType.STL,
    ".3mf": FileType.THREE_MF,
    ".obj": FileType.OBJ,
    ".step": FileType.STEP,
    ".stp": FileType.STEP,
    ".dxf": FileType.DXF,
    ".glb": FileType.GLB,
    ".ply": FileType.PLY,
    ".gltf": FileType.GLTF,
    ".3dm": FileType.THREE_DM,
    ".fbx": FileType.FBX,
    ".gcode": FileType.GCODE,
    ".g": FileType.GCODE,
    ".gco": FileType.GCODE,
    # PrusaSlicer binary G-code: metadata + thumbnail parse like a text G-code.
    ".bgcode": FileType.GCODE,
}


class PrinterStatus(str, Enum):
    UNKNOWN = "unknown"
    OFFLINE = "offline"
    READY = "ready"
    PRINTING = "printing"
    PAUSED = "paused"
    ERROR = "error"


class PrinterProvider(str, Enum):
    MOONRAKER = "moonraker"
    BAMBU_LAN = "bambu_lan"
    PRUSALINK = "prusalink"
    ELEGOO_CENTAURI = "elegoo_centauri"
    OCTOPRINT = "octoprint"
    FLASHFORGE = "flashforge"
    CREALITY_LAN = "creality_lan"
    DUET = "duet"
    ULTIMAKER = "ultimaker"
    RAISE3D = "raise3d"


MONITORING_PROVIDERS = frozenset(
    {
        PrinterProvider.FLASHFORGE,
        PrinterProvider.CREALITY_LAN,
        PrinterProvider.DUET,
        PrinterProvider.ULTIMAKER,
        PrinterProvider.RAISE3D,
    }
)


class PrintJobState(str, Enum):
    QUEUED = "queued"
    UPLOADING = "uploading"
    STARTED = "started"
    PRINTING = "printing"
    PAUSED = "paused"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    FAILED = "failed"


class FeedChangeKind(StrEnum):
    """What a print drawing from a new tray means."""

    FIRST = "first"
    """The tray the printer picked for a print nobody chose a tray for."""
    TAKEOVER = "takeover"
    """It took over from a tray of this print."""
    UNEXPLAINED = "unexplained"
    """It feeds this print, and nothing says which filament."""


class FeedHoldReason(StrEnum):
    REQUIRED = "feed_assignment_required"
    SLOT_EMPTY = "feed_slot_empty"
    MATERIAL_CHANGED = "feed_material_changed"
    COLOR_CHANGED = "feed_color_changed"
    UNIT_MISSING = "feed_unit_missing"
    STATE_UNKNOWN = "feed_state_unknown"
    UNSUPPORTED = "feed_mapping_unsupported"


class RestoreHoldReason(StrEnum):
    """A restored queue entry may already have printed after its backup."""

    RESTORED = "restored_from_backup"


class StartMode(StrEnum):
    """When a queued print may start; no mode means as soon as possible."""

    AT_TIME = "at_time"
    CHEAPEST = "cheapest"


class ScheduleHoldReason(StrEnum):
    """The latest start a person accepted passed before the print could start."""

    WINDOW_MISSED = "start_window_missed"


DISPATCH_OUTCOME_UNKNOWN = "dispatch_outcome_unknown"
PROVIDER_JOB_DISAPPEARED = "provider_job_disappeared"
PRINT_END_UNEXPLAINED = "print_end_unexplained"
UNKNOWN_OUTCOMES = frozenset(
    {DISPATCH_OUTCOME_UNKNOWN, PROVIDER_JOB_DISAPPEARED, PRINT_END_UNEXPLAINED}
)


class AttemptOutcome(StrEnum):
    """What is known of how a run ended, which its state alone does not say."""

    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"


class DispatchResolution(StrEnum):
    REBOUND = "rebound"
    PRINTED = "printed"
    DID_NOT_PRINT = "did_not_print"


class FailureCategory(StrEnum):
    ADHESION = "adhesion"
    SPAGHETTI = "spaghetti"
    CLOG = "clog"
    LAYER_SHIFT = "layer_shift"
    FILAMENT_RUNOUT = "filament_runout"
    POWER_LOSS = "power_loss"
    FIRMWARE_ERROR = "firmware_error"
    USER_CANCELLED = "user_cancelled"
    UNKNOWN = "unknown"


class PrintVerdict(StrEnum):
    """What a person said about the pieces of a print."""

    GOOD = "good"
    BAD = "bad"


class PrintPhotoKind(StrEnum):
    """Why the printer's camera photographed a print."""

    FINISH = "finish"
    ALERT = "alert"


class PrintPhotoType(StrEnum):
    JPEG = "image/jpeg"
    PNG = "image/png"


class PrintSpoolRole(StrEnum):
    """Which record of a print attempt a spool row belongs to.

    ``PLANNED`` is the operator's selection when starting or logging the
    attempt. ``REPORTED`` is what the printer's own history says it tracked
    during the run. The two are kept apart because a flat provider report
    does not say which tool used which spool, and a reimport must never
    rewrite what the operator chose.
    """

    PLANNED = "planned"
    REPORTED = "reported"


class VaultAuditMode(str, Enum):
    QUICK = "quick"
    FULL = "full"


class VaultAuditRunState(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    FAILED = "failed"


class GcRunState(str, Enum):
    """Durable phases of a destructive garbage-collection decision."""

    PREVIEW = "preview"
    QUARANTINED = "quarantined"
    FINALIZING = "finalizing"
    COMPLETED = "completed"
    ABORTED = "aborted"
    BLOCKED = "blocked"


class VaultAuditSeverity(str, Enum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class VaultAuditFindingState(str, Enum):
    OPEN = "open"
    RESOLVED = "resolved"
    IGNORED = "ignored"


class InboxSourceKind(str, Enum):
    URL = "url"
    BROWSER = "browser"
    UPLOAD = "upload"
    EXTERNAL = "external"


class InboxImportIntent(str, Enum):
    REVIEW = "review"
    IMPORT = "import"


class InboxGrouping(str, Enum):
    """What the files of one Pending Import become in the library.

    ``MULTIPART`` reads the print profiles of a design as alternatives of one Part.
    ``PARTS`` makes each profile a Part too, for a design whose profiles are the
    different pieces it needs.
    """

    SEPARATE = "separate"
    MULTIPART = "multipart"
    PARTS = "parts"


class InboxReviewReason(str, Enum):
    FILES_NEED_REVIEW = "files_need_review"
    DESTINATION_NOT_EDITABLE = "destination_not_editable"
    ALREADY_IMPORTED = "already_imported"


class InboxItemState(str, Enum):
    CAPTURED = "captured"
    RESOLVING = "resolving"
    REVIEW = "review"
    IMPORTING = "importing"
    COMPLETED = "completed"
    FAILED = "failed"
    DISMISSED = "dismissed"


class InboxItemCompletion(str, Enum):
    COMPLETE = "complete"
    PARTIAL = "partial"


class InboxItemResultState(str, Enum):
    IMPORTED = "imported"
    DEDUPLICATED = "deduplicated"
    FAILED = "failed"


class CaptureUploadSlotState(str, Enum):
    PENDING = "pending"
    UPLOADED = "uploaded"


class ArtifactUploadState(str, Enum):
    CREATED = "created"
    UPLOADING = "uploading"
    VERIFYING = "verifying"
    INGESTING = "ingesting"
    COMPLETED = "completed"
    FAILED = "failed"
    ABORTED = "aborted"
    EXPIRED = "expired"


class StorageObjectState(str, Enum):
    PENDING = "pending"
    COMMITTED = "committed"
    BLOCKED = "blocked"
    RETIRING = "retiring"


class JobState(StrEnum):
    """Lifecycle of one background Job, shared by every job definition.

    ``interrupted`` is not terminal: the execution was lost (crash, upgrade,
    restore) and the reconciler resubmits the same Job as its next attempt.
    """

    QUEUED = "queued"
    RUNNING = "running"
    INTERRUPTED = "interrupted"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class JobKind(StrEnum):
    """Every Job Definition, named ``<owner>.<verb>`` after the owning module.

    A Job's ``kind`` is one of these and nothing else: the catalog refuses a
    definition whose name is not listed here, and the API publishes the list,
    so a client can switch over it exhaustively. Adding a definition adds its
    member here, in the owner's block.
    """

    ADMINISTRATION_AUDIT = "administration.audit"
    ANALYTICS_PROJECT = "analytics.project"
    ANALYTICS_TELEMETRY = "analytics.telemetry"
    ANALYTICS_TELEMETRY_SUMMARY = "analytics.telemetry_summary"
    ANALYTICS_INSIGHTS = "analytics.insights"
    BACKUPS_AUTOMATIC = "backups.automatic"
    BACKUPS_CREATE = "backups.create"
    BACKUPS_RETRY_DESTINATION = "backups.retry_destination"
    BACKUPS_SNAPSHOT = "backups.snapshot"
    BACKUPS_SNAPSHOT_SCHEDULE = "backups.snapshot_schedule"
    BACKUPS_TRASH_GC = "backups.trash_gc"
    DERIVATIVES_CANONICAL_3MF = "derivatives.canonical_3mf"
    DERIVATIVES_GCODE = "derivatives.gcode"
    DERIVATIVES_MESH = "derivatives.mesh"
    DERIVATIVES_PREVIEWS = "derivatives.previews"
    DERIVATIVES_PROJECT_CONVERSION = "derivatives.project_conversion"
    DERIVATIVES_PLATES = "derivatives.plates"
    DERIVATIVES_PROJECT_PROFILE = "derivatives.project_profile"
    DERIVATIVES_TOOLPATH = "derivatives.toolpath"
    DERIVATIVES_VIEWER_MESH = "derivatives.viewer_mesh"
    DERIVATIVES_VIEWER_STL = "derivatives.viewer_stl"
    IDENTITY_RETENTION = "identity.retention"
    INFERENCE_MODEL_DOWNLOAD = "inference.model_download"
    INGESTION_ARCHIVE_INSPECT = "ingestion.archive_inspect"
    INGESTION_ARCHIVE_SELECTION = "ingestion.archive_selection"
    INGESTION_ARTIFACT_UPLOAD = "ingestion.artifact_upload"
    INGESTION_COLLECTION = "ingestion.collection"
    INGESTION_INBOX_IMPORT = "ingestion.inbox_import"
    INGESTION_INBOX_RESOLVE = "ingestion.inbox_resolve"
    INGESTION_INBOX_RETENTION = "ingestion.inbox_retention"
    INGESTION_LIBRARY_IMPORT = "ingestion.library_import"
    INGESTION_UPLOAD = "ingestion.upload"
    INGESTION_UPLOAD_RECOVERY = "ingestion.upload_recovery"
    INGESTION_URL = "ingestion.url"
    INGESTION_URL_SELECTION = "ingestion.url_selection"
    INGESTION_SAMPLES = "ingestion.samples"
    INGESTION_SCRATCH_CLEANUP = "ingestion.scratch_cleanup"
    LIBRARY_EXPORT_CLEANUP = "library.export_cleanup"
    LIBRARY_MULTIPART_EXPORT = "library.multipart_export"
    NOTIFICATIONS_DELIVER = "notifications.deliver"
    NOTIFICATIONS_RETENTION = "notifications.retention"
    PRINTING_DISPATCH = "printing.dispatch"
    PRINTING_HISTORY_SYNC = "printing.history_sync"
    PRINTING_FAILURE_WATCH = "printing.failure_watch"
    PRINTING_FAILURE_MODEL = "printing.failure_model"
    PRINTING_ENERGY_RETENTION = "printing.energy_retention"
    PRINTING_ENERGY = "printing.energy"
    PRINTING_SETTLE = "printing.settle"
    PRINTING_SLICER_QUEUE = "printing.slicer_queue"
    PRINTING_BACKFILL = "printing.backfill"
    PRINTING_DISCOVER = "printing.discover"
    PRINTING_FINISH_PHOTO = "printing.finish_photo"
    PRINTING_TIMELAPSE = "printing.timelapse"
    PRINTING_SPOOL_ESTIMATE = "printing.spool_estimate"
    SEARCH_CAPTION = "search.caption"
    SEARCH_CAPTION_QUEUE = "search.caption_queue"
    SEARCH_EXPAND = "search.expand"
    SEARCH_GENERATION = "search.generation"
    SEARCH_INDEX = "search.index"
    SEARCH_PROJECT = "search.project"
    SEARCH_REPAIR = "search.repair"
    SHARING_REQUEST_RETENTION = "sharing.request_retention"
    SIMILARITY_ANALYZE = "similarity.analyze"
    SIMILARITY_VERIFY = "similarity.verify"
    SOURCES_SCAN = "sources.scan"
    STORAGE_INVENTORY = "storage.inventory"
    STORAGE_MIGRATE = "storage.migrate"
    WORK_HOUSEKEEPING = "work.housekeeping"


class LaneName(StrEnum):
    """A lane: a concurrency class of work, and the engine queue behind it."""

    CAPTIONS = "captions"
    DERIVE_LIGHT = "derive.light"
    DERIVE_NATIVE = "derive.native"
    EXPANSION = "expansion"
    INGEST = "ingest"
    MAINTENANCE = "maintenance"
    NETWORK = "network"
    NOTIFY = "notify"
    PERIODIC = "periodic"
    PRINTING = "printing"
    RECONCILE = "reconcile"
    SEARCH = "search"
    SIMILARITY = "similarity"


class DerivativeKind(StrEnum):
    """An output derived from an Artifact's bytes, each at its own recipe."""

    METADATA = "metadata"
    PLATES = "plates"
    PROJECT_PROFILE = "project_profile"
    PREVIEWS = "previews"
    THUMBNAIL = "thumbnail"
    TOOLPATH = "toolpath"
    VIEWER_STL = "viewer_stl"
    VIEWER_MESH = "viewer_mesh"
    CANONICAL_3MF = "canonical_3mf"
    PROJECT_CONVERSION = "project_conversion"


class DerivativeState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    READY = "ready"
    SKIPPED = "skipped"
    FAILED = "failed"
    CANCELLED = "cancelled"


class IngestionEntryState(StrEnum):
    PENDING = "pending"
    IMPORTED = "imported"
    DEDUPLICATED = "deduplicated"
    FAILED = "failed"
    SKIPPED = "skipped"


class IngestRequestKind(StrEnum):
    """What an accepted ingest request asks the ``ingest`` jobs to do."""

    UPLOAD = "upload"
    URL = "url"
    ARCHIVE_INSPECT = "archive_inspect"
    ARCHIVE_SELECTION = "archive_selection"
    URL_SELECTION = "url_selection"
    COLLECTION = "collection"


class CaptureProvider(str, Enum):
    MYMINIFACTORY = "myminifactory"
    CULTS = "cults"


class RoutingStrategy(str, Enum):
    MANUAL = "manual"
    DEFAULT = "default"
    LEAST_BUSY = "least_busy"


class MaterialSlotState(str, Enum):
    LOADED = "loaded"
    EMPTY = "empty"
    UNKNOWN = "unknown"


class MaterialSource(str, Enum):
    MANUAL = "manual"
    BAMBU_AMS = "bambu_ams"
    MOONRAKER_SPOOLMAN = "moonraker_spoolman"
    QIDI_BOX = "qidi_box"
    CREALITY_CFS = "creality_cfs"
    SNAPMAKER_U1 = "snapmaker_u1"
    HAPPY_HARE = "happy_hare"
    MOONRAKER_LANES = "moonraker_lanes"
    FLASHFORGE_STATION = "flashforge_station"
    ELEGOO_CANVAS = "elegoo_canvas"


class MaterialPresenceBasis(str, Enum):
    """What makes a slot count as loaded or empty."""

    SENSOR = "sensor"
    TAG = "tag"
    DECLARED = "declared"
    UNKNOWN = "unknown"


class JobPriority(str, Enum):
    LOW = "low"
    NORMAL = "normal"
    RUSH = "rush"


class CompatibilityPolicy(str, Enum):
    SAFE = "safe"
    ALLOW_MISMATCH = "allow_mismatch"


class OperatorGateState(str, Enum):
    NOT_REQUIRED = "not_required"
    PENDING = "pending"
    RELEASED = "released"
    HELD = "held"


class ApiKeyAccess(StrEnum):
    ACCOUNT = "account"
    LIBRARY_READ = "library_read"
    LIBRARY_UPLOAD = "library_upload"
    LIBRARY_EDIT = "library_edit"
    LIBRARY_WRITE = "library_write"
    SLICER_PRINT = "slicer_print"
    """Reads the library, uploads, and queues those uploads on its user's printers."""

    @property
    def queues_prints(self) -> bool:
        return self in (ApiKeyAccess.ACCOUNT, ApiKeyAccess.SLICER_PRINT)


class CollectionRole(str, Enum):
    VIEW = "view"
    EDIT = "edit"
    ADMIN = "admin"


class PrinterRole(str, Enum):
    """Ordered access levels for one physical printer."""

    VIEW = "view"
    PRINT = "print"
    CONTROL = "control"
    ADMIN = "admin"


class NotificationEventType(str, Enum):
    """Lifecycle events users can subscribe to.

    ``print_cancelled`` is split from ``print_failed`` so a user-initiated
    cancellation can be muted without silencing genuine print failures.
    """

    PRINT_COMPLETED = "print_completed"
    PRINT_FAILED = "print_failed"
    PRINT_CANCELLED = "print_cancelled"
    PRINT_FAILURE_SUSPECTED = "print_failure_suspected"
    PRINTER_OFFLINE = "printer_offline"
    PRINTER_NEEDS_YOU = "printer_needs_you"
    STORAGE_REGRESSION = "storage_regression"
    STORAGE_RECOVERY = "storage_recovery"
    STORAGE_AUDIT_FAILED = "storage_audit_failed"
    STORAGE_AUDIT_CANCELLED = "storage_audit_cancelled"
    STORAGE_AUDIT_OVERDUE = "storage_audit_overdue"
    STORAGE_REPAIR_FAILED = "storage_repair_failed"
    ANALYTICS_INSIGHT = "analytics_insight"
    VAULT_MIGRATION = "vault_migration"
    PRINT_REQUEST_RECEIVED = "print_request_received"


class NotificationTarget(str, Enum):
    """Where a notification is delivered."""

    WEBHOOK = "webhook"
    DISCORD = "discord"
    TELEGRAM = "telegram"
    NTFY = "ntfy"
    BARK = "bark"
    WECOM = "wecom"
    FEISHU = "feishu"
    DINGTALK = "dingtalk"


class NotificationDeliveryStatus(str, Enum):
    PENDING = "pending"  # queued, awaiting first/next attempt
    SENDING = "sending"  # claimed by a dispatcher, in flight
    SENT = "sent"  # delivered successfully
    FAILED = "failed"  # gave up after exhausting retries


class NotificationFailure(str, Enum):
    """Why the last notification attempt failed.

    Stored instead of the receiver's own text, which can echo webhook URLs or
    tokens. The UI translates each value; HTTP failures also keep the status.
    """

    RENDER_FAILED = "render_failed"  # the channel's config cannot build a message
    BLOCKED_HOST = "blocked_host"  # the target resolves to a non-public address
    HTTP = "http"  # the receiver answered with a non-2xx status
    REFUSED = "refused"
    TIMEOUT = "timeout"
    UNREACHABLE = "unreachable"  # the connection could not be opened
    TRANSPORT = "transport"  # any other failure while sending
    CANCELLED = "cancelled"
    INSIGHT_SUBSCRIPTION_WITHDRAWN = "insight_subscription_withdrawn"


class DocumentVisibility(StrEnum):
    COLLECTION = "collection"
    DIRECT = "direct"
    SUBTREE = "subtree"


class DocumentKind(str, Enum):
    MARKDOWN = "markdown"  # editable in-app, content in ``body``
    PDF = "pdf"  # binary blob under document_file_key
    OTHER = "other"  # any other uploaded binary


class ExternalLibraryCollectionMode(str, Enum):
    """How a scanned file's NAS subfolder maps to a vault Collection."""

    # Mirror the folder tree: ``{root}/functional/brackets/x.stl`` -> "functional/brackets".
    MIRROR = "mirror"
    # Drop everything into one fixed target collection (``target_collection_id``).
    SINGLE = "single"


class ExternalLibraryArchiveMode(str, Enum):
    """What a library source's archive files (ZIP, 7z, RAR, tar) become.

    A listed archive is shown in the folder that holds it and can be
    downloaded from the source. An indexed archive is also read, without
    being copied or changed, and the models inside it are indexed where they
    lie, the archive and its folders becoming collections.
    """

    # Archives are left out of the catalog (the default, as before).
    IGNORE = "ignore"
    # Each archive is listed in its folder for download.
    LIST = "list"
    # Listed, and the models inside it are indexed (mounted sources only).
    INDEX = "index"


class ArchiveSkipReason(StrEnum):
    """Why an archive, or an entry inside one, was not read."""

    LAYER_LIMIT = "layer_limit"
    ENCRYPTED = "encrypted"
    CORRUPT = "corrupt"
    UNSUPPORTED_FORMAT = "unsupported_format"
    FORMAT_UNAVAILABLE = "format_unavailable"
    TOO_MANY_ENTRIES = "too_many_entries"
    TOO_LARGE = "too_large"
    COMPRESSION_RATIO = "compression_ratio"
    PATH_TOO_DEEP = "path_too_deep"
    UNSAFE_ENTRY = "unsafe_entry"
    DUPLICATE_ENTRY = "duplicate_entry"


class ExternalLibraryScanStatus(str, Enum):
    OK = "ok"
    ERROR = "error"
    RUNNING = "running"
    # Scan completed but one or more files failed to index — terminal, like OK,
    # but surfaces the partial failure instead of a misleading green status.
    PARTIAL = "partial"


class ExternalLibraryWatchMode(str, Enum):
    """Whether a library is watched for real-time changes (watchfiles).

    Real-time watching only works on local filesystems; on network mounts
    (NFS/SMB/CIFS) the kernel does not deliver inotify events, so the library
    falls back to its scheduled scan. ``AUTO`` decides from the detected
    filesystem; ``EVENTS``/``OFF`` are explicit user overrides.
    """

    # Watch only when the root is on a local filesystem (auto-detected).
    AUTO = "auto"
    # Force watching regardless of detected filesystem.
    EVENTS = "events"
    # Never watch; rely solely on the schedule / manual scans.
    OFF = "off"


class LibrarySourceKind(str, Enum):
    MOUNTED = "mounted"
    S3 = "s3"
    WEBDAV = "webdav"
    SFTP = "sftp"
    GDRIVE = "gdrive"


class StorageConnectionPurpose(str, Enum):
    """Product workflows allowed to reuse one remote-storage connection."""

    LIBRARY = "library"
    BACKUP = "backup"
    BOTH = "both"

    def allows(self, required: "StorageConnectionPurpose") -> bool:
        """Return whether this profile may serve the requested workflow."""
        return self in {required, StorageConnectionPurpose.BOTH}


# Sentinel hashes for external (non-vault) print jobs.
SENTINEL_MODEL_HASH = "ext-model-sentinel-000000000000000000000000000000000000000000"

SENTINEL_FILE_HASH = "ext-file-sentinel-0000000000000000000000000000000000000000000"
