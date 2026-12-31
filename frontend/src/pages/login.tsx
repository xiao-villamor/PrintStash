"use client";

import { userMessage } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import { useUiLocale } from "@/lib/i18n";

import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { loginProvidersOptions } from "@/features/auth/entry";
import { useLocation } from "@tanstack/react-router";
import {
  clearOidcReturn,
  landingAfterSignIn,
  readOidcReturn,
  signInReturn,
  stageOidcReturn,
} from "@/features/auth/return-destination";
import { useRouter } from "@/lib/navigation";
import { Info } from "lucide-react";
import { PasswordToggle } from "@/components/ui/password-toggle";
import { ErrorState } from "@/components/ui/error-state";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { useAuth } from "@/lib/auth-context";
import { AuthFrame } from "@/components/auth-frame";
import { ExternalSessionRecovery } from "@/components/external-session-recovery";
import { authFieldInput, authFieldLabel } from "@/components/auth-field-classes";
import { consumeSessionExpired } from "@/lib/auth";
import { oidcLoginUrl } from "@/lib/api";
import { useI18n } from "@/lib/i18n";

/** Where an operator learns how a forgotten password is reset; there is no self-service reset. */
const PASSWORD_RECOVERY_DOCS =
  "https://github.com/xiao-villamor/PrintStash/blob/main/docs/first-run.md#forgotten-password";

/** What the OIDC redirect back to /login is telling us, read once from the URL. */
type OidcCallback = "none" | "success" | "failed";

function readOidcCallback(): OidcCallback {
  const params = new URLSearchParams(window.location.search);
  if (params.get("oidc") === "success") return "success";
  if (params.has("oidc_error")) return "failed";
  return "none";
}

const MCP_REQUEST_KEY = "printstash.mcp-request";

function readMcpRequest(): string | null {
  const params = new URLSearchParams(window.location.search);
  const request =
    params.get("mcp_request") ??
    (params.has("oidc") || params.has("oidc_error")
      ? sessionStorage.getItem(MCP_REQUEST_KEY)
      : null);
  return request && /^[A-Za-z0-9_-]{43}$/.test(request) ? request : null;
}

