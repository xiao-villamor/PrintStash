/**
 * An OctoPrint is added without typing its key: somebody allows PrintStash in OctoPrint and
 * the server keeps what arrives. The page only ever holds the ID of the request.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { PrintersPage } from "@/components/printers-list";
import type { OctoPrintKeyDecision } from "@/lib/api/octoprint-keys";
import { aDiscoveredPrinter, aPrinter, aPrinterDiscovery } from "@/test-support/factories";
import { json, renderApp, type RouteTable } from "@/test-support/render";

import { octoPrintAddress } from "../use-octoprint-key";

const KEYS = "/api/v1/octoprint-key-requests";
const ADDRESS = "http://192.168.1.41:5000";
const OCTOPI = aDiscoveredPrinter({ provider: "octoprint", address: ADDRESS, name: "OctoPi" });

function decisions() {
  const pending: ((state: OctoPrintKeyDecision) => void)[] = [];
  return {
    wait: () =>
      new Promise<Response>((resolve) => pending.push((state) => resolve(json({ state })))),
    async decide(state: OctoPrintKeyDecision) {
      await waitFor(() => expect(pending).not.toHaveLength(0));
      pending.shift()?.(state);
    },
  };
}

async function openForm(routes: RouteTable = {}) {
  const { wait, decide } = decisions();
  const app = renderApp(<PrintersPage />, {
    at: "/printers",
    routes: {
      "GET /api/v1/printers": () => json([]),
      "GET /api/v1/printer-discovery": () => json(aPrinterDiscovery({ printers: [OCTOPI] })),
      "POST /api/v1/printers/connection-test": () => json({ ok: true, code: null }),
      "POST /api/v1/printers": () => json(aPrinter({ id: 9 }), 201),
      [`POST ${KEYS}/support`]: () => json({ supported: true }),
      [`POST ${KEYS}`]: () => json({ id: "request-1" }, 201),
      [`POST ${KEYS}/request-1/wait`]: wait,
      [`DELETE ${KEYS}/request-1`]: () => json(null, 204),
      ...routes,
    },
  });
  await userEvent.click(await screen.findByRole("button", { name: "1 printer found nearby" }));
  const dialog = within(screen.getByRole("dialog", { name: "Add printer" }));
  const sent = (method: string, prefix: string) =>
    app
      .requestsWithMethod(method)
      .filter(({ url }) => url.startsWith(prefix))
      .map(({ url, body }) => ({ url, body: body ? JSON.parse(body) : null }));
  return { ...app, dialog, decide, sent };
}

async function chooseFound(routes: RouteTable = {}) {
  const form = await openForm(routes);
  await userEvent.click(form.dialog.getByRole("button", { name: "Add OctoPi" }));
  return form;
}

async function askForKey(routes: RouteTable = {}) {
  const form = await chooseFound(routes);
  await userEvent.click(
    await form.dialog.findByRole("button", { name: "Ask OctoPrint for a key" }),
  );
  return form;
}

describe("asking OctoPrint for a key", () => {
  it("adds the printer once OctoPrint allows it", async () => {
    const { dialog, decide, sent } = await askForKey();
    expect(dialog.getByRole("status")).toHaveTextContent("Press Allow in OctoPrint.");
    expect(dialog.getByRole("link", { name: "Open OctoPrint" })).toHaveAttribute("href", ADDRESS);
    await decide("waiting");
    await decide("allowed");
    await waitFor(() =>
      expect(dialog.getByRole("status")).toHaveTextContent("OctoPrint allowed PrintStash."),
    );
    expect(dialog.queryByLabelText("API key")).not.toBeInTheDocument();

    await userEvent.click(dialog.getByRole("button", { name: "Add printer" }));

    const body = {
      name: "OctoPi",
      provider: "octoprint",
      octoprint_url: ADDRESS,
      octoprint_key_request: "request-1",
      operator_release_required: true,
    };
    await waitFor(() =>
      expect(sent("POST", "/api/v1/printers")).toEqual([
        { url: "/api/v1/printers/connection-test", body },
        { url: "/api/v1/printers", body },
      ]),
    );
    expect(sent("DELETE", KEYS)).toEqual([]);
  });

  it.each([
    ["refused", "OctoPrint refused the request."],
    ["expired", "Nobody allowed the request in time. Ask again."],
  ] as const)("can ask again after a request that was %s", async (state, text) => {
    const { dialog, decide } = await askForKey();

    await decide(state);

    await waitFor(() => expect(dialog.getByRole("status")).toHaveTextContent(text));
    expect(dialog.getByLabelText("API key")).toBeEnabled();
    expect(dialog.getByRole("button", { name: "Ask OctoPrint for a key" })).toBeEnabled();
  });

  it("says when OctoPrint does not answer", async () => {
    const { dialog } = await askForKey({
      [`POST ${KEYS}`]: () => json({ detail: "octoprint_unreachable" }, 502),
    });

    await waitFor(() =>
      expect(dialog.getByRole("status")).toHaveTextContent("OctoPrint did not answer."),
    );
  });

  it("ends the request when the form closes", async () => {
    const { dialog, sent } = await askForKey();
    await waitFor(() => expect(sent("POST", `${KEYS}/request-1/wait`)).toHaveLength(1));

    await userEvent.click(dialog.getByRole("button", { name: "Cancel" }));

    await waitFor(() =>
      expect(sent("DELETE", KEYS)).toEqual([{ url: `${KEYS}/request-1`, body: null }]),
    );
  });

  it("ends the request when the address changes", async () => {
    const { dialog, decide, sent } = await askForKey();
    await decide("allowed");
    await dialog.findByRole("button", { name: "Enter a key instead" });

    await userEvent.click(dialog.getByRole("button", { name: "Edit details" }));
    await userEvent.type(dialog.getByLabelText("OctoPrint URL"), "0");

    expect(dialog.getByLabelText("API key")).toBeVisible();
    await waitFor(() => expect(sent("DELETE", KEYS)).toHaveLength(1));
  });

  it("goes back to a typed key", async () => {
    const { dialog, sent } = await askForKey();
    await waitFor(() => expect(sent("POST", `${KEYS}/request-1/wait`)).toHaveLength(1));
    await userEvent.click(dialog.getByRole("button", { name: "Stop waiting" }));
    await userEvent.type(dialog.getByLabelText("API key"), "typed-key");

    await userEvent.click(dialog.getByRole("button", { name: "Add printer" }));

    await waitFor(() => expect(sent("POST", "/api/v1/printers")).toHaveLength(2));
    expect(sent("DELETE", KEYS)).toHaveLength(1);
    const added = sent("POST", "/api/v1/printers").at(-1)?.body;
    expect(added).toMatchObject({ octoprint_api_key: "typed-key" });
    expect(added).not.toHaveProperty("octoprint_key_request");
  });

  it("asks for a key by hand when OctoPrint cannot be asked", async () => {
    const { dialog, sent } = await chooseFound({
      [`POST ${KEYS}/support`]: () => json({ supported: false }),
    });
    await waitFor(() => expect(sent("POST", `${KEYS}/support`)).toHaveLength(1));

    expect(dialog.getByLabelText("API key")).toBeRequired();
    expect(dialog.queryByRole("button", { name: "Ask OctoPrint for a key" })).toBeNull();
  });

  it("asks a typed address only when it is complete", async () => {
    const { dialog, sent } = await openForm();
    await userEvent.selectOptions(dialog.getByLabelText("Integration"), "octoprint");
    await userEvent.type(dialog.getByLabelText("OctoPrint URL"), ADDRESS);
    expect(sent("POST", KEYS)).toEqual([]);

    await userEvent.tab();

    expect(await dialog.findByRole("button", { name: "Ask OctoPrint for a key" })).toBeVisible();
    expect(sent("POST", KEYS)).toEqual([{ url: `${KEYS}/support`, body: { address: ADDRESS } }]);
  });
});

describe("octoPrintAddress", () => {
  it.each([
    [" http://octopi.local ", "http://octopi.local"],
    ["https://192.168.1.41/octoprint", "https://192.168.1.41/octoprint"],
    ["192.168.1.41", null],
    ["ftp://192.168.1.41", null],
    ["http://admin:pw@192.168.1.41", null],
    ["http://192.168.1.41/?a=b", null],
    ["", null],
  ])("reads %j as %j", (typed, address) => {
    expect(octoPrintAddress(typed)).toBe(address);
  });
});
