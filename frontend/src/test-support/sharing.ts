/** Shared Collections and print requests, as the API answers them. */
import type {
  CollectionShareRead,
  PrintRequestRead,
  PublicPrintRequestRead,
  SharedCollectionRead,
  SharedModelRead,
  SharedModelSummary,
} from "@/types/sharing";

export function aSharedCollection(over: Partial<SharedCollectionRead> = {}): SharedCollectionRead {
  return {
    name: "Workshop gifts",
    readme: null,
    cover: null,
    allow_download: false,
    allow_requests: false,
    request_retention_days: 90,
    ...over,
  };
}

export function aSharedModelSummary(over: Partial<SharedModelSummary> = {}): SharedModelSummary {
  return { ref: "ref-hook", name: "Wall hook", has_thumbnail: false, ...over };
}

export function aSharedModel(over: Partial<SharedModelRead> = {}): SharedModelRead {
  return {
    ...aSharedModelSummary(),
    description: null,
    files: [],
    preview_look: "sky",
    ...over,
  };
}

export function aPublicPrintRequest(
  over: Partial<PublicPrintRequestRead> = {},
): PublicPrintRequestRead {
  return {
    model_name: "Wall hook",
    quantity: 3,
    material_wish: null,
    status: "received",
    decline_message: null,
    created_at: "2026-07-15T00:00:00Z",
    retention_days: 90,
    ...over,
  };
}

export function aPrintRequest(over: Partial<PrintRequestRead> = {}): PrintRequestRead {
  return {
    id: 5,
    model_id: 7,
    model_name: "Wall hook",
    collection_name: "Workshop gifts",
    requester_name: "Noa",
    contact: null,
    quantity: 3,
    material_wish: null,
    message: null,
    status: "received",
    decline_message: null,
    created_at: "2026-07-15T00:00:00Z",
    closed_at: null,
    jobs: [],
    ...over,
  };
}

export function aCollectionShare(over: Partial<CollectionShareRead> = {}): CollectionShareRead {
  return {
    id: 11,
    collection_id: 4,
    expires_at: "2026-08-15T00:00:00Z",
    include_descendants: true,
    allow_download: false,
    allow_requests: false,
    access_count: 2,
    created_at: "2026-07-15T00:00:00Z",
    is_active: true,
    ...over,
  };
}
