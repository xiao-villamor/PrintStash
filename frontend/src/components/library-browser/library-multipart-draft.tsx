import { DeferredDialog } from "@/components/deferred-dialog";
import { useI18n } from "@/lib/i18n";
import { lazyImport } from "@/lib/lazy-component";
import type { MultipartDraft } from "./use-multipart-draft";

const NewMultipartModelModal = lazyImport(() =>
  import("@/components/new-multipart-model-modal").then((module) => ({
    default: module.NewMultipartModelModal,
  })),
);

export function NewMultipartDialog({ multipart: { draft, close } }: { multipart: MultipartDraft }) {
  const { t } = useI18n();
  if (!draft) return null;
  return (
    <DeferredDialog open={draft.open} title={t("multipart.new")} onClose={close}>
      <NewMultipartModelModal
        key={draft.intent}
        open={draft.open}
        initialModels={draft.models}
        onClose={close}
        collection={draft.collection}
        returnTo={draft.returnTo}
      />
    </DeferredDialog>
  );
}
