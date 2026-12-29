/**
 * The vault's failure detector. The access token is write-only, a test names what
 * to fix, and removing the detector says that every printer stops being watched.
 * The model is downloaded only when asked, and every way it can fail says what to do.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import type {
  DetectorProblem,
  DetectorServer,
  FailureDetector,
  FailureDetectorState,
  FailureModel,
  ModelProblem,
} from "@/lib/api/failure-alerts";
import { json, renderApp, type RouteTable } from "@/test-support/render";
import { FailureDetectorSettings } from "..";

const PATH = "/api/v1/failure-detector";
const saved: DetectorServer = {
  kind: "server",
  url: "http://obico-ml:3333",
  photo_base_url: "http://printstash:8000",
  has_access_token: true,
  problem: null,
  checked_at: "2026-03-11T12:23:00Z",
};

function show(detector: FailureDetector | null, routes: RouteTable = {}, publicUrl?: string) {
  return renderApp(<FailureDetectorSettings />, {
    routes: {
      [`GET ${PATH}`]: () => json({ detector, model: null, public_url: publicUrl ?? null }),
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

  it("keeps no saved token on screen", async () => {
    const user = userEvent.setup();
    let stored: FailureDetector | null = null;
    const app = show(null, {
      [`GET ${PATH}`]: () => json({ detector: stored, model: null, public_url: null }),
      [`PUT ${PATH}`]: () => {
        stored = { ...saved, checked_at: null };
        return json({ detector: stored, model: null, public_url: null });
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
      [`PUT ${PATH}`]: json({ detector: saved, model: null, public_url: null }),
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
      [`GET ${PATH}`]: () => json({ detector, model: null, public_url: null }),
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
        fails
          ? json({ detail: "boom" }, 500)
          : json({ detector: null, model: null, public_url: null }),
    });

    const retry = await screen.findByRole("button", { name: "Retry" });
    expect(screen.queryByLabelText("Detector address")).not.toBeInTheDocument();
    fails = false;
    await userEvent.click(retry);

    expect(await screen.findByLabelText("Detector address")).toBeVisible();
  });
});

const model: FailureModel = {
  size_bytes: 202_223_918,
  source_url: "https://github.com/TheSpaghettiDetective/obico-server/releases/tag/weights",
  installation: null,
};
const installing: FailureModel = {
  ...model,
  installation: { state: "installing", job_id: "model-job", progress: 0.43 },
};

function showState(first: Partial<FailureDetectorState>, routes: RouteTable = {}) {
  let state: FailureDetectorState = { detector: null, model, public_url: null, ...first };
  const app = renderApp(<FailureDetectorSettings />, {
    routes: { [`GET ${PATH}`]: () => json(state), ...routes },
  });
  return {
    app,
    becomes(next: Partial<FailureDetectorState>) {
      state = { ...state, ...next };
      return json(state);
    },
  };
}

describe("FailureDetectorSettings with a model it can run", () => {
  it("offers the model with its licence before any server field", async () => {
    showState({});

    const offer = await screen.findByRole("region", { name: "Obico’s detection model" });
    expect(within(offer).getByText(/AGPL-3\.0 license/)).toBeVisible();
    expect(within(offer).getByRole("link", { name: "View on GitHub" })).toHaveAttribute(
      "href",
      model.source_url,
    );
    expect(screen.queryByLabelText("Detector address")).not.toBeInTheDocument();
  });

  it("follows the download until the model is in use", async () => {
    const { app, becomes } = showState(
      {},
      { [`POST ${PATH}/model`]: () => becomes({ model: installing }) },
    );

    await userEvent.click(await screen.findByRole("button", { name: "Install" }));
    expect(
      await screen.findByRole("progressbar", { name: "Downloading the model" }),
    ).toHaveAttribute("aria-valuenow", "43");
    becomes({ detector: { kind: "model", problem: null, checked_at: null }, model });

    expect(await screen.findByText("Not used yet", {}, { timeout: 3_000 })).toBeVisible();
    expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
    expect(app.requestsWithMethod("POST")).toHaveLength(1);
  });

  it("offers the model again after its download is cancelled", async () => {
    const { app, becomes } = showState(
      { model: installing },
      {
        "POST /api/v1/jobs/model-job/cancel": () => {
          becomes({ model });
          return json({});
        },
      },
    );

    await userEvent.click(await screen.findByRole("button", { name: "Cancel" }));

    expect(await screen.findByRole("button", { name: "Install" })).toBeEnabled();
    expect(app.requestsWithMethod("POST")).toHaveLength(1);
  });

  it.each([
    ["no_space", "There is not enough free space."],
    ["download_failed", "The download did not finish. Check the internet connection."],
    ["wrong_file", "The downloaded file is not the expected one."],
    ["does_not_run", "The model does not run on this computer."],
    ["interrupted", "PrintStash stopped during the installation."],
  ] as const)("explains an installation that ends with %s", async (problem, message) => {
    showState({ model: { ...model, installation: { state: "failed", problem } } });

    expect(await screen.findByText(message)).toBeVisible();
    expect(screen.getByRole("button", { name: "Try again" })).toBeEnabled();
  });

  it.each<[ModelProblem, string]>([
    ["timeout", "The model took too long to look at the last photo."],
    ["model_missing", "The model file is missing. Remove the detector and install it again."],
    ["model_failed", "The model stopped while looking at the last photo."],
    ["out_of_memory", "There was not enough memory to look at the last photo."],
  ])("says what went wrong with the last photo after %s", async (problem, message) => {
    showState({ detector: { kind: "model", problem, checked_at: "2026-03-11T12:23:00Z" } });

    expect(await screen.findByText(message)).toBeVisible();
  });

  it("removes an installed model", async () => {
    const user = userEvent.setup();
    const { becomes } = showState(
      { detector: { kind: "model", problem: null, checked_at: null } },
      {
        [`DELETE ${PATH}`]: () => {
          becomes({ detector: null });
          return json(null, 204);
        },
      },
    );

    await user.click(await screen.findByRole("button", { name: "Remove" }));
    const dialog = screen.getByRole("dialog", { name: "Remove the detector?" });
    await user.click(within(dialog).getByRole("button", { name: "Remove" }));

    expect(await screen.findByRole("button", { name: "Install" })).toBeEnabled();
  });

  it("replaces an installed model with a server only on saving it", async () => {
    const user = userEvent.setup();
    const { app, becomes } = showState(
      { detector: { kind: "model", problem: null, checked_at: null } },
      { [`PUT ${PATH}`]: () => becomes({ detector: { ...saved, has_access_token: false } }) },
    );

    await user.click(await screen.findByRole("button", { name: "Use my server" }));
    expect(screen.getByText("Saving a server removes the installed model.")).toBeVisible();
    expect(app.requestsWithMethod("PUT")).toEqual([]);
    await user.type(screen.getByLabelText("Detector address"), saved.url);
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Installing it replaces your server.")).toBeVisible();
    expect(screen.getByLabelText("Detector address")).toHaveValue(saved.url);
  });

  it("leaves the server fields without saving", async () => {
    const { app } = showState({});

    await userEvent.click(await screen.findByRole("button", { name: "Use my server" }));
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));

    expect(screen.queryByLabelText("Detector address")).not.toBeInTheDocument();
    expect(app.requestsWithMethod("PUT")).toEqual([]);
  });

  it("says why an installation could not start", async () => {
    showState({}, { [`POST ${PATH}/model`]: json({ detail: "forbidden" }, 500) });

    await userEvent.click(await screen.findByRole("button", { name: "Install" }));

    expect(await screen.findByRole("alert")).toBeVisible();
    expect(screen.getByRole("button", { name: "Install" })).toBeEnabled();
  });
});
