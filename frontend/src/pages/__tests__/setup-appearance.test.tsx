/** The appearance step persists only confirmed owner choices and can recover from a failed request. */
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { usePathname } from "@/lib/navigation";
import SetupAppearancePage from "@/pages/setup-appearance";
import { aVaultConfig } from "@/test-support/factories";
import {
  adminSession,
  json,
  memberSession,
  renderApp,
  type RouteTable,
} from "@/test-support/render";

function Path() {
  return <output aria-label="Current path">{usePathname()}</output>;
}

function renderAppearance(routes: RouteTable = {}, auth = adminSession()) {
  return renderApp(
    <>
      <SetupAppearancePage />
      <Path />
    </>,
    {
      at: "/setup-appearance",
      auth,
      routes: {
        "GET /api/v1/config/preview-example": () => new Response(null, { status: 204 }),
        "GET /api/v1/config": () => json(aVaultConfig()),
        ...routes,
      },
    },
  );
}

describe("SetupAppearancePage", () => {
  it("applies the chosen rendering preferences", async () => {
    const user = userEvent.setup();
    const config = aVaultConfig();
    let precondition: string | null = null;
    const appearance = renderAppearance({
      "PUT /api/v1/config": (_url, init) => {
        precondition = new Headers(init?.headers).get("If-Match");
        return json({
          ...config,
          edit_version: config.edit_version + 1,
          preview_look: "sage",
          preview_floor_grid: false,
        });
      },
    });
    await user.click(await screen.findByRole("radio", { name: "Sage" }));
    await user.click(screen.getByRole("switch", { name: "Floor grid" }));
    await user.click(screen.getByRole("button", { name: "Save appearance" }));

    expect(await screen.findByText("/getting-started")).toBeVisible();
    expect(appearance.requestsWithMethod("PUT")).toEqual([
      {
        method: "PUT",
        url: "/api/v1/config",
        body: JSON.stringify({ preview_look: "sage", preview_floor_grid: false }),
      },
    ]);
    expect(precondition).toBe(`"vault-config-e${config.edit_epoch}-v${config.edit_version}"`);
  });

  it("continues without writing untouched defaults", async () => {
    const user = userEvent.setup();
    const appearance = renderAppearance();
    expect(
      screen.getByRole("checkbox", { name: "Add the PrintStash sample collection" }),
    ).not.toBeChecked();
    await screen.findByRole("radio", { name: "Sky" });
    await user.click(screen.getByRole("button", { name: "Save appearance" }));

    expect(await screen.findByText("/getting-started")).toBeVisible();
    expect(appearance.requestsWithMethod("PUT")).toHaveLength(0);
    expect(appearance.requestsWithMethod("POST")).toHaveLength(0);
  });

  it("requests the sample collection after explicit selection", async () => {
    const user = userEvent.setup();
    const appearance = renderAppearance({
      "POST /api/v1/config/sample-collection": () => json({ job_id: "setup-samples" }),
    });
    await screen.findByRole("radio", { name: "Sky" });
    await user.click(
      screen.getByRole("checkbox", { name: "Add the PrintStash sample collection" }),
    );
    await user.click(screen.getByRole("button", { name: "Save appearance" }));

    expect(await screen.findByText("/getting-started")).toBeVisible();
    expect(appearance.requestsWithMethod("POST")).toEqual([
      {
        method: "POST",
        url: "/api/v1/config/sample-collection",
        body: JSON.stringify({ include: true }),
      },
    ]);
  });

  it("recovers a failed configuration read through Retry", async () => {
    const user = userEvent.setup();
    const appearance = renderAppearance({
      "GET /api/v1/config": () => json({ detail: "temporarily_unavailable" }, 503),
    });
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Configuration could not be loaded.",
    );
    expect(screen.getByRole("button", { name: "Save appearance" })).toBeDisabled();

    appearance.route({ "GET /api/v1/config": () => json(aVaultConfig()) });
    await user.click(screen.getByRole("button", { name: "Retry" }));

    expect(await screen.findByRole("radio", { name: "Sky" })).toBeChecked();
    expect(screen.getByRole("button", { name: "Save appearance" })).toBeEnabled();
  });

  it("keeps the selected appearance after the write fails", async () => {
    const user = userEvent.setup();
    const appearance = renderAppearance({
      "PUT /api/v1/config": () => json({ detail: "temporarily_unavailable" }, 503),
    });
    await user.click(await screen.findByRole("radio", { name: "Sage" }));
    await user.click(
      screen.getByRole("checkbox", { name: "Add the PrintStash sample collection" }),
    );
    await user.click(screen.getByRole("button", { name: "Save appearance" }));

    expect(await screen.findByRole("alert")).toBeVisible();
    expect(screen.getByRole("radio", { name: "Sage" })).toBeChecked();
    expect(screen.getByRole("status", { name: "Current path" })).toHaveTextContent(
      "/setup-appearance",
    );
    expect(appearance.requestsWithMethod("POST")).toHaveLength(0);
  });

  it.each([
    { kind: "a member", auth: memberSession(), path: "/" },
    { kind: "a signed-out visitor", auth: adminSession({ user: null }), path: "/login" },
  ])("redirects $kind away from the owner step", async ({ auth, path }) => {
    const appearance = renderAppearance({}, auth);

    expect(await screen.findByText(path)).toBeVisible();
    expect(screen.queryByRole("heading", { name: "Customize previews" })).not.toBeInTheDocument();
    expect(appearance.requestsWithMethod("GET")).toHaveLength(0);
  });
});
