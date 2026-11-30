/** Sliced plate selection shows exactly one toolpath and never reuses another file's plate. */
import { screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { GcodeViewer, type GcodeViewerProps } from "@/components/gcode-viewer";
import { ApiError } from "@/lib/errors";
import { aFilePlate, aMetadata, aRevision } from "@/test-support/factories";
import { json, renderApp } from "@/test-support/render";
import { GcodePreview } from "../gcode-preview";

const sliced = aRevision({ id: 10, file_type: "gcode", original_filename: "project.gcode.3mf" });
const second = aRevision({ id: 11, file_type: "3mf", original_filename: "second.gcode.3mf" });
const revision = aRevision({
  id: 12,
  file_type: "gcode",
  original_filename: "part.gcode",
  is_recommended: true,
});
const bedSizeFor = () => null;

function Toolpath({ url }: GcodeViewerProps) {
  return (
    <>
      <p role="img" aria-label="Toolpath">
        {url}
      </p>
    </>
  );
}

const platesRoute = { "GET /api/v1/files/10/gcode-plates": json({ plates: [2, 10] }) };

// Each render owns a real Query client and transport; only WebGL is replaced.
function preview(files = [sliced]) {
  return <GcodePreview files={files} bedSizeFor={bedSizeFor} ToolpathViewer={Toolpath} />;
}

describe("GcodePreview", () => {
  it("keeps the sliced plate picker outside the toolpath controls", async () => {
    function WithPlateArea() {
      const [target, setTarget] = useState<HTMLDivElement | null>(null);
      return (
        <>
          <div data-testid="plate-area" ref={setTarget} />
          <GcodePreview
            files={[sliced]}
            bedSizeFor={bedSizeFor}
            ToolpathViewer={Toolpath}
            plateContainer={target}
          />
        </>
      );
    }
    renderApp(<WithPlateArea />, { routes: platesRoute });
    const area = screen.getByTestId("plate-area");
    const secondPlate = await within(area).findByRole("button", { name: "Plate 10" });
    expect(
      within(screen.getByRole("complementary", { name: "Toolpath controls" })).queryByRole(
        "group",
        { name: "Sliced plates" },
      ),
    ).not.toBeInTheDocument();
    await userEvent.click(secondPlate);
    expect(secondPlate).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("img", { name: "Toolpath" })).toHaveTextContent("plate_index=10");
  });
  it("opens the corresponding sliced plate using its declared identity", async () => {
    const sources = [
      aFilePlate({ number: 1, name: "Shelf", object_count: 5 }),
      aFilePlate({ number: 2, name: "Wall mount", object_count: 1 }),
    ];
    renderApp(
      <GcodePreview
        files={[sliced]}
        bedSizeFor={bedSizeFor}
        ToolpathViewer={Toolpath}
        sourcePlates={sources}
        selectedSourcePlate={2}
      />,
      {
        routes: {
          "GET /api/v1/files/10/gcode-plates": json({
            plates: [2, 10],
            identities: [
              { number: 10, name: "Wall mount", object_count: 1 },
              { number: 2, name: "Shelf", object_count: 5 },
            ],
          }),
        },
      },
    );
    expect(await screen.findByRole("button", { name: /Plate 10.*Wall mount/ })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(screen.getByRole("img", { name: "Toolpath" })).toHaveTextContent("plate_index=10");
  });

  it("explains when the selected source plate cannot be mapped", async () => {
    const source = aFilePlate({ number: 2, name: "Wall mount", object_count: 1 });
    renderApp(
      <GcodePreview
        files={[sliced]}
        bedSizeFor={bedSizeFor}
        ToolpathViewer={Toolpath}
        sourcePlates={[source]}
        selectedSourcePlate={2}
      />,
      { routes: platesRoute },
    );
    expect(
      await screen.findByText("The selected source plate could not be matched to a sliced plate."),
    ).toBeVisible();
  });

  it("defaults to the first actual sliced plate", async () => {
    renderApp(preview(), { routes: platesRoute });

    expect(await screen.findByRole("img", { name: "Toolpath" })).toHaveTextContent(
      "/files/10/embedded-gcode?plate_index=2",
    );
    expect(screen.getByRole("button", { name: "Plate 02" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("previews the selected plate", async () => {
    renderApp(preview(), { routes: platesRoute });

    await userEvent.click(await screen.findByRole("button", { name: "Plate 10" }));

    expect(screen.getByRole("img", { name: "Toolpath" })).toHaveTextContent(
      "/files/10/embedded-gcode?plate_index=10",
    );
    expect(screen.queryByRole("button", { name: "All plates" })).not.toBeInTheDocument();
  });

  it("switches sliced plates using the keyboard", async () => {
    const user = userEvent.setup();
    renderApp(preview(), { routes: platesRoute });
    const first = await screen.findByRole("button", { name: "Plate 02" });
    first.focus();

    await user.tab();
    expect(screen.getByRole("button", { name: "Plate 10" })).toHaveFocus();
    await user.keyboard("{Enter}");

    expect(screen.getByRole("button", { name: "Plate 10" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(screen.getByRole("img", { name: "Toolpath" })).toHaveTextContent("plate_index=10");
    expect(screen.getByRole("button", { name: "Plate 10" })).toHaveFocus();
  });

  it("retains plate choice after a metadata refresh", async () => {
    const view = renderApp(preview(), { routes: platesRoute });
    await userEvent.click(await screen.findByRole("button", { name: "Plate 10" }));

    view.rerender(preview([{ ...sliced, metadata: aMetadata({ printer_model: "New printer" }) }]));

    expect(screen.getByRole("button", { name: "Plate 10" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(screen.getByRole("img", { name: "Toolpath" })).toHaveTextContent("plate_index=10");
  });

  it("keeps plate selection usable when a toolpath cannot be previewed", async () => {
    renderApp(
      <GcodePreview
        files={[sliced]}
        bedSizeFor={bedSizeFor}
        ToolpathViewer={GcodeViewer}
        viewerProps={{
          privateEventsEnabled: false,
          toolpathFetcher: async () => {
            throw new ApiError(422, "toolpath_invalid", "Invalid toolpath");
          },
        }}
      />,
      { routes: platesRoute },
    );
    expect(await screen.findByRole("alert")).toHaveTextContent("could not be validated");

    await userEvent.click(screen.getByRole("button", { name: "Plate 10" }));

    expect(screen.getByRole("button", { name: "Plate 10" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(screen.getByRole("button", { name: "Plate 02" })).toBeEnabled();
    expect(await screen.findByRole("alert")).toHaveTextContent("could not be validated");
  });

  it("resets plate selection when changing files", async () => {
    renderApp(preview([sliced, second]), {
      routes: {
        ...platesRoute,
        "GET /api/v1/files/11/gcode-plates": json({ plates: [3] }),
      },
    });
    await userEvent.click(await screen.findByRole("button", { name: "Plate 10" }));

    await userEvent.selectOptions(screen.getByRole("combobox", { name: "G-code file" }), "11");

    expect(await screen.findByRole("button", { name: "Plate 03" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(screen.getByRole("img", { name: "Toolpath" })).toHaveTextContent(
      "/files/11/embedded-gcode?plate_index=3",
    );
  });

  it("follows the inspected Revision after an external selection change", () => {
    const other = aRevision({ id: 13, file_type: "gcode", original_filename: "other.gcode" });
    const view = renderApp(
      <GcodePreview
        files={[revision, other]}
        bedSizeFor={bedSizeFor}
        ToolpathViewer={Toolpath}
        selectedFileId={12}
      />,
    );
    expect(screen.getByRole("img", { name: "Toolpath" })).toHaveTextContent("/files/12/toolpath");
    view.rerender(
      <GcodePreview
        files={[revision, other]}
        bedSizeFor={bedSizeFor}
        ToolpathViewer={Toolpath}
        selectedFileId={13}
      />,
    );
    expect(screen.getByRole("img", { name: "Toolpath" })).toHaveTextContent("/files/13/toolpath");
  });

  it("preserves the recommended ordinary G-code preview", () => {
    const view = renderApp(preview([sliced, revision]));

    expect(screen.getByRole("img", { name: "Toolpath" })).toHaveTextContent("/files/12/toolpath");
    expect(view.requests()).toEqual([]);
  });

  it("uses the latest ordinary G-code without a recommendation", () => {
    renderApp(
      preview([aRevision({ id: 1, file_type: "gcode" }), aRevision({ id: 2, file_type: "gcode" })]),
    );

    expect(screen.getByRole("img", { name: "Toolpath" })).toHaveTextContent("/files/2/toolpath");
  });

  it("explains an unsliced archive", async () => {
    renderApp(preview(), { routes: { "GET /api/v1/files/10/gcode-plates": json({ plates: [] }) } });

    expect(await screen.findByText(/This 3MF has no sliced G-code/)).toBeVisible();
    expect(screen.queryByRole("img", { name: "Toolpath" })).not.toBeInTheDocument();
  });

  it("shows loading until discovery completes", async () => {
    const view = renderApp(preview(), {
      routes: {
        "GET /api/v1/files/10/gcode-plates": () => new Promise<Response>(() => {}),
      },
    });

    expect(screen.getByRole("status")).toHaveTextContent("Loading sliced plates…");
    await waitFor(() => expect(view.requests()).toHaveLength(1));
  });

  it("retries a failed discovery", async () => {
    const view = renderApp(preview(), {
      routes: {
        "GET /api/v1/files/10/gcode-plates": json({ detail: "embedded_gcode_busy" }, 429),
      },
    });
    const panel = await screen.findByRole("alert", { name: "Couldn’t load sliced plates" });
    expect(panel.parentElement).toHaveClass("toolpath-notice");
    view.route(platesRoute);

    await userEvent.click(screen.getByRole("button", { name: "Retry" }));

    expect(await screen.findByRole("img", { name: "Toolpath" })).toHaveTextContent("plate_index=2");
  });

  it("forgets a selected artifact removed from the model", async () => {
    const view = renderApp(preview([sliced, second]), {
      routes: {
        ...platesRoute,
        "GET /api/v1/files/11/gcode-plates": json({ plates: [3] }),
      },
    });
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "G-code file" }), "11");
    await screen.findByRole("button", { name: "Plate 03" });

    view.rerender(preview([sliced]));

    expect(await screen.findByRole("button", { name: "Plate 02" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(screen.getByRole("img", { name: "Toolpath" })).toHaveTextContent(
      "/files/10/embedded-gcode?plate_index=2",
    );
  });

  it("renders no preview when no supported file remains", () => {
    const view = renderApp(preview([aRevision({ file_type: "stl" })]));

    expect(screen.queryByRole("img", { name: "Toolpath" })).not.toBeInTheDocument();
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    expect(view.requests()).toEqual([]);
  });

  it("hides the previous toolpath while another archive loads", async () => {
    renderApp(preview([sliced, second]), {
      routes: {
        ...platesRoute,
        "GET /api/v1/files/11/gcode-plates": () => new Promise<Response>(() => {}),
      },
    });
    await screen.findByRole("img", { name: "Toolpath" });

    await userEvent.selectOptions(screen.getByRole("combobox", { name: "G-code file" }), "11");

    expect(screen.getByRole("status")).toHaveTextContent("Loading sliced plates…");
    expect(screen.queryByRole("img", { name: "Toolpath" })).not.toBeInTheDocument();
  });
});
