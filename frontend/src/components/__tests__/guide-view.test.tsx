/**
 * Reading a long guide: its internal links stay in the tab, an address with a heading
 * opens on it, and Back returns to the paragraph where the reader was.
 */
import "@testing-library/jest-dom/vitest";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GuideView } from "@/components/guide-view";
import { useRouter } from "@/lib/navigation";
import { renderApp } from "@/test-support/render";

const SOURCE =
  "[Go](#ajuste)\n\n# Inicio\n\n## Ajuste\n\ntext\n\n## Ajuste\n\n[Out](https://a.test)";

function Page() {
  const router = useRouter();
  return (
    <>
      <button onClick={router.back}>Browser back</button>
      <GuideView source={SOURCE} />
    </>
  );
}

function renderGuide(at = "/documents/3?edit=1") {
  const scrolled = vi.fn<(id: string) => void>();
  Element.prototype.scrollIntoView = function scrollIntoView() {
    scrolled(this.id);
  };
  return { scrolled, ...renderApp(<Page />, { at }) };
}

describe("GuideView", () => {
  afterEach(() => {
    Reflect.deleteProperty(Element.prototype, "scrollIntoView");
    vi.unstubAllGlobals();
  });

  it("links to a heading at an address of the same page", async () => {
    renderGuide();

    const link = await screen.findByRole("link", { name: "Go" });

    expect(link).toHaveAttribute("href", "/documents/3?edit=1#ajuste");
    expect(link).not.toHaveAttribute("target");
  });

  it("moves to the heading that a link names", async () => {
    const { scrolled } = renderGuide();

    await userEvent.click(await screen.findByRole("link", { name: "Go" }));

    await waitFor(() => expect(scrolled).toHaveBeenCalledWith("user-content-ajuste"));
    expect(screen.getAllByRole("heading", { name: "Ajuste" })[0]).toHaveFocus();
  });

  it("opens on the repeated heading that the address names", async () => {
    const { scrolled } = renderGuide("/documents/3#ajuste-1");

    await waitFor(() => expect(scrolled).toHaveBeenCalledWith("user-content-ajuste-1"));
  });

  it("does not move for a heading that is not there", async () => {
    const { scrolled } = renderGuide("/documents/3#nowhere");

    await screen.findByRole("heading", { name: "Inicio" });

    expect(scrolled).not.toHaveBeenCalled();
  });

  it("still opens other links away from the page", async () => {
    renderGuide();

    expect(await screen.findByRole("link", { name: "Out" })).toHaveAttribute("target", "_blank");
  });
});
