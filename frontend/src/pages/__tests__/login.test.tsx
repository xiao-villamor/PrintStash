/*
 * The only page a signed-out visitor can reach.
 *
 * Two things make it worth its own file. First, "why am I here?" — landing on
 * the login form is the same screen whether the user opened the tab, was thrown
 * out by an expired session, or came back from an identity provider that
 * refused them. Those are different situations and the page has to say which,
 * because a user who does not know their session expired assumes the app broke.
 * The expiry notice is also consumed on read: it explains *this* landing, not
 * every subsequent one.
 *
 * Second, the failure copy. A wrong password is the user's problem to fix and
 * says so plainly; anything else is the server's, and repeating "invalid
 * username or password" for a 500 sends people to reset a password that was
 * always correct.
 *
 * SSO is offered only when the server has it configured — a button leading to an
 * identity provider nobody set up is a dead end — and an "?oidc=success" landing
 * is already mid-exchange, so the form must be busy from the first paint rather
 * than inviting a second sign-in over the top of it.
 */

import "@testing-library/jest-dom/vitest";
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import LoginPage from "@/pages/login";
import { Outlet, useLocation } from "@tanstack/react-router";
import { Link } from "@/lib/link";
import { adminSession, json, renderApp, type RenderAppOptions } from "@/test-support/render";
import { AppShell } from "@/components/app-shell";
import { RouteOutlet } from "@/lib/route-outlet";
import { AuthProvider } from "@/lib/auth-provider";
import type { AuthApi, AuthState } from "@/lib/auth-context";
import { ApiError } from "@/lib/errors";
import type { AuthProvidersRead, UserRead } from "@/types";

const NO_SSO: AuthProvidersRead = { oidc_enabled: false, oidc_display_name: "" };
const WITH_SSO: AuthProvidersRead = { oidc_enabled: true, oidc_display_name: "Authentik" };

/** Signed out — the only state in which this page is the right screen. */
function signedOut(over: Partial<AuthState> = {}): AuthState {
  return adminSession({ user: null, ...over });
}

function renderLogin(options: RenderAppOptions & { providers?: AuthProvidersRead } = {}) {
  const { providers = NO_SSO, auth = signedOut(), routes = {}, ...rest } = options;
  return renderApp(<LoginPage />, {
    auth,
    routes: { "GET /api/v1/auth/providers": json(providers), ...routes },
    ...rest,
  });
}

/**
 * The OIDC outcome is read from `window.location.searchStr`, not from the router:
 * the identity provider redirects the whole browser back here, so the query
 * string is the only thing carrying the result.
 */
function landOn(search: string) {
  window.history.replaceState({}, "", `/login${search}`);
}

const realLocation = window.location;

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  landOn("");
});

afterEach(() => {
  Object.defineProperty(window, "location", { configurable: true, value: realLocation });
  vi.unstubAllGlobals();
});

