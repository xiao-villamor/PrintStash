/** A compact 3MF download waits for preparation and reports refusals by cause. */
// @vitest-environment node
import { describe, expect, it, vi } from "vitest";
import type { getDerivedBlob, saveBlob } from "@/lib/api/request";
import { ApiError } from "@/lib/errors";
import { canonical3mfFilename, downloadCanonical3mf } from "../canonical-3mf";

const blob = new Blob(["PK"]);

function setup(...answers: (Awaited<ReturnType<typeof getDerivedBlob>> | Error)[]) {
  const fetch = vi.fn<typeof getDerivedBlob>();
  for (const answer of answers) {
    if (answer instanceof Error) fetch.mockRejectedValueOnce(answer);
    else fetch.mockResolvedValueOnce(answer);
  }
  const save = vi.fn<typeof saveBlob>();
  const wait = vi.fn<(ms: number) => Promise<void>>().mockResolvedValue();
  return { fetch, save, wait };
}

describe("canonical3mfFilename", () => {
  it("replaces the source extension with .3mf", () => {
    expect(canonical3mfFilename("bracket v2.stl")).toBe("bracket v2.3mf");
  });

  it("keeps a name without an extension whole", () => {
    expect(canonical3mfFilename(".hidden")).toBe(".hidden.3mf");
  });
});

describe("downloadCanonical3mf", () => {
  it("saves the package under the source name once it is ready", async () => {
    const io = setup({ ready: true, blob });

    const outcome = await downloadCanonical3mf(7, "bracket.stl", io);

    expect(outcome).toEqual({ saved: true });
    expect(io.fetch).toHaveBeenCalledWith("/api/v1/files/7/canonical-3mf");
    expect(io.save).toHaveBeenCalledWith(blob, "bracket.3mf");
  });

  it("polls every second while the server prepares it", async () => {
    const io = setup({ ready: false }, { ready: false }, { ready: true, blob });

    await downloadCanonical3mf(7, "bracket.stl", io);

    expect(io.fetch).toHaveBeenCalledTimes(3);
    expect(io.wait.mock.calls).toEqual([[1000], [1000]]);
  });

  it("reports a refused package by its cause without saving", async () => {
    const io = setup(new ApiError(422, "invalid_source", "invalid_source"));

    const outcome = await downloadCanonical3mf(7, "bracket.stl", io);

    expect(outcome).toEqual({
      saved: false,
      message: expect.stringMatching(/couldn't read this file/),
    });
    expect(io.save).not.toHaveBeenCalled();
  });

  it("rethrows an error that is not a refusal", async () => {
    const unavailable = new ApiError(501, "canonical_3mf_unavailable", "");
    const io = setup(unavailable);

    await expect(downloadCanonical3mf(7, "bracket.stl", io)).rejects.toBe(unavailable);
  });

  it("stops waiting after fifteen minutes of preparation", async () => {
    const io = setup();
    io.fetch.mockResolvedValue({ ready: false });

    const outcome = await downloadCanonical3mf(7, "bracket.stl", io);

    expect(io.fetch).toHaveBeenCalledTimes(900);
    expect(outcome).toEqual({
      saved: false,
      message: "The compact 3MF is still being prepared. Try again in a few minutes.",
    });
  });
});
