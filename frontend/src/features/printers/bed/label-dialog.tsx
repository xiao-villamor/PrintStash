import { useQuery } from "@tanstack/react-query";
import { Plus, Printer, QrCode as LabelIcon } from "lucide-react";
import { useState } from "react";
import { createPortal } from "react-dom";

import { BrandMark } from "@/components/brand-mark";
import { QrCode } from "@/components/qr-code";
import { SettingsChoiceCards, SettingsNotice, SettingsRowMenu } from "@/components/settings-card";
import { Button } from "@/components/ui/button";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { Modal } from "@/components/ui/modal";
import { Skeleton } from "@/components/ui/skeleton";
import type { BedLabelAccess, BedLabelPolicy } from "@/lib/api/bed-labels";
import { userMessage } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import type { PrinterRead } from "@/types";
import { bedLabelAddress } from "./address";
import { bedLabelOptions, useBedLabelCommands } from "./queries";
import { useBedText, type BedText } from "./text";
import "./label.css";

const DEFAULT_POLICY: BedLabelPolicy = { access: "label", photo_access: "hidden" };

type LabelledPrinter = Pick<PrinterRead, "id" | "name">;

function BedLabel({ name, url, text }: { name: string; url: string | null; text: BedText }) {
  return (
    <div className="bed-label">
      <p className="bed-label-name">{name}</p>
      {url === null ? (
        <span className="bed-label-code grid place-items-center">
          <LabelIcon className="size-12 opacity-20" aria-hidden />
        </span>
      ) : (
        <QrCode value={url} label={text("label.qr", { name })} className="bed-label-code" />
      )}
      <p className="bed-label-hint">{text("label.scan")}</p>
      <p className="bed-label-brand">
        <BrandMark className="bed-label-mark" />
        PrintStash
      </p>
    </div>
  );
}

function Failure({ error, onRetry }: { error: Error; onRetry?: () => void }) {
  return (
    <div role="alert" className="flex flex-wrap items-center justify-between gap-3 text-sm">
      <span className="text-destructive">{userMessage(error)}</span>
      {onRetry && (
        <Button size="sm" variant="outline" onClick={onRetry}>
          {uiText("Retry")}
        </Button>
      )}
    </div>
  );
}

function AccessChoice({
  value,
  onChange,
  disabled,
  text,
}: {
  value: BedLabelAccess;
  onChange: (access: BedLabelAccess) => void;
  disabled: boolean;
  text: BedText;
}) {
  return (
    <div>
      <h3 className="text-sm font-semibold">{text("label.who")}</h3>
      <SettingsChoiceCards
        label={text("label.who")}
        value={value}
        onChange={onChange}
        disabled={disabled}
        options={[
          { value: "label", label: text("label.open"), detail: text("label.openHow") },
          { value: "account", label: text("label.account"), detail: text("label.accountHow") },
        ]}
      />
      <p className="text-pretty text-sm text-muted-foreground">{text("label.about")}</p>
    </div>
  );
}

/** Makes a printer's label, shows it, and prints it alone, without the page behind it. */
export function BedLabelDialog({
  open,
  printer,
  onClose,
}: {
  open: boolean;
  printer: LabelledPrinter;
  onClose: () => void;
}) {
  const text = useBedText();
  const saved = useQuery({ ...bedLabelOptions(printer.id), enabled: open });
  const { create, change, remove } = useBedLabelCommands(printer.id);
  const [draft, setDraft] = useState(DEFAULT_POLICY);
  const [ending, setEnding] = useState<"replace" | "remove" | null>(null);
  const address = saved.data ? bedLabelAddress(saved.data.path) : null;
  const label = text && address && <BedLabel name={printer.name} url={address.url} text={text} />;
  const failure = create.error ?? change.error ?? remove.error;
  const busy = create.isPending || change.isPending || remove.isPending;
  const { access, photo_access } = change.isPending ? change.variables : (saved.data ?? draft);
  const policy = { access, photo_access };

  function choose(next: BedLabelPolicy) {
    if (!saved.data) setDraft(next);
    else if (next.access !== access || next.photo_access !== photo_access) change.mutate(next);
  }

  function end() {
    const settled = { onSettled: () => setEnding(null) };
    if (ending === "remove")
      remove.mutate(undefined, { ...settled, onSuccess: () => setDraft(DEFAULT_POLICY) });
    else create.mutate(policy, settled);
  }

  return (
    <>
      <Modal
        open={open}
        onClose={onClose}
        title={uiText("printer.bedLabel")}
        className="sm:max-w-3xl"
        headerExtra={
          text &&
          label && (
            <SettingsRowMenu
              label={text("label.options")}
              disabled={busy}
              items={[
                { label: text("label.replace"), onSelect: () => setEnding("replace") },
                { label: text("label.remove"), onSelect: () => setEnding("remove"), danger: true },
              ]}
            />
          )
        }
        footer={
          <>
            <Button variant="outline" onClick={onClose}>
              {uiText("Close")}
            </Button>
            {saved.data === null && text ? (
              <Button loading={create.isPending} onClick={() => create.mutate(policy)}>
                {!create.isPending && <Plus className="size-4" aria-hidden />}
                {text("label.create")}
              </Button>
            ) : (
              <Button disabled={!label} onClick={() => window.print()}>
                <Printer className="size-4" aria-hidden />
                {uiText("Print")}
              </Button>
            )}
          </>
        }
      >
        {(!text || saved.isPending) && <Skeleton className="h-80 w-full" />}
        {saved.isError && !saved.data && (
          <Failure error={saved.error} onRetry={() => void saved.refetch()} />
        )}
        {text && saved.data !== undefined && (
          <div className="grid items-start gap-6 md:grid-cols-[auto_minmax(0,1fr)]">
            <div className="grid justify-items-center rounded-lg bg-muted p-5">
              {label ?? <BedLabel name={printer.name} url={null} text={text} />}
            </div>
            <div className="grid min-w-0 gap-4">
              <AccessChoice
                value={access}
                onChange={(value) => choose({ ...policy, access: value })}
                disabled={busy}
                text={text}
              />
              <div>
                <h3 className="text-sm font-semibold">{text("photo.title")}</h3>
                <SettingsChoiceCards<BedLabelPolicy["photo_access"]>
                  label={text("photo.title")}
                  value={photo_access}
                  disabled={busy}
                  onChange={(value) => choose({ ...policy, photo_access: value })}
                  options={[
                    { value: "hidden", label: text("photo.hidden") },
                    { value: "camera", label: text("photo.camera") },
                    { value: "label", label: text("photo.label") },
                  ]}
                />
                <p className="text-pretty text-sm text-muted-foreground">{text("photo.how")}</p>
              </div>
              {address?.onlyThisComputer && (
                <SettingsNotice tone="warning" role="alert" title={text("label.local")}>
                  {text("label.localHow")}
                </SettingsNotice>
              )}
              {failure && <Failure error={failure} />}
            </div>
          </div>
        )}
      </Modal>
      {text && ending && (
        <ConfirmModal
          open
          title={text(ending === "remove" ? "label.removeTitle" : "label.replaceTitle")}
          description={text(ending === "remove" ? "label.removeHow" : "label.replaceHow")}
          confirmLabel={text(ending === "remove" ? "label.remove" : "label.replace")}
          variant="destructive"
          busy={busy}
          onClose={() => setEnding(null)}
          onConfirm={end}
        />
      )}
      {open && label && createPortal(<div className="bed-label-sheet">{label}</div>, document.body)}
    </>
  );
}
