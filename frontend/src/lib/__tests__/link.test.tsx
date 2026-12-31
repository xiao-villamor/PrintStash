/** Internal links preserve Router push/replace history and their complete destination. */
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useLocation } from "@tanstack/react-router";
import { TestRouter } from "@/test-support/router";
import { useRouter } from "@/lib/navigation";
import { describe, expect, it } from "vitest";
import { Link, StaticLink } from "@/lib/link";

function Navigation({ replace }: { replace: boolean }) {
  const location = useLocation();
  const navigation = useRouter();
  return (
    <>
      <Link href="/models/7?tab=files#preview" replace={replace}>
        Open model
      </Link>
      <button onClick={() => void navigation.back()}>Back</button>
      <output aria-label="Location">
        {location.pathname}
        {location.searchStr}
        {location.hash ? `#${location.hash}` : ""}
      </output>
    </>
  );
}

describe("Link", () => {
  it.each([
    {
      replace: false,
      back: "/library",
      behaviour: "follows a library link through client navigation",
    },
    { replace: true, back: "/earlier", behaviour: "replaces the current entry when requested" },
  ])("$behaviour", async ({ replace, back }) => {
    const user = userEvent.setup();
    render(
      <TestRouter initialEntries={["/earlier", "/library"]}>
        <Navigation replace={replace} />
      </TestRouter>,
    );
    expect(screen.getByRole("link", { name: "Open model" })).toHaveAttribute(
      "href",
      "/models/7?tab=files#preview",
    );
    await user.click(screen.getByRole("link", { name: "Open model" }));
    expect(screen.getByLabelText("Location")).toHaveTextContent("/models/7?tab=files#preview");
    await user.click(screen.getByRole("button", { name: "Back" }));
    expect(screen.getByLabelText("Location")).toHaveTextContent(back);
  });
});

function StaticNavigation({ onClick }: { onClick?: (event: { preventDefault(): void }) => void }) {
  const location = useLocation();
  return (
    <>
      <StaticLink
        href="/models/7?tab=files#preview"
        state={() => ({ libraryOrigin: "origin-entry" })}
        onClick={onClick}
      >
        Open model
      </StaticLink>
      <output aria-label="Location">
        {location.pathname}
        {location.searchStr}
        {location.hash ? `#${location.hash}` : ""}
      </output>
      <output aria-label="Origin">{String(location.state.libraryOrigin ?? "")}</output>
    </>
  );
}

describe("StaticLink", () => {
  it("navigates a plain click through the Router with the state of that moment", async () => {
    const user = userEvent.setup();
    render(
      <TestRouter initialEntries={["/library"]}>
        <StaticNavigation />
      </TestRouter>,
    );
    expect(screen.getByRole("link", { name: "Open model" })).toHaveAttribute(
      "href",
      "/models/7?tab=files#preview",
    );
    await user.click(screen.getByRole("link", { name: "Open model" }));
    expect(screen.getByLabelText("Location")).toHaveTextContent("/models/7?tab=files#preview");
    expect(screen.getByLabelText("Origin")).toHaveTextContent("origin-entry");
  });
  it.each([{ ctrlKey: true }, { metaKey: true }, { shiftKey: true }, { button: 1 }])(
    "leaves the native gesture %j to the browser",
    (gesture) => {
      render(
        <TestRouter initialEntries={["/library"]}>
          <StaticNavigation />
        </TestRouter>,
      );
      expect(fireEvent.click(screen.getByRole("link", { name: "Open model" }), gesture)).toBe(true);
      expect(screen.getByLabelText("Location")).toHaveTextContent("/library");
    },
  );
  it("respects a click its owner already handled", async () => {
    const user = userEvent.setup();
    render(
      <TestRouter initialEntries={["/library"]}>
        <StaticNavigation onClick={(event) => event.preventDefault()} />
      </TestRouter>,
    );
    await user.click(screen.getByRole("link", { name: "Open model" }));
    expect(screen.getByLabelText("Location")).toHaveTextContent("/library");
  });
});
