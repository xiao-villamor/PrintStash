/** Skipping an object is final: it is chosen by name, asked about, and shown as skipped. */
import "@testing-library/jest-dom/vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import type { CommandResult } from "@/components/printer-bed-surface";
import { SkipObject, SkippedObjects } from "@/features/printers/objects";
import { parseApiError } from "@/lib/errors";
import { aPrinter } from "@/test-support/factories";
import { json, renderApp } from "@/test-support/render";
import type { PrinterRead, PrinterSnapshot } from "@/types";
import type { PrintObject } from "@/types/printers";

const base = aPrinter({ id: 3 });
const klipper = {
  ...base,
  capabilities: { ...base.capabilities, controls: ["skip_object"] },
} satisfies PrinterRead;
const LIST = "GET /api/v1/printers/3/objects";
const SKIP = "POST /api/v1/printers/3/objects/skip";
const STARTED = "2026-04-01T09:00:00Z";

function part(name: string, over: Partial<PrintObject> = {}): PrintObject {
  return { name, center: [20, 40], skipped: false, printing: false, ...over };
}

function counting(count: number, skipped = 0): PrinterSnapshot {
  return { print_objects: { count, skipped } };
}

function show({
  objects = [part("CLIP_1", { printing: true }), part("CLIP_2"), part("CLIP_3")],
  routes = {},
  ...over
}: {
  objects?: PrintObject[];
  routes?: NonNullable<Parameters<typeof renderApp>[1]>["routes"];
  printer?: PrinterRead;
  snapshot?: PrinterSnapshot;
  printing?: boolean;
  disabled?: boolean;
} = {}) {
  async function run(command: () => Promise<void>, report: (result: CommandResult) => void) {
    try {
      await command();
      report({ kind: "success" });
    } catch (cause) {
      report({ kind: "error", error: parseApiError(cause) });
    }
  }
  return renderApp(
    <>
      <SkippedObjects snapshot={counting(9, 1)} />
      <SkipObject
        printer={klipper}
        snapshot={counting(3)}
        printing
        disabled={false}
        sending={false}
        run={(command, report) => void run(command, report)}
        {...over}
      />
    </>,
    {
      routes: {
        [LIST]: json({ filename: "plate.gcode", started_at: STARTED, objects }),
        [SKIP]: json({ ok: true }),
        ...routes,
      },
    },
  );
}

async function openList() {
  await userEvent.click(await screen.findByRole("button", { name: "Skip object" }));
  return within(await screen.findByRole("dialog", { name: "Skip an object" }));
}

async function choose(name: string) {
  const list = await openList();
  await userEvent.click(await list.findByRole("radio", { name: new RegExp(name) }));
  await userEvent.click(list.getByRole("button", { name: "Skip…" }));
  return within(await screen.findByRole("dialog", { name: `Skip “${name}”?` }));
}

