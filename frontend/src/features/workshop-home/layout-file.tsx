import { useMutation } from "@tanstack/react-query";
import { MoreHorizontal } from "lucide-react";
import { useRef, useState } from "react";
import { JsonFilePicker, type JsonFilePickerHandle } from "@/components/json-file-picker";
import { Button } from "@/components/ui/button";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { exportHomeLayout, previewHomeLayout } from "@/lib/api/home";
import { useAuth } from "@/lib/auth-context";
import { parseApiError, userMessage } from "@/lib/errors";
import { useI18n, type MessageKey } from "@/lib/i18n";
import { readJsonFile, saveJsonFile, UnreadableJsonFile } from "@/lib/json-file";
import { useRouter, useSearchParams } from "@/lib/navigation";
import { toast } from "@/lib/toast";
import { layoutFromLink } from "./layout-link";
import type { HomeEditor } from "./use-home-editor";
import "@/components/library-items.css";

function previewError(error: Error, unreadable: string) {
  return error instanceof UnreadableJsonFile || parseApiError(error).status === 422
    ? unreadable
    : userMessage(error);
}

export function HomeLayoutMenu({ editor }: { editor: HomeEditor }) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const opener = useRef<HTMLButtonElement>(null);
  const picker = useRef<JsonFilePickerHandle>(null);
  const save = useMutation({
    mutationFn: () => exportHomeLayout(),
    onSuccess: (file) => saveJsonFile(file, "printstash-home"),
    onError: (error) => toast.error(error),
  });
  const read = useMutation({
    mutationFn: async (picked: File) => previewHomeLayout(await readJsonFile(picked)),
    onSuccess: editor.propose,
    onError: (error) => toast.error(previewError(error, t("workshop.layout.unreadable"))),
  });
  return (
    <>
      <JsonFilePicker
        ref={picker}
        label={t("workshop.layout.file")}
        onPick={(file) => read.mutate(file)}
      />
      <DropdownMenu
        open={open}
        onOpenChange={setOpen}
        portal
        returnFocusRef={opener}
        aria-label={t("workshop.layout.actions")}
        contentClassName="flex w-52 flex-col border border-border bg-popover p-1 text-popover-foreground shadow-lg"
        trigger={
          <Button
            ref={opener}
            data-menu-trigger
            type="button"
            variant="outline"
            size="icon-sm"
            aria-haspopup="menu"
            aria-expanded={open}
            aria-label={t("workshop.layout.actions")}
            loading={save.isPending || read.isPending}
            onClick={() => setOpen((shown) => !shown)}
          >
            <MoreHorizontal aria-hidden className="size-4" />
          </Button>
        }
      >
        <button
          type="button"
          role="menuitem"
          className="library-card-menu-item"
          onClick={() => {
            setOpen(false);
            save.mutate();
          }}
        >
          {t("workshop.layout.export")}
        </button>
        <button
          type="button"
          role="menuitem"
          className="library-card-menu-item"
          onClick={() => {
            setOpen(false);
            picker.current?.open();
          }}
        >
          {t("workshop.layout.import")}
        </button>
      </DropdownMenu>
    </>
  );
}

/** Offers the layout a `/home?layout=…` link carries, to the account it was made for. */
export function HomeLayoutProposal({ editor }: { editor: HomeEditor }) {
  const { t } = useI18n();
  const { user } = useAuth();
  const params = useSearchParams();
  const router = useRouter();
  const proposed = params.get("layout");
  const preview = useMutation({
    mutationFn: previewHomeLayout,
    onSuccess: (result) => {
      editor.propose(result);
      dismiss();
    },
  });

  function dismiss() {
    const next = new URLSearchParams(params);
    next.delete("layout");
    next.delete("account");
    const query = next.toString();
    router.replace(query ? `/home?${query}` : "/home", { resetScroll: false });
  }

  if (proposed === null) return null;
  const refusal: MessageKey | null =
    params.get("account") !== String(user?.id)
      ? "workshop.layout.otherAccount"
      : editor.wide
        ? null
        : "workshop.layout.narrow";
  if (refusal) {
    return (
      <p role="alert" className="text-sm">
        {t(refusal)}
      </p>
    );
  }
  return (
    <ConfirmModal
      open
      variant="default"
      title={t("workshop.layout.proposedTitle")}
      description={t("workshop.layout.proposedDescription")}
      confirmLabel={t("workshop.layout.preview")}
      busy={preview.isPending}
      onClose={dismiss}
      onConfirm={() => preview.mutate(layoutFromLink(proposed))}
    >
      {preview.isError && (
        <p role="alert" className="text-sm text-destructive">
          {previewError(preview.error, t("workshop.layout.linkUnreadable"))}
        </p>
      )}
    </ConfirmModal>
  );
}
