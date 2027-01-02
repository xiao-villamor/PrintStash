/** Process names may be shared by multiple installed presets for the same machine. */
import { useState } from "react";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { formatMessage } from "@/lib/locale";
import { sliceCatalog, sliceEngine, sliceProfile } from "@/test-support/slicing";
import { offline } from "../materials";
import english from "../messages/en.json";
import { Profiles } from "../profiles";

function ProfilePicker({ sameLabel = false }: { sameLabel?: boolean }) {
  const engines = sameLabel
    ? ["one", "two"].map((id) => ({
        ...sliceEngine,
        id,
        label: "Desk",
        execution: "desktop" as const,
      }))
    : [sliceEngine];
  const [profile, setProfile] = useState(sliceProfile);
  const textured = { ...sliceProfile, id: "x1c-textured", sha256: "f".repeat(64) };
  return (
    <Profiles
      text={(key, values) => formatMessage("en", english[key], values)}
      catalog={{ ...sliceCatalog, profiles: [...sliceCatalog.profiles, textured] }}
      engines={engines}
      engine={engines[0]}
      profile={profile}
      target={offline}
      spoolId={null}
      imported={null}
      restore={null}
      onEngine={vi.fn<() => void>()}
      onProfile={setProfile}
      onTarget={vi.fn<() => void>()}
    />
  );
}

describe("Profiles", () => {
  it("distinguishes providers sharing a visible label", () => {
    render(<ProfilePicker sameLabel />);
    const picker = screen.getByRole("combobox", { name: "Engine" });
    expect(within(picker).getByRole("option", { name: /Desk \(one\)/ })).toHaveValue("one");
    expect(within(picker).getByRole("option", { name: /Desk \(two\)/ })).toHaveValue("two");
  });
  it("disambiguates equivalent process labels by profile ID", async () => {
    const user = userEvent.setup();
    render(<ProfilePicker />);
    const process = screen.getByRole("combobox", { name: "Process" });
    expect(process).toHaveDisplayValue("0.20 mm Standard · x1c-standard");
    expect(within(process).getByRole("option", { name: "0.16 mm Fine" })).toHaveValue("fine");
    await user.selectOptions(
      process,
      within(process).getByRole("option", { name: "0.20 mm Standard · x1c-textured" }),
    );
    expect(process).toHaveValue("x1c-textured");
    expect(process).toHaveAttribute("title", "0.20 mm Standard · x1c-textured");
  });
});
