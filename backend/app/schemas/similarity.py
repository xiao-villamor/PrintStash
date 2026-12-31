"""Public candidate projections for the review queue and comparison."""

from typing import Annotated, Literal, TypedDict

from printstash_core.mesh.similarity.verification import EvidenceClass
from pydantic import BaseModel, Field, with_config

from app.schemas.instants import StoredUtcInstant


class SimilarityModelRef(BaseModel):
    id: int
    name: str
    slug: str
    thumbnail_file_id: int | None


class SimilaritySource(BaseModel):
    file_id: int
    component_index: int
    surface_area: float | None
    volume: float | None
    face_count: int | None
    watertight: bool | None


class SimilarityPart(BaseModel):
    model_id: int
    quantity: int


TransformRow = Annotated[list[float], Field(min_length=4, max_length=4)]


# Persisted verification and composition records vary by algorithm version.
# Keep version-specific measurements and never fill omitted keys with null.
@with_config(extra="allow")
class SimilarityEvidence(TypedDict, total=False):
    evidence_class: EvidenceClass
    confidence: float
    exact_equivalence: bool
    scale_factor: float
    mirrored: bool
    mirror_ambiguous: bool
    transform: Annotated[list[TransformRow], Field(min_length=4, max_length=4)]
    sampled_hausdorff_mm: float
    sampled_chamfer_mm: float
    voxel_iou: float | None
    sample_points: int
    evaluation_seeds: list[int]
    tolerance_relative: float
    convergence_error: float
    unavailable: list[tuple[str, str]]
    contained_side: Literal["a", "b"]
    copies: int
    composition: list[SimilarityPart]
    unmatched_components: int


class SimilarityObservation(BaseModel):
    id: int
    candidate_id: int
    fingerprint_a_id: int | None
    fingerprint_b_id: int | None
    lineage_key: str
    input_hash_a: str
    input_hash_b: str
    kind: Literal["whole", "component_match"]
    contained_side: Literal["a", "b"] | None
    multiplicity_a: int
    multiplicity_b: int
    created_at: StoredUtcInstant
    updated_at: StoredUtcInstant
    evidence: SimilarityEvidence
    source_a: SimilaritySource | None
    source_b: SimilaritySource | None


class SimilarityCandidateRead(BaseModel):
    id: int
    model_a_id: int
    model_b_id: int
    model_a: SimilarityModelRef
    model_b: SimilarityModelRef
    algorithm_version: str
    run_id: int | None
    evidence_class: EvidenceClass
    confidence: float
    exact_equivalence: bool
    primary_lineage_key: str | None
    review_state: Literal["open", "confirmed", "rejected", "later"]
    resolution_kind: Literal["evidence_only", "multipart"] | None
    freshness: Literal["current", "stale"]
    stale_reason: Literal["source_changed_or_unavailable"] | None
    reviewer_id: int | None
    reconsidered_candidate_id: int | None
    version: int
    created_at: StoredUtcInstant
    updated_at: StoredUtcInstant
    reviewed_at: StoredUtcInstant | None
    summary: SimilarityEvidence
    allowed_actions: list[
        Literal["confirm_evidence", "create_multipart", "reject", "later", "reopen"]
    ]


class SimilarityCandidateDetail(SimilarityCandidateRead):
    observations: list[SimilarityObservation]
    observations_truncated: bool


class SimilarityCandidatePage(BaseModel):
    items: list[SimilarityCandidateRead]
    next_cursor: str | None


@with_config(extra="allow")
class SimilarityCounters(TypedDict, total=False):
    """Work counted so far. A phase that has not reported omits its counters."""

    ready: int
    partial: int
    unsupported: int
    failed: int
    cached: int
    stale: int
    artifacts_processed: int
    shortlisted: int
    skipped_by_budget: int
    candidates: int
    verified: int
    observations: int
    verification_cached: int
    verification_failed: int
    rejected_by_cloud: int
    implied_by_whole: int
    embedded: int
    embedding_cached: int
    embedding_stale: int
    embedding_failed: int


@with_config(extra="allow")
class SimilarityCheckpoint(TypedDict, total=False):
    """Run progress. Other keys are resume positions, not a stable contract."""

    embedding_failure_code: str


class SimilarityRunRead(BaseModel):
    id: int
    actor_id: int | None
    scope: Literal["library", "collections", "models", "sources"]
    scope_ids: list[int]
    algorithm_version: str
    state: Literal[
        "queued", "running", "cancelling", "cancelled", "completed", "failed"
    ]
    phase: Literal["fingerprint", "embeddings", "candidates"]
    checkpoint: SimilarityCheckpoint
    counters: SimilarityCounters
    cutoff: StoredUtcInstant
    cancel_requested: bool
    failure_code: str | None
    trigger: Literal["manual", "schedule", "ingest"]
    peak_rss_bytes: int | None
    created_at: StoredUtcInstant
    started_at: StoredUtcInstant | None
    finished_at: StoredUtcInstant | None


class SimilarityQueryResult(SimilarityCandidatePage):
    run: SimilarityRunRead


class SimilarityRunPage(BaseModel):
    items: list[SimilarityRunRead]
    next_cursor: int | None


class SimilaritySelectionRead(BaseModel):
    minimum_confidence: float
    class_overrides: dict[EvidenceClass, float]


class SimilaritySettingsRead(SimilaritySelectionRead):
    enabled: bool
    fingerprint_on_ingest: bool
    triangle_cap: int
    sample_points: int
    voxel_resolution: Literal[64]
    max_candidates: int
    page_size: int
    schedule_hours: int
    embeddings_enabled: bool


class SimilarityCapabilities(BaseModel):
    multipart_resolution: bool
    step: bool
    local_embeddings: bool
    text_to_shape: bool
    embedding_reason: str | None


class SimilarityStatusRead(BaseModel):
    """Installation state. Only an administrator receives ``settings``."""

    enabled: bool
    embeddings_enabled: bool
    algorithm_version: str
    capabilities: SimilarityCapabilities
    pending_fingerprints: int
    selection: SimilaritySelectionRead
    settings: SimilaritySettingsRead | None


class SimilaritySelectionPreview(BaseModel):
    """Reviewable pairs per class. A class without any pair is omitted."""

    total: int
    by_class: dict[EvidenceClass, int]


class SimilarityDecisionResult(BaseModel):
    decision_id: int
    resolution_kind: Literal["evidence_only", "multipart"] | None
    target_id: int | None
    candidate: SimilarityCandidateDetail


class SemanticNeighbor(BaseModel):
    model: SimilarityModelRef
    score: float
    evidence_kind: Literal["semantic"]


class SemanticNeighbors(BaseModel):
    items: list[SemanticNeighbor]
    evidence_kind: Literal["semantic"]
    space_id: int
    index_state: Literal["ready", "empty", "missing_model_vectors"]
    scanned: int
    truncated: bool
