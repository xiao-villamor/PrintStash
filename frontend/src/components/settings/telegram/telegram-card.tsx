import { useQuery } from "@tanstack/react-query";
import { ExternalLink } from "lucide-react";
import { useId, useState, type ReactNode } from "react";
import { SettingsCard, SettingsEmptyRow, SettingsStatus } from "@/components/settings-card";
import { formatDate } from "@/components/settings/settings-format";
import { TelegramPairingDialog } from "@/components/settings/telegram/pairing-dialog";
import {
  telegramFailure,
  useTelegramText,
  type TelegramText,
} from "@/components/settings/telegram/text";
import { TelegramTokenForm } from "@/components/settings/telegram/token-form";
import { useTelegramToken } from "@/components/settings/telegram/use-telegram-token";
import { Button } from "@/components/ui/button";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { ErrorState } from "@/components/ui/error-state";
import { Modal } from "@/components/ui/modal";
import { uiText } from "@/lib/locale";
import {
  telegramBotOptions,
  telegramLinkOptions,
  useTelegramCommands,
} from "@/lib/queries/settings-telegram";
import { getSessionVersion } from "@/lib/session-transport";
import { useCommandLifecycle } from "@/lib/use-command-lifecycle";
import type { TelegramBot, TelegramChatKind, TelegramLink } from "@/types/telegram";

const BOTFATHER_URL = "https://t.me/BotFather";

type Dialog =
  | { kind: "connect"; chat: TelegramChatKind }
  | { kind: "replace" }
  | { kind: "remove"; bot: string }
  | { kind: "disconnect" };

function BotFatherLink({ text }: { text: TelegramText }) {
  return (
    <Button asChild variant="outline" size="sm">
      <a href={BOTFATHER_URL} target="_blank" rel="noopener noreferrer">
        {text("botfather")}
        <ExternalLink className="size-3.5 text-muted-foreground" aria-hidden />
      </a>
    </Button>
  );
}

function Row({
  title,
  status,
  detail,
  children,
}: {
  title: string;
  status?: ReactNode;
  detail?: string;
  children: ReactNode;
}) {
  return (
    <div className="settings-list-row">
      <div>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <span className="settings-list-title wrap-anywhere">{title}</span>
          {status}
        </div>
        {detail && <p className="settings-list-meta">{detail}</p>}
      </div>
      <div>{children}</div>
    </div>
  );
}

function BotRow({
  bot,
  text,
  onOpen,
}: {
  bot: TelegramBot;
  text: TelegramText;
  onOpen: (dialog: Dialog) => void;
}) {
  return (
    <Row
      title={`@${bot.username}`}
      status={
        bot.problem === null ? (
          <SettingsStatus tone="success">{text("status.working")}</SettingsStatus>
        ) : (
          <SettingsStatus tone="danger">{text("status.broken")}</SettingsStatus>
        )
      }
      detail={bot.problem === null ? undefined : text(`problem.${bot.problem}`)}
    >
      <Button variant="outline" size="sm" onClick={() => onOpen({ kind: "replace" })}>
        {text("replace")}
      </Button>
      <Button
        variant="danger"
        size="sm"
        onClick={() => onOpen({ kind: "remove", bot: bot.username })}
      >
        {text("remove")}
      </Button>
    </Row>
  );
}

function PersonRow({
  link,
  text,
  onOpen,
}: {
  link: Exclude<TelegramLink, { state: "no_bot" }>;
  text: TelegramText;
  onOpen: (dialog: Dialog) => void;
}) {
  if (link.state === "unlinked")
    return (
      <Row title={text("person")} detail={text("person.unlinked", { bot: link.bot })}>
        <Button size="sm" onClick={() => onOpen({ kind: "connect", chat: "person" })}>
          {text("connect.person")}
        </Button>
      </Row>
    );
  return (
    <Row
      title={text("person")}
      status={<SettingsStatus tone="success">{text("status.connected")}</SettingsStatus>}
      detail={text("person.linked", { bot: link.bot, date: formatDate(link.linkedAt) })}
    >
      <Button variant="outline" size="sm" onClick={() => onOpen({ kind: "disconnect" })}>
        {uiText("Disconnect")}
      </Button>
    </Row>
  );
}

function NewBot({ text }: { text: TelegramText }) {
  const draft = useTelegramToken(text, () => {});
  return (
    <TelegramTokenForm formId={useId()} draft={draft} text={text}>
      <Button type="submit" size="sm" loading={draft.busy}>
        {uiText("Save")}
      </Button>
    </TelegramTokenForm>
  );
}

