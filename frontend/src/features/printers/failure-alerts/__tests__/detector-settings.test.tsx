/**
 * The vault's failure detector. The access token is write-only, a test names what
 * to fix, and removing the detector says that every printer stops being watched.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import type { DetectorProblem, FailureDetector } from "@/lib/api/failure-alerts";
import { json, renderApp, type RouteTable } from "@/test-support/render";
import { FailureDetectorSettings } from "..";

const PATH = "/api/v1/failure-detector";
const saved: FailureDetector = {
  url: "http://obico-ml:3333",
  photo_base_url: "http://printstash:8000",
  has_access_token: true,
  problem: null,
  checked_at: "2026-03-11T12:23:00Z",
};

function show(detector: FailureDetector | null, routes: RouteTable = {}, publicUrl?: string) {
  return renderApp(<FailureDetectorSettings />, {
    routes: {
      [`GET ${PATH}`]: () => json({ detector, public_url: publicUrl ?? null }),
      ...routes,
    },
  });
}

describe("FailureDetectorSettings", () => {
  it("proposes the vault's own address the first time", async () => {
    show(null, {}, "https://vault.example");

    expect(await screen.findByLabelText("PrintStash address for the detector")).toHaveValue(
      "https://vault.example",
    );
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Remove" })).not.toBeInTheDocument();
  });

  it("saves the token and forgets it", async () => {
    const user = userEvent.setup();
    let stored: FailureDetector | null = null;
    const app = show(null, {
      [`GET ${PATH}`]: () => json({ detector: stored, public_url: null }),
      [`PUT ${PATH}`]: () => {
        stored = { ...saved, checked_at: null };
        return json({ detector: stored, public_url: null });
      },
    });

    await user.type(await screen.findByLabelText("Detector address"), saved.url);
    await user.type(screen.getByLabelText(/^Access token/), "synthetic-token");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Not used yet")).toBeVisible();
    expect(JSON.parse(app.lastBody())).toEqual({
      url: saved.url,
      photo_base_url: window.location.origin,
      access_token: "synthetic-token",
    });
    expect(screen.getByLabelText(/^Access token/)).toHaveValue("");
    await waitFor(() =>
      expect(JSON.stringify(app.client.getMutationCache().getAll())).not.toContain(
        "synthetic-token",
      ),
    );
  });

  it("keeps the saved token when only the PrintStash address changes", async () => {
    const user = userEvent.setup();
    const app = show(saved, {
      [`PUT ${PATH}`]: json({ detector: saved, public_url: null }),
    });

    const address = await screen.findByLabelText("PrintStash address for the detector");
    await user.clear(address);
    await user.type(address, "http://10.0.0.5:8000");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(app.requestsWithMethod("PUT")).toHaveLength(1));
    expect(JSON.parse(app.requestsWithMethod("PUT")[0]!.body)).toEqual({
      url: saved.url,
      photo_base_url: "http://10.0.0.5:8000",
    });
  });

  it("asks for the token again when the detector's address changes", async () => {
    show(saved);

    await userEvent.type(await screen.findByLabelText("Detector address"), "0");

    expect(screen.getByText("Enter the token again for the new address.")).toBeVisible();
  });

  it.each<[DetectorProblem | null, string]>([
    [null, "The detector works."],
    ["address_not_allowed", "This address is not in the allowed networks."],
    ["unreachable", "The detector does not answer at this address."],
    ["timeout", "The detector took too long to answer."],
    ["unauthorized", "The detector refused the access token."],
    ["photo_unreachable", "The detector cannot download photos from the PrintStash address."],
    ["unexpected_answer", "This is not an Obico ML server, or its model did not load."],
  ])("explains a test that ends with %s", async (problem, message) => {
    show(saved, { [`POST ${PATH}/test`]: json({ problem }) });

    await userEvent.click(await screen.findByRole("button", { name: "Test" }));

    expect(await screen.findByText(message)).toBeVisible();
  });

  it("drops the test result once the form changes", async () => {
    const user = userEvent.setup();
    show(saved, { [`POST ${PATH}/test`]: json({ problem: null }) });

    await user.click(await screen.findByRole("button", { name: "Test" }));
    await screen.findByText("The detector works.");
    await user.type(screen.getByLabelText("Detector address"), "0");

    expect(screen.queryByText("The detector works.")).not.toBeInTheDocument();
  });

  it("shows what went wrong with the last real photo", async () => {
    show({ ...saved, problem: "unreachable" });

    expect(await screen.findByText("The detector does not answer at this address.")).toBeVisible();
    expect(screen.getByText(/^Last checked/)).toBeVisible();
  });

  it("removes the detector only after saying what stops", async () => {
    const user = userEvent.setup();
    let detector: FailureDetector | null = saved;
    const app = show(saved, {
      [`GET ${PATH}`]: () => json({ detector, public_url: null }),
      [`DELETE ${PATH}`]: () => {
        detector = null;
        return json(null, 204);
      },
    });

    await user.click(await screen.findByRole("button", { name: "Remove" }));
    const dialog = screen.getByRole("dialog", { name: "Remove the detector?" });
    expect(within(dialog).getByText("Failure alerts stop on every printer.")).toBeVisible();
    expect(app.requestsWithMethod("DELETE")).toEqual([]);
    await user.click(within(dialog).getByRole("button", { name: "Remove" }));

    await waitFor(() => expect(screen.getByLabelText("Detector address")).toHaveValue(""));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("offers a retry when the settings cannot be read", async () => {
    let fails = true;
    show(null, {
      [`GET ${PATH}`]: () =>
        fails ? json({ detail: "boom" }, 500) : json({ detector: null, public_url: null }),
    });

    const retry = await screen.findByRole("button", { name: "Retry" });
    expect(screen.queryByLabelText("Detector address")).not.toBeInTheDocument();
    fails = false;
    await userEvent.click(retry);

    expect(await screen.findByLabelText("Detector address")).toBeVisible();
  });
});
