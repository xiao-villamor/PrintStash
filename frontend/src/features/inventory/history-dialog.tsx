import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { Modal } from "@/components/ui/modal";
import { Skeleton } from "@/components/ui/skeleton";
import { userMessage } from "@/lib/errors";
import { parseApiInstant } from "@/lib/format";
import { useI18n } from "@/lib/i18n";
import type { Spool, SpoolMovement } from "@/types/inventory";

import { gramsText } from "./balance";
import { useSpoolHistory } from "./queries";
import { useInventoryText } from "./text";

function Movements({ rows }: { rows: readonly SpoolMovement[] }) {
  const { t, locale } = useI18n();
  const text = useInventoryText();
  const when = new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "short" });
  return (
    <table className="w-full text-sm">
      <caption className="sr-only">{t("History")}</caption>
      <thead className="text-xs text-muted-foreground">
        <tr>
          <th scope="col" className="pb-2 text-start font-medium">
            {text("movement")}
          </th>
          <th scope="col" className="pb-2 ps-4 text-end font-medium">
            {text("change")}
          </th>
          <th scope="col" className="pb-2 ps-4 text-end font-medium">
            {t("materials.remaining")}
          </th>
        </tr>
      </thead>
      <tbody>
        {rows.map((row) => {
          const at = parseApiInstant(row.created_at);
          return (
            <tr key={row.id} className="border-t border-border align-top">
              <th scope="row" className="py-2.5 text-start font-normal wrap-anywhere">
                <span className="block font-medium">{text(`movement.${row.kind}`)}</span>
                {(row.kind !== "opening" || row.reason !== "Opening balance") && (
                  <span className="block">{row.reason}</span>
                )}
                {at && (
                  <time
                    dateTime={at.toISOString()}
                    className="mt-0.5 block text-xs text-muted-foreground"
                  >
                    {when.format(at)}
                  </time>
                )}
              </th>
              <td className="py-2.5 ps-4 text-end whitespace-nowrap tabular-nums">
                {gramsText(row.delta_g, { signed: true })}
              </td>
              <td className="py-2.5 ps-4 text-end whitespace-nowrap tabular-nums">
                {gramsText(row.balance_g)}
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

export function SpoolHistoryDialog({
  open,
  onClose,
  spool,
}: {
  open: boolean;
  onClose: () => void;
  spool: Spool;
}) {
  const { t } = useI18n();
  const text = useInventoryText();
  const history = useSpoolHistory(spool.id);
  return (
    <Modal open={open} onClose={onClose} title={text("historyTitle", { name: spool.name })}>
      {history.isPending && (
        <div role="status" className="space-y-3">
          <span className="sr-only">{t("Loading…")}</span>
          <Skeleton className="h-10 w-full" />
          <Skeleton className="h-10 w-full" />
        </div>
      )}
      {history.isError && (
        <ErrorState
          title={text("historyFailed")}
          message={userMessage(history.error)}
          retryLabel={t("Retry")}
          retrying={history.isFetching}
          onRetry={() =>
            void (history.isFetchNextPageError ? history.fetchNextPage() : history.refetch())
          }
        />
      )}
      {history.data && <Movements rows={history.data.pages.flat()} />}
      {history.hasNextPage && (
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="mt-4"
          loading={history.isFetchingNextPage}
          onClick={() => void history.fetchNextPage()}
        >
          {t("Show more")}
        </Button>
      )}
    </Modal>
  );
}
