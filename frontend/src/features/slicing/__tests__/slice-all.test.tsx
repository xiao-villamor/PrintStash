/** A user starts one ordered sequence in the current editor; only a reviewed draft can advance it. */
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { retirePrivateSessionScope } from "@/lib/auth-store";
import { setEventSocketFactory } from "@/lib/events";
import { useSearchParams } from "@/lib/navigation";
import { boxSoup } from "@/test-support/meshes";
import {
  aSlice,
  sliceCatalog,
  sliceEngine,
  sliceFile,
  sliceModel,
  sliceProfile,
} from "@/test-support/slicing";
import { json, renderApp, type RouteTable } from "@/test-support/render";
import type { SliceInput, SliceRequest, SliceStatus, SlicingEngine } from "@/types/slicing";
import { atPose, origin } from "../placement";
import { catalogOptions } from "../queries";
import SlicingWorkspace from "../workspace";

const root = "/api/v1/slicing";
const validate = "POST " + root + "/validate";
const submission = "POST " + root + "/requests";
const firstStatus = "GET " + root + "/requests/draft1";
const cancel = "POST " + root + "/requests/draft1/cancel";
const source = { name: "Panel.stl", positions: boxSoup([-6, -5, 0], [6, 5, 8]), file: null };
const browser: SlicingEngine = {
  ...sliceEngine,
  id: "browser",
  name: "Muon3D",
  execution: "browser",
  provider_sha256: "d".repeat(64),
};
const browserProfile = { ...sliceProfile, id: "bbl-x1c-0.4" };
const plate = (number: number, x = number * 4) => ({
  number,
  items: [atPose(source, { ...origin, x })],
});
const button = (name: string) => screen.getByRole("button", { name });
const tab = (n: number) => screen.getByRole("tab", { name: "Plate " + n });
const items = () => screen.getByRole("menuitem", { name: "Slice all" });
const readRequest = (init?: RequestInit): SliceRequest => JSON.parse(String(init?.body));
const readInput = (init?: RequestInit): SliceInput => JSON.parse(String(init?.body));

function Address() {
  const id = useSearchParams().get("sliceId");
  return <output aria-label="Slice address">{id}</output>;
}
function restored() {
  const status = aSlice({ id: "old", stage: "cancelled", result: null });
  const config = status.plan.configuration;
  config.other_plates = [{ number: 3, objects: config.objects, settings: { ...config.settings } }];
  return status;
}
function workspace({
  plates = [plate(1), plate(3)],
  routes = {},
  replay,
  local = false,
}: {
  plates?: ReturnType<typeof plate>[];
  routes?: RouteTable;
  replay?: SliceStatus;
  local?: boolean;
} = {}) {
  const engine = local ? browser : sliceEngine;
  const profile = local ? browserProfile : sliceProfile;
  const catalog = local ? { ...sliceCatalog, profiles: [profile] } : sliceCatalog;
  const sent: SliceRequest[] = [];
  const deliveries: FormData[] = [];
  const plan = (input: SliceInput) => ({ ...aSlice().plan, ...input, engine, profile });
  function draft(number: number, stage: SliceStatus["stage"] = "completed"): SliceStatus {
    const data = sent.findLast((request) => request.input.configuration.plate_number === number);
    if (!data) throw Error("No submitted plate " + number);
    const base = aSlice();
    return {
      ...base,
      plan: plan(data.input),
      id: "draft" + number,
      stage,
      job_id: "job" + number,
      result:
        stage === "completed" || stage === "saved"
          ? { ...base.result!, layers: number * 100 }
          : null,
      revision_file_id: stage === "saved" ? 55 : null,
      error: stage === "failed" ? "slicing_failed" : null,
    };
  }
  function submit(request: SliceRequest) {
    sent.push(request);
    return json(draft(request.input.configuration.plate_number, "queued"), 202);
  }
  const view = renderApp(
    <>
      <SlicingWorkspace model={sliceModel} />
      <Address />
    </>,
    {
      at: "/models/1?slice=1&artifact=9" + (replay ? "&sliceId=" + replay.id : ""),
      seed: [[["slicing", "plate", sliceFile.id, sliceFile.sha256, replay?.id ?? null], plates]],
      routes: {
        ["GET " + root + "/engines"]: json({ enabled: true, engines: [engine] }),
        ["GET " + root + "/profiles"]: json(catalog),
        ["GET " + root + "/requests/old"]: json(replay ?? null),
        [validate]: (_, init) => {
          const input = readInput(init);
          return json({
            plan: plan(input),
            validation_token: "valid-" + input.configuration.plate_number,
          });
        },
        [submission]: (_, init) => submit(readRequest(init)),
        ["POST " + root + "/browser/requests"]: (_, init) => {
          const form = init?.body;
          if (!(form instanceof FormData)) throw new Error("Missing browser delivery");
          deliveries.push(form);
          return submit(JSON.parse(String(form.get("delivery"))).submission);
        },
        ["GET " + root + "/requests/draft"]: (url) => {
          if (url.endsWith("/gcode")) return json({ detail: "slicing_expired" }, 410);
          return json(draft(Number(url.split("draft")[1])));
        },
        ...routes,
      },
    },
  );
  const validations = () =>
    view
      .requestsWithMethod("POST")
      .filter((r) => r.url === root + "/validate")
      .map((r) => readInput({ body: r.body }).configuration.plate_number);
  const numbers = () => sent.map(({ input }) => input.configuration.plate_number);
  return { view, sent, deliveries, draft, submit, plan, validations, numbers };
}

