"""Register every domain table and expose the shared SQLModel metadata."""

# Versioned database contracts also install on the direct create_all path.
from app.db import analytics_capture as _analytics_capture  # noqa: F401, E402
from app.db import (
    browser_edit_contracts_v1 as _browser_edit_contracts_v1,  # noqa: F401, E402
)
from app.db import (
    collection_edit_contracts_v1 as _collection_edit_contracts_v1,  # noqa: F401, E402
)
from app.db import (
    config_edit_contracts_v7 as _config_edit_contracts_v7,  # noqa: F401, E402
)
from app.db import (
    connection_edit_contracts_v1 as _connection_edit_contracts_v1,  # noqa: F401, E402
)
from app.db import (
    library_authorization_v2 as _library_authorization_v2,  # noqa: F401, E402
)
from app.db import library_browse_v2 as _library_browse_v2  # noqa: F401, E402
from app.db import library_browse_v3 as _library_browse_v3  # noqa: F401, E402
from app.db import library_browse_v4 as _library_browse_v4  # noqa: F401, E402
from app.db import library_browse_v5 as _library_browse_v5  # noqa: F401, E402
from app.db import library_browse_v6 as _library_browse_v6  # noqa: F401, E402
from app.db import library_contracts_v1 as _library_contracts_v1  # noqa: F401, E402
from app.db import (
    notification_edit_contracts_v1 as _notification_edit_contracts_v1,  # noqa: F401, E402
)
from app.db import (
    printer_edit_contracts_v2 as _printer_edit_contracts_v2,  # noqa: F401, E402
)
from app.db import (
    profile_edit_contracts_v1 as _profile_edit_contracts_v1,  # noqa: F401, E402
)
from app.db import (
    search_edit_contracts_v1 as _search_edit_contracts_v1,  # noqa: F401, E402
)
from app.db import (
    source_edit_contracts_v1 as _source_edit_contracts_v1,  # noqa: F401, E402
)
from app.db import (
    spoolman_edit_contracts_v1 as _spoolman_edit_contracts_v1,  # noqa: F401, E402
)
from app.db import spoolman_target_contract as _spoolman_target_contract  # noqa: F401, E402

