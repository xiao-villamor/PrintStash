/** Evidence-only review preserves each Model. Stale evidence and missing previews remain explicit. */
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import SimilarModelComparisonPage from "@/pages/similar-model-comparison";
import { aModel, aMultipartModel } from "@/test-support/factories";
import { aSimilarityCandidate } from "@/test-support/similarity";
import { json, renderApp, type RenderAppOptions } from "@/test-support/render";
import type { ReviewState, SimilarityCandidate } from "@/types/similarity";

function renderComparison(
  candidate: SimilarityCandidate = aSimilarityCandidate(),
  options: RenderAppOptions = {},
) {
  return renderApp(<SimilarModelComparisonPage />, {
    at: "/library/similar/1",
    routePath: "/library/similar/:id",
    ...options,
    routes: {
      "GET /api/v1/similarity/candidates/1": json(candidate),
      "GET /api/v1/models/1": json(aModel()),
      "GET /api/v1/models/2": json(aModel({ id: 2 })),
      "GET /api/v1/models/1/print-jobs": json([]),
      "GET /api/v1/models/2/print-jobs": json([]),
      "POST /api/v1/similarity/candidates/1/decision": json({
        decision_id: 7,
        target_id: null,
        resolution_kind: "evidence_only",
        candidate: {
          ...candidate,
          review_state: "confirmed",
          resolution_kind: "evidence_only",
          version: 2,
        },
      }),
      ...options.routes,
    },
  });
}
afterEach(() => {
  vi.unstubAllGlobals();
});

