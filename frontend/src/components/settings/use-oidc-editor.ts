import { useEffect, useRef, useState } from "react";
import { captureEditingBase } from "@/lib/api/editing";
import { onAuthChange } from "@/lib/auth-store";
import { parseApiError } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import { useVaultConfigCommand } from "@/lib/queries/settings-config";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import type { VaultConfigRead, VaultConfigUpdate } from "@/types";
import type { EditingBase } from "@/types/editing";

type OidcDraft = Pick<
  VaultConfigRead,
  | "oidc_enabled"
  | "oidc_issuer_url"
  | "oidc_client_id"
  | "oidc_scopes"
  | "oidc_username_claim"
  | "oidc_groups_claim"
  | "oidc_admin_groups"
  | "oidc_display_name"
  | "oidc_redirect_uri"
  | "oidc_allow_insecure_http"
>;

/** What happens to the stored client secret on the next save. It is never read back. */
type SecretChange = { kind: "keep" } | { kind: "enter"; value: string } | { kind: "remove" };

type SaveProblem = "conflict" | "unconfirmed";
export type ConfigReview =
  | { phase: "idle" }
  | { phase: "required" | "loading"; problem: SaveProblem }
  | { phase: "ready"; problem: SaveProblem; snapshot: VaultConfigRead };

const KEEP_SECRET: SecretChange = { kind: "keep" };

function oidcDraft(config: VaultConfigRead): OidcDraft {
  return {
    oidc_enabled: config.oidc_enabled,
    oidc_issuer_url: config.oidc_issuer_url,
    oidc_client_id: config.oidc_client_id,
    oidc_scopes: config.oidc_scopes,
    oidc_username_claim: config.oidc_username_claim,
    oidc_groups_claim: config.oidc_groups_claim,
    oidc_admin_groups: config.oidc_admin_groups,
    oidc_display_name: config.oidc_display_name,
    oidc_redirect_uri: config.oidc_redirect_uri,
    oidc_allow_insecure_http: config.oidc_allow_insecure_http,
  };
}

/** The canonical full config is the remote owner; this editor keeps only its draft. */
export function useOidcEditor({
  config,
  unavailable,
  reload,
}: {
  config: VaultConfigRead;
  unavailable: boolean;
  reload: () => Promise<VaultConfigRead>;
}) {
  const [chosenDraft, setDraft] = useState(() => oidcDraft(config));
  const [edited, setEdited] = useState(false);
  const [base, setBase] = useState(() => captureEditingBase(config));
  const [review, setReview] = useState<ConfigReview>({ phase: "idle" });
  const [secret, setSecretChange] = useState<SecretChange>(KEEP_SECRET);
  const [retired, setRetired] = useState(false);
  const command = useVaultConfigCommand();
  const live = useRef(true);
  const generation = useRef(0);
  const saving = command.isPending;
  const saved = oidcDraft(config);
  const draft = edited ? chosenDraft : saved;
  const ready = Boolean(draft.oidc_issuer_url.trim() && draft.oidc_client_id.trim());

  useEffect(() => {
    live.current = true;
    const release = onAuthChange(() => {
      generation.current += 1;
      setSecretChange(KEEP_SECRET);
      setRetired(true);
    });
    return () => {
      live.current = false;
      release();
    };
  }, []);

  function change(patch: Partial<OidcDraft>) {
    generation.current += 1;
    if (!edited) setBase(captureEditingBase(config));
    setDraft({ ...draft, ...patch });
    setEdited(true);
  }

  function reset(snapshot: VaultConfigRead) {
    generation.current += 1;
    setDraft(oidcDraft(snapshot));
    setBase(captureEditingBase(snapshot));
    setEdited(false);
    setSecretChange(KEEP_SECRET);
    setReview({ phase: "idle" });
  }

  async function save(reviewedBase?: EditingBase) {
    if (draft.oidc_enabled && !ready) {
      toast.error(uiText("Issuer URL and client ID are required before enabling SSO."));
      return;
    }
    if (unavailable || retired || saving || (review.phase !== "idle" && !reviewedBase)) return;
    const session = getSessionVersion();
    const captured = generation.current;
    const payload: OidcDraft & Pick<VaultConfigUpdate, "oidc_client_secret"> = { ...draft };
    if (secret.kind === "enter" && secret.value) payload.oidc_client_secret = secret.value;
    else if (secret.kind === "remove") payload.oidc_client_secret = "";
    try {
      const acknowledged = await command.mutateAsync({
        session,
        payload,
        base: reviewedBase ?? (edited ? base : captureEditingBase(config)),
      });
      if (!live.current || session !== getSessionVersion()) return;
      if (captured === generation.current) reset(acknowledged);
      toast.success(uiText("Single sign-on settings saved."));
    } catch (error) {
      if (!live.current || session !== getSessionVersion()) return;
      const { status } = parseApiError(error);
      const conflict = status === 412 || status === 428;
      if (conflict || status === 0 || status >= 500)
        setReview({ phase: "required", problem: conflict ? "conflict" : "unconfirmed" });
      toast.error(error);
    }
  }

  async function reviewLatest() {
    if (review.phase === "idle" || review.phase === "loading" || saving) return;
    const session = getSessionVersion();
    const { problem } = review;
    setReview({ phase: "loading", problem });
    try {
      const snapshot = await reload();
      if (live.current && session === getSessionVersion())
        setReview({ phase: "ready", problem, snapshot });
    } catch (error) {
      if (!live.current || session !== getSessionVersion()) return;
      setReview({ phase: "required", problem });
      toast.error(error);
    }
  }

  const secretChanged = secret.kind === "remove" || (secret.kind === "enter" && !!secret.value);
  // SAFETY: `oidcDraft` builds this object from exactly these keys.
  const fields = Object.keys(saved) as (keyof OidcDraft)[];
  return {
    draft,
    ready,
    review,
    retired,
    saving,
    secret,
    disabled: unavailable || saving || retired,
    hasSecret: config.has_oidc_client_secret,
    changed: secretChanged || fields.some((field) => draft[field] !== saved[field]),
    change,
    changeSecret(next: SecretChange) {
      change({});
      setSecretChange(next);
    },
    discard: () => reset(config),
    save: () => save(),
    reviewLatest,
    adoptLatest: reset,
    saveOver: (snapshot: VaultConfigRead) => save(captureEditingBase(snapshot)),
  };
}

export type OidcEditor = ReturnType<typeof useOidcEditor>;
