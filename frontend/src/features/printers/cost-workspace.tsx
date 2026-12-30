// Keep the administrative ledger independent of optional analytics projections.
import { Suspense } from "react";
import { TabBar } from "@/components/ui/tabs";
import { useAuth } from "@/lib/auth-context";
import { useI18n } from "@/lib/i18n";
import { lazyImport } from "@/lib/lazy-component";
import { reportText } from "./cost-reports/text";
import { REPORT_VIEWS, reportView, reportViewLabel, type ReportView } from "./cost-reports/views";
import { usePathname, useRouter, useSearchParams } from "@/lib/navigation";

const Lots = lazyImport(async () => ({ default: (await import("./cost-lots")).CostLotsPanel }));
const Shipments = lazyImport(async () => ({
  default: (await import("./shipments")).ShipmentsPanel,
}));
const Expenses = lazyImport(async () => ({
  default: (await import("./expense-catalog")).ExpenseCatalogPanel,
}));
const Reports = lazyImport(async () => ({
  default: (await import("./cost-reports")).CostReportsPanel,
}));

const LEDGERS = ["lots", "shipments", "expenses"] as const;
type CostView = ReportView | (typeof LEDGERS)[number];

function costView(params: URLSearchParams): CostView {
  return LEDGERS.find((view) => view === params.get("view")) ?? reportView(params);
}

function isReport(view: CostView): view is ReportView {
  return REPORT_VIEWS.some((report) => report === view);
}

export function CostWorkspace({ currency }: { currency: string | null }) {
  const { user } = useAuth();
  const { t } = useI18n();
  const path = usePathname();
  const params = useSearchParams();
  const router = useRouter();
  if (!user?.is_superuser) return null;
  const active = costView(params);
  return (
    // The report's views and the ledgers are one row of sections, so each is one press from
    // any other and none is left through a Back button.
    <section className="@container/costs min-w-0" aria-label={t("costs.tab")}>
      <div className="border-b">
        <TabBar
          variant="section"
          label={t("costs.tab")}
          className="-mb-px @max-[44rem]/costs:flex-wrap @max-[44rem]/costs:[&>span]:hidden"
          activeTabClassName="@max-[44rem]/costs:underline @max-[44rem]/costs:decoration-2 @max-[44rem]/costs:underline-offset-8"
          active={active}
          tabs={[...REPORT_VIEWS, ...LEDGERS].map((key) => ({
            key,
            label: isReport(key) ? reportText(reportViewLabel[key]) : t(`costs.${key}`),
          }))}
          onChange={(view) => {
            const next = new URLSearchParams(params);
            if (isReport(view)) {
              next.set("view", "reports");
              next.set("report", view);
              next.delete("reportGap");
            } else next.set("view", view);
            // A tab opens its list; an open lot belongs to the link that opened it.
            next.delete("lot");
            router.replace(`${path}?${next}`, { resetScroll: false });
          }}
        />
      </div>
      <div className="grid min-w-0 grid-cols-1 gap-4 pt-4">
        <Suspense fallback={<p role="status">{t("Loading...")}</p>}>
          {isReport(active) && <Reports currency={currency} />}
          {active === "lots" && <Lots />}
          {active === "shipments" && <Shipments />}
          {active === "expenses" && <Expenses />}
        </Suspense>
      </div>
    </section>
  );
}
