/** A Home layout from a file or an assistant's link is only a draft until Done stores it. */
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { HomeLayoutPreview, Placement } from "@/lib/api/home";
import { watchDownloads } from "@/test-support/downloads";
import { adminSession, json, renderApp, type RenderAppOptions } from "@/test-support/render";
import { HomeDashboard, HomeEditActions } from "../home-dashboard";
import { useHomeEditor } from "../use-home-editor";

const LAYOUT = "/api/v1/home/layout";
const CLOCK: Placement = { widget: "clock", x: 0, y: 0, w: 3, h: 2 };
const ATTENTION: Placement = { widget: "attention", x: 0, y: 0, w: 4, h: 3 };
const LINK = "/home?layout=attention-0-0-4-3&account=1";

function Home() {
  const editor = useHomeEditor();
  return (
    <>
      <HomeEditActions editor={editor} />
      <HomeDashboard editor={editor} />
    </>
  );
}

function openHome({ routes, at = "/home", ...options }: Omit<RenderAppOptions, "auth"> = {}) {
  const preview: HomeLayoutPreview = { widgets: [ATTENTION], unavailable: [] };
  return renderApp(<Home />, {
    at,
    auth: adminSession({ verified: true }),
    routes: {
      [`GET ${LAYOUT}`]: json({ widgets: [CLOCK], customized: true }),
      [`POST ${LAYOUT}/preview`]: json(preview),
      [`PUT ${LAYOUT}`]: json({ widgets: [ATTENTION], customized: true }),
      "GET /api/v1/fleet/overview": json({ has_printers: false, attention: [], running: [] }),
      "GET /api/v1/inbox/attention": json([]),
      "GET /api/v1/storage/write-state": json({ state: "ready" }),
      ...routes,
    },
    ...options,
  });
}

async function pick(content = "{}") {
  await userEvent.upload(
    await screen.findByLabelText("Home layout file"),
    new File([content], "home.json", { type: "application/json" }),
  );
}

afterEach(() => vi.restoreAllMocks());

describe("HomeLayoutMenu", () => {
  it("downloads the stored layout", async () => {
    const saved = watchDownloads();
    const file = { format: "printstash.home-layout", version: 1, widgets: [CLOCK] };
    openHome({ routes: { [`GET ${LAYOUT}/export`]: json(file) } });

    await userEvent.click(await screen.findByRole("button", { name: "Home layout actions" }));
    await userEvent.click(await screen.findByRole("menuitem", { name: "Export layout" }));

    await waitFor(() => expect(saved).toHaveLength(1));
    expect(saved[0]?.name).toBe("printstash-home.json");
    expect(JSON.parse(await saved[0]!.blob.text())).toEqual(file);
  });

  it("previews a file without storing it", async () => {
    const { requestsWithMethod } = openHome();

    await pick();

    expect(
      await screen.findByRole("button", { name: "Move Requires attention" }),
    ).toBeInTheDocument();
    expect(screen.getByText(/This is a preview\./)).toBeVisible();
    expect(requestsWithMethod("PUT")).toEqual([]);
  });

  it("stores the previewed layout on Done", async () => {
    const { requestsWithMethod } = openHome();
    await pick();

    await userEvent.click(await screen.findByRole("button", { name: "Done" }));

    await waitFor(() =>
      expect(requestsWithMethod("PUT").map(({ body }) => JSON.parse(body))).toEqual([
        { widgets: [ATTENTION] },
      ]),
    );
    await waitFor(() => expect(screen.queryByText(/This is a preview/)).toBeNull());
  });

  it("returns to the stored layout on Cancel", async () => {
    openHome();
    await pick();

    await userEvent.click(await screen.findByRole("button", { name: "Cancel" }));

    expect(await screen.findByRole("region", { name: "Clock" })).toBeInTheDocument();
    expect(screen.queryByText(/This is a preview/)).toBeNull();
  });

  it("names the widgets it left out", async () => {
    openHome({
      routes: {
        [`POST ${LAYOUT}/preview`]: json({ widgets: [ATTENTION], unavailable: ["storage"] }),
      },
    });

    await pick();

    expect(await screen.findByText(/only administrators can see them: Storage/)).toBeVisible();
  });

  it("says when the file is not a layout", async () => {
    openHome();

    await pick("not json");

    expect(await screen.findByText(/This file is not a Home layout/)).toBeVisible();
    expect(screen.getByRole("button", { name: "Customize" })).toBeInTheDocument();
  });
});

describe("HomeLayoutProposal", () => {
  it("previews the layout of an assistant's link once it is accepted", async () => {
    const { requests } = openHome({ at: LINK });

    await userEvent.click(await screen.findByRole("button", { name: "Preview" }));

    expect(
      await screen.findByRole("button", { name: "Move Requires attention" }),
    ).toBeInTheDocument();
    const checked = requests().find(({ url }) => url === `${LAYOUT}/preview`);
    expect(JSON.parse(checked!.body)).toEqual({
      format: "printstash.home-layout",
      version: 1,
      widgets: [ATTENTION],
    });
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("leaves Home alone when the link is dismissed", async () => {
    const { requestsWithMethod } = openHome({ at: LINK });

    await userEvent.click(await screen.findByRole("button", { name: "Cancel" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(await screen.findByRole("button", { name: "Customize" })).toBeInTheDocument();
    expect(requestsWithMethod("POST")).toEqual([]);
  });

  it("refuses a link made for another account", async () => {
    openHome({ at: "/home?layout=attention-0-0-4-3&account=2" });

    expect(await screen.findByText(/link is for a different account/)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Preview" })).toBeNull();
  });

  it("asks for a wider screen where Home cannot be arranged", async () => {
    openHome({ at: LINK, matchesMedia: () => false });

    expect(await screen.findByText(/Open this link on a wider screen/)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Preview" })).toBeNull();
  });

  it("explains a link the server cannot read", async () => {
    openHome({
      at: "/home?layout=nonsense&account=1",
      routes: { [`POST ${LAYOUT}/preview`]: json({ detail: [{ msg: "Input" }] }, 422) },
    });

    await userEvent.click(await screen.findByRole("button", { name: "Preview" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("does not hold a Home layout");
  });
});