from .administration import (
    AuditLog as AuditLog,
)
from .administration import (
    SystemConfig as SystemConfig,
)
from .administration import VaultAuditEvent as VaultAuditEvent
from .administration import (
    VaultAuditFinding as VaultAuditFinding,
)
from .administration import VaultAuditPolicy as VaultAuditPolicy
from .administration import (
    VaultAuditRun as VaultAuditRun,
)
from .analytics import AnalyticsChange as AnalyticsChange
from .analytics import AnalyticsFactKind as AnalyticsFactKind
from .analytics import AnalyticsProjectionState as AnalyticsProjectionState
from .analytics import AnalyticsTelemetryStart as AnalyticsTelemetryStart
from .analytics import DurationCorrection as DurationCorrection
from .analytics import InsightDirection as InsightDirection
from .analytics import InsightEvaluation as InsightEvaluation
from .analytics import InsightFeedback as InsightFeedback
from .analytics import InsightFinding as InsightFinding
from .analytics import InsightKind as InsightKind
from .analytics import InsightMaintenance as InsightMaintenance
from .analytics import InsightResolution as InsightResolution
from .analytics import InsightSubscription as InsightSubscription
from .analytics import PrintTelemetrySummary as PrintTelemetrySummary
from .analytics import StatisticsDashboard as StatisticsDashboard
from .analytics import StatisticsOverview as StatisticsOverview
from .artifact_uploads import ArtifactUploadPart as ArtifactUploadPart
from .artifact_uploads import ArtifactUploadSession as ArtifactUploadSession
from .attempt_receipts import AttemptBackfill as AttemptBackfill
from .attempt_receipts import AttemptReceipt as AttemptReceipt
from .attempt_receipts import AttemptSettlement as AttemptSettlement
from .backups import (
    BackupDestinationResult as BackupDestinationResult,
)
from .backups import (
    BackupRetryAttempt as BackupRetryAttempt,
)
from .backups import (
    BackupRun as BackupRun,
)
from .backups import (
    GcItem as GcItem,
)
from .backups import (
    GcRun as GcRun,
)
from .base import (
    SQLModel as SQLModel,
)
from .bed_labels import BedLabelAccess as BedLabelAccess
from .bed_labels import BedPhotoAccess as BedPhotoAccess
from .bed_labels import PrinterBedLabel as PrinterBedLabel
from .cameras import PrinterCamera as PrinterCamera
from .cameras import PrinterCameraPermission as PrinterCameraPermission
from .capacity import CapacityAdmissionEvent as CapacityAdmissionEvent
from .capacity import CapacityLock as CapacityLock
from .capacity import CapacityReservation as CapacityReservation
from .capacity import StorageInventorySample as StorageInventorySample
from .captions import SubjectCaption as SubjectCaption
from .cost_lots import CostLot as CostLot
from .cost_lots import CostLotAttempt as CostLotAttempt
from .cost_lots import CostLotCommand as CostLotCommand
from .design_versions import DesignSourceHash as DesignSourceHash
from .design_versions import DesignVersion as DesignVersion
from .design_versions import DesignVersionOrigin as DesignVersionOrigin
from .design_versions import DesignVersionParent as DesignVersionParent
from .energy import EnergyBinding as EnergyBinding
from .energy import EnergyConnection as EnergyConnection
from .energy import EnergyCredential as EnergyCredential
from .energy import EnergyReading as EnergyReading
from .energy import EnergyWork as EnergyWork
from .energy_alerts import EnergyAlertCostReference as EnergyAlertCostReference
from .energy_alerts import EnergyAlertEpisode as EnergyAlertEpisode
from .energy_alerts import EnergyAlertRule as EnergyAlertRule
from .energy_alerts import EnergyIdleInterval as EnergyIdleInterval
from .energy_rollups import EnergyRetentionPosition as EnergyRetentionPosition
from .energy_rollups import EnergyRollup as EnergyRollup
from .energy_tariffs import EnergyTariff as EnergyTariff
from .expense_catalog import ExpenseCatalogCommand as ExpenseCatalogCommand
from .expense_catalog import ExpenseItem as ExpenseItem
from .expense_catalog import ExpensePeriod as ExpensePeriod
from .expense_catalog import ExpensePeriodLine as ExpensePeriodLine
from .expense_catalog import ExpenseVersion as ExpenseVersion
from .failure_alerts import FailureDetector as FailureDetector
from .failure_alerts import PrinterFailureSettings as PrinterFailureSettings
from .failure_alerts import PrintFailureAlert as PrintFailureAlert
from .failure_alerts import PrintFailureWatch as PrintFailureWatch
from .home import HomeLayout as HomeLayout
from .identity import (
    ApiKey as ApiKey,
)
from .identity import AuthAdmission as AuthAdmission
from .identity import (
    BrowserDevice as BrowserDevice,
)
from .identity import (
    BrowserPairingCode as BrowserPairingCode,
)
from .identity import (
    CollectionPermission as CollectionPermission,
)
from .identity import McpOAuthKind as McpOAuthKind
from .identity import McpOAuthRecord as McpOAuthRecord
from .identity import (
    PrinterPermission as PrinterPermission,
)
from .identity import (
    ProviderConnection as ProviderConnection,
)
from .identity import (
    ProviderOAuthState as ProviderOAuthState,
)
from .identity import (
    RefreshToken as RefreshToken,
)
from .identity import (
    ShareLink as ShareLink,
)
from .identity import User as User
from .identity import UserAvatar as UserAvatar
from .identity import WebSocketTicket as WebSocketTicket
from .inference import EmbeddingSpace as EmbeddingSpace
from .inference import IndexGeneration as IndexGeneration
from .inference import InferenceEndpoint as InferenceEndpoint
from .inference import PassageVector as PassageVector
from .inference import SearchGenerationLease as SearchGenerationLease
from .inference import SearchIndexFailure as SearchIndexFailure
from .ingestion import (
    CaptureUploadSlot as CaptureUploadSlot,
)
from .ingestion import (
    InboxItem as InboxItem,
)
from .ingestion import (
    InboxItemResult as InboxItemResult,
)
from .ingestion import IngestionEntry as IngestionEntry
from .ingestion import (
    IngestRequest as IngestRequest,
)
from .ingestion import (
    StagingLease as StagingLease,
)
from .ingestion_scratch import IngestionScratchWindow as IngestionScratchWindow
from .library import (
    ArtifactMaterialRequirement as ArtifactMaterialRequirement,
)
from .library import (
    Collection as Collection,
)
from .library import (
    CollectionTagLink as CollectionTagLink,
)
from .library import (
    Document as Document,
)
from .library import (
    File as File,
)
from .library import (
    FilePlate as FilePlate,
)
from .library import FilePlateMaterialRequirement as FilePlateMaterialRequirement
from .library import (
    FileTagLink as FileTagLink,
)
from .library import LibraryRevision as LibraryRevision
from .library import (
    Metadata as Metadata,
)
from .library import (
    Model as Model,
)
from .library import ModelCover as ModelCover
from .library import (
    ModelStar as ModelStar,
)
from .library import (
    ModelTagLink as ModelTagLink,
)
from .library import (
    MultipartModel as MultipartModel,
)
from .library import (
    MultipartModelChoice as MultipartModelChoice,
)
from .library import (
    MultipartModelStar as MultipartModelStar,
)
from .library import (
    MultipartModelTagLink as MultipartModelTagLink,
)
from .library import (
    MultipartPart as MultipartPart,
)
from .library import (
    PartGroup as PartGroup,
)
from .library import (
    PartOption as PartOption,
)
from .library import (
    SavedView as SavedView,
)
from .library import (
    Tag as Tag,
)
from .local_spools import LocalManufacturer as LocalManufacturer
from .local_spools import LocalSpool as LocalSpool
from .local_spools import LocalSpoolMovement as LocalSpoolMovement
from .local_spools import SpoolMovementKind as SpoolMovementKind
from .maintenance import MaintenanceCare as MaintenanceCare
from .maintenance import MaintenanceInterval as MaintenanceInterval
from .media import (
    ArtifactDerivative as ArtifactDerivative,
)
from .media import (
    DerivativeGroupRegeneration as DerivativeGroupRegeneration,
)
from .media import (
    DerivativeRegeneration as DerivativeRegeneration,
)
from .media import MeshFingerprintContinuation as MeshFingerprintContinuation
from .multipart_exports import MultipartExport as MultipartExport
from .notifications import (
    NotificationChannel as NotificationChannel,
)
from .notifications import (
    NotificationDelivery as NotificationDelivery,
)
from .octoprint_keys import OctoPrintKeyRequest as OctoPrintKeyRequest
from .print_photos import PrintPhoto as PrintPhoto
from .print_photos import PrintPhotoRequest as PrintPhotoRequest
from .print_reviews import AutomaticPromotion as AutomaticPromotion
from .print_reviews import PrintReview as PrintReview
from .printer_discovery import DetectorOutcome as DetectorOutcome
from .printer_discovery import DetectorReason as DetectorReason
from .printer_discovery import DiscoveredPrinter as DiscoveredPrinter
from .printer_discovery import DiscoveryCadence as DiscoveryCadence
from .printer_discovery import DiscoveryDetector as DiscoveryDetector
from .printer_discovery import DiscoveryRange as DiscoveryRange
from .printer_discovery import DiscoverySettings as DiscoverySettings
from .printer_discovery import ProbeMode as ProbeMode
from .printing import (
    FilamentProfile as FilamentProfile,
)
from .printing import (
    MultipartBuild as MultipartBuild,
)
from .printing import (
    MultipartBuildAttempt as MultipartBuildAttempt,
)
from .printing import (
    MultipartBuildConfirmation as MultipartBuildConfirmation,
)
from .printing import (
    MultipartBuildPart as MultipartBuildPart,
)
from .printing import (
    MultipartBuildPartPlan as MultipartBuildPartPlan,
)
from .printing import PricingTemplate as PricingTemplate
from .printing import (
    PrintBatch as PrintBatch,
)
from .printing import PrintDispatchFailure as PrintDispatchFailure
from .printing import PrintDispatchResolution as PrintDispatchResolution
from .printing import (
    Printer as Printer,
)
from .printing import (
    PrinterDispatchGrant as PrinterDispatchGrant,
)
from .printing import (
    PrinterDispatchLease as PrinterDispatchLease,
)
from .printing import (
    PrinterFile as PrinterFile,
)
from .printing import (
    PrinterHistorySync as PrinterHistorySync,
)
from .printing import (
    PrinterMaintenanceLog as PrinterMaintenanceLog,
)
from .printing import (
    PrinterMaintenanceWindow as PrinterMaintenanceWindow,
)
from .printing import (
    PrinterMaterialSlot as PrinterMaterialSlot,
)
from .printing import (
    PrinterObservation as PrinterObservation,
)
from .printing import (
    PrinterProfile as PrinterProfile,
)
from .printing import (
    PrinterTool as PrinterTool,
)
from .printing import (
    PrintFailure as PrintFailure,
)
from .printing import (
    PrintJob as PrintJob,
)
from .printing import (
    PrintJobFeedAssignment as PrintJobFeedAssignment,
)
from .printing import (
    PrintJobFeedChange as PrintJobFeedChange,
)
from .printing import (
    PrintJobSpool as PrintJobSpool,
)
from .printing import (
    PrintJobStartOption as PrintJobStartOption,
)
from .production_attempts import ProductionAttempt as ProductionAttempt
from .provenance import (
    ArtifactProvenanceLink as ArtifactProvenanceLink,
)
from .provenance import (
    ModelProvenanceField as ModelProvenanceField,
)
from .provenance import (
    ModelProvenanceSource as ModelProvenanceSource,
)
from .provenance import (
    ModelSourceCover as ModelSourceCover,
)
from .provenance import (
    ProvenanceCapture as ProvenanceCapture,
)
from .revision_projects import RevisionProject as RevisionProject
from .rustic import RusticRepository as RusticRepository
from .rustic import RusticSnapshot as RusticSnapshot
from .rustic import RusticTask as RusticTask
from .search import SearchDependency as SearchDependency
from .search import SearchLexicalPosting as SearchLexicalPosting
from .search import SearchLexicalState as SearchLexicalState
from .search import SearchLexicalTerm as SearchLexicalTerm
from .search import SearchPassage as SearchPassage
from .search import SearchProjectionRequest as SearchProjectionRequest
from .search import SearchReconciliationState as SearchReconciliationState
from .search_expansion import SearchExpansion as SearchExpansion
from .search_expansion import SearchExpansionTerm as SearchExpansionTerm
from .search_preferences import UserSearchPreferences as UserSearchPreferences
from .sharing import PrintRequest as PrintRequest
from .sharing import PrintRequestJob as PrintRequestJob
from .sharing import PrintRequestState as PrintRequestState
from .shipments import Shipment as Shipment
from .shipments import ShipmentClaim as ShipmentClaim
from .shipments import ShipmentCommand as ShipmentCommand
from .shipments import ShipmentRevision as ShipmentRevision
from .similarity import GeometryFingerprint as GeometryFingerprint
from .similarity import SimilarityCandidate as SimilarityCandidate
from .similarity import SimilarityCandidateObservation as SimilarityCandidateObservation
from .similarity import SimilarityEmptyVerification as SimilarityEmptyVerification
from .similarity import SimilarityPairOutcome as SimilarityPairOutcome
from .similarity import SimilarityReviewDecision as SimilarityReviewDecision
from .similarity import SimilarityRun as SimilarityRun
from .similarity import SimilarityRunPair as SimilarityRunPair
from .slicer_print_requests import SlicerPrintRequest as SlicerPrintRequest
from .slicer_print_requests import SlicerPrintState as SlicerPrintState
from .sources import (
    ArchiveIndexSkip as ArchiveIndexSkip,
)
from .sources import (
    ArchiveMember as ArchiveMember,
)
from .sources import (
    ExternalLibrary as ExternalLibrary,
)
from .sources import (
    ExternalLibraryCheckpoint as ExternalLibraryCheckpoint,
)
from .sources import (
    ExternalLibraryObservation as ExternalLibraryObservation,
)
from .sources import (
    ExternalLibraryTombstone as ExternalLibraryTombstone,
)
from .sources import (
    RemoteDiscoveryDirectory as RemoteDiscoveryDirectory,
)
from .sources import (
    RemoteDiscoveryEntry as RemoteDiscoveryEntry,
)
from .sources import (
    RemoteDiscoveryInventory as RemoteDiscoveryInventory,
)
from .sources import (
    SourceArchive as SourceArchive,
)
from .spool_consumption import SpoolConsumptionReceipt as SpoolConsumptionReceipt
from .spool_reservations import SpoolReservationAttempt as SpoolReservationAttempt
from .spool_reservations import SpoolReservationFence as SpoolReservationFence
from .spool_reservations import SpoolReservationPlan as SpoolReservationPlan
from .spool_reservations import SpoolReservationSettings as SpoolReservationSettings
from .spool_reservations import StockAttemptState as StockAttemptState
from .spool_reservations import StockReason as StockReason
from .storage import (
    OwnedStorageObject as OwnedStorageObject,
)
from .storage import (
    RestoreMarker as RestoreMarker,
)
from .storage import (
    StorageConnection as StorageConnection,
)
from .storage import (
    StorageDeleteIntent as StorageDeleteIntent,
)
from .storage import (
    StorageFailureDomainDeclaration as StorageFailureDomainDeclaration,
)
from .storage import StoragePublicationLocator as StoragePublicationLocator
from .telegram import BotLocale as BotLocale
from .telegram import TelegramAction as TelegramAction
from .telegram import TelegramBot as TelegramBot
from .telegram import TelegramBotProblem as TelegramBotProblem
from .telegram import TelegramButton as TelegramButton
from .telegram import TelegramChat as TelegramChat
from .telegram import TelegramChatKind as TelegramChatKind
from .telegram import TelegramOutcome as TelegramOutcome
from .telegram import TelegramPairing as TelegramPairing
from .telegram import TelegramPeriod as TelegramPeriod
from .telegram import TelegramTopic as TelegramTopic
from .telegram import TelegramView as TelegramView
from .timelapses import PrintTimelapse as PrintTimelapse
from .types import (
    SENTINEL_FILE_HASH as SENTINEL_FILE_HASH,
)
from .types import (
    SENTINEL_MODEL_HASH as SENTINEL_MODEL_HASH,
)
from .types import (
    SUFFIX_TO_FILE_TYPE as SUFFIX_TO_FILE_TYPE,
)
from .types import ApiKeyAccess as ApiKeyAccess
from .types import (
    ArchiveSkipReason as ArchiveSkipReason,
)
from .types import ArtifactUploadState as ArtifactUploadState
from .types import (
    CaptureProvider as CaptureProvider,
)
from .types import (
    CaptureUploadSlotState as CaptureUploadSlotState,
)
from .types import (
    CollectionRole as CollectionRole,
)
from .types import (
    CompatibilityPolicy as CompatibilityPolicy,
)
from .types import (
    DerivativeKind as DerivativeKind,
)
from .types import (
    DerivativeState as DerivativeState,
)
from .types import DispatchResolution as DispatchResolution
from .types import DocumentKind as DocumentKind
from .types import DocumentVisibility as DocumentVisibility
from .types import (
    ExternalLibraryArchiveMode as ExternalLibraryArchiveMode,
)
from .types import (
    ExternalLibraryCollectionMode as ExternalLibraryCollectionMode,
)
from .types import (
    ExternalLibraryScanStatus as ExternalLibraryScanStatus,
)
from .types import (
    ExternalLibraryWatchMode as ExternalLibraryWatchMode,
)
from .types import (
    FailureCategory as FailureCategory,
)
from .types import FeedChangeKind as FeedChangeKind
from .types import FeedHoldReason as FeedHoldReason
from .types import (
    FileRevisionStatus as FileRevisionStatus,
)
from .types import (
    FileType as FileType,
)
from .types import (
    GcRunState as GcRunState,
)
from .types import InboxGrouping as InboxGrouping
from .types import InboxImportIntent as InboxImportIntent
from .types import (
    InboxItemCompletion as InboxItemCompletion,
)
from .types import (
    InboxItemResultState as InboxItemResultState,
)
from .types import (
    InboxItemState as InboxItemState,
)
from .types import (
    InboxReviewReason as InboxReviewReason,
)
from .types import (
    InboxSourceKind as InboxSourceKind,
)
from .types import IngestionEntryState as IngestionEntryState
from .types import (
    IngestRequestKind as IngestRequestKind,
)
from .types import (
    JobKind as JobKind,
)
from .types import (
    JobPriority as JobPriority,
)
from .types import (
    JobState as JobState,
)
from .types import (
    LaneName as LaneName,
)
from .types import (
    LibrarySourceKind as LibrarySourceKind,
)
from .types import (
    MaterialPresenceBasis as MaterialPresenceBasis,
)
from .types import (
    MaterialSlotState as MaterialSlotState,
)
from .types import (
    MaterialSource as MaterialSource,
)
from .types import (
    NotificationDeliveryStatus as NotificationDeliveryStatus,
)
from .types import (
    NotificationEventType as NotificationEventType,
)
from .types import (
    NotificationFailure as NotificationFailure,
)
from .types import (
    NotificationTarget as NotificationTarget,
)
from .types import (
    OperatorGateState as OperatorGateState,
)
from .types import (
    PrinterProvider as PrinterProvider,
)
from .types import (
    PrinterRole as PrinterRole,
)
from .types import (
    PrinterStatus as PrinterStatus,
)
from .types import (
    PrintJobState as PrintJobState,
)
from .types import (
    PrintPhotoKind as PrintPhotoKind,
)
from .types import (
    PrintPhotoType as PrintPhotoType,
)
from .types import (
    PrintSpoolRole as PrintSpoolRole,
)
from .types import (
    PrintVerdict as PrintVerdict,
)
from .types import RestoreHoldReason as RestoreHoldReason
from .types import (
    RoutingStrategy as RoutingStrategy,
)
from .types import ScheduleHoldReason as ScheduleHoldReason
from .types import StartMode as StartMode
from .types import (
    StorageConnectionPurpose as StorageConnectionPurpose,
)
from .types import (
    StorageObjectState as StorageObjectState,
)
from .types import (
    VaultAuditFindingState as VaultAuditFindingState,
)
from .types import (
    VaultAuditMode as VaultAuditMode,
)
from .types import (
    VaultAuditRunState as VaultAuditRunState,
)
from .types import (
    VaultAuditSeverity as VaultAuditSeverity,
)
from .types import (
    WorkPriority as WorkPriority,
)
from .vault_migration import VaultGeneration as VaultGeneration
from .vault_migration import VaultMigrationObject as VaultMigrationObject
from .vault_migration import VaultMigrationRun as VaultMigrationRun
from .work import ACTIVE_JOB_STATES as ACTIVE_JOB_STATES
from .work import Job as Job
from .work import ReconcileCursor as ReconcileCursor
from .work import WorkExecutor as WorkExecutor
from .work import WorkFence as WorkFence
from .work import WorkLaneOverride as WorkLaneOverride
