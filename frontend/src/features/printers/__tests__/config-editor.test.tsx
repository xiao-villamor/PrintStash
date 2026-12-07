/** The config gutter counts the textarea's logical lines and follows the selected file's scroll offset. */
import "@testing-library/jest-dom/vitest";
import { fireEvent, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { PrinterConfigEditor } from "../config-editor";
import { json, renderApp, type RouteTable } from "@/test-support/render";

const longFile = "includes/disposable.cfg";
const shortFile = "printer.cfg";
const contents = Array.from({ length: 80 }, (_, index) => `# Source line ${index + 1}\r\n`).join(
  "",
);

function renderConfigEditor(routes: RouteTable = {}, selectedFile: string | null = longFile) {
  return renderApp(<PrinterConfigEditor printerId={4} />, {
    routePath: "/printers/:id",
    at:
      selectedFile === null
        ? "/printers/4?tab=config"
        : `/printers/4?tab=config&${new URLSearchParams({ file: selectedFile })}`,
    routes: {
      "GET /api/v1/printers/4/config/files": json({
        files: [longFile, shortFile].map((path) => ({
          path,
          writable: true,
          size_bytes: 0,
          modified: 0,
        })),
      }),
      "GET /api/v1/printers/4/config/file?": (url) => {
        const path = new URL(url, "http://localhost").searchParams.get("path");
        return json({
          path,
          content: path === longFile ? contents : "[printer]",
          revision: "test-revision",
          writable: true,
        });
      },
      ...routes,
    },
  });
}

function lineNumbers(editor: HTMLElement) {
  const gutter = editor.parentElement?.querySelector("pre");
  if (!gutter) throw new Error("Missing line number gutter");
  return gutter;
}

describe("PrinterConfigEditor", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("counts the trailing blank line in a long CRLF file", async () => {
    renderConfigEditor();
    const editor = await screen.findByRole("textbox", { name: /includes\/disposable\.cfg/ });
    expect(editor).toHaveValue(contents.replaceAll("\r", ""));
    expect(lineNumbers(editor).textContent?.split("\n")).toEqual(
      Array.from({ length: 81 }, (_, index) => String(index + 1)),
    );
  });

  it("moves the gutter by the full source scroll offset", async () => {
    renderConfigEditor();
    const editor = await screen.findByRole("textbox", { name: /includes\/disposable\.cfg/ });
    editor.scrollTop = 933;
    fireEvent.scroll(editor);
    expect(lineNumbers(editor).style.transform).toBe("translateY(-933px)");
  });

  it("opens folders by keyboard without changing the current file", async () => {
    renderConfigEditor();
    const folder = await screen.findByRole("button", { name: "includes" });
    const selectedFile = screen.getByRole("button", { name: "disposable.cfg" });
    folder.focus();
    await userEvent.keyboard("{Enter}");
    expect(folder).toHaveAttribute("aria-expanded", "false");
    expect(selectedFile).not.toBeVisible();
    await userEvent.keyboard("{Enter}");
    expect(selectedFile).toBeVisible();
    expect(selectedFile).toHaveAttribute("aria-current", "true");
    expect(await screen.findByRole("textbox", { name: /includes\/disposable\.cfg/ })).toBeVisible();
  });

  it("resets the editor scroll position on file switch", async () => {
    renderConfigEditor();
    const editor = await screen.findByRole("textbox", { name: /includes\/disposable\.cfg/ });
    editor.scrollTop = 933;
    fireEvent.scroll(editor);

    await userEvent.click(await screen.findByRole("button", { name: shortFile }));
    const next = await screen.findByRole("textbox", { name: /printer\.cfg/ });
    expect(next.scrollTop).toBe(0);
    expect(lineNumbers(next).style.transform).toBe("");
    expect(lineNumbers(next).textContent).toBe("1");
  });

  it("uses the reviewed revision when retrying a conflicted draft", async () => {
    const user = userEvent.setup();
    const original = {
      path: longFile,
      content: "[printer]\n",
      revision: "original",
      writable: true,
    };
    const current = { ...original, content: "[printer]\n# Printer edit\n", revision: "current" };
    const draft = "[printer]\n# Browser edit\n";
    let remote = original;
    const editor = renderConfigEditor({
      "GET /api/v1/printers/4/config/file?": () => json(remote),
      "PUT /api/v1/printers/4/config/file?": (_url, init) => {
        const request: { content: string; base_revision: string } = JSON.parse(String(init?.body));
        if (request.base_revision !== remote.revision)
          return json({ detail: "printer_config_conflict" }, 409);
        remote = { ...remote, content: request.content, revision: "saved" };
        return json(remote);
      },
    });
    const input = await screen.findByRole("textbox", { name: /disposable\.cfg/ });
    fireEvent.change(input, { target: { value: draft } });
    remote = current;
    const save = screen.getByRole("button", { name: "Save file" });
    await user.click(save);

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "This file changed on the printer. Review the current file before saving.",
    );
    expect(save).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Review printer file" }));
    expect(await screen.findByText("# Printer edit", { exact: false })).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Keep draft against current revision" }));
    expect(input).toHaveValue(draft);
    await user.click(save);

    expect(await screen.findByText("Saved to the printer")).toBeVisible();
    expect(editor.requestsWithMethod("PUT").map(({ body }) => JSON.parse(body))).toEqual([
      { content: draft, base_revision: "original" },
      { content: draft, base_revision: "current" },
    ]);
  });

  it("confirms a save whose response was lost by reading back the same draft", async () => {
    const user = userEvent.setup();
    const draft = "[printer]\n# Local adjustment\n";
    let remote = "[printer]\n";
    const app = renderConfigEditor({
      "GET /api/v1/printers/4/config/file?": () =>
        json({
          path: longFile,
          content: remote,
          revision: "test-revision",
          writable: true,
        }),
      "PUT /api/v1/printers/4/config/file?": () => {
        remote = draft;
        return json({ detail: "upstream_timeout" }, 504);
      },
    });
    const input = await screen.findByRole("textbox", { name: /disposable\.cfg/ });
    fireEvent.change(input, { target: { value: draft } });
    fireEvent.keyDown(input, { key: "s", ctrlKey: true });

    expect(await screen.findByRole("alert")).toHaveTextContent("Save could not be confirmed");
    expect(screen.getByRole("button", { name: "Save file" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Review printer file" }));

    expect(await screen.findByText("Saved to the printer")).toBeVisible();
    expect(input).toHaveValue(draft);
    expect(app.requestsWithMethod("PUT")).toHaveLength(1);
  });

  it.each([
    {
      status: 403,
      code: "printer_config_read_only",
      message: "Moonraker refused to write",
      readOnly: true,
    },
    {
      status: 413,
      code: "printer_config_too_large",
      message: "exceeds the editor size limit",
      readOnly: false,
    },
    {
      status: 400,
      code: "invalid_configuration",
      message: "Could not save this configuration file",
      readOnly: false,
    },
  ])(
    "retains the draft when the printer rejects it with $status",
    async ({ status, code, message, readOnly }) => {
      const user = userEvent.setup();
      renderConfigEditor({ "PUT /api/v1/printers/4/config/file?": json({ detail: code }, status) });
      const input = await screen.findByRole("textbox", { name: /disposable\.cfg/ });
      const save = screen.getByRole("button", { name: "Save file" });
      fireEvent.change(input, { target: { value: "# Local draft" } });
      await user.click(save);

      expect(await screen.findByRole("alert")).toHaveTextContent(message);
      expect(input).toHaveValue("# Local draft");
      expect(input).toHaveProperty("readOnly", readOnly);
      expect(save).toHaveProperty("disabled", readOnly);
    },
  );

  it("recovers from a read failure without changing the selected file", async () => {
    const user = userEvent.setup();
    const read = vi
      .fn<() => Response>()
      .mockImplementationOnce(() => json({ detail: "printer_config_file_not_found" }, 404))
      .mockImplementationOnce(() =>
        json({
          path: longFile,
          content: "# Restored",
          revision: "restored",
          writable: true,
        }),
      );
    renderConfigEditor({ "GET /api/v1/printers/4/config/file?": read });

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "no longer available on the printer",
    );
    await user.click(screen.getByRole("button", { name: "Retry file" }));

    expect(await screen.findByRole("textbox", { name: /disposable\.cfg/ })).toHaveValue(
      "# Restored",
    );
    expect(read).toHaveBeenCalledTimes(2);
  });

  it("opens the default file after refreshing a failed file list", async () => {
    const user = userEvent.setup();
    const files = [longFile, "includes/other.cfg", shortFile].map((path) => ({
      path,
      writable: path !== shortFile,
      size_bytes: 0,
      modified: 0,
    }));
    const list = vi
      .fn<() => Response>()
      .mockImplementationOnce(() => json({ detail: "offline" }, 503))
      .mockImplementationOnce(() => json({ files: [] }))
      .mockImplementationOnce(() => json({ files }));
    renderConfigEditor(
      {
        "GET /api/v1/printers/4/config/files": list,
        "GET /api/v1/printers/4/config/file?": json({
          path: shortFile,
          content: "[printer]",
          revision: "read-only",
          writable: false,
        }),
      },
      null,
    );

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Could not list configuration files",
    );
    const refresh = screen.getByRole("button", { name: "Refresh files" });
    await user.click(refresh);
    expect(await screen.findByText("No configuration files available.")).toBeVisible();
    await user.click(refresh);

    const editor = await screen.findByRole("textbox", { name: /printer\.cfg/ });
    const current = screen.getByRole("button", { name: shortFile });
    expect(current).toHaveAttribute("aria-current", "true");
    expect(editor).toHaveProperty("readOnly", true);
    expect(screen.getByRole("status")).toHaveTextContent("Read-only");
    await user.click(current);
    expect(editor).toHaveValue("[printer]");
  });

  it("keeps the editor draft when a write or review returns a different file", async () => {
    const user = userEvent.setup();
    const original = {
      path: longFile,
      content: "# Original",
      revision: "original",
      writable: true,
    };
    const wrongFile = { ...original, path: shortFile, content: "# Wrong file" };
    const read = vi
      .fn<() => Response>()
      .mockImplementationOnce(() => json(original))
      .mockImplementationOnce(() => json(wrongFile))
      .mockImplementationOnce(() => json({ detail: "printer_config_not_text" }, 422))
      .mockImplementationOnce(() =>
        json({ ...original, content: "# On printer", revision: "current" }),
      );
    renderConfigEditor({
      "GET /api/v1/printers/4/config/file?": read,
      "PUT /api/v1/printers/4/config/file?": json(wrongFile),
    });
    const input = await screen.findByRole("textbox", { name: /disposable\.cfg/ });
    fireEvent.change(input, { target: { value: "# Local draft" } });
    await user.click(screen.getByRole("button", { name: "Save file" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Save could not be confirmed");

    const review = screen.getByRole("button", { name: "Review printer file" });
    await user.click(review);
    expect(await screen.findByText("Could not read the configuration file.")).toBeVisible();
    expect(input).toHaveValue("# Local draft");
    await user.click(review);
    expect(
      await screen.findByText("This file is not valid UTF-8 configuration text."),
    ).toBeVisible();
    await user.click(review);
    await user.click(await screen.findByRole("button", { name: "Use printer version" }));

    expect(input).toHaveValue("# On printer");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("keeps the unsaved draft when cancelling a file switch", async () => {
    const user = userEvent.setup();
    const editor = renderConfigEditor();
    const input = await screen.findByRole("textbox", { name: /disposable\.cfg/ });
    fireEvent.change(input, { target: { value: "# Local draft" } });
    await user.click(screen.getByRole("button", { name: shortFile }));
    const confirm = await screen.findByRole("dialog", { name: "Discard unsaved edits?" });
    await user.click(within(confirm).getByRole("button", { name: /^Cancel$/ }));

    expect(input).toHaveValue("# Local draft");
    expect(screen.getByRole("status")).toHaveTextContent("Unsaved edits");
    expect(editor.requestsWithMethod("PUT")).toHaveLength(0);
  });
});
