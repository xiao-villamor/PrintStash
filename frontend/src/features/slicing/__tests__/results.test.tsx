/** A saved revision reports its source, and storage failures explain how to recover. */
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { formatMessage } from "@/lib/locale";
import { json, renderApp } from "@/test-support/render";
import { aSlice, sliceFile } from "@/test-support/slicing";
import type { SliceStatus } from "@/types/slicing";
import english from "../messages/en.json";
import { Notices, RevisionForm } from "../results";
import type { SliceText } from "../text";
import { useCommands } from "../use-commands";

const text: SliceText = (key, values) => formatMessage("en", english[key], values);

function RevisionActions({ status }: { status: SliceStatus }) {
  const commands = useCommands(sliceFile, text, vi.fn<() => void>());
  return (
    <>
      <Notices text={text} commands={commands} status={status} />
      <RevisionForm
        text={text}
        commands={commands}
        status={status}
        openRevisions={vi.fn<() => void>()}
      />
    </>
  );
}

describe("RevisionForm", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("translates known import notices among runner diagnostics", async () => {
    const draft = aSlice();
    draft.plan = { ...draft.plan, warnings: ["import_step", "import_step", "Overhang at 4 mm"] };
    renderApp(<RevisionActions status={draft} />);
    expect(await screen.findByText(/STEP solids/)).toBeVisible();
    expect(screen.getByText("Overhang at 4 mm")).toBeVisible();
  });

  it("explains insufficient storage on save", async () => {
    const user = userEvent.setup();
    renderApp(<RevisionActions status={aSlice()} />, {
      routes: {
        "POST /api/v1/slicing/requests/slice1/save": json(
          { detail: "storage_capacity_exceeded" },
          507,
        ),
      },
    });
    await user.click(await screen.findByRole("button", { name: "Save revision" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Free up space and retry.");
  });

  it("explains insufficient storage on a failed job", async () => {
    const status = aSlice({ stage: "failed", error: "storage_capacity_exceeded", result: null });
    renderApp(<RevisionActions status={status} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Free up space and retry.");
  });

  it("reports a saved revision without assuming test status", async () => {
    const status = aSlice({ stage: "saved", revision_file_id: 53 });
    renderApp(<RevisionActions status={status} />);
    expect(await screen.findByRole("status")).toHaveTextContent(
      "G-code saved to this design version.",
    );
    expect(screen.getByRole("button", { name: "View revisions" })).toBeVisible();
  });
});