describe("SimilarModelComparisonPage", () => {
  it.each([
    {
      label: "filtered matches",
      value: "/library/similar?review_state=confirmed&file_type=stl",
      name: "Back to similar models",
    },
    { label: "model context", value: "/models/17?tab=similar", name: "Back to model" },
  ])("returns to $label", async ({ value, name }) => {
    renderComparison(aSimilarityCandidate(), {
      at: `/library/similar/1?${new URLSearchParams({ returnTo: value })}`,
    });
    expect(await screen.findByRole("link", { name })).toHaveAttribute("href", value);
  });

  it.each([
    "https://example.com/library/similar",
    "//example.com/library/similar",
    "/library/similar/../../settings",
    "/settings",
    "/models/not-a-number",
    "/models/17#external",
    "/library/similar?value=\\escape",
    "/library/similar?value=\n",
  ])("rejects an invalid return location %s", async (value) => {
    renderComparison(aSimilarityCandidate(), {
      at: `/library/similar/1?${new URLSearchParams({ returnTo: value })}`,
    });
    expect(await screen.findByRole("link", { name: "Back to similar models" })).toHaveAttribute(
      "href",
      "/library/similar",
    );
  });

  it("explains confirmation before opening a decision dialog", async () => {
    renderComparison();
    await screen.findByRole("button", { name: "Confirm match" });
    expect(screen.getByText(/Models, files and print history remain separate/)).toBeVisible();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByText("0.03 mm")).toBeVisible();
  });

  it("reuses the canonical Model detail snapshot", async () => {
    const app = renderComparison(aSimilarityCandidate(), { seed: [[["models", 1], aModel()]] });
    await screen.findByRole("button", { name: "Side by side" });
    expect(
      app.requestsWithMethod("GET").filter((request) => request.url === "/api/v1/models/1"),
    ).toEqual([]);
    expect(app.client.getQueryData(["model", 1])).toBeUndefined();
  });
  it.each([
    { label: "Model metadata", endpoint: "/api/v1/models/1", response: aModel() },
    { label: "print history", endpoint: "/api/v1/models/1/print-jobs", response: [] },
  ])("retries failed $label alongside the comparison", async ({ endpoint, response }) => {
    const app = renderComparison(aSimilarityCandidate(), {
      routes: { [`GET ${endpoint}`]: json({ detail: "unavailable" }, 503) },
    });
    await screen.findByRole("alert");
    expect(screen.getByRole("table")).toBeVisible();
    expect(screen.getByRole("button", { name: "Confirm match" })).toBeEnabled();
    app.route({ [`GET ${endpoint}`]: json(response) });
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
    expect(
      app.requestsWithMethod("GET").filter((request) => request.url === endpoint),
    ).toHaveLength(2);
  });
  it.each([403, 404])("suppresses an inaccessible cached review after %s", async (code) => {
    const app = renderComparison();
    await screen.findByRole("button", { name: "Confirm match" });
    app.route({
      "GET /api/v1/similarity/candidates/1": json({ detail: "candidate_not_found" }, code),
    });
    await act(async () => {
      await app.client.invalidateQueries({ queryKey: ["similarity", "candidate", 1] });
    });
    await screen.findByText("Could not load similarity results");
    expect(screen.queryByRole("button", { name: "Confirm match" })).not.toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(screen.queryByText("Bracket · Bracket copy")).not.toBeInTheDocument();
  });
  it("keeps a failed background review draft read-only until retry", async () => {
    const app = renderComparison(
      aSimilarityCandidate({
        allowed_actions: ["create_multipart"],
        summary: { composition: [{ model_id: 1, quantity: 6 }] },
      }),
      { routes: { "GET /api/v1/multipart-models": json([]) } },
    );
    await userEvent.click(await screen.findByRole("button", { name: "Create multipart model" }));
    const dialog = within(screen.getByRole("dialog"));
    await userEvent.clear(dialog.getByRole("textbox"));
    await userEvent.type(dialog.getByRole("textbox"), "My proposed assembly");
    app.route({ "GET /api/v1/similarity/candidates/1": json({ detail: "unavailable" }, 503) });
    await act(async () => {
      await app.client.invalidateQueries({ queryKey: ["similarity", "candidate", 1] });
    });
    await dialog.findByRole("alert");
    expect(dialog.getByRole("textbox")).toHaveValue("My proposed assembly");
    expect(dialog.getByRole("button", { name: "Create multipart model" })).toBeDisabled();
    app.route({
      "GET /api/v1/similarity/candidates/1": json(
        aSimilarityCandidate({
          allowed_actions: ["create_multipart"],
          summary: { composition: [{ model_id: 1, quantity: 6 }] },
        }),
      ),
    });
    await userEvent.click(dialog.getByRole("button", { name: "Try again" }));
    await waitFor(() =>
      expect(dialog.getByRole("button", { name: "Create multipart model" })).toBeEnabled(),
    );
    expect(dialog.getByRole("textbox")).toHaveValue("My proposed assembly");
    expect(app.requestsWithMethod("POST")).toHaveLength(0);
  });
  it("confirms evidence with a durable request identity over plain HTTP", async () => {
    vi.stubGlobal("crypto", { getRandomValues: crypto.getRandomValues.bind(crypto) });
    const user = userEvent.setup();
    const rendered = renderComparison();
    await user.click(await screen.findByRole("button", { name: "Confirm match" }));
    const dialog = screen.getByRole("dialog");
    expect(
      within(dialog).getByText(/Models, files and print history remain separate/),
    ).toBeVisible();
    await user.click(within(dialog).getByRole("button", { name: "Confirm match" }));
    await waitFor(() => expect(rendered.requestsWithMethod("POST")).toHaveLength(1));
    expect(JSON.parse(rendered.requestsWithMethod("POST")[0].body)).toEqual({
      action: "confirm_evidence",
      version: 1,
      request_id: expect.stringMatching(/^[a-f0-9]{32}$/),
    });
    expect(await screen.findByText("Resolution: evidence confirmed")).toBeVisible();
  });
  it("hides confirmation when evidence is stale", async () => {
    renderComparison(
      aSimilarityCandidate({ freshness: "stale", allowed_actions: ["reject", "later", "reopen"] }),
    );
    expect(await screen.findByText("Stale evidence")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Confirm match" })).not.toBeInTheDocument();
  });
  it("keeps the metadata table usable without previews", async () => {
    renderComparison();
    await screen.findByRole("table", { name: "Measurements and print history" });
    expect(screen.getByRole("table")).toBeVisible();
    expect(screen.getAllByText("3D preview unavailable").length).toBeGreaterThan(0);
    expect(screen.getByRole("rowheader", { name: "Original dimensions" })).toBeVisible();
    expect(screen.getByText("0.03 mm")).toBeVisible();
  });
  it("submits the verified plate quantity", async () => {
    const user = userEvent.setup();
    const rendered = renderComparison(
      aSimilarityCandidate({
        evidence_class: "plate_of",
        exact_equivalence: false,
        summary: { copies: 6, composition: [{ model_id: 1, quantity: 6 }] },
        allowed_actions: ["create_multipart", "confirm_evidence"],
      }),
    );
    await user.click(await screen.findByRole("button", { name: "Create multipart model" }));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText("Quantity: 6")).toBeVisible();
    await user.click(within(dialog).getByRole("button", { name: "Create multipart model" }));
    await waitFor(() => expect(rendered.requestsWithMethod("POST")).toHaveLength(1));
    expect(JSON.parse(rendered.requestsWithMethod("POST")[0].body)).toMatchObject({
      action: "create_multipart",
      parts: [{ name: "Bracket", model_ids: [1], quantity: 6 }],
    });
  });
  it("keeps the same request identity after a failed confirmation", async () => {
    const user = userEvent.setup();
    const rendered = renderComparison(aSimilarityCandidate(), {
      routes: {
        "POST /api/v1/similarity/candidates/1/decision": json(
          { detail: "temporarily_unavailable" },
          503,
        ),
      },
    });
    await user.click(await screen.findByRole("button", { name: "Confirm match" }));
    await user.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "Confirm match" }),
    );
    await waitFor(() =>
      expect(
        within(screen.getByRole("dialog")).getByRole("button", { name: "Confirm match" }),
      ).toBeEnabled(),
    );
    await user.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "Confirm match" }),
    );
    await waitFor(() => expect(rendered.requestsWithMethod("POST")).toHaveLength(2));
    expect(rendered.requestsWithMethod("POST")[0].body).toBe(
      rendered.requestsWithMethod("POST")[1].body,
    );
  });
  it("renders review controls in Spanish", async () => {
    renderComparison(aSimilarityCandidate(), { locale: "es" });
    expect(await screen.findByRole("button", { name: "Confirmar coincidencia" })).toBeVisible();
  });
});

