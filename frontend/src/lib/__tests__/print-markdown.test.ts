/** Printing waits for document images and cleans up the temporary print sheet. */
import { afterEach, describe, expect, it, vi } from "vitest";
import { printMarkdown } from "@/lib/print-markdown";

const originalDecode = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype, "decode");

afterEach(() => {
  window.dispatchEvent(new Event("afterprint"));
  vi.restoreAllMocks();
  if (originalDecode) Object.defineProperty(HTMLImageElement.prototype, "decode", originalDecode);
  else Reflect.deleteProperty(HTMLImageElement.prototype, "decode");
});

function stubImageDecode(decode: HTMLImageElement["decode"]) {
  Object.defineProperty(HTMLImageElement.prototype, "decode", {
    configurable: true,
    value: decode,
  });
}

describe("printMarkdown", () => {
  it("prints the rendered document once its images have decoded", async () => {
    const decoded = Promise.withResolvers<void>();
    const decode = vi.fn<HTMLImageElement["decode"]>(() => decoded.promise);
    stubImageDecode(decode);
    const print = vi.spyOn(window, "print").mockImplementation(() => {});
    const previousTitle = document.title;
    const content = document.createElement("section");
    content.innerHTML =
      '<button>Edit</button><div class="prose"><p>Assembly</p><img alt="Guide"></div>';

    const pending = printMarkdown("Instructions", content);
    expect(decode).toHaveBeenCalledOnce();
    expect(print).not.toHaveBeenCalled();
    const sheet = document.querySelector(".document-print-sheet");
    expect(sheet?.querySelector("h1")?.textContent).toBe("Instructions");
    expect(sheet?.querySelector("p")?.textContent).toBe("Assembly");
    expect(sheet?.querySelector("button")).toBeNull();
    // Paper is light whatever the screen theme.
    expect(sheet?.getAttribute("data-preview-theme")).toBe("light");
    expect(content.querySelector(".prose img")).not.toBeNull();
    expect(document.title).toBe("Instructions");
    await printMarkdown("Another print", content);
    expect(document.querySelectorAll(".document-print-sheet")).toHaveLength(1);

    decoded.resolve();
    await pending;
    expect(print).toHaveBeenCalledOnce();
    window.dispatchEvent(new Event("afterprint"));
    expect(sheet?.isConnected).toBe(false);
    expect(document.title).toBe(previousTitle);
  });

  it("includes the document even when its attached image cannot decode", async () => {
    const content = document.createElement("section");
    content.innerHTML = '<p>Layer dimensions</p><img alt="Missing guide">';
    stubImageDecode(() => Promise.reject(new Error("Missing image")));
    const print = vi.spyOn(window, "print").mockImplementation(() => {});

    await printMarkdown("Dimensions", content);

    expect(print).toHaveBeenCalledOnce();
    expect(document.querySelector(".document-print-sheet p")?.textContent).toBe("Layer dimensions");
  });

  it("removes all temporary print state when the dialog fails", async () => {
    const failure = new Error("Print unavailable");
    vi.spyOn(window, "print").mockImplementation(() => {
      throw failure;
    });
    const previousTitle = document.title;
    const styleCount = document.head.querySelectorAll("style").length;

    await expect(printMarkdown("Assembly", document.createElement("div"))).rejects.toBe(failure);

    expect(document.title).toBe(previousTitle);
    expect(document.querySelector(".document-print-sheet")).toBeNull();
    expect(document.head.querySelectorAll("style")).toHaveLength(styleCount);
  });
});
