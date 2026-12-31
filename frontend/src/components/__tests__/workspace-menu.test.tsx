/** Shared account controls retain their navigation owners and offer safe MCP setup destinations. */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { SidebarNav } from "@/components/sidebar-nav";
import { BottomNavBar } from "@/components/bottom-nav-bar";
import { KeyboardShortcuts } from "@/components/keyboard-shortcuts";
import {
  adminSession,
  memberSession,
  renderApp,
  json,
  type RenderAppOptions,
} from "@/test-support/render";
import { usePathname } from "@/lib/navigation";

function Location() {
  return <output aria-label="Location">{usePathname()}</output>;
}
function renderMenu(options: RenderAppOptions & { mobile?: boolean } = {}) {
  const { mobile = false, ...rest } = options;
  return renderApp(
    <>
      {mobile ? <BottomNavBar /> : <SidebarNav />}
      <KeyboardShortcuts />
      <Location />
    </>,
    { routes: { "GET /api/v1/inbox/count": json(0) }, ...rest },
  );
}
async function openMenu(mobile = false) {
  await userEvent.click(screen.getByRole("button", { name: mobile ? "More" : "My workspace" }));
  return screen.getByRole("menu");
}
beforeEach(() => {
  localStorage.clear();
  document.documentElement.classList.remove("dark");
});
describe("WorkspaceMenu", () => {
  it("identifies the current account", async () => {
    renderMenu();
    const menu = await openMenu();
    expect(menu).toHaveTextContent("admin");
    expect(menu).toHaveTextContent("Administrator");
  });
  it("keeps desktop account destinations compact", async () => {
    renderMenu();
    const menu = await openMenu();
    expect(
      within(menu)
        .getAllByRole("menuitem")
        .map((x) => x.textContent),
    ).toEqual([
      "Settings",
      "LanguageEnglish",
      "Connect MCP",
      "Getting started",
      "Docsprintstash.org",
      "Log out",
    ]);
  });
  it("keeps the setup guide out of a member's menu", async () => {
    renderMenu({ auth: memberSession() });
    const menu = await openMenu();
    expect(within(menu).queryByRole("menuitem", { name: "Getting started" })).toBeNull();
  });
  describe("Connect MCP", () => {
    const guide = "https://www.printstash.org/en/docs/guides/mcp-clients/";

    async function openMcpMenu() {
      const workspace = await openMenu();
      const trigger = within(workspace).getByRole("menuitem", { name: "Connect MCP" });
      await userEvent.click(trigger);
      return screen.getByRole("menu", { name: "Connect MCP" });
    }

    it("offers MCP setup to a member", async () => {
      renderMenu({
        auth: memberSession(),
        routes: { "GET /api/v1/config/mcp": json({ url: null }) },
      });
      expect(await openMcpMenu()).toBeVisible();
    });

    it.each(["Escape", "ArrowLeft"])("restores focus to Connect MCP after %s", async (key) => {
      renderMenu({ routes: { "GET /api/v1/config/mcp": json({ url: null }) } });
      const submenu = await openMcpMenu();
      const chatgpt = within(submenu).getByRole("menuitem", { name: /ChatGPT/ });
      chatgpt.focus();
      await userEvent.keyboard(`{${key}}`);
      await waitFor(() =>
        expect(screen.queryByRole("menu", { name: "Connect MCP" })).not.toBeInTheDocument(),
      );
      expect(screen.getByRole("menuitem", { name: "Connect MCP" })).toHaveFocus();
    });

    it("dismisses the menu stack on outside click", async () => {
      renderMenu({ routes: { "GET /api/v1/config/mcp": json({ url: null }) } });
      await openMcpMenu();
      await userEvent.click(document.body);
      await waitFor(() => expect(screen.queryAllByRole("menu")).toHaveLength(0));
    });

    it.each(["https://vault.example.com/mcp", "https://vault.example.com:443/mcp"])(
      "preserves the configured public endpoint %s in Claude prefill",
      async (url) => {
        renderMenu({
          routes: { "GET /api/v1/config/mcp": json({ url }) },
        });
        const submenu = await openMcpMenu();
        const claude = within(submenu).getByRole("menuitem", { name: "Claude" });
        await waitFor(() =>
          expect(claude).toHaveAccessibleDescription("Prefill with your public MCP URL"),
        );
        expect(claude).toHaveAttribute(
          "href",
          `https://claude.ai/customize/connectors?modal=add-custom-connector&connectorName=PrintStash&connectorUrl=${encodeURIComponent(url)}`,
        );
        expect(claude).toHaveAttribute("rel", "noopener noreferrer");
      },
    );

    it.each([
      { label: "disabled MCP", response: json({ url: null }) },
      { label: "a local hostname", response: json({ url: "https://vault.home.arpa/mcp" }) },
      { label: "an IP literal", response: json({ url: "https://192.168.0.10/mcp" }) },
      {
        label: "a nonstandard port",
        response: json({ url: "https://vault.example.com:8443/mcp" }),
      },
      { label: "an insecure address", response: json({ url: "http://vault.example.com/mcp" }) },
      {
        label: "credentials",
        response: json({ url: "https://demo:placeholder@vault.example.com/mcp" }),
      },
      {
        label: "a query string",
        response: json({ url: "https://vault.example.com/mcp?demo=placeholder" }),
      },
      { label: "a fragment", response: json({ url: "https://vault.example.com/mcp#demo" }) },
      { label: "a private path", response: json({ url: "https://vault.example.com/demo/mcp" }) },
      { label: "a malformed endpoint", response: json({ url: "not-an-address" }) },
      { label: "a failed settings request", response: json({}, 503) },
    ])("offers the Claude guide for $label", async ({ response }) => {
      renderMenu({ routes: { "GET /api/v1/config/mcp": response } });
      const submenu = await openMcpMenu();
      const claude = within(submenu).getByRole("menuitem", { name: "Claude" });
      await waitFor(() => expect(claude).toHaveAccessibleDescription("Setup guide"));
      expect(claude).toHaveAttribute("href", `${guide}#claude-on-the-web`);
    });

    it("waits for the MCP settings before offering the Claude link", async () => {
      renderMenu({ routes: { "GET /api/v1/config/mcp": () => new Promise<Response>(() => {}) } });
      const submenu = await openMcpMenu();
      const claude = within(submenu).getByRole("menuitem", { name: "Claude" });
      expect(claude).toHaveAttribute("aria-disabled", "true");
      expect(claude).not.toHaveAttribute("href");
    });

    it("links ChatGPT to the official manual setup", async () => {
      renderMenu({ routes: { "GET /api/v1/config/mcp": json({ url: null }) } });
      const submenu = await openMcpMenu();
      expect(
        within(submenu).getByRole("menuitem", { name: "ChatGPT", description: "Manual setup" }),
      ).toHaveAttribute("href", "https://developers.openai.com/api/docs/guides/custom-mcp-server");
    });

    it("links other assistants to the PrintStash MCP guide", async () => {
      renderMenu({ routes: { "GET /api/v1/config/mcp": json({ url: null }) } });
      const submenu = await openMcpMenu();
      expect(
        within(submenu).getByRole("menuitem", { name: /Other AI assistants/ }),
      ).toHaveAttribute("href", guide);
    });

    it("moves focus across the provider separator", async () => {
      renderMenu({ routes: { "GET /api/v1/config/mcp": json({ url: null }) } });
      const submenu = await openMcpMenu();
      const chatgpt = within(submenu).getByRole("menuitem", { name: "ChatGPT" });
      const separator = within(submenu).getByRole("separator");
      const other = within(submenu).getByRole("menuitem", { name: "Other AI assistants" });
      expect(chatgpt).toAppearBefore(separator);
      expect(separator).toAppearBefore(other);
      await waitFor(() => expect(submenu.contains(document.activeElement)).toBe(true));
      chatgpt.focus();
      await userEvent.keyboard("{ArrowDown}");
      expect(other).toHaveFocus();
    });

    it("uses the active locale for the provider chooser", async () => {
      renderMenu({ routes: { "GET /api/v1/config/mcp": json({ url: null }) } });
      const workspace = await openMenu();
      await userEvent.click(within(workspace).getByRole("menuitem", { name: "Language: English" }));
      const languages = screen.getByRole("menu", { name: "Language" });
      await userEvent.click(within(languages).getByRole("menuitemradio", { name: "Español" }));
      await userEvent.click(within(workspace).getByRole("menuitem", { name: "Conectar MCP" }));
      const submenu = screen.getByRole("menu", { name: "Conectar MCP" });
      expect(
        within(submenu).getByRole("menuitem", {
          name: "ChatGPT",
          description: "Configuración manual",
        }),
      ).toBeVisible();
      expect(
        within(submenu).getByRole("menuitem", { name: /Otros asistentes de IA/ }),
      ).toBeVisible();
    });
  });
  it.each([
    { label: "administrator", auth: adminSession() },
    { label: "member", auth: memberSession() },
  ])("opens the official documentation for a $label", async ({ auth }) => {
    renderMenu({ auth });
    const menu = await openMenu();
    expect(within(menu).getByRole("menuitem", { name: /Docs/ })).toHaveAttribute(
      "href",
      "https://www.printstash.org/docs/",
    );
  });
  it("keeps all mobile destinations reachable", async () => {
    renderMenu({ mobile: true });
    const menu = await openMenu(true);
    for (const name of [
      "Favorites",
      "Profiles",
      "Similar models",
      "Trash",
      "Statistics",
      "Settings",
    ])
      expect(within(menu).getByRole("menuitem", { name })).toBeVisible();
    expect(screen.getByRole("link", { name: "Printers" })).toHaveAttribute("href", "/printers");
  });
  it("omits privileged account destinations for a member", async () => {
    renderMenu({ mobile: true, auth: memberSession() });
    const menu = await openMenu(true);
    expect(within(menu).queryByRole("menuitem", { name: "Statistics" })).not.toBeInTheDocument();
    expect(within(menu).queryByRole("menuitem", { name: "Trash" })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Profiles" })).toHaveAttribute("href", "/profiles");
  });
  it("navigates through the client router", async () => {
    renderMenu();
    const menu = await openMenu();
    await userEvent.click(within(menu).getByRole("menuitem", { name: "Settings" }));
    await waitFor(() =>
      expect(screen.getByRole("status", { name: "Location" })).toHaveTextContent("/settings"),
    );
  });
  it("returns focus to the account trigger after Escape", async () => {
    renderMenu();
    await openMenu();
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("menu")).not.toBeInTheDocument());
    expect(screen.getByRole("button", { name: "My workspace" })).toHaveFocus();
  });
  it("uses the shared explicit theme preference", async () => {
    renderMenu();
    const menu = await openMenu();
    await userEvent.click(within(menu).getByRole("menuitemradio", { name: "Dark" }));
    expect(localStorage.getItem("printstash.theme")).toBe("dark");
    expect(document.documentElement).toHaveClass("dark");
  });
  it("retains the system theme preference", async () => {
    renderMenu();
    const menu = await openMenu();
    await userEvent.click(within(menu).getByRole("menuitemradio", { name: "System" }));
    expect(localStorage.getItem("printstash.theme")).toBe("system");
  });
  it("switches the real locale immediately", async () => {
    renderMenu();
    const menu = await openMenu();
    await userEvent.click(within(menu).getByRole("menuitem", { name: "Language: English" }));
    const languages = screen.getByRole("menu", { name: "Language" });
    await userEvent.click(within(languages).getByRole("menuitemradio", { name: "Español" }));
    expect(await screen.findByRole("menuitem", { name: "Cerrar sesión" })).toBeVisible();
  });
  it.each([
    { label: "takes it", answer: json(null, 204) },
    { label: "refuses it", answer: json({ detail: "maintenance" }, 503) },
  ])("tells the Telegram bot the chosen language when it $label", async ({ answer }) => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    const app = renderMenu({ routes: { "PUT /api/v1/telegram/language": answer } });
    const menu = await openMenu();
    await userEvent.click(within(menu).getByRole("menuitem", { name: "Language: English" }));
    const languages = screen.getByRole("menu", { name: "Language" });
    await userEvent.click(within(languages).getByRole("menuitemradio", { name: "Español" }));
    expect(await screen.findByRole("menuitem", { name: "Cerrar sesión" })).toBeVisible();
    await waitFor(() =>
      expect(app.requestsWithMethod("PUT")).toEqual([
        expect.objectContaining({ body: JSON.stringify({ locale: "es" }) }),
      ]),
    );
  });
  it("keeps keyboard help off mobile More but available from a keyboard", async () => {
    renderMenu({ mobile: true });
    const menu = await openMenu(true);
    expect(within(menu).queryByRole("menuitem", { name: "Keyboard shortcuts" })).toBeNull();
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(menu).not.toBeInTheDocument());
    await userEvent.keyboard("?");
    const help = screen.getByRole("dialog", { name: "Keyboard shortcuts" });
    expect(await within(help).findByText("Find and move around")).toBeVisible();
  });
  it("logs out through the authenticated shell owner", async () => {
    const logout = vi.fn<() => Promise<void>>().mockResolvedValue();
    renderMenu({ auth: adminSession({ logout }) });
    const menu = await openMenu();
    await userEvent.click(within(menu).getByRole("menuitem", { name: "Log out" }));
    expect(logout).toHaveBeenCalledOnce();
    await waitFor(() =>
      expect(screen.getByRole("status", { name: "Location" })).toHaveTextContent("/login"),
    );
  });
  it("offers sign in without a private session", () => {
    renderMenu({ auth: adminSession({ user: null }) });
    expect(screen.getByRole("link", { name: "Sign in" })).toHaveAttribute("href", "/login");
  });
});