describe("Multipart resolution", () => {
  it("replays the captured composition after a lost acknowledgement", async () => {
    const candidate = aSimilarityCandidate({
      evidence_class: "plate_of",
      summary: { composition: [{ model_id: 1, quantity: 6 }] },
      allowed_actions: ["create_multipart"],
    });
    const app = renderComparison(candidate, {
      routes: {
        "GET /api/v1/multipart-models": json([]),
        "POST /api/v1/similarity/candidates/1/decision": json(
          { detail: "temporarily_unavailable" },
          503,
        ),
      },
    });
    await userEvent.click(await screen.findByRole("button", { name: "Create multipart model" }));
    const dialog = within(screen.getByRole("dialog"));
    await userEvent.click(dialog.getByRole("button", { name: "Create multipart model" }));
    await waitFor(() =>
      expect(dialog.getByRole("button", { name: "Create multipart model" })).toBeEnabled(),
    );
    app.route({
      "GET /api/v1/similarity/candidates/1": json({
        ...candidate,
        version: 2,
        model_a: { ...candidate.model_a, name: "Renamed remotely" },
        summary: { composition: [{ model_id: 1, quantity: 8 }] },
      }),
    });
    await act(async () => {
      await app.client.invalidateQueries({ queryKey: ["similarity", "candidate", 1] });
    });
    await screen.findByRole("link", { name: "Renamed remotely" });
    expect(dialog.getByText("Quantity: 6")).toBeVisible();
    await userEvent.click(dialog.getByRole("button", { name: "Create multipart model" }));
    await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(2));
    expect(app.requestsWithMethod("POST")[1].body).toBe(app.requestsWithMethod("POST")[0].body);
  });
  it("adds verified quantities to an existing composition", async () => {
    const user = userEvent.setup();
    const app = renderComparison(
      aSimilarityCandidate({
        evidence_class: "plate_of",
        summary: { composition: [{ model_id: 1, quantity: 6 }] },
        allowed_actions: ["create_multipart"],
      }),
      {
        routes: {
          "GET /api/v1/multipart-models": json([
            aMultipartModel({ id: 12, name: "Workshop assembly", effective_role: "edit" }),
          ]),
        },
      },
    );
    await user.click(await screen.findByRole("button", { name: "Create multipart model" }));
    const dialog = screen.getByRole("dialog");
    await user.selectOptions(await within(dialog).findByRole("combobox"), "12");
    expect(within(dialog).queryByRole("textbox")).not.toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Add reviewed parts" }));
    await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
    const payload = JSON.parse(app.requestsWithMethod("POST")[0].body);
    expect(payload).toMatchObject({
      action: "create_multipart",
      target_id: 12,
      parts: [{ name: "Bracket", model_ids: [1], quantity: 6 }],
    });
    expect(payload).not.toHaveProperty("name");
  });
});

