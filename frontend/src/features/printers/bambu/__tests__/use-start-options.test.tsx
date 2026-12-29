/** An option nobody touched is not sent, and only what every target supports is offered. */
import "@testing-library/jest-dom/vitest";
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { useStartOptions } from "@/features/printers/bambu/use-start-options";
import { aPrinter } from "@/test-support/factories";
import { renderApp } from "@/test-support/render";
import type { PrinterRead } from "@/types";

const p1s = aPrinter({ id: 1, start_options: ["bed_levelling", "timelapse"] });
const a1 = aPrinter({ id: 2, start_options: ["bed_levelling", "flow_calibration", "timelapse"] });

function Draft({ plate = "1", targets }: { plate?: string; targets: PrinterRead[] }) {
  const options = useStartOptions(plate, targets);
  return (
    <>
      {options.field}
      <output aria-label="Sent to 1">{JSON.stringify(options.of(1)) ?? "nothing"}</output>
      <output aria-label="Sent to 9">{JSON.stringify(options.of(9)) ?? "nothing"}</output>
    </>
  );
}

describe("useStartOptions", () => {
  it("sends only what someone decided", async () => {
    renderApp(<Draft targets={[p1s]} />);
    expect(screen.getByLabelText("Sent to 1")).toHaveTextContent("nothing");
    await userEvent.selectOptions(await screen.findByLabelText("Timelapse video"), "On");
    await userEvent.selectOptions(screen.getByLabelText("Bed leveling"), "Off");
    expect(screen.getByLabelText("Sent to 1")).toHaveTextContent(
      JSON.stringify({ bed_levelling: false, timelapse: true }),
    );
  });

  it("gives a decision back to the printer", async () => {
    renderApp(<Draft targets={[p1s]} />);
    await userEvent.selectOptions(await screen.findByLabelText("Timelapse video"), "On");
    await userEvent.selectOptions(screen.getByLabelText("Timelapse video"), "Printer decides");
    expect(screen.getByLabelText("Sent to 1")).toHaveTextContent("nothing");
  });

  it("offers only what every selected printer supports", async () => {
    renderApp(<Draft targets={[a1, p1s]} />);
    expect(await screen.findByLabelText("Timelapse video")).toBeVisible();
    expect(screen.queryByLabelText("Flow calibration")).not.toBeInTheDocument();
  });

  it("forgets the choice when the plate changes", async () => {
    const { rerender } = renderApp(<Draft targets={[p1s]} />);
    await userEvent.selectOptions(await screen.findByLabelText("Timelapse video"), "On");
    rerender(<Draft plate="2" targets={[p1s]} />);
    expect(screen.getByLabelText("Sent to 1")).toHaveTextContent("nothing");
  });

  it("sends nothing to a printer outside the choice", async () => {
    renderApp(<Draft targets={[p1s]} />);
    await userEvent.selectOptions(await screen.findByLabelText("Timelapse video"), "On");
    expect(screen.getByLabelText("Sent to 9")).toHaveTextContent("nothing");
  });
});
