/** A Library effect still mounted during navigation must leave the new address alone. */
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { GettingStartedReminder } from "@/components/getting-started-reminder";
import { usePathname } from "@/lib/navigation";
import { renderApp } from "@/test-support/render";
import { useLibraryReader } from "../use-library-reader";
import { useLibraryAddress } from "../use-library-address";
import { useCanonicalAddress, useLibraryDestination } from "../use-library-destination";

function LibraryDuringNavigation() {
  const reader = useLibraryReader();
  const address = useLibraryAddress(reader);
  const destination = useLibraryDestination(address, reader.verifiedId);
  useCanonicalAddress(address, destination, false);
  return (
    <>
      <GettingStartedReminder />
      <output>{usePathname()}</output>
    </>
  );
}

describe("useCanonicalAddress", () => {
  it("keeps the guide address when leaving a canonical Library view", async () => {
    renderApp(<LibraryDuringNavigation />, { at: "/?type=all&sort=date-desc" });
    await userEvent.click(screen.getByRole("button", { name: "Resume the getting-started guide" }));
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("/getting-started"));
  });
});
