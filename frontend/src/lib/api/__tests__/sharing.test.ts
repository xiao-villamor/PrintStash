/**
 * Shared Collections and print requests on the wire.
 *
 * The visitor half carries its authorisation in the path, so it must never send
 * the owner's session along. The owner half must reach the routes that check it.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { getPrintRequestSummary } from "@/lib/api/print-request-summary";
import {
  acceptPrintRequest,
  createCollectionShare,
  declinePrintRequest,
  getPrintRequest,
  getPublicPrintRequest,
  getSharedCollection,
  getSharedCollectionModel,
  linkPrintRequestJobs,
  listCollectionShares,
  listPrintRequests,
  listSharedModels,
  markPrintRequestReady,
  revokeCollectionShare,
  sendPrintRequest,
  sharedCollectionDownloadUrl,
  sharedCollectionMeshUrl,
  sharedCollectionStlUrl,
  sharedModelThumbnailUrl,
} from "@/lib/api/sharing";
import { expectRequest, fetchMock, lastBody, lastCall, respondWith } from "./_wire";

const REQUEST = {
  request_key: "0".repeat(32),
  name: "Noa",
  contact: null,
  quantity: 2,
  material_wish: null,
  message: null,
};

const FILE = {
  ref: "f/1",
  original_filename: "hook.stl",
  file_type: "stl",
  size_bytes: 10,
  bbox_x_mm: null,
  bbox_y_mm: null,
  bbox_z_mm: null,
  triangle_count: null,
} as const;

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
  fetchMock.mockReset();
  window.localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("what a visitor reads", () => {
  it.each([
    ["the collection", () => getSharedCollection("t/k"), "/api/v1/shared-collections/t%2Fk"],
    [
      "a Model",
      () => getSharedCollectionModel("tok", "m/1"),
      "/api/v1/shared-collections/tok/models/m%2F1",
    ],
    [
      "the first page",
      () => listSharedModels("tok", { search: "", cursor: undefined }),
      "/api/v1/shared-collections/tok/models?limit=48",
    ],
    [
      "a later page of a search",
      () => listSharedModels("tok", { search: "wall hook", cursor: "c1" }),
      "/api/v1/shared-collections/tok/models?limit=48&q=wall+hook&cursor=c1",
    ],
    ["a request", () => getPublicPrintRequest("s/t"), "/api/v1/print-request-status/s%2Ft"],
  ])("asks for %s without the session", async (_name, read, url) => {
    respondWith({});
    await read();
    expectRequest(url);
    expect(lastCall().init).toMatchObject({ credentials: "omit" });
  });

  it("sends a request without the session", async () => {
    respondWith({ token: "s", url: "/share/request/s" }, 201);
    await sendPrintRequest("tok", "m1", REQUEST);
    expectRequest("/api/v1/shared-collections/tok/models/m1/requests", "POST");
    expect(lastCall().init).toMatchObject({ credentials: "omit" });
    expect(lastBody()).toEqual(REQUEST);
  });

  it.each([
    [
      "thumbnail",
      sharedModelThumbnailUrl("tok", "m1"),
      "/api/v1/shared-collections/tok/models/m1/thumbnail",
    ],
    [
      "mesh source",
      sharedCollectionStlUrl("tok", "f/1"),
      "/api/v1/shared-collections/tok/files/f%2F1/stl",
    ],
    [
      "download",
      sharedCollectionDownloadUrl("tok", "f/1"),
      "/api/v1/shared-collections/tok/files/f%2F1/download",
    ],
    [
      "compact mesh",
      sharedCollectionMeshUrl("tok", { ...FILE, viewer_mesh_version: "a b" }),
      "/api/v1/shared-collections/tok/files/f%2F1/viewer-mesh?v=a%20b",
    ],
    [
      "missing compact mesh",
      sharedCollectionMeshUrl("tok", { ...FILE, viewer_mesh_version: null }),
      null,
    ],
  ])("addresses the %s through the link", (_name, url, expected) => {
    expect(url).toBe(expected);
  });
});

describe("what the owner manages", () => {
  const share = {
    expires_in_days: 7,
    include_descendants: true,
    allow_download: false,
    allow_requests: true,
  };

  it.each([
    ["GET", "/api/v1/collections/4/shares", () => listCollectionShares(4)],
    ["POST", "/api/v1/collections/4/shares", () => createCollectionShare(4, share)],
    ["DELETE", "/api/v1/collections/4/shares/11", () => revokeCollectionShare(4, 11)],
    ["GET", "/api/v1/print-requests/summary", () => getPrintRequestSummary()],
    [
      "GET",
      "/api/v1/print-requests",
      () => listPrintRequests({ status: null, beforeId: undefined }),
    ],
    [
      "GET",
      "/api/v1/print-requests?status=ready&before_id=9",
      () => listPrintRequests({ status: "ready", beforeId: 9 }),
    ],
    ["GET", "/api/v1/print-requests/5", () => getPrintRequest(5)],
    ["POST", "/api/v1/print-requests/5/accept", () => acceptPrintRequest(5)],
    ["POST", "/api/v1/print-requests/5/ready", () => markPrintRequestReady(5)],
  ])("%s %s", async (method, url, call) => {
    respondWith({});
    await call();
    expectRequest(url, method);
  });

  it("sends the reason with a refusal", async () => {
    respondWith({});
    await declinePrintRequest(5, "Too big");
    expectRequest("/api/v1/print-requests/5/decline", "POST");
    expect(lastBody()).toEqual({ message: "Too big" });
  });

  it("names the jobs that answer a request", async () => {
    respondWith({});
    await linkPrintRequestJobs(5, [31, 32]);
    expectRequest("/api/v1/print-requests/5/jobs", "POST");
    expect(lastBody()).toEqual({ job_ids: [31, 32] });
  });
});
