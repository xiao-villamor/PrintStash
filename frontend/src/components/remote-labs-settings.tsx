import { useEffect, useState } from "react";
import {
  SettingsCard,
  SettingsEmptyRow,
  SettingsNotice,
  SettingsRowMenu,
  SettingsStatus,
} from "@/components/settings-card";
import {
  SETTINGS_BUTTON,
  SETTINGS_BUTTON_PRIMARY,
  SETTINGS_FIELD,
} from "@/components/settings-controls";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { Modal } from "@/components/ui/modal";
import { useRemoteLabs } from "@/features/printers/remote-labs";
import type { RemoteLab } from "@/lib/api/connect";
import { copyText } from "@/lib/clipboard";
import { userMessage } from "@/lib/errors";
import { useUiLocale } from "@/lib/i18n";
import { Link } from "@/lib/link";
import { uiText, type MessageKey } from "@/lib/locale";
import { labPermission, providerLabel } from "@/lib/printer-providers";
import { toast } from "@/lib/toast";
import { cn } from "@/lib/utils";

// These commands must match the installed binary in every locale. The
// invitation is supplied on stdin and must never appear in a command line.
const pairCommand = "printstash-connect pair PATH_TO_NEW_LAB_DIR";
const runCommand = "printstash-connect run PATH_TO_LAB_DIR --config printers.json";

const labStates = {
  unpaired: "connect.unpaired",
  pending: "connect.pending",
  offline: "Offline",
  online: "Connected",
  revoked: "Revoked",
} satisfies Record<RemoteLab["state"], MessageKey>;

type LabMutation = ReturnType<typeof useRemoteLabs>["command"];

// Issuing a new invitation clears an old revocation. Keep that invitation
// visible through the refresh, but discard it as soon as a device claims it.
function labIdentity(lab: RemoteLab) {
  return lab.state === "unpaired" || lab.state === "revoked"
    ? lab.id
    : `${lab.id}:${lab.state}:${lab.fingerprint}`;
}

function Invitation({ site, secret, close }: { site: string; secret: string; close: () => void }) {
  const [copied, setCopied] = useState(false);
  return (
    <Modal
      open
      onClose={close}
      title={uiText("connect.invitation", { site })}
      description={uiText("connect.instructions")}
      footer={
        <>
          <button type="button" className={SETTINGS_BUTTON} onClick={close}>
            {uiText("Done")}
          </button>
          <button
            type="button"
            className={SETTINGS_BUTTON_PRIMARY}
            onClick={() => {
              void copyText(secret).then(
                () => setCopied(true),
                () => toast.error(uiText("connect.copyFailed")),
              );
            }}
          >
            {uiText(copied ? "Copied" : "Copy")}
          </button>
        </>
      }
    >
      <code className="block break-all text-sm" translate="no">
        {pairCommand}
      </code>
      <textarea
        className={cn(SETTINGS_FIELD, "mt-3 h-24 w-full break-all font-mono text-xs")}
        aria-label={uiText("connect.secret")}
        readOnly
        value={secret}
        spellCheck={false}
        autoComplete="off"
        onFocus={(event) => event.currentTarget.select()}
      />
    </Modal>
  );
}