describe("LoginPage", () => {
  describe("the form", () => {
    it("welcomes the visitor", () => {
      renderLogin();

      expect(screen.getByText("Welcome back")).toBeInTheDocument();
    });

    it("asks for a username", () => {
      renderLogin();

      expect(screen.getByLabelText("Username")).toBeInTheDocument();
    });

    it("asks for a password", () => {
      renderLogin();

      expect(screen.getByLabelText("Password")).toBeInTheDocument();
    });

    it("offers to remember the device", () => {
      renderLogin();

      expect(screen.getByLabelText("Remember me")).toBeInTheDocument();
    });

    it("points a forgotten password to administrator recovery", async () => {
      renderLogin({ auth: signedOut() });

      await userEvent.click(screen.getByRole("button", { name: "Forgot password?" }));

      expect(screen.getByText(/Another administrator can reset it/)).toBeVisible();
      expect(screen.getByRole("link", { name: "How recovery works" })).toHaveAttribute(
        "href",
        expect.stringContaining("first-run.md#forgotten-password"),
      );
    });

    it("says credentials never leave the server", () => {
      // The reassurance is the product's whole pitch; losing it is a
      // self-hosting promise quietly dropped.
      renderLogin();

      expect(
        screen.getByText("Your credentials stay with your self-hosted server."),
      ).toBeInTheDocument();
    });
  });

  describe("signing in", () => {
    it("submits what the visitor typed", async () => {
      const user = userEvent.setup();
      const login = vi.fn<AuthState["login"]>().mockResolvedValue(undefined);
      renderLogin({ auth: signedOut({ login }) });
      await user.type(screen.getByLabelText("Username"), "maker");
      await user.type(screen.getByLabelText("Password"), "hunter2");

      await user.click(screen.getByRole("button", { name: "Sign in" }));

      await waitFor(() =>
        expect(login).toHaveBeenCalledWith("maker", "hunter2", false, expect.any(AbortSignal)),
      );
    });

    it("asks to be remembered when the visitor said so", async () => {
      // "Remember me" is the difference between a session cookie and a token
      // that survives a reboot; dropping it silently logs people out nightly.
      const user = userEvent.setup();
      const login = vi.fn<AuthState["login"]>().mockResolvedValue(undefined);
      renderLogin({ auth: signedOut({ login }) });
      await user.type(screen.getByLabelText("Username"), "maker");
      await user.type(screen.getByLabelText("Password"), "hunter2");
      await user.click(screen.getByLabelText("Remember me"));

      await user.click(screen.getByRole("button", { name: "Sign in" }));

      await waitFor(() =>
        expect(login).toHaveBeenCalledWith("maker", "hunter2", true, expect.any(AbortSignal)),
      );
    });

    it("toggles remember-me from its visible text", async () => {
      // The text is the larger target; a dead label makes people miss the box.
      const user = userEvent.setup();
      renderLogin();
      const box = screen.getByRole("checkbox", { name: "Remember me" });

      await user.click(screen.getByText("Remember me on this device"));
      expect(box).toHaveAttribute("aria-checked", "true");

      await user.click(box);
      expect(box).toHaveAttribute("aria-checked", "false");
    });

    it("says the credentials were wrong for a 401", async () => {
      const user = userEvent.setup();
      renderLogin({
        auth: signedOut({
          login: vi.fn<AuthState["login"]>().mockRejectedValue(new Error("HTTP 401: nope")),
        }),
      });
      await user.type(screen.getByLabelText("Username"), "maker");
      await user.type(screen.getByLabelText("Password"), "wrong");

      await user.click(screen.getByRole("button", { name: "Sign in" }));

      expect(await screen.findByRole("alert")).toHaveTextContent("Invalid username or password.");
    });

    it("reports the server's own failure rather than blaming the password", async () => {
      // Repeating "invalid username or password" for a 500 sends people to
      // reset a password that was always correct.
      const user = userEvent.setup();
      renderLogin({
        auth: signedOut({
          login: vi.fn<AuthState["login"]>().mockRejectedValue(new Error("HTTP 503: down")),
        }),
      });
      await user.type(screen.getByLabelText("Username"), "maker");
      await user.type(screen.getByLabelText("Password"), "hunter2");

      await user.click(screen.getByRole("button", { name: "Sign in" }));

      expect(await screen.findByRole("alert")).toHaveTextContent(
        "The server had a problem. Try again in a moment.",
      );
    });

    it("describes a refusal on both fields", async () => {
      // Screen-reader users get the error announced against the input, not as
      // loose text somewhere on the page.
      const user = userEvent.setup();
      renderLogin({
        auth: signedOut({
          login: vi.fn<AuthState["login"]>().mockRejectedValue(new Error("HTTP 401: nope")),
        }),
      });
      await user.type(screen.getByLabelText("Username"), "maker");
      await user.type(screen.getByLabelText("Password"), "wrong");

      await user.click(screen.getByRole("button", { name: "Sign in" }));

      await waitFor(() =>
        expect(screen.getByLabelText("Username")).toHaveAttribute(
          "aria-describedby",
          "login-error",
        ),
      );
      expect(screen.getByLabelText("Password")).toHaveAttribute("aria-describedby", "login-error");
    });

    it("marks both fields after a refusal, until one of them changes", async () => {
      // A 401 cannot say which of the two was wrong, so both are marked and
      // the banner names both.
      const user = userEvent.setup();
      renderLogin({
        auth: signedOut({
          login: vi.fn<AuthState["login"]>().mockRejectedValue(new Error("HTTP 401: nope")),
        }),
      });
      await user.type(screen.getByLabelText("Username"), "maker");
      await user.type(screen.getByLabelText("Password"), "wrong");

      await user.click(screen.getByRole("button", { name: "Sign in" }));

      await screen.findByRole("alert");
      expect(screen.getByLabelText("Username")).toHaveAttribute("aria-invalid", "true");
      expect(screen.getByLabelText("Password")).toHaveAttribute("aria-invalid", "true");

      await user.type(screen.getByLabelText("Password"), "x");

      expect(screen.getByLabelText("Username")).not.toHaveAttribute("aria-invalid");
      expect(screen.getByLabelText("Password")).not.toHaveAttribute("aria-invalid");
    });

    it("leaves the fields unmarked when the server itself failed", async () => {
      const user = userEvent.setup();
      renderLogin({
        auth: signedOut({
          login: vi.fn<AuthState["login"]>().mockRejectedValue(new Error("HTTP 503: down")),
        }),
      });
      await user.type(screen.getByLabelText("Username"), "maker");
      await user.type(screen.getByLabelText("Password"), "hunter2");

      await user.click(screen.getByRole("button", { name: "Sign in" }));

      await screen.findByRole("alert");
      expect(screen.getByLabelText("Username")).not.toHaveAttribute("aria-invalid");
      expect(screen.getByLabelText("Password")).not.toHaveAttribute("aria-invalid");
    });
  });

  describe("why the visitor is here", () => {
    it("explains a session that expired", async () => {
      window.sessionStorage.setItem("printstash.session-expired", "1");

      renderLogin();

      expect(await screen.findByRole("status")).toHaveTextContent(
        "Session expired. Sign in again to continue.",
      );
    });

    it("says nothing about expiry on an ordinary visit", () => {
      renderLogin();

      expect(screen.queryByRole("status")).toBeNull();
    });

    it("clears the expiry notice once it has been shown", () => {
      // It explains *this* landing. Left set, it reappears on every future
      // sign-in and stops meaning anything.
      window.sessionStorage.setItem("printstash.session-expired", "1");

      renderLogin();

      expect(window.sessionStorage.getItem("printstash.session-expired")).toBeNull();
    });

    it("explains an identity provider that refused", async () => {
      landOn("?oidc_error=access_denied");

      renderLogin();

      expect(await screen.findByRole("alert")).toHaveTextContent(
        "Single sign-on failed. Try again or use local login.",
      );
    });
  });

  describe("single sign-on", () => {
    it("offers nothing when the server has no provider configured", async () => {
      // A button leading to an identity provider nobody set up is a dead end.
      renderLogin();

      await waitFor(() => expect(screen.queryByText("or")).toBeNull());
    });

    it("names the provider the server configured", async () => {
      renderLogin({ providers: WITH_SSO });

      expect(
        await screen.findByRole("button", { name: "Sign in with Authentik" }),
      ).toBeInTheDocument();
    });

    it("sends the visitor to the provider", async () => {
      const user = userEvent.setup();
      const assign = vi.fn<(url: string) => void>();
      Object.defineProperty(window, "location", {
        configurable: true,
        value: { href: realLocation.href, origin: realLocation.origin, search: "", assign },
      });
      renderLogin({ providers: WITH_SSO });

      await user.click(await screen.findByRole("button", { name: "Sign in with Authentik" }));

      expect(assign).toHaveBeenCalledWith(expect.stringContaining("/api/v1/auth/oidc/login"));
    });

    it("still offers local sign-in alongside it", async () => {
      // The provider going down must not lock the operator out of their own
      // self-hosted server.
      renderLogin({ providers: WITH_SSO });

      await screen.findByRole("button", { name: "Sign in with Authentik" });
      expect(screen.getByRole("button", { name: "Sign in" })).toBeEnabled();
    });
  });

  describe("coming back from the provider", () => {
    it("picks up the session the provider granted", async () => {
      const refresh = vi.fn<AuthState["refresh"]>().mockResolvedValue(undefined);
      landOn("?oidc=success");

      renderLogin({ auth: signedOut({ refresh }) });

      await waitFor(() => expect(refresh).toHaveBeenCalled());
    });

    it("holds the form busy while the exchange finishes", () => {
      // The landing is already mid-exchange; an inviting form would let the
      // visitor sign in a second time over the top of it.
      landOn("?oidc=success");

      renderLogin({
        auth: signedOut({
          refresh: vi.fn<AuthState["refresh"]>().mockReturnValue(new Promise(() => {})),
        }),
      });

      expect(screen.getByRole("button", { name: "Sign in" })).toBeDisabled();
    });

    it("falls back to the form when the exchange fails", async () => {
      const refresh = vi.fn<AuthState["refresh"]>().mockRejectedValue(new Error("boom"));
      landOn("?oidc=success");

      renderLogin({ auth: signedOut({ refresh }) });

      expect(await screen.findByRole("alert")).toHaveTextContent(
        "Single sign-on failed. Try again or use local login.",
      );
    });
  });

  describe("a visitor who is already signed in", () => {
    it("shows no form at all", () => {
      // Offering a sign-in to somebody with a session is how a user ends up
      // wondering whether they were logged out.
      renderLogin({ auth: adminSession() });

      expect(screen.queryByLabelText("Username")).toBeNull();
    });
  });

  describe("in Spanish", () => {
    it("renders the form in the chosen language", () => {
      renderLogin({ locale: "es" });

      expect(screen.getByText("Te damos la bienvenida")).toBeInTheDocument();
    });
  });
});