describe("Multipart destination discovery", () => {
  it("retries unavailable Multipart destinations", async () => {
    const app = renderComparison(
      aSimilarityCandidate({
        allowed_actions: ["create_multipart"],
        summary: { composition: [{ model_id: 1, quantity: 2 }] },
      }),
      { routes: { "GET /api/v1/multipart-models": json({ detail: "unavailable" }, 503) } },
    );
    await userEvent.click(await screen.findByRole("button", { name: "Create multipart model" }));
    const dialog = within(screen.getByRole("dialog"));
    await dialog.findByText(
      "Could not load existing multipart models. You can still create a new one.",
    );
    app.route({
      "GET /api/v1/multipart-models": json([
        aMultipartModel({ id: 31, name: "Recovered assembly", effective_role: "edit" }),
      ]),
    });
    await userEvent.click(dialog.getByRole("button", { name: "Try again" }));
    expect(await dialog.findByRole("option", { name: "Recovered assembly" })).toBeInTheDocument();
    expect(app.requestsWithMethod("POST")).toEqual([]);
  });
  const composition = () =>
    aSimilarityCandidate({
      evidence_class: "plate_of",
      summary: { composition: [{ model_id: 1, quantity: 6 }] },
      allowed_actions: ["create_multipart"],
    });
  it("finds destinations beyond the first page", async () => {
    const user = userEvent.setup();
    const firstPage = Array.from({ length: 30 }, (_, index) =>
      aMultipartModel({ id: index + 1, name: `Assembly ${index}`, effective_role: "edit" }),
    );
    renderComparison(composition(), {
      routes: {
        "GET /api/v1/multipart-models": (url) =>
          json(
            new URL(url, "http://localhost").searchParams.get("offset") === "30"
              ? [aMultipartModel({ id: 31, name: "Last assembly", effective_role: "edit" })]
              : firstPage,
          ),
      },
    });
    await user.click(await screen.findByRole("button", { name: "Create multipart model" }));
    const dialog = within(screen.getByRole("dialog"));
    await user.click(await dialog.findByRole("button", { name: "Load more destinations" }));
    expect(await dialog.findByRole("option", { name: "Last assembly" })).toBeInTheDocument();
    expect(
      dialog.queryByRole("button", { name: "Load more destinations" }),
    ).not.toBeInTheDocument();
  });
  it("preserves the selected destination while searching", async () => {
    const user = userEvent.setup();
    const app = renderComparison(composition(), {
      routes: {
        "GET /api/v1/multipart-models": (url) =>
          json(
            new URL(url, "http://localhost").searchParams.get("q")
              ? []
              : [aMultipartModel({ id: 31, name: "Chosen assembly", effective_role: "edit" })],
          ),
      },
    });
    await user.click(await screen.findByRole("button", { name: "Create multipart model" }));
    const dialog = within(screen.getByRole("dialog"));
    await dialog.findByRole("option", { name: "Chosen assembly" });
    await user.selectOptions(dialog.getByRole("combobox"), "31");
    await user.click(dialog.getByRole("searchbox", { name: "Search existing multipart models" }));
    await user.paste("unrelated");
    await waitFor(() =>
      expect(
        app.requestsWithMethod("GET").some((request) => request.url.includes("q=unrelated")),
      ).toBe(true),
    );
    expect(dialog.getByRole("combobox")).toHaveValue("31");
    await user.click(dialog.getByRole("button", { name: "Add reviewed parts" }));
    await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
    expect(JSON.parse(app.requestsWithMethod("POST")[0].body).target_id).toBe(31);
  });
  it("keeps creation available when destination loading fails", async () => {
    const user = userEvent.setup();
    renderComparison(composition(), {
      routes: { "GET /api/v1/multipart-models": json({ detail: "unavailable" }, 503) },
    });
    await user.click(await screen.findByRole("button", { name: "Create multipart model" }));
    const dialog = within(screen.getByRole("dialog"));
    expect(await dialog.findByRole("status")).toHaveTextContent("You can still create a new one");
    expect(dialog.getByRole("button", { name: "Create multipart model" })).toBeEnabled();
  });
});