function LabSettings({ lab, command }: { lab: RemoteLab; command: LabMutation }) {
  const { id: site, state, fingerprint } = lab;
  const [confirm, setConfirm] = useState<"approve" | "revoke" | null>(null);
  const [secret, setSecret] = useState<string | null>(null);
  useEffect(() => {
    if (!secret) return;
    const expiry = setTimeout(() => setSecret(null), 10 * 60 * 1000);
    return () => clearTimeout(expiry);
  }, [secret]);
  const canInvite = state === "unpaired" || state === "revoked";
  const canRevoke = !canInvite && !!fingerprint;
  const busy = command.isPending;
  return (
    <SettingsCard
      title={site}
      action={
        <>
          <SettingsStatus tone={state === "pending" || state === "offline" ? "warning" : undefined}>
            {uiText(labStates[state])}
          </SettingsStatus>
          {canInvite && (
            <button
              type="button"
              className={SETTINGS_BUTTON}
              disabled={busy}
              onClick={() => command.mutate({ kind: "invite", site, receive: setSecret })}
            >
              {uiText("connect.invite")}
            </button>
          )}
          {state === "pending" && fingerprint && (
            <button
              type="button"
              className={SETTINGS_BUTTON_PRIMARY}
              disabled={busy}
              onClick={() => setConfirm("approve")}
            >
              {uiText("connect.verify")}
            </button>
          )}
          {canRevoke && (
            <SettingsRowMenu
              label={uiText("More actions for {value1}", { value1: site })}
              disabled={busy}
              items={[
                { label: uiText("Revoke"), onSelect: () => setConfirm("revoke"), danger: true },
              ]}
            />
          )}
        </>
      }
    >
      {canInvite ? (
        <SettingsEmptyRow>{uiText("connect.unpairedHint")}</SettingsEmptyRow>
      ) : state === "offline" ? (
        <SettingsEmptyRow>
          {uiText("connect_offline")}
          {fingerprint && (
            <code className="mt-1 block break-all text-xs" translate="no">
              {runCommand}
            </code>
          )}
        </SettingsEmptyRow>
      ) : state === "pending" ? (
        <SettingsEmptyRow>{uiText("connect.verifyHint")}</SettingsEmptyRow>
      ) : lab.printers.length === 0 ? (
        <SettingsEmptyRow>{uiText("connect.noPrinters")}</SettingsEmptyRow>
      ) : (
        lab.printers.map((printer) => (
          <div key={printer.id} className="settings-preference-row">
            <div>
              <span className="break-all font-medium">{printer.name}</span>
              <span className="settings-row-hint">
                {providerLabel(printer)} · {labPermission(printer.upload, printer.start)}
              </span>
            </div>
            {printer.printer_id !== null ? (
              <Link
                className={cn(SETTINGS_BUTTON, "justify-self-end")}
                href={`/printers/${printer.printer_id}`}
              >
                {uiText("Open printer")}
              </Link>
            ) : (
              fingerprint && (
                <button
                  type="button"
                  className={cn(SETTINGS_BUTTON, "justify-self-end")}
                  disabled={busy}
                  onClick={() => command.mutate({ kind: "bind", site, fingerprint, printer })}
                >
                  {uiText("Add printer")}
                </button>
              )
            )}
          </div>
        ))
      )}
      {secret && <Invitation site={site} secret={secret} close={() => setSecret(null)} />}
      {confirm && fingerprint && (
        <ConfirmModal
          open
          busy={busy}
          onClose={() => setConfirm(null)}
          variant={confirm === "approve" ? "default" : "destructive"}
          title={uiText(confirm === "approve" ? "connect.approveTitle" : "connect.revokeTitle", {
            site,
          })}
          description={uiText(confirm === "approve" ? "connect.verifyHint" : "connect.revokeHint")}
          confirmLabel={uiText(confirm === "approve" ? "connect.approve" : "Revoke")}
          onConfirm={() => {
            command.mutate({ kind: confirm, site, fingerprint });
            setConfirm(null);
          }}
        >
          <code
            dir="ltr"
            className="block max-w-[32ch] break-all font-mono text-sm select-all"
            translate="no"
          >
            {fingerprint}
          </code>
        </ConfirmModal>
      )}
    </SettingsCard>
  );
}

export function RemoteLabsSettings({ userId }: { userId: number }) {
  useUiLocale();
  const { labs, command, session } = useRemoteLabs(userId);
  if (labs.isPending)
    return (
      <p role="status" className="text-sm text-muted-foreground">
        {uiText("Loading connections…")}
      </p>
    );
  const retry = (
    <button
      type="button"
      className={SETTINGS_BUTTON}
      disabled={labs.isFetching}
      onClick={() => void labs.refetch()}
    >
      {uiText(labs.isError ? "Retry" : "Refresh")}
    </button>
  );
  if (labs.isError)
    return (
      <SettingsNotice tone="danger" role="alert" action={retry}>
        {userMessage(labs.error)}
      </SettingsNotice>
    );
  if (!labs.data.enabled || !labs.data.sites.length)
    return (
      <SettingsCard title={uiText("connect.setup")}>
        <SettingsEmptyRow action={retry}>
          {uiText(labs.data.enabled ? "connect.empty" : "connect.disabled")}
        </SettingsEmptyRow>
      </SettingsCard>
    );
  return (
    <div className="settings-grouped">
      {command.isError && (
        <SettingsNotice tone="danger" role="alert">
          {userMessage(command.error)}
        </SettingsNotice>
      )}
      {labs.data.sites.map((lab) => (
        <LabSettings key={`${session}:${labIdentity(lab)}`} lab={lab} command={command} />
      ))}
    </div>
  );
}
