/** The wire decoder admits only the two documented preview cases. */
import { describe, expect, it } from "vitest";
import {
  coverImageKind,
  isModelPreviews,
  NO_PREVIEWS,
  previewArtifact,
  previewsInFlight,
  publishedViews,
  type ArtifactPreviews,
} from "../previews";

const published: ArtifactPreviews = {
  kind: "artifact",
  cover_camera: "unknown",
  file_id: 7,
  state: "ready",
  reason: null,
  published: {
    profile: "orbit",
    manifest_url: "/api/v1/models/1/previews/g",
    views: [{ id: "orbit-0", role: "orbit", url: "/api/v1/models/1/previews/g/orbit-0" }],
  },
};

describe("model previews", () => {
  it("decodes a mixed gallery with a separate full-size cover kind", () => {
    const previews: ArtifactPreviews = {
      ...published,
      cover_image_kind: "render",
      large_cover_image_kind: "photo",
      large_cover_url: "/cover",
      large_cover_thumbnail_url: "/thumbnail",
      large_cover_view: "orbit-0",
      archive_images: [
        { file_id: 9, url: "/plate", image_kind: "slicer_render", plate: 2 },
        { file_id: 10, url: "/photo", image_kind: "photo", plate: null },
      ],
      source_images: [
        {
          id: "source-1",
          role: "source",
          source_id: 1,
          position: 0,
          provider: "printables",
          url: "/provider-image",
        },
      ],
    };

    expect(isModelPreviews(previews)).toBe(true);
    expect(coverImageKind(previews, "thumbnail")).toBe("render");
    expect(coverImageKind(previews, "full")).toBe("photo");
    expect(coverImageKind(NO_PREVIEWS, "full")).toBe("render");
    expect(publishedViews(previews)).toEqual([
      { ...previews.source_images?.[0], image_kind: "photo" },
      ...publishedViews(published),
      { ...previews.archive_images?.[0], id: "archive-0", role: "archive" },
      { ...previews.archive_images?.[1], id: "archive-1", role: "archive" },
    ]);
  });

  it("exposes no views or Artifact for a Model without a mesh", () => {
    expect(publishedViews(NO_PREVIEWS)).toEqual([]);
    expect(previewArtifact(NO_PREVIEWS)).toBeNull();
    expect(previewsInFlight(NO_PREVIEWS)).toBe(false);
  });

  it("keeps a previous generation visible while a replacement runs", () => {
    const running = { ...published, state: "running" as const };
    expect(publishedViews(running)).toHaveLength(1);
    expect(previewsInFlight(running)).toBe(true);
    expect(previewArtifact(running)).toBe(7);
  });

  it.each(["disabled", "failed", "cancelled", "unsupported", "ready"] as const)(
    "stops following a settled %s set",
    (state) => expect(previewsInFlight({ ...published, state })).toBe(false),
  );

  it("accepts both documented cases", () => {
    expect(isModelPreviews(NO_PREVIEWS)).toBe(true);
    expect(isModelPreviews(published)).toBe(true);
    expect(isModelPreviews({ ...published, state: "pending", published: null })).toBe(true);
  });

  it("publishes planar views once their first generation is available", () => {
    const planar: ArtifactPreviews = {
      ...published,
      published: {
        profile: "planar",
        manifest_url: "/preview/manifest",
        cover_view: "face",
        views: [{ id: "face", role: "face", url: "/preview/face" }],
      },
    };

    expect(isModelPreviews(planar)).toBe(true);
    expect(publishedViews(planar)).toEqual(planar.published?.views);
    expect(publishedViews({ ...planar, state: "queued", published: null })).toEqual([]);
  });

  it.each([
    ["an unknown case", { kind: "other", cover_camera: "unknown" }],
    ["an invented cover camera", { ...NO_PREVIEWS, cover_camera: "orbit-0" }],
    ["an unknown state", { ...published, state: "done" }],
    ["a missing Artifact", { ...published, file_id: 0 }],
    ["a nonnumeric Artifact", { ...published, file_id: "7" }],
    ["an invalid reason", { ...published, reason: 7 }],
    ["an invalid cover kind", { ...NO_PREVIEWS, cover_image_kind: "archive" }],
    ["an invalid full-size cover kind", { ...NO_PREVIEWS, large_cover_image_kind: "archive" }],
    ["an invalid full-size cover URL", { ...NO_PREVIEWS, large_cover_url: null }],
    ["an invalid full-size thumbnail URL", { ...NO_PREVIEWS, large_cover_thumbnail_url: 7 }],
    ["an invalid full-size view", { ...NO_PREVIEWS, large_cover_view: "back" }],
    ["a non-array gallery", { ...NO_PREVIEWS, archive_images: {} }],
    [
      "a render in the archived gallery",
      {
        ...NO_PREVIEWS,
        archive_images: [{ image_kind: "render", file_id: 2, url: "/view", plate: null }],
      },
    ],
    [
      "an invalid plate position",
      {
        ...NO_PREVIEWS,
        archive_images: [{ image_kind: "photo", file_id: 2, url: "/view", plate: 0 }],
      },
    ],
    ["an empty publication", { ...published, published: { ...published.published!, views: [] } }],
    [
      "an unknown view",
      {
        ...published,
        published: { ...published.published!, views: [{ id: "side", role: "orbit", url: "/x" }] },
      },
    ],
    [
      "a negative source image position",
      {
        ...NO_PREVIEWS,
        source_images: [
          {
            id: "source-1",
            role: "source",
            source_id: 1,
            position: -1,
            provider: "thingiverse",
            url: "/image",
          },
        ],
      },
    ],
    ["null", null],
  ])("rejects %s", (_, value) =>
    // Malformed values reach the decoder as parsed HTTP JSON, never as typed data.
    expect(isModelPreviews(JSON.parse(JSON.stringify(value)))).toBe(false),
  );
});
