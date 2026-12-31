/*
 * What the Library says once an upload has made its Model.
 *
 * The view a person uploads from may not list the result: another folder, a filter
 * it does not match. Nothing moves them then. They are told, and opening the Model
 * carries the way back to the same folder and filters.
 */
import "@testing-library/jest-dom/vitest";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useLocation } from "@tanstack/react-router";
import { describe, expect, it } from "vitest";

import { useUploadOutcome } from "@/components/library-browser/use-upload-outcome";
import type { UploadedModelResult } from "@/lib/model-upload-result";
import { aLibrarySelectionPage, aModelListItem } from "@/test-support/factories";
import { json, renderApp, type RouteAnswer } from "@/test-support/render";

const VIEW = "/?c=doors&cid=3&tag=draft";

function Upload({ result }: { result: UploadedModelResult }) {
  const location = useLocation();
  const announce = useUploadOutcome(
    { collection: "doors", tag: ["draft"], direct: false, view: "all", sort: "name-asc" },
    VIEW,
  );
  return (
    <>
      <output aria-label="Location">{location.href}</output>
      <button type="button" onClick={() => void announce(result)}>
        Finish
      </button>
    </>
  );
}

async function finish(listed: RouteAnswer, result: UploadedModelResult) {
  const app = renderApp(<Upload result={result} />, {
    at: VIEW,
    routes: { "GET /api/v1/models/browse/selection": listed },
  });
  await userEvent.click(screen.getByRole("button", { name: "Finish" }));
  return app;
}

const holding = (...ids: number[]) =>
  json(aLibrarySelectionPage(ids.map((id) => aModelListItem({ id }))));

describe("useUploadOutcome", () => {
  it("says that the current view does not show a new Model", async () => {
    await finish(holding(1), { id: 9, created: true });

    expect(
      await screen.findByText("Created a new Model. This folder and its filters do not show it."),
    ).toBeVisible();
    expect(screen.getByLabelText("Location")).toHaveTextContent(VIEW);
  });

  it("opens it with the way back to the same view", async () => {
    await finish(holding(1), { id: 9, created: true });

    await userEvent.click(await screen.findByRole("button", { name: "Open Model" }));

    await waitFor(() =>
      expect(screen.getByLabelText("Location")).toHaveTextContent(
        `/models/9?${new URLSearchParams({ return: VIEW })}`,
      ),
    );
  });

  it("stays plain when the view lists it", async () => {
    await finish(holding(9), { id: 9, created: true });

    expect(await screen.findByText("Created a new Model.")).toBeVisible();
  });

  it("claims nothing about the view when it could not check", async () => {
    await finish(json({ detail: "broken" }, 500), { id: 9, created: true });

    expect(await screen.findByText("Created a new Model.")).toBeVisible();
  });

  it("names an existing Model as such", async () => {
    await finish(holding(9), { id: 9, created: false });

    expect(
      await screen.findByText("Saved to an existing Model. Open it to review files and revisions."),
    ).toBeVisible();
  });
});
