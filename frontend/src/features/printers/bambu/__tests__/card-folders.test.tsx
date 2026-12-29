/** The card is read when someone opens a folder, and a deletion carries the listing's tag. */
import "@testing-library/jest-dom/vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import CardFolders from "@/features/printers/bambu/card-folders";
import { json, renderApp, type RouteTable } from "@/test-support/render";

const video = { name: "video_1.mp4", size_bytes: 2048, delete_etag: '"tag-1"' };
const LISTING = "GET /api/v1/printers/3/card/timelapse";

function show(routes: RouteTable, deletionBlockReason: string | null = null) {
  return renderApp(<CardFolders printerId={3} deletionBlockReason={deletionBlockReason} />, {
    routes,
  });
}

describe("CardFolders", () => {
  it("reads nothing before a folder is opened", async () => {
    const { requests } = show({ [LISTING]: json([video]) });
    expect(await screen.findByRole("button", { name: "Timelapses" })).toBeVisible();
    expect(requests()).toEqual([]);
  });

  it("lists the opened folder", async () => {
    show({ [LISTING]: json([video]) });
    await userEvent.click(await screen.findByRole("button", { name: "Timelapses" }));
    const row = within(await screen.findByRole("listitem"));
    expect(row.getByText("video_1.mp4")).toBeVisible();
    expect(row.getByText(/^2(\.0)? KB$/)).toBeVisible();
  });

  it("says when a folder holds more files than it shows", async () => {
    const videos = Array.from({ length: 1000 }, (_, index) => ({
      ...video,
      name: `video_${index}.mp4`,
    }));
    show({ [LISTING]: json(videos) });
    await userEvent.click(await screen.findByRole("button", { name: "Timelapses" }));
    expect(await screen.findByText(/Only the first 1,?000 files are shown/)).toBeVisible();
  });

  it("deletes a file after a confirmation, then reads the folder again", async () => {
    const { route, requestsWithMethod } = show({
      [LISTING]: json([video]),
      "DELETE /api/v1/printers/3/card/timelapse": new Response(null, { status: 204 }),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Timelapses" }));
    await userEvent.click(await screen.findByRole("button", { name: "Delete video_1.mp4" }));
    const dialog = within(await screen.findByRole("dialog"));
    expect(requestsWithMethod("DELETE")).toEqual([]);
    route({ [LISTING]: json([]) });
    await userEvent.click(dialog.getByRole("button", { name: "Delete" }));
    expect(await screen.findByText("There are no files here.")).toBeVisible();
    expect(requestsWithMethod("DELETE").map(({ url }) => url)).toEqual([
      "/api/v1/printers/3/card/timelapse?name=video_1.mp4",
    ]);
  });

  it("keeps deletion closed with its reason", async () => {
    show({ [LISTING]: json([video]) }, "Developer Mode is off.");
    await userEvent.click(await screen.findByRole("button", { name: "Timelapses" }));
    expect(await screen.findByRole("button", { name: "Delete video_1.mp4" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Download video_1.mp4" })).toBeEnabled();
    expect(screen.getByText("Developer Mode is off.")).toBeVisible();
  });

  it("says the card could not be read when the printer does not answer", async () => {
    show({ [LISTING]: json({ detail: "bambu_ftps_timeout" }, 502) });
    await userEvent.click(await screen.findByRole("button", { name: "Timelapses" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "PrintStash could not read the memory card.",
    );
  });

  it("offers to read a folder again after a failure", async () => {
    const { route } = show({});
    await userEvent.click(await screen.findByRole("button", { name: "Timelapses" }));
    const retry = await screen.findByRole("button", { name: /retry|try again/i });
    route({ [LISTING]: json([video]) });
    await userEvent.click(retry);
    await waitFor(() => expect(screen.getByText("video_1.mp4")).toBeVisible());
  });
});