describe("SkipObject", () => {
  it("sends the chosen object with the print it was seen in", async () => {
    const { requestsWithMethod } = show();
    const question = await choose("CLIP_2");
    expect(question.getByText(/This cannot be undone\./)).toBeVisible();
    expect(requestsWithMethod("POST")).toEqual([]);
    await userEvent.click(question.getByRole("button", { name: "Skip object" }));
    await waitFor(() =>
      expect(requestsWithMethod("POST")).toEqual([
        expect.objectContaining({
          url: "/api/v1/printers/3/objects/skip",
          body: JSON.stringify({
            name: "CLIP_2",
            filename: "plate.gcode",
            started_at: STARTED,
          }),
        }),
      ]),
    );
  });

  it("sends nothing when the person thinks better of it", async () => {
    const { requestsWithMethod } = show();
    const question = await choose("CLIP_2");
    await userEvent.click(question.getByRole("button", { name: "Cancel" }));
    expect(await screen.findByRole("dialog", { name: "Skip an object" })).toBeVisible();
    expect(requestsWithMethod("POST")).toEqual([]);
  });

  it("shows the place of each object with its state", async () => {
    show({
      objects: [
        part("CLIP_1", { printing: true }),
        part("CLIP_2", { skipped: true }),
        part("CLIP_3", { center: null }),
        part("CLIP_4"),
      ],
    });
    const list = await openList();
    expect(
      await list.findByRole("radio", { name: "CLIP_1 Printing now X 20 · Y 40 mm" }),
    ).toBeEnabled();
    expect(list.getByRole("radio", { name: "CLIP_2 Skipped X 20 · Y 40 mm" })).toBeDisabled();
    expect(list.getByRole("radio", { name: "CLIP_3" })).toBeEnabled();
  });

  it("asks for a choice before it can skip", async () => {
    show();
    const list = await openList();
    await list.findByRole("radio", { name: /CLIP_1/ });
    expect(list.getByRole("button", { name: "Skip…" })).toBeDisabled();
  });

  it("points to cancelling instead of skipping the last object", async () => {
    show({ objects: [part("CLIP_1", { skipped: true }), part("CLIP_2")] });
    const list = await openList();
    expect(await list.findByRole("radio", { name: /CLIP_2/ })).toBeDisabled();
    expect(list.getByText("Only one object is left. To stop it, cancel the print.")).toBeVisible();
  });

  it("says that the object was skipped until the next choice", async () => {
    show();
    const question = await choose("CLIP_2");
    await userEvent.click(question.getByRole("button", { name: "Skip object" }));
    const list = within(await screen.findByRole("dialog", { name: "Skip an object" }));
    expect(list.getByRole("status")).toHaveTextContent("Object skipped");
    await userEvent.click(list.getByRole("radio", { name: /CLIP_3/ }));
    expect(list.queryByText("Object skipped")).not.toBeInTheDocument();
  });

  it("says that the printer did not confirm the skip", async () => {
    show({ routes: { [SKIP]: json({ detail: "printer_command_outcome_unknown" }, 502) } });
    const question = await choose("CLIP_2");
    await userEvent.click(question.getByRole("button", { name: "Skip object" }));
    const list = within(await screen.findByRole("dialog", { name: "Skip an object" }));
    expect(
      await list.findByText(
        "The printer did not confirm the command. Check the printer before you try again.",
      ),
    ).toBeVisible();
    expect(list.queryByText("Object skipped")).not.toBeInTheDocument();
  });

  it.each([
    [
      "print_object_skip_unproven",
      "An earlier skip is not confirmed yet, so this may be the last object. Wait for the printer.",
    ],
    ["print_object_name_unsafe", "PrintStash cannot send this object’s name to the printer."],
  ])("explains the refusal %s", async (detail, message) => {
    show({ routes: { [SKIP]: json({ detail }, 409) } });
    const question = await choose("CLIP_2");
    await userEvent.click(question.getByRole("button", { name: "Skip object" }));
    const list = within(await screen.findByRole("dialog", { name: "Skip an object" }));
    expect(await list.findByText(message)).toBeVisible();
  });

  it("says that it is reading while the printer answers", async () => {
    show({ routes: { [LIST]: () => new Promise<Response>(() => {}) } });
    const list = await openList();
    expect(list.getByRole("status")).toHaveTextContent("Reading the objects from the printer…");
  });

  it("offers another read when the list does not arrive", async () => {
    show({ routes: { [LIST]: json({ detail: "printer_not_printing" }, 409) } });
    const list = await openList();
    expect(await list.findByText("The printer is not printing now.")).toBeVisible();
    expect(list.getByRole("button", { name: "Retry" })).toBeEnabled();
  });

  it("says that the print has no objects", async () => {
    show({ objects: [] });
    const list = await openList();
    expect(await list.findByText("The printer lists no objects for this print.")).toBeVisible();
  });

  it.each([
    ["a print of one object", { snapshot: counting(1) }],
    ["a print without objects", { snapshot: {} }],
    ["an idle printer", { printing: false }],
    ["a printer that cannot skip", { printer: base }],
  ])("is not offered for %s", async (_name, over) => {
    show(over);
    await screen.findByText("1 of 9 objects skipped");
    expect(screen.queryByRole("button", { name: "Skip object" })).not.toBeInTheDocument();
  });

  it("stays closed to someone who may not control the printer", async () => {
    show({ disabled: true });
    expect(await screen.findByRole("button", { name: "Skip object" })).toBeDisabled();
  });
});

describe("SkippedObjects", () => {
  it("counts the objects left out of the print", async () => {
    renderApp(<SkippedObjects snapshot={counting(60, 2)} />);
    expect(await screen.findByText("2 of 60 objects skipped")).toBeVisible();
  });
});