describe("Login entry lifetime", () => {
  it("aborts providers when the Login entry leaves", async () => {
    let signal: AbortSignal | null | undefined;
    const reply = Promise.withResolvers<Response>();
    const view = renderLogin({
      routes: {
        "GET /api/v1/auth/providers": (_url, options) => {
          signal = options?.signal;
          return reply.promise;
        },
      },
    });
    await waitFor(() => expect(signal).toBeDefined());

    view.unmount();
    await act(async () => reply.resolve(json(WITH_SSO)));

    expect(signal?.aborted).toBe(true);
  });

  it("suppresses navigation from a disposed OIDC entry", async () => {
    landOn("?oidc=success");
    const refresh = Promise.withResolvers<void>();
    const user = userEvent.setup();
    renderApp(
      <>
        <Link href="/leave">Leave entry</Link>
        <Outlet />
      </>,
      {
        at: "/login",
        routerRoutes: [
          { path: "/login", element: <LoginPage /> },
          { path: "/leave", element: <p>Another entry</p> },
          { path: "/", element: <p>Private destination</p> },
        ],
        auth: signedOut({ refresh: () => refresh.promise }),
        routes: { "GET /api/v1/auth/providers": json(NO_SSO) },
      },
    );
    await user.click(screen.getByRole("link", { name: "Leave entry" }));

    await act(async () => refresh.resolve());

    expect(screen.getByText("Another entry")).toBeVisible();
    expect(screen.queryByText("Private destination")).not.toBeInTheDocument();
  });

  it("retires the history hint after the login form captures it", async () => {
    const user = userEvent.setup();
    function LoginWithLocation() {
      const returnHref = useLocation({ select: ({ state }) => state.signInReturn });
      return (
        <>
          <output>{returnHref ?? "No pending return"}</output>
          <LoginPage />
        </>
      );
    }
    renderApp(
      <>
        <Link href="/login" state={{ signInReturn: "/models/42?return=%2F%3Fsort%3Ddate-desc" }}>
          Open sign-in
        </Link>
        <Outlet />
      </>,
      {
        at: "/leave",
        routerRoutes: [
          { path: "/login", element: <LoginWithLocation /> },
          { path: "/leave", element: <p>Another entry</p> },
        ],
        auth: signedOut(),
        routes: { "GET /api/v1/auth/providers": json(NO_SSO) },
      },
    );
    await user.click(screen.getByRole("link", { name: "Open sign-in" }));
    expect(await screen.findByText("No pending return")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Sign in" })).toBeVisible();
  });

  it.each(["verification", "verification retry"] as const)(
    "resumes the captured model after cross-tab %s",
    async (flow) => {
      const account: UserRead = {
        id: 8,
        username: "maker",
        email: null,
        is_superuser: false,
        is_active: true,
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      };
      const verified = Promise.withResolvers<UserRead>();
      const getMe = vi.fn<AuthApi["getMe"]>(() => verified.promise);
      if (flow === "verification retry") {
        getMe.mockRejectedValueOnce(new ApiError(503, "unavailable", "unavailable"));
      }
      const api: AuthApi = {
        getMe,
        login: vi.fn<AuthApi["login"]>(),
        logout: vi.fn<AuthApi["logout"]>(),
      };

      function EntryApp() {
        const { pathname, state } = useLocation();
        return (
          <AuthProvider api={api} boundary={pathname === "/login" ? "entry" : "private"}>
            <AppShell>
              {pathname === "/login" && (
                <output>{state.signInReturn ?? "No pending return"}</output>
              )}
              <RouteOutlet />
            </AppShell>
          </AuthProvider>
        );
      }

      renderApp(<EntryApp />, {
        at: "/models/5",
        routerRoutes: [
          { path: "/login", element: <LoginPage /> },
          { path: "/models/5", element: <p>Model 5 opened</p> },
          { path: "/", element: <p>Library opened</p> },
        ],
        auth: signedOut(),
        routes: { "GET /api/v1/auth/providers": json(NO_SSO) },
      });

      await screen.findByText("Welcome back");
      expect(await screen.findByText("No pending return")).toBeVisible();
      act(() => {
        localStorage.setItem("printstash.user", JSON.stringify(account));
        window.dispatchEvent(new StorageEvent("storage", { key: "printstash.user" }));
      });

      if (flow === "verification retry") {
        await userEvent.click(await screen.findByRole("button", { name: "Retry" }));
      }
      await waitFor(() =>
        expect(getMe).toHaveBeenCalledTimes(flow === "verification retry" ? 2 : 1),
      );
      await act(async () => verified.resolve(account));

      expect(await screen.findByText("Model 5 opened")).toBeVisible();
      expect(screen.queryByText("Library opened")).not.toBeInTheDocument();
    },
  );

  it("aborts sign-in when the entry route leaves", async () => {
    const login = Promise.withResolvers<void>();
    let signal: AbortSignal | undefined;
    const user = userEvent.setup();
    renderApp(
      <>
        <Link href="/leave">Leave entry</Link>
        <Outlet />
      </>,
      {
        at: "/login",
        routerRoutes: [
          { path: "/login", element: <LoginPage /> },
          { path: "/leave", element: <p>Another entry</p> },
          { path: "/", element: <p>Private destination</p> },
        ],
        auth: signedOut({
          login: (_username, _password, _remember, caller) => {
            signal = caller;
            return login.promise;
          },
        }),
        routes: { "GET /api/v1/auth/providers": json(NO_SSO) },
      },
    );
    await user.type(screen.getByLabelText("Username"), "maker");
    await user.type(screen.getByLabelText("Password"), "password");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    await user.click(screen.getByRole("link", { name: "Leave entry" }));
    await act(async () => login.resolve());

    expect(signal?.aborted).toBe(true);
    expect(screen.getByText("Another entry")).toBeVisible();
  });

  it("keeps local sign-in quiet when the provider list is unavailable", async () => {
    renderLogin({
      routes: {
        "GET /api/v1/auth/providers": () => json({ detail: "unavailable" }, 503),
      },
    });
    expect(await screen.findByRole("button", { name: "Sign in" })).toBeEnabled();
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
    expect(screen.queryByText("Other sign-in options could not be loaded.")).toBeNull();
  });

  it("rejects duplicate credential submissions", async () => {
    const login = vi.fn<AuthState["login"]>().mockReturnValue(new Promise(() => {}));
    renderLogin({ auth: signedOut({ login }) });
    const form = screen.getByLabelText("Username").closest("form");
    if (!form) throw new Error("Login form missing");
    fireEvent.change(screen.getByLabelText("Username"), { target: { value: "admin" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "secret" } });

    fireEvent.submit(form);
    fireEvent.submit(form);

    expect(login).toHaveBeenCalledTimes(1);
  });

  it("explains each missing field under it instead of a browser bubble", () => {
    const login = vi.fn<AuthState["login"]>();
    renderLogin({ auth: signedOut({ login }) });
    const form = screen.getByLabelText("Username").closest("form");
    if (!form) throw new Error("Login form missing");
    expect(form).toHaveAttribute("novalidate");

    fireEvent.submit(form);

    expect(login).not.toHaveBeenCalled();
    expect(screen.getByLabelText("Username")).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByText("Enter your username.")).toBeVisible();
    expect(screen.getByText("Enter your password.")).toBeVisible();

    fireEvent.change(screen.getByLabelText("Username"), { target: { value: "admin" } });
    expect(screen.queryByText("Enter your username.")).not.toBeInTheDocument();
  });
});
