/** The camera photo of a print shows small in its row and opens large. */
import "@testing-library/jest-dom/vitest";
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { finishPhotoOf, PrintPhoto } from "@/features/printers/outcomes";
import { renderApp } from "@/test-support/render";

const job = { id: 7, finish_photo_id: 12, finished_at: "2026-12-28T10:00:00Z" };
const PATH = "/api/v1/printers/4/jobs/7/photos/12";

describe("PrintPhoto", () => {
  it("opens the original of the thumbnail it shows", async () => {
    renderApp(<PrintPhoto photo={finishPhotoOf(job, 4, "Benchy")} />);
    const open = screen.getByRole("button", { name: "Open the photo of Benchy" });
    expect(within(open).getByAltText("")).toHaveAttribute(
      "src",
      expect.stringContaining(`${PATH}?size=thumbnail`),
    );

    await userEvent.click(open);

    const dialog = within(screen.getByRole("dialog", { name: "Benchy" }));
    expect(dialog.getByRole("img", { name: "Photo of Benchy when it ended" })).toHaveAttribute(
      "src",
      expect.stringContaining(`${PATH}?size=original`),
    );
  });

  it("says when the original cannot be read", async () => {
    renderApp(<PrintPhoto photo={finishPhotoOf(job, 4, "Benchy")} />);
    await userEvent.click(screen.getByRole("button", { name: "Open the photo of Benchy" }));

    fireEvent.error(screen.getByRole("img", { name: "Photo of Benchy when it ended" }));

    expect(await screen.findByText("The photo could not be loaded.")).toBeVisible();
  });

  it("returns to the thumbnail when it closes", async () => {
    renderApp(<PrintPhoto photo={finishPhotoOf(job, 4, "Benchy")} />);
    const open = screen.getByRole("button", { name: "Open the photo of Benchy" });
    await userEvent.click(open);

    await userEvent.keyboard("{Escape}");

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(open).toHaveFocus();
  });
});

describe("finishPhotoOf", () => {
  it.each([
    { reason: "the print has no photo", photo: null, printer: 4 },
    { reason: "its printer is gone", photo: 12, printer: null },
  ])("shows nothing when $reason", ({ photo, printer }) => {
    renderApp(
      <PrintPhoto photo={finishPhotoOf({ ...job, finish_photo_id: photo }, printer, "Benchy")} />,
    );

    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });
});
