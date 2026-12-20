"""Public candidate projections for the review queue and comparison."""

from typing import Annotated, Literal, TypedDict

from printstash_core.mesh.similarity.verification import EvidenceClass
from pydantic import BaseModel, Field, NaiveDatetime, with_config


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
    created_at: NaiveDatetime
    updated_at: NaiveDatetime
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
    created_at: NaiveDatetime
    updated_at: NaiveDatetime
    reviewed_at: NaiveDatetime | None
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
