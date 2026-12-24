import { Globe } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { browserLastUsed } from "@/components/settings/settings-format";
import { SettingsRowMenu, SettingsStatus } from "@/components/settings-card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { onAuthChange } from "@/lib/auth-store";
import { parseApiError, userMessage } from "@/lib/errors";
import { useI18n } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { getSessionVersion } from "@/lib/session-transport";
import type { BrowserDeviceRead } from "@/types";

/** A connected browser at rest: what it is, that it works, and its menu. */
export function BrowserSummary({
  name,
  lastUsedAt,
  busy,
  onRename,
  onDisconnect,
}: {
  name: string;
  lastUsedAt: string | null;
  busy: boolean;
  onRename?: () => void;
  onDisconnect: () => void;
}) {
  return (
    <div className="settings-list-row">
      <div className="flex items-center gap-3">
        <Globe className="size-4 shrink-0 text-muted-foreground" aria-hidden />
        <div className="min-w-0">
          <p className="text-sm font-medium">{name}</p>
          <p className="text-field text-muted-foreground">{browserLastUsed(lastUsedAt)}</p>
        </div>
      </div>
      <div>
        <SettingsStatus tone="success">{uiText("Connected")}</SettingsStatus>
        <SettingsRowMenu
          label={uiText("More actions for {value1}", { value1: name })}
          disabled={busy}
          items={[
            ...(onRename ? [{ label: uiText("Rename"), onSelect: onRename }] : []),
            { label: uiText("Disconnect"), danger: true, onSelect: onDisconnect },
          ]}
        />
      </div>
    </div>
  );
}

type BrowserReview =
  | { phase: "idle" }
  | { phase: "required" }
  | { phase: "ready"; snapshot: BrowserDeviceRead }
  | { phase: "denied" };

/**
 * One paired browser: its name, which another tab may be editing, and its menu.
 * A rename that lost the race asks for a review before it is written again.
 */
export function BrowserDeviceRow({
  device,
  busy,
  onSave,
  onReview,
  onRevoke,
}: {
  device: BrowserDeviceRead;
  busy: string | null;
  onSave: (device: BrowserDeviceRead, name: string) => Promise<BrowserDeviceRead>;
  onReview: (id: number) => Promise<BrowserDeviceRead>;
  onRevoke: (device: BrowserDeviceRead) => void;
}) {
  const { t } = useI18n();
  // No copied server list: this snapshot exists only after a deliberate edit/adoption.
  const [draft, setDraft] = useState<{ base: BrowserDeviceRead; name: string } | null>(null);
  const [review, setReview] = useState<BrowserReview>({ phase: "idle" });
  const [error, setError] = useState<string | null>(null);
  const [renaming, setRenaming] = useState(false);
  const live = useRef(true);
  useEffect(() => {
    live.current = true;
    const release = onAuthChange(() => {
      setRenaming(false);
      setDraft(null);
      setReview({ phase: "idle" });
      setError(null);
    });
    return () => {
      live.current = false;
      release();
    };
  }, []);
  const current = (session: number) => live.current && session === getSessionVersion();
  const revoked = device.revoked_at !== null || draft?.base.revoked_at != null;
  const name = draft?.name ?? device.name;
  const snapshot = review.phase === "ready" ? review.snapshot : null;
  const replaced = snapshot !== null && snapshot.edit_epoch !== (draft?.base ?? device).edit_epoch;
  const edited = name.trim() !== (draft?.base ?? device).name;

  function failure(cause: unknown) {
    if ([401, 403, 404].includes(parseApiError(cause).status)) {
      setDraft(null);
      setReview({ phase: "denied" });
    } else setReview({ phase: "required" });
    setError(userMessage(cause));
  }
  async function save(revised: boolean) {
    if (!draft || !edited || busy !== null || !name.trim()) return;
    if (revised ? !snapshot || replaced || snapshot.revoked_at !== null : review.phase !== "idle")
      return;
    const session = getSessionVersion();
    setError(null);
    try {
      await onSave(revised && snapshot ? snapshot : draft.base, name.trim());
      if (current(session)) {
        setRenaming(false);
        setDraft(null);
        setReview({ phase: "idle" });
      }
    } catch (cause) {
      if (current(session)) failure(cause);
    }
  }
  async function reviewCurrent() {
    const session = getSessionVersion();
    setError(null);
    setReview({ phase: "required" });
    try {
      const next = await onReview(device.id);
      if (current(session)) setReview({ phase: "ready", snapshot: next });
    } catch (cause) {
      if (current(session)) failure(cause);
    }
  }
  if (review.phase === "denied") return <p role="alert">{error}</p>;
  const editing = !revoked && (renaming || draft !== null || review.phase !== "idle");
  return (
    <div role="listitem" className="settings-list-item">
      {editing ? (
        <form
          className="settings-list-row"
          onSubmit={(event) => {
            event.preventDefault();
            void save(false);
          }}
        >
          <Input
            aria-label={t("settings.pairedBrowsers.name", { name: device.name })}
            value={name}
            onChange={(event) =>
              setDraft({ base: draft?.base ?? device, name: event.target.value })
            }
            disabled={busy !== null}
            maxLength={128}
            required
            pattern={".*\\S.*"}
            autoFocus
            className="max-w-sm"
          />
          <div>
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={busy !== null}
              onClick={() => {
                setRenaming(false);
                setDraft(null);
                setReview({ phase: "idle" });
                setError(null);
              }}
            >
              {t("Cancel")}
            </Button>
            <Button
              type="submit"
              size="sm"
              disabled={!edited || review.phase !== "idle" || busy !== null}
              loading={busy === `rename-${device.id}`}
              aria-label={t("settings.pairedBrowsers.saveName")}
            >
              {t("Save")}
            </Button>
          </div>
        </form>
      ) : (
        <BrowserSummary
          name={device.name}
          lastUsedAt={device.last_used_at}
          busy={busy !== null}
          onRename={() => setRenaming(true)}
          onDisconnect={() => onRevoke(device)}
        />
      )}
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      {review.phase !== "idle" && (
        <div role="status" className="space-y-2 text-sm">
          <p>{t("settings.pairedBrowsers.reviewRequired")}</p>
          {snapshot && <p>{t("settings.pairedBrowsers.currentName", { name: snapshot.name })}</p>}
          {replaced && <p>{t("settings.pairedBrowsers.replaced")}</p>}
          {snapshot?.revoked_at && <p>{t("settings.pairedBrowsers.revoked")}</p>}
          <div className="flex flex-wrap gap-2">
            <Button
              size="sm"
              variant="outline"
              disabled={busy !== null}
              onClick={() => void reviewCurrent()}
            >
              {t("Review current values")}
            </Button>
            {snapshot && (
              <>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={busy !== null}
                  onClick={() => {
                    setDraft({ base: snapshot, name: snapshot.name });
                    setReview({ phase: "idle" });
                    setError(null);
                  }}
                >
                  {t("Use current values")}
                </Button>
                <Button
                  size="sm"
                  disabled={
                    busy !== null ||
                    replaced ||
                    snapshot.revoked_at !== null ||
                    !edited ||
                    !name.trim()
                  }
                  onClick={() => void save(true)}
                >
                  {t("Save revised changes")}
                </Button>
              </>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
