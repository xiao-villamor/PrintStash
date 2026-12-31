/*
 * The part of a trash confirmation that names the Multipart Models losing a part.
 *
 * It says nothing when nothing depends on the selection. While it does not know, or
 * could not check, nothing can be confirmed: the reader would lose the warning. A
 * retry and the way out are always there.
 */
import "@testing-library/jest-dom/vitest";
import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { TrashConfirmModal } from "@/components/trash-impact";
import { json, renderApp, type RouteAnswer } from "@/test-support/render";

const IMPACT = "POST /api/v1/models/batch/trash-impact";

const NO_SETS = () => json({ multipart_models: [] });
const confirm = () => screen.getByRole("button", { name: "Delete" });

function show(answer: RouteAnswer) {
  const onConfirm = vi.fn<() => void>();
  const onClose = vi.fn<() => void>();
  const app = renderApp(
    <TrashConfirmModal
      open
      modelIds={[7]}
      title="Delete model?"
      description="It moves to trash."
      onConfirm={onConfirm}
      onClose={onClose}
    />,
    { routes: { [IMPACT]: answer } },
  );
  return { ...app, onConfirm, onClose };
}

describe("TrashConfirmModal", () => {
  it("names every set with the parts it keeps", async () => {
    const app = show(
      json({
        multipart_models: [
          {
            id: 1,
            name: "Box",
            part_count: 3,
            available_part_count: 3,
            remaining_part_count: 2,
          },
          {
            id: 2,
            name: "Desk",
            part_count: 2,
            available_part_count: 1,
            remaining_part_count: 0,
          },
        ],
      }),
    );

    const sets = await screen.findByRole("list", { name: "Used in 2 Multipart Models" });
    expect(sets).toHaveTextContent("Box3 of 3 parts available now, 2 afterwards");
    expect(sets).toHaveTextContent("Desk1 of 2 parts available now, 0 afterwards");
    expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toEqual({
      model_ids: [7],
      source_file_ids: [],
    });
  });

  it("says nothing when no set depends on it", async () => {
    show(json({ multipart_models: [] }));

    await waitFor(() =>
      expect(screen.queryByText("Checking which Multipart Models use this…")).toBeNull(),
    );

    expect(screen.queryByRole("list")).not.toBeInTheDocument();
  });

  it("waits for a late answer before it can be confirmed", async () => {
    const impact = Promise.withResolvers<Response>();
    const { onConfirm } = show(() => impact.promise);
    expect(await screen.findByText("Checking which Multipart Models use this…")).toBeVisible();

    await userEvent.click(confirm());

    expect(onConfirm).not.toHaveBeenCalled();
    impact.resolve(NO_SETS());
    await waitFor(() => expect(confirm()).toBeEnabled());
  });

  it.each([
    { failure: "a transient failure", status: 503, says: /Could not check/ },
    { failure: "a missing permission", status: 403, says: /don’t have permission/ },
  ])("stays closed to confirmation after $failure", async ({ status, says }) => {
    const { onClose } = show(() => json({ detail: "Secret set" }, status));

    expect(await screen.findByText(says)).toBeVisible();

    expect(confirm()).toBeDisabled();
    expect(screen.queryByText(/Secret set/)).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onClose).toHaveBeenCalledOnce();
  });

  it("can be confirmed once a retry answers", async () => {
    const answers = [json({ detail: "busy" }, 503), NO_SETS()];
    const { onConfirm } = show(() => answers.shift() ?? NO_SETS());
    await screen.findByText(/Could not check/);

    await userEvent.click(screen.getByRole("button", { name: "Retry" }));

    await waitFor(() => expect(confirm()).toBeEnabled());
    await userEvent.click(confirm());
    expect(onConfirm).toHaveBeenCalledOnce();
  });

  it("ignores the late answer of an abandoned check", async () => {
    const abandoned = Promise.withResolvers<Response>();
    const current = Promise.withResolvers<Response>();
    const checks = [abandoned, current];
    const { requestsWithMethod } = show(() => (checks.shift() ?? current).promise);
    await screen.findByText(/Checking/);
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(requestsWithMethod("POST")).toHaveLength(2));

    await act(async () => abandoned.resolve(NO_SETS()));

    expect(confirm()).toBeDisabled();
    current.resolve(NO_SETS());
    await waitFor(() => expect(confirm()).toBeEnabled());
  });
});