beforeEach(() => {
  vi.stubGlobal("scrollTo", () => {});
  window.localStorage.removeItem("printstash.slicing.detail");
  setEventSocketFactory(async () => ({
    onopen: null,
    onclose: null,
    onmessage: null,
    send() {},
    close() {},
  }));
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

async function options() {
  await userEvent.click(await screen.findByRole("button", { name: "Slicing options" }));
  return items();
}
async function start() {
  const item = await options();
  expect(item).toBeEnabled();
  await userEvent.click(item);
}
const preview = (n: number) => screen.findByText(n * 100 + " layers", {}, { timeout: 5000 });

describe("Slice all", () => {
  it("keeps one plate on the ordinary slice action", async () => {
    const { numbers } = workspace({ plates: [plate(1)] });
    await userEvent.click(await screen.findByRole("button", { name: "Slice plate" }));
    expect(screen.queryByRole("button", { name: "Slicing options" })).toBeNull();
    expect(await preview(1)).toBeVisible();
    expect(numbers()).toEqual([1]);
  });
  it("waits for the matching result before slicing the next plate", async () => {
    const first = Promise.withResolvers<Response>();
    const { sent, numbers, draft, validations, view } = workspace({
      plates: [plate(1), plate(3), plate(7)],
      routes: { [firstStatus]: () => first.promise },
    });
    try {
      await userEvent.click(await screen.findByRole("tab", { name: "Plate 3" }));
      fireEvent.change(screen.getByLabelText("Wall loops"), { target: { value: "4" } });
      await userEvent.click(tab(7));
      await start();
      await screen.findByText("Queued for slicing");
      expect(screen.getByText("Plate 1 · 1 of 3")).toBeVisible();
      expect(screen.getByText(/Keep this tab open/)).toBeVisible();
      expect(tab(3)).toBeDisabled();
      expect(button("Add plate")).toBeDisabled();
      expect(button("Slice history")).toBeDisabled();
      fireEvent.keyDown(document.body, { key: "r", ctrlKey: true });
      expect(validations()).toEqual([1]);
      first.resolve(json(draft(1)));
      await preview(7);
      expect(numbers()).toEqual([1, 3, 7]);
      expect(validations()).toEqual([1, 3, 7]);
      expect(sent.map((r) => r.validation_token)).toEqual(["valid-1", "valid-3", "valid-7"]);
      expect(new Set(sent.map((r) => r.idempotency_key)).size).toBe(3);
      expect(sent.map((r) => r.input.configuration.settings.wall_loops)).toEqual([2, 4, 2]);
      expect(sent[2].input.configuration.other_plates.map((p) => p.number)).toEqual([1, 3]);
      expect(view.requestsWithMethod("POST")).toHaveLength(6);
    } finally {
      first.resolve(json(null));
    }
  });
  it("keeps the running sequence when engine discovery order changes", async () => {
    const first = Promise.withResolvers<Response>();
    const { view, draft, sent, validations } = workspace({
      routes: { [firstStatus]: () => first.promise },
    });
    try {
      await start();
      await screen.findByText("Queued for slicing");
      act(() =>
        view.client.setQueryData(["slicing", "engines"], {
          enabled: true,
          engines: [browser, sliceEngine],
        }),
      );
      expect(await screen.findByLabelText("Engine")).toHaveValue("orca");
      expect(button("Cancel all")).toBeEnabled();
      first.resolve(json(draft(1)));
      await preview(3);
      expect(validations()).toEqual([1, 3]);
      expect(sent.map((v) => v.input.configuration.engine_id)).toEqual(["orca", "orca"]);
    } finally {
      first.resolve(json(null));
    }
  });
  it("opens each completed draft from the plate tabs", async () => {
    const { view, draft } = workspace();
    await start();
    await preview(3);
    await userEvent.click(tab(1));
    expect(await preview(1)).toBeVisible();
    expect(screen.getByLabelText("Slice address")).toHaveTextContent("draft1");
    view.route({
      ["POST " + root + "/requests/draft1/save"]: () => json(draft(1, "saved")),
      [firstStatus]: () => json(draft(1, "saved")),
    });
    await userEvent.click(button("Save revision"));
    await screen.findByText("G-code saved to this design version.");
    await userEvent.click(tab(3));
    await preview(3);
    expect(screen.getByLabelText("Slice address")).toHaveTextContent("draft3");
    expect(button("Save revision")).toBeEnabled();
    expect(
      view
        .requestsWithMethod("POST")
        .filter((r) => r.url.endsWith("/save"))
        .map((r) => r.url),
    ).toEqual([root + "/requests/draft1/save"]);
  });
  it("refuses to queue an invalid sibling before any upload", async () => {
    const { view } = workspace({ plates: [plate(1), plate(3, 200)] });
    expect(await options()).toBeDisabled();
    expect(screen.getByText(/Plate 3.*build volume/)).toBeVisible();
    expect(tab(1)).toHaveAttribute("aria-selected", "true");
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
  });
  it("checks the inactive plate’s support filament against the palette", async () => {
    const replay = restored();
    replay.plan.profile = { ...sliceProfile, expert_defaults: { support_filament: 0 } };
    const settings = replay.plan.configuration.other_plates[0].settings;
    settings.enable_support = true;
    settings.expert = { support_filament: 2 };
    const { view } = workspace({ replay });
    expect(await options()).toBeDisabled();
    expect(screen.getByText(/Plate 3.*Expert/)).toBeVisible();
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
  });
  it("reports the incompatible sibling setting", async () => {
    const replay = restored();
    replay.plan.configuration.other_plates[0].settings.wall_loops = 9;
    const { view } = workspace({ replay });
    expect(await options()).toBeDisabled();
    expect(screen.getByText(/Plate 3.*Wall loops/)).toBeVisible();
    expect(view.requestsWithMethod("POST")).toHaveLength(0);
  });
});

describe("An interrupted sequence", () => {
  it("stops at a rejected validation without dropping finished previews", async () => {
    const { view, validations, plan } = workspace({ plates: [plate(1), plate(3), plate(7)] });
    let rejected = false;
    view.route({
      [validate]: (_, init) => {
        const input = readInput(init);
        if (input.configuration.plate_number === 3 && !rejected) {
          rejected = true;
          return json({ detail: "slicing_invalid_plate" }, 422);
        }
        return json({ plan: plan(input), validation_token: "valid" });
      },
    });
    await start();
    await screen.findByRole("alert");
    expect(tab(3)).toHaveAttribute("aria-selected", "true");
    expect(validations()).toEqual([1, 3]);
    await userEvent.click(button("Slice plate"));
    await preview(3);
    expect(validations()).toEqual([1, 3, 3]);
    await userEvent.click(tab(1));
    expect(await preview(1)).toBeVisible();
  });
  it("leaves the remaining plates untouched after a failed job", async () => {
    const { draft, view, validations } = workspace();
    view.route({ [firstStatus]: () => json(draft(1, "failed")) });
    await start();
    await screen.findByText("Slicing failed");
    expect(tab(1)).toHaveAttribute("aria-selected", "true");
    await waitFor(() => expect(button("Slice plate")).toBeEnabled());
    expect(validations()).toEqual([1]);
  });
  it("blocks a final preview for a different plate", async () => {
    const { view, draft, validations } = workspace();
    view.route({
      [firstStatus]: () => {
        const wrong = draft(1);
        wrong.plan.configuration = { ...wrong.plan.configuration, plate_number: 3 };
        return json(wrong);
      },
    });
    await start();
    await screen.findByText("Couldn’t open this slice");
    expect(screen.queryByRole("button", { name: "Save revision" })).toBeNull();
    expect(button("Preview")).toBeDisabled();
    view.route({ [firstStatus]: () => json(draft(1)) });
    await userEvent.click(button("Retry"));
    expect(await preview(1)).toBeVisible();
    expect(validations()).toEqual([1]);
  });
  it("retires a sequence when access changes", async () => {
    const first = Promise.withResolvers<Response>();
    const { draft, validations } = workspace({ routes: { [firstStatus]: () => first.promise } });
    await start();
    await screen.findByText("Queued for slicing");
    act(() => retirePrivateSessionScope());
    await act(async () => first.resolve(json(draft(1))));
    expect(screen.queryByRole("button", { name: "Cancel all" })).toBeNull();
    expect(validations()).toEqual([1]);
  });
  it("stops the sequence when a status read fails", async () => {
    const { view, validations, draft } = workspace({
      routes: { [firstStatus]: json({ detail: "slicing_unavailable" }, 503) },
    });
    await start();
    await screen.findByText("Couldn’t open this slice");
    view.route({ [firstStatus]: () => json(draft(1)) });
    await userEvent.click(button("Retry"));
    expect(await preview(1)).toBeVisible();
    expect(validations()).toEqual([1]);
  });
});

describe("Stopping a sequence", () => {
  it("cancels the current job before leaving the remaining plates pending", async () => {
    const { view, validations, draft } = workspace();
    view.route({
      [firstStatus]: () => json(draft(1, "slicing")),
      [cancel]: () => {
        view.route({ [firstStatus]: () => json(draft(1)) });
        return json(draft(1));
      },
    });
    await start();
    await screen.findByText("Slicing the plate…");
    await userEvent.click(button("Cancel all"));
    expect(await preview(1)).toBeVisible();
    expect(validations()).toEqual([1]);
    expect(view.requestsWithMethod("POST").filter((r) => r.url.endsWith("/cancel"))).toHaveLength(
      1,
    );
  });
  it("waits for admission when cancelling a submitted plate", async () => {
    const admission = Promise.withResolvers<Response>();
    const { view, validations, draft, submit } = workspace();
    view.route({
      [submission]: (_, init) => {
        submit(readRequest(init));
        return admission.promise;
      },
      [firstStatus]: () => json(draft(1, "slicing")),
      [cancel]: () => {
        view.route({ [firstStatus]: () => json(draft(1, "cancelled")) });
        return json(draft(1, "cancelled"));
      },
    });
    try {
      await start();
      await waitFor(() => expect(view.requestsWithMethod("POST")).toHaveLength(2));
      await userEvent.click(button("Cancel all"));
      expect(button("Cancelling…")).toBeDisabled();
      admission.resolve(json(draft(1, "queued"), 202));
      await screen.findByText("Slice cancelled");
      expect(validations()).toEqual([1]);
      expect(view.requestsWithMethod("POST").filter((r) => r.url.endsWith("/cancel"))).toHaveLength(
        1,
      );
    } finally {
      admission.resolve(json(null));
    }
  });
  it("cancels validation without dispatching a request", async () => {
    const pending = Promise.withResolvers<Response>();
    const { view, plan, validations } = workspace({
      routes: { [validate]: () => pending.promise },
    });
    await start();
    await waitFor(() => expect(validations()).toEqual([1]));
    await userEvent.click(button("Cancel all"));
    const input = readInput({ body: view.requestsWithMethod("POST")[0].body });
    await act(async () => pending.resolve(json({ plan: plan(input), validation_token: "late" })));
    expect(button("Slice plate")).toBeEnabled();
    expect(view.requestsWithMethod("POST")).toHaveLength(1);
  });
  it("cancels a changed plate after losing the previous receipt", async () => {
    const { view, plan, validations } = workspace({
      routes: {
        [submission]: () => {
          throw new TypeError("disconnected");
        },
      },
    });
    await start();
    await screen.findByRole("alert");
    fireEvent.change(screen.getByLabelText("Wall loops"), { target: { value: "4" } });
    const pending = Promise.withResolvers<Response>();
    view.route({ [validate]: () => pending.promise });
    await start();
    await waitFor(() => expect(validations()).toEqual([1, 1]));
    await userEvent.click(button("Cancel all"));
    const input = readInput({ body: view.requestsWithMethod("POST")[2].body });
    await act(async () => pending.resolve(json({ plan: plan(input), validation_token: "late" })));
    expect(button("Slice plate")).toBeEnabled();
    expect(
      view.requestsWithMethod("POST").filter((r) => r.url === root + "/requests"),
    ).toHaveLength(1);
  });
  it("does not resume a sequence after the editor closes", async () => {
    const first = Promise.withResolvers<Response>();
    const { view, draft, validations } = workspace({
      routes: { [firstStatus]: () => first.promise },
    });
    await start();
    await screen.findByText("Queued for slicing");
    view.unmount();
    await act(async () => first.resolve(json(draft(1))));
    expect(validations()).toEqual([1]);
  });
  it("rechecks spool identity before advancing", async () => {
    const first = Promise.withResolvers<Response>();
    const { view, draft, validations, sent } = workspace({
      routes: { [firstStatus]: () => first.promise },
    });
    try {
      await userEvent.selectOptions(await screen.findByLabelText("Printer"), "printer:7");
      await userEvent.selectOptions(screen.getByLabelText("Loaded spool"), "external:1");
      await start();
      await screen.findByText("Queued for slicing");
      expect(sent[0].input.configuration.spool_id).toBe(4);
      const next = structuredClone(sliceCatalog);
      next.printers[0].feeds[0].spool_id = 99;
      act(() => view.client.setQueryData(catalogOptions(sliceEngine.id).queryKey, next));
      await screen.findByText(/spool is no longer available/);
      first.resolve(json(draft(1)));
      await preview(1);
      expect(validations()).toEqual([1]);
    } finally {
      first.resolve(json(null));
    }
  });
  it("rejects a receipt for a different plate", async () => {
    const { view, sent, draft, validations } = workspace();
    view.route({
      [submission]: (_, init) => {
        sent.push(readRequest(init));
        const wrong = draft(1, "queued");
        wrong.plan.configuration = { ...wrong.plan.configuration, plate_number: 3 };
        return json(wrong, 202);
      },
    });
    await start();
    expect(await screen.findByRole("alert")).toHaveTextContent(/source or configuration changed/);
    expect(screen.getByLabelText("Slice address")).toBeEmptyDOMElement();
    expect(validations()).toEqual([1]);
  });
});

describe("Browser sequence", () => {
  it("prepares each browser plate with its own geometry", async () => {
    const client = await import("../wasm/client");
    const invoked: number[] = [];
    vi.spyOn(client, "sliceInBrowser").mockImplementation(async ({ items }) => {
      const x = items[0].pose.x;
      invoked.push(x);
      return {
        sha256: "8".repeat(64),
        gcode: new Blob(["G1 X" + x]),
        seconds: 2,
        grams: 1,
        filament_cost: null,
        layers: 2,
        warnings: [],
      };
    });
    const { numbers, deliveries } = workspace({ local: true });
    await start();
    await preview(3);
    expect(numbers()).toEqual([1, 3]);
    expect(invoked).toEqual([4, 12]);
    expect(
      deliveries.map(
        (row) =>
          JSON.parse(String(row.get("delivery"))).submission.input.configuration.objects[0].x,
      ),
    ).toEqual([4, 12]);
  });
  it("stops browser work before delivery on cancellation", async () => {
    const waiting = Promise.withResolvers<Response>();
    const { view, deliveries, validations } = workspace({
      local: true,
      routes: {
        ["GET " + root + "/browser/runtime/bbl-x1c-0.4.json"]: () => waiting.promise,
      },
    });
    try {
      await start();
      await screen.findByText(/Slicing in this tab/);
      await userEvent.click(button("Cancel all"));
      expect(button("Slice plate")).toBeEnabled();
      expect(deliveries).toEqual([]);
      expect(validations()).toEqual([1]);
      expect(view.requestsWithMethod("POST")).toHaveLength(1);
    } finally {
      waiting.resolve(json({}));
    }
  });
});
