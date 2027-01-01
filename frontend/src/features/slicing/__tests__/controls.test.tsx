/** Expert settings extend the process inspector without changing lightweight installations. */
import { useState } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";
import { formatMessage } from "@/lib/locale";
import { sliceProfile } from "@/test-support/slicing";
import type { SliceSettings, SliceProfile } from "@/types/slicing";
import { Controls } from "../controls";
import english from "../messages/en.json";

const profile: SliceProfile = {
  ...sliceProfile,
  expert_defaults: {
    initial_layer_print_height: 0.2,
    initial_layer_infill_speed: 105,
    initial_layer_acceleration: 1200,
    default_acceleration: 2500,
    inner_wall_acceleration: 1200,
    fan_min_speed: 15,
    fan_max_speed: 75,
    ironing_type: "top",
    support_on_build_plate_only: true,
  },
};

function Inspector({
  installed = profile,
  filamentCount,
  initial,
}: {
  installed?: SliceProfile;
  filamentCount?: number;
  initial?: SliceSettings;
}) {
  const [values, set] = useState<SliceSettings>(
    initial ?? { ...sliceProfile.defaults, wall_loops: 4 },
  );
  return (
    <>
      <Controls
        filamentCount={filamentCount}
        profile={installed}
        values={values}
        plateNumber={null}
        onChange={set}
        text={(key, params) => formatMessage("en", english[key], params)}
      />
      <output aria-label="Effective settings">{JSON.stringify(values)}</output>
    </>
  );
}

function effective() {
  return JSON.parse(screen.getByLabelText("Effective settings").textContent ?? "{}");
}

describe("Controls", () => {
  beforeEach(() => localStorage.removeItem("printstash.slicing.detail"));
  it("selects a separate filament for support interfaces", async () => {
    const user = userEvent.setup();
    const palette = {
      ...profile,
      multicolor: true,
      expert_defaults: { support_filament: 0, support_interface_filament: 0 },
    };
    render(
      <Inspector
        installed={palette}
        filamentCount={2}
        initial={{ ...profile.defaults, wall_loops: 4, enable_support: true }}
      />,
    );
    await user.click(screen.getByRole("radio", { name: "Expert" }));
    await user.click(screen.getByRole("tab", { name: /^Support\b/ }));
    const input = screen.getByRole("combobox", { name: "Support interface filament" });
    expect(input).toHaveDisplayValue("Automatic");
    await user.selectOptions(input, "2");
    expect(effective().expert).toEqual({ support_interface_filament: 2 });
    expect(effective().wall_loops).toBe(4);
    expect(screen.queryByRole("option", { name: "Filament 3" })).toBeNull();
    await user.selectOptions(input, "0");
    expect(effective().expert).toBeUndefined();
  });
  it("lets an operator clear an unavailable interface material", async () => {
    const user = userEvent.setup();
    render(
      <Inspector
        installed={{ ...profile, expert_defaults: { support_interface_filament: 0 } }}
        filamentCount={1}
        initial={{
          ...profile.defaults,
          enable_support: true,
          expert: { support_interface_filament: 2 },
        }}
      />,
    );
    await user.click(screen.getByRole("radio", { name: "Expert" }));
    await user.click(screen.getByRole("tab", { name: /^Support\b/ }));
    expect(screen.getByRole("alert")).toBeVisible();
    await user.selectOptions(
      screen.getByRole("combobox", { name: "Support interface filament" }),
      "0",
    );
    expect(screen.queryByRole("alert")).toBeNull();
  });
  it("opens expert settings from the existing inspector", async () => {
    const user = userEvent.setup();
    render(<Inspector />);
    await user.click(screen.getByRole("radio", { name: "Expert" }));
    fireEvent.change(screen.getByRole("spinbutton", { name: "First layer height" }), {
      target: { value: "0.18" },
    });
    expect(effective().expert).toEqual({ initial_layer_print_height: 0.18 });
    expect(effective().wall_loops).toBe(4);
  });
  it("does not advertise unsupported options", () => {
    render(<Inspector installed={sliceProfile} />);
    expect(screen.queryByRole("radio", { name: "Expert" })).not.toBeInTheDocument();
  });
  it("resets an expert option without removing ordinary edits", async () => {
    const user = userEvent.setup();
    render(<Inspector />);
    await user.click(screen.getByRole("radio", { name: "Expert" }));
    fireEvent.change(screen.getByRole("spinbutton", { name: "First layer height" }), {
      target: { value: "0.18" },
    });
    await user.click(screen.getByRole("button", { name: "Reset First layer height" }));
    expect(effective().expert).toBeUndefined();
    expect(effective().wall_loops).toBe(4);
  });
  it("flags conflicting cooling limits", async () => {
    const user = userEvent.setup();
    render(<Inspector />);
    await user.click(screen.getByRole("radio", { name: "Expert" }));
    await user.click(screen.getByRole("tab", { name: "Other" }));
    const input = screen.getByRole("spinbutton", { name: "Minimum fan speed" });
    fireEvent.change(input, { target: { value: "92" } });
    expect(input).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByRole("alert")).toHaveTextContent(/minimum fan speed/i);
  });
});