function ReplaceTokenDialog({ text, onClose }: { text: TelegramText; onClose: () => void }) {
  const formId = useId();
  const draft = useTelegramToken(text, onClose);
  return (
    <Modal
      open
      onClose={onClose}
      dismissible={!draft.busy}
      title={text("replace.title")}
      description={text("replace.note")}
      className="settings-dialog sm:max-w-130"
      footer={
        <>
          <Button variant="outline" disabled={draft.busy} onClick={onClose}>
            {uiText("Cancel")}
          </Button>
          <Button type="submit" form={formId} loading={draft.busy}>
            {uiText("Save")}
          </Button>
        </>
      }
    >
      <TelegramTokenForm formId={formId} draft={draft} text={text} />
    </Modal>
  );
}

type Undoing = Extract<Dialog, { kind: "remove" | "disconnect" }>;

function UndoDialog({
  target,
  text,
  onClose,
}: {
  target: Undoing;
  text: TelegramText;
  onClose: () => void;
}) {
  const commands = useTelegramCommands();
  const lifecycle = useCommandLifecycle();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function confirm() {
    const session = getSessionVersion();
    setBusy(true);
    setError(null);
    try {
      await (target.kind === "remove" ? commands.remove(session) : commands.disconnect(session));
      if (lifecycle.isCurrent(session)) onClose();
    } catch (cause) {
      if (!lifecycle.isCurrent(session)) return;
      setError(telegramFailure(text, cause));
      setBusy(false);
    }
  }

  return (
    <ConfirmModal
      open
      onClose={onClose}
      onConfirm={() => void confirm()}
      title={
        target.kind === "remove"
          ? text("remove.title", { bot: target.bot })
          : text("disconnect.title")
      }
      description={text(`${target.kind}.description`)}
      confirmLabel={target.kind === "remove" ? text("remove") : uiText("Disconnect")}
      busy={busy}
    >
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
    </ConfirmModal>
  );
}

function OpenDialog({
  dialog,
  text,
  onClose,
}: {
  dialog: Dialog;
  text: TelegramText;
  onClose: () => void;
}) {
  switch (dialog.kind) {
    case "connect":
      return <TelegramPairingDialog kind={dialog.chat} text={text} onClose={onClose} />;
    case "replace":
      return <ReplaceTokenDialog text={text} onClose={onClose} />;
    case "remove":
    case "disconnect":
      return <UndoDialog target={dialog} text={text} onClose={onClose} />;
  }
}

/** The bot of this installation and the reader's own chat with it. */
export function TelegramCard({ canEdit }: { canEdit: boolean }) {
  const text = useTelegramText();
  const bot = useQuery({ ...telegramBotOptions(), enabled: canEdit });
  const link = useQuery(telegramLinkOptions());
  const [dialog, setDialog] = useState<Dialog | null>(null);
  useCommandLifecycle({ onSessionChange: () => setDialog(null) });
  if (!text) return null;

  function rows(words: TelegramText) {
    if (link.data === undefined || (canEdit && bot.data === undefined)) {
      const failure = link.error ?? bot.error;
      if (failure === null)
        return (
          <p role="status" className="py-3.5 text-sm text-muted-foreground">
            {uiText("Loading…")}
          </p>
        );
      return (
        <ErrorState
          className="my-3"
          title={words("unavailable")}
          message={telegramFailure(words, failure)}
          retryLabel={uiText("Retry")}
          retrying={link.isFetching || bot.isFetching}
          onRetry={() => {
            void link.refetch();
            if (canEdit) void bot.refetch();
          }}
        />
      );
    }
    return (
      <>
        {bot.data === null && <NewBot text={words} />}
        {bot.data && <BotRow bot={bot.data} text={words} onOpen={setDialog} />}
        {link.data.state !== "no_bot" && (
          <PersonRow link={link.data} text={words} onOpen={setDialog} />
        )}
        {link.data.state === "no_bot" && !canEdit && (
          <SettingsEmptyRow>{words("no_bot")}</SettingsEmptyRow>
        )}
        {bot.data && (
          <Row title={words("group")} detail={words("group.detail")}>
            <Button
              variant="outline"
              size="sm"
              onClick={() => setDialog({ kind: "connect", chat: "group" })}
            >
              {words("connect.group")}
            </Button>
          </Row>
        )}
      </>
    );
  }

  return (
    <SettingsCard
      title={uiText("Telegram")}
      description={text("description")}
      action={canEdit && bot.data === null ? <BotFatherLink text={text} /> : undefined}
    >
      {rows(text)}
      {dialog && <OpenDialog dialog={dialog} text={text} onClose={() => setDialog(null)} />}
    </SettingsCard>
  );
}
