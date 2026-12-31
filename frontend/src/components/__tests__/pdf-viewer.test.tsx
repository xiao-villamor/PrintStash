/*
 * The PDF viewer reports the renderer's underlying failure instead of hiding
 * the only actionable diagnostic behind a generic preview error.
 */

import "@testing-library/jest-dom/vitest";
import { act, render, screen } from "@testing-library/react";
import { isValidElement } from "react";
import type { DocumentProps, PageProps } from "react-pdf";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.hoisted(() => {
  vi.stubGlobal("DOMMatrix", class DOMMatrixStub {});
});

import { PdfViewer } from "@/components/pdf-viewer";

const documentProps: DocumentProps[] = [];

function renderDocument(props: DocumentProps) {
  documentProps.push(props);
  return <div data-testid="pdf-document" />;
}

class ResizeObserverStub {
  constructor(private readonly measured: () => void) {}
  observe() {
    this.measured();
  }
  disconnect() {}
}

vi.stubGlobal("ResizeObserver", ResizeObserverStub);

function firstPage(): PageProps {
  const page = documentProps.at(-1)?.children;
  if (!isValidElement<PageProps>(page)) throw new Error("Expected a rendered page");
  return page.props;
}

beforeEach(() => {
  documentProps.length = 0;
});

describe("PdfViewer", () => {
  it("shows the underlying PDF.js error when rendering fails", () => {
    render(<PdfViewer file={new Blob(["pdf"])} renderDocument={renderDocument} />);

    act(() => documentProps.at(-1)?.onLoadError?.(new Error("worker crashed")));

    expect(screen.getByText("Could not render this PDF.")).toBeInTheDocument();
    expect(screen.getByText("worker crashed")).toBeInTheDocument();
  });

  it.each([
    { outcome: "cannot be loaded", settle: (page: PageProps) => page.onLoadError?.(new Error()) },
    { outcome: "cannot be drawn", settle: (page: PageProps) => page.onRenderError?.(new Error()) },
  ])("removes the loading mark when the page $outcome", ({ settle }) => {
    vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(800);
    const { container } = render(
      <PdfViewer file={new Blob(["pdf"])} renderDocument={renderDocument} />,
    );
    expect(container.querySelector("[aria-busy=true]")).not.toBeNull();

    act(() => settle(firstPage()));

    expect(container.querySelector("[aria-busy=true]")).toBeNull();
  });
});
