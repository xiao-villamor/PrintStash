import { Box } from "lucide-react";
import { ProtectedThumbnail } from "@/components/protected-thumbnail";
import { Printer3D } from "@/components/ui/printer-3d";
import { isReady, usePrintable } from "@/features/library/printable";
import { nothingPrintable, printableFacts } from "@/features/library/printable-text";
import { ANY_READY } from "@/features/library/ready-filter";
import { useAuth } from "@/lib/auth-context";
import { useI18n } from "@/lib/i18n";
import { Note, Panel, PanelLink, ReadError } from "../panel";
import { RowLink, WidgetLoading } from "./row-link";

const SHOWN = 5;

export function ReadyToPrintWidget() {
  const { t } = useI18n();
  const { user, verified } = useAuth();
  const { query, items, last } = usePrintable(
    { ready: ANY_READY, group: "ready", sort: "date-desc", limit: SHOWN },
    user !== null && verified === true,
  );
  const ready = items.filter(isReady).slice(0, SHOWN);
  return (
    <Panel
      title={t("workshop.widget.ready_to_print")}
      action={<PanelLink href="/?v=models&ready=any" label={t("ready.openList")} />}
    >
      {query.isError && ready.length === 0 && (
        <ReadError message={t("ready.modelsUnavailable")} retry={() => void query.refetch()} />
      )}
      {query.isPending && !query.isError && <WidgetLoading />}
      {ready.length > 0 && (
        <ul className="divide-y divide-border">
          {ready.map((item) => {
            const { printer, amounts } = printableFacts(item);
            return (
              <li key={item.model.id}>
                <RowLink
                  href={`/models/${item.model.id}`}
                  title={item.model.name}
                  caption={[printer, amounts].filter(Boolean).join(" · ")}
                  thumbnail={
                    <ProtectedThumbnail
                      path={item.model.thumbnail_url}
                      alt=""
                      className="relative size-9 shrink-0 overflow-hidden rounded-md border border-border bg-muted/40"
                      imageClassName="size-full object-contain"
                      placeholder={
                        <span className="grid size-full place-items-center">
                          <Box aria-hidden className="size-4 text-muted-foreground" />
                        </span>
                      }
                    />
                  }
                />
              </li>
            );
          })}
        </ul>
      )}
      {query.isSuccess && ready.length === 0 && (
        <Note icon={Printer3D}>{nothingPrintable(last?.nothing)}</Note>
      )}
    </Panel>
  );
}
