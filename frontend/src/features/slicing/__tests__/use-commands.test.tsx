/** A mounted project stages each local mesh once across plate submissions and refreshes dead leases. */
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { json, renderApp } from "@/test-support/render";
import { aSlice, sliceFile } from "@/test-support/slicing";
import type { ProjectSource, SliceInput, SliceStatus } from "@/types/slicing";
import { useCommands } from "../use-commands";

beforeEach(() => {
  vi.stubGlobal("scrollTo", () => {});
});
afterEach(() => vi.unstubAllGlobals());

const ready = aSlice();
const original = ready.plan.configuration;

function submitProject(count = 1, project?: ProjectSource) {
  const sources = Array.from({ length: count }, (_, n) => new File(["stl" + n], "clip.stl"));
  const submitted = vi.fn<(status: SliceStatus) => void>();
  const staged = vi.fn<() => Response>(() =>
    json(
      {
        token: crypto.randomUUID().replaceAll("-", ""),
        filename: "clip.stl",
        size_bytes: 4,
        sha256: "f".repeat(64),
      },
      201,
    ),
  );
  const checked = { plan: ready.plan, validation_token: "checked" };
  function Project() {
    const commands = useCommands(sliceFile, (name) => name, submitted, project);
    const objects = [
      ...original.objects,
      ...sources.map((_, n) => ({ ...original.objects[0], source: n + 1 })),
    ];
    return (
      <>
        <button
          disabled={!!commands.busy}
          onClick={() =>
            commands.submit(
              { ...original, objects, plate_number: submitted.mock.calls.length + 1 },
              sources,
              true,
            )
          }
        >
          Slice
        </button>
        {commands.state.kind === "error" && <p role="alert">{commands.state.message}</p>}
      </>
    );
  }
  const validation = "POST /api/v1/slicing/validate";
  const app = renderApp(<Project />, {
    routes: {
      "POST /api/v1/slicing/sources": staged,
      [validation]: json(checked),
      "POST /api/v1/slicing/requests": json(ready, 202),
    },
  });
  const submit = () => fireEvent.click(screen.getByRole("button", { name: "Slice" }));
  async function accept(expected: number) {
    submit();
    await waitFor(() => expect(submitted).toHaveBeenCalledTimes(expected));
    expect(screen.getByRole("button", { name: "Slice" })).toBeEnabled();
  }
  return { app, staged, sources, accept, submit, validation, checked };
}

describe("Local slicing sources", () => {
  it("binds an accepted project to the next submission", async () => {
    const project: ProjectSource = {
      format: "3mf",
      manifest_sha256: "f".repeat(64),
      parts: ["5".repeat(64)],
      acknowledged: true,
    };
    const { app, accept, staged } = submitProject(0, project);
    await accept(1);
    const [validation, request] = app
      .requestsWithMethod("POST")
      .map(({ body }) => JSON.parse(body));
    expect(validation.project).toEqual(project);
    expect(request.input).toEqual(validation);
    expect(staged).not.toHaveBeenCalled();
  });
  it("reuses eight distinct mesh receipts through a fifth plate", async () => {
    const { app, staged, accept } = submitProject(8);
    for (let n = 1; n <= 5; n++) await accept(n);
    const receipts = app
      .requests()
      .filter(({ url }) => url.endsWith("/validate"))
      .map(({ body }): SliceInput => JSON.parse(body));
    expect(receipts.map((r) => r.configuration.plate_number)).toEqual([1, 2, 3, 4, 5]);
    expect(new Set(receipts[0].extras.map((e) => e.token)).size).toBe(8);
    expect(receipts[4].extras).toEqual(receipts[0].extras);
    expect(staged).toHaveBeenCalledTimes(8);
  });
  it("stages a replacement file with the same name separately", async () => {
    const { sources, staged, accept } = submitProject(2);
    await accept(1);
    sources[1] = new File(["changed"], sources[1].name);
    await accept(2);
    expect(staged).toHaveBeenCalledTimes(3);
  });
  it("stages again on retry after expiration but keeps valid files for placement edits", async () => {
    const { app, staged, validation, checked, submit, accept } = submitProject();
    await accept(1);
    app.route({ [validation]: json({ detail: "slicing_invalid_plate" }, 422) });
    submit();
    expect(await screen.findByRole("alert")).toBeVisible();
    expect(staged).toHaveBeenCalledTimes(1);
    app.route({ [validation]: json({ detail: "slicing_expired" }, 410) });
    submit();
    expect(await screen.findByRole("alert")).toBeVisible();
    app.route({ [validation]: json(checked) });
    await accept(2);
    expect(staged).toHaveBeenCalledTimes(2);
  });
});
