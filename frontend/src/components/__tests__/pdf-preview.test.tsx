/** A PDF whose viewer cannot be downloaded says so, instead of loading forever. */
import "@testing-library/jest-dom/vitest";
import { screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { PdfPreview } from "@/components/pdf-preview";
import { pdfViewer } from "@/components/pdf-viewer-loader";
import { renderApp } from "@/test-support/render";

describe("PdfPreview", () => {
  it("offers a reload when the viewer's code cannot be downloaded", async () => {
    vi.spyOn(pdfViewer, "load").mockRejectedValue(new Error("offline"));

    renderApp(<PdfPreview file={new Blob(["pdf"])} />);

    expect(await screen.findByRole("alert")).toHaveTextContent(/Reload the page and try again/);
    expect(screen.getByRole("button", { name: "Reload page" })).toBeVisible();
  });
});