export default function LoginPage() {
  useUiLocale();
  const { login, refresh, user, verified, externalSessionCheck } = useAuth();
  const { t } = useI18n();
  const router = useRouter();
  const location = useLocation();
  const historyReturn = location.state.signInReturn;
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [passwordVisible, setPasswordVisible] = useState(false);
  const [recoveryOpen, setRecoveryOpen] = useState(false);
  const [remember_me, setremember_me] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [missing, setMissing] = useState({ username: false, password: false });
  const [credentialsRefused, setCredentialsRefused] = useState(false);
  const providerRead = useQuery({
    ...loginProvidersOptions(),
    enabled: !user && !externalSessionCheck,
  });
  const providers = providerRead.data;
  const view = useRef<AbortController | null>(null);
  const submitting = useRef(false);
  const [sessionExpired] = useState(consumeSessionExpired);
  // The redirect outcome is fixed by the URL we mounted on, so it is read once
  // rather than re-derived (router.replace below rewrites the query string).
  const [oidcCallback] = useState(readOidcCallback);
  const [mcpRequest] = useState(readMcpRequest);
  const [returnHref] = useState(
    () => signInReturn(historyReturn ?? null) ?? readOidcReturn(oidcCallback !== "none"),
  );
  const [ssoFailed, setSsoFailed] = useState(oidcCallback === "failed");
  // A "?oidc=success" landing is already mid-exchange: the session refresh below
  // starts on mount, so the form is busy from the very first paint.
  const [busy, setBusy] = useState(oidcCallback === "success");

  // Kept out of state so the message follows the locale toggle on this page.
  const error = formError ?? (ssoFailed ? t("auth.ssoFailed") : null);
  const fieldDescription =
    [sessionExpired && !error && "login-session-expired", error && "login-error"]
      .filter(Boolean)
      .join(" ") || undefined;

  useEffect(() => {
    const controller = new AbortController();
    view.current = controller;
    clearOidcReturn();
    return () => controller.abort(new DOMException("login_entry_disposed", "AbortError"));
  }, []);

  useEffect(() => {
    if (!user && historyReturn) {
      // The active form captured the return. Going Back and Forward to this
      // login entry cannot revive an abandoned request.
      router.replace(location.href, { state: { signInReturn: undefined }, resetScroll: false });
    }
  }, [historyReturn, location.href, router, user]);

  useEffect(() => {
    if (mcpRequest) sessionStorage.setItem(MCP_REQUEST_KEY, mcpRequest);
    if (user && mcpRequest) {
      sessionStorage.removeItem(MCP_REQUEST_KEY);
      window.location.replace(`/mcp/consent/${mcpRequest}`);
    }
  }, [mcpRequest, user]);

  useEffect(() => {
    if (oidcCallback !== "success") return;
    const controller = new AbortController();
    void refresh(controller.signal)
      .catch(() => {
        if (!controller.signal.aborted) setSsoFailed(true);
      })
      .finally(() => {
        if (!controller.signal.aborted) setBusy(false);
      });
    return () => controller.abort(new DOMException("oidc_entry_disposed", "AbortError"));
  }, [oidcCallback, refresh]);

  useEffect(() => {
    if (user && !mcpRequest)
      router.replace(verified === false ? "/" : landingAfterSignIn(user.id, returnHref));
  }, [mcpRequest, returnHref, router, user, verified]);

  // Keep the entry mounted while its session changes. It owns the one-shot
  // destination captured from history, as well as an outstanding MCP or OIDC flow.
  if (externalSessionCheck) return <ExternalSessionRecovery check={externalSessionCheck} />;
  if (user) return null;

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    const controller = view.current;
    if (!controller || controller.signal.aborted || submitting.current || busy) return;
    const nextMissing = { username: !username.trim(), password: !password };
    setMissing(nextMissing);
    if (nextMissing.username || nextMissing.password) {
      // A new field problem replaces the previous server answer instead of sitting beside it.
      setFormError(null);
      document.getElementById(nextMissing.username ? "username" : "password")?.focus();
      return;
    }
    submitting.current = true;
    setFormError(null);
    setCredentialsRefused(false);
    setSsoFailed(false);
    setBusy(true);
    try {
      await login(username, password, remember_me, controller.signal);
    } catch (err) {
      if (controller.signal.aborted) return;
      if (err instanceof Error && err.message.includes("401")) {
        setFormError(t("auth.invalid"));
        setCredentialsRefused(true);
      } else {
        setFormError(userMessage(err));
      }
    } finally {
      submitting.current = false;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return (
    <AuthFrame layout="signin" note={t("auth.local")}>
      <h1 className="text-2xl font-semibold tracking-tight text-foreground">{t("auth.welcome")}</h1>
      <p className="mt-1.5 text-sm leading-relaxed text-muted-foreground">
        {t("auth.description")}
      </p>

      <form onSubmit={handleSubmit} noValidate className="mt-6 grid gap-4">
        {sessionExpired && !error && (
          <div
            id="login-session-expired"
            role="status"
            className="flex items-start gap-2.5 rounded-md border border-border bg-muted/50 px-3 py-2.5 text-sm font-medium text-foreground"
          >
            <Info className="mt-px h-4 w-4 shrink-0 text-muted-foreground" aria-hidden />
            <p>{t("auth.expired")}</p>
          </div>
        )}

        {error && (
          <div id="login-error">
            <ErrorState message={error} className="border-destructive/40 bg-destructive/10" />
          </div>
        )}

        <div className="grid gap-1.5">
          <label htmlFor="username" className={authFieldLabel}>
            {t("auth.username")}
          </label>
          <Input
            id="username"
            type="text"
            value={username}
            onChange={(e) => {
              setUsername(e.target.value);
              setCredentialsRefused(false);
              setMissing((current) => ({ ...current, username: false }));
            }}
            aria-invalid={missing.username || credentialsRefused ? true : undefined}
            aria-describedby={
              [fieldDescription, missing.username && "login-username-error"]
                .filter(Boolean)
                .join(" ") || undefined
            }
            autoComplete="username"
            autoCapitalize="none"
            spellCheck={false}
            autoFocus
            required
            className={authFieldInput}
          />
          {missing.username && (
            <p id="login-username-error" role="alert" className="text-xs text-destructive">
              {t("auth.usernameRequired")}
            </p>
          )}
        </div>

        <div className="grid min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-x-2 gap-y-1.5">
          <label htmlFor="password" className={`col-start-1 row-start-1 ${authFieldLabel}`}>
            {t("auth.password")}
          </label>
          <div className="relative col-span-2 row-start-2">
            <Input
              id="password"
              type={passwordVisible ? "text" : "password"}
              value={password}
              onChange={(e) => {
                setPassword(e.target.value);
                setCredentialsRefused(false);
                setMissing((current) => ({ ...current, password: false }));
              }}
              aria-invalid={missing.password || credentialsRefused ? true : undefined}
              aria-describedby={
                [fieldDescription, missing.password && "login-password-error"]
                  .filter(Boolean)
                  .join(" ") || undefined
              }
              autoComplete="current-password"
              required
              className={`${authFieldInput} pr-10`}
            />
            <PasswordToggle
              visible={passwordVisible}
              onToggle={() => setPasswordVisible((visible) => !visible)}
              label={t(passwordVisible ? "setup.hideField" : "setup.showField", {
                field: t("auth.password"),
              })}
              controls="password"
            />
          </div>
          <Button
            type="button"
            variant="ghost"
            className="col-start-2 row-start-1 h-auto min-h-6 p-0 text-xs font-normal text-muted-foreground underline-offset-2 hover:bg-transparent hover:underline"
            aria-expanded={recoveryOpen}
            aria-controls="login-password-recovery"
            onClick={() => setRecoveryOpen((open) => !open)}
          >
            {t("auth.forgotAction")}
          </Button>
          {missing.password && (
            <p
              id="login-password-error"
              role="alert"
              className="col-span-2 text-xs text-destructive"
            >
              {t("auth.passwordRequired")}
            </p>
          )}
          <p
            id="login-password-recovery"
            hidden={!recoveryOpen}
            className="col-span-2 text-xs leading-relaxed text-muted-foreground"
          >
            {t("auth.forgotHelp")}{" "}
            <a
              href={PASSWORD_RECOVERY_DOCS}
              target="_blank"
              rel="noreferrer"
              className="font-medium text-foreground underline underline-offset-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              {t("auth.forgotLink")}
            </a>
          </p>
        </div>

        {/* The whole row toggles the box, as a native checkbox label would. */}
        <label className="flex min-h-6 w-fit cursor-action items-center gap-2.5 text-field text-foreground">
          <Checkbox
            checked={remember_me}
            onChange={setremember_me}
            ariaLabel={uiText("Remember me")}
          />
          <span>{t("auth.remember")}</span>
        </label>

        <Button type="submit" loading={busy} className="w-full">
          {t("auth.signIn")}
        </Button>
      </form>

      {providers?.oidc_enabled && (
        <>
          <div
            role="separator"
            className="my-4 flex items-center gap-3 text-xs text-muted-foreground"
          >
            <span className="h-px flex-1 bg-border" />
            <span>{t("auth.or")}</span>
            <span className="h-px flex-1 bg-border" />
          </div>
          <Button
            type="button"
            variant="outline"
            className="w-full"
            disabled={busy}
            onClick={() => {
              if (!mcpRequest) stageOidcReturn(returnHref);
              window.location.assign(oidcLoginUrl());
            }}
          >
            {t("auth.signInWith", { provider: providers.oidc_display_name })}
          </Button>
        </>
      )}
    </AuthFrame>
  );
}