describe("Comparison address validation", () => {
  it.each(["0", "-1", "invalid", "9007199254740992"])(
    "rejects invalid comparison address %s",
    async (id) => {
      const app = renderComparison(aSimilarityCandidate(), { at: `/library/similar/${id}` });
      expect(await screen.findByText("Could not load similarity results")).toBeVisible();
      expect(screen.getByRole("link", { name: "Back to similar models" })).toHaveAttribute(
        "href",
        "/library/similar",
      );
      expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
      expect(
        app
          .requestsWithMethod("GET")
          .filter((request) => request.url.includes("similarity/candidates")),
      ).toEqual([]);
    },
  );
});

describe("Review state controls", () => {
  it.each([
    { label: "Reject match", action: "reject", state: "open" },
    { label: "Review later", action: "later", state: "open" },
    { label: "Reopen review", action: "reopen", state: "rejected" },
  ] satisfies { label: string; action: string; state: ReviewState }[])(
    "submits $action",
    async ({ label, action, state }) => {
      const user = userEvent.setup();
      const app = renderComparison(aSimilarityCandidate({ review_state: state, version: 4 }));
      await user.click(await screen.findByRole("button", { name: label }));
      await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
      expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toEqual({
        action,
        version: 4,
        request_id: expect.any(String),
      });
    },
  );
  it.each(["Confirm match", "Create multipart model"])(
    "cancels %s without writing",
    async (label) => {
      const user = userEvent.setup();
      const app = renderComparison(
        aSimilarityCandidate({
          allowed_actions: ["confirm_evidence", "create_multipart"],
          summary: { composition: [{ model_id: 1, quantity: 2 }] },
        }),
      );
      await user.click(await screen.findByRole("button", { name: label }));
      await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel" }));
      await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
      expect(app.requestsWithMethod("POST")).toEqual([]);
    },
  );
  it("submits an edited Multipart name", async () => {
    const user = userEvent.setup();
    const app = renderComparison(
      aSimilarityCandidate({
        allowed_actions: ["create_multipart"],
        summary: { unmatched_components: 1, composition: [{ model_id: 2, quantity: 3 }] },
      }),
    );
    await user.click(await screen.findByRole("button", { name: "Create multipart model" }));
    const dialog = within(screen.getByRole("dialog"));
    await user.clear(dialog.getByRole("textbox"));
    expect(dialog.getByRole("button", { name: "Create multipart model" })).toBeDisabled();
    await user.click(dialog.getByRole("textbox"));
    await user.paste("  Workshop parts  ");
    await user.click(dialog.getByRole("button", { name: "Create multipart model" }));
    await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(1));
    expect(JSON.parse(app.requestsWithMethod("POST")[0].body)).toMatchObject({
      name: "Workshop parts",
      parts: [{ name: "Bracket copy", model_ids: [2], quantity: 3 }],
    });
  });
  it("retries a failed comparison request", async () => {
    const user = userEvent.setup();
    let failed = true;
    renderComparison(aSimilarityCandidate(), {
      routes: {
        "GET /api/v1/similarity/candidates/1": () =>
          failed ? json({ detail: "unavailable" }, 503) : json(aSimilarityCandidate()),
      },
    });
    await screen.findByText("Could not load similarity results");
    failed = false;
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("button", { name: "Confirm match" })).toBeVisible();
  });
});

describe("Concurrent review recovery", () => {
  it("refreshes a conflicted review before retry", async () => {
    const user = userEvent.setup();
    let conflicted = false;
    const app = renderComparison(aSimilarityCandidate(), {
      routes: {
        "GET /api/v1/similarity/candidates/1": () =>
          json(aSimilarityCandidate({ version: conflicted ? 2 : 1 })),
        "POST /api/v1/similarity/candidates/1/decision": () => {
          conflicted = true;
          return json({ detail: "similarity_version_conflict" }, 409);
        },
      },
    });
    await user.click(await screen.findByRole("button", { name: "Confirm match" }));
    await user.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "Confirm match" }),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "This evidence changed. Review the updated comparison before confirming again.",
    );
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    await user.click(screen.getByRole("button", { name: "Confirm match" }));
    await user.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "Confirm match" }),
    );
    await waitFor(() => expect(app.requestsWithMethod("POST")).toHaveLength(2));
    const first = JSON.parse(app.requestsWithMethod("POST")[0].body);
    const second = JSON.parse(app.requestsWithMethod("POST")[1].body);
    expect(second.version).toBe(2);
    expect(second.request_id).not.toBe(first.request_id);
  });
});
