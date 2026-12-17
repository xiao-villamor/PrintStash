// Keep the administrative ledger independent of optional analytics projections.
import { Suspense } from "react";
import { TabBar } from "@/components/ui/tabs";
import { useAuth } from "@/lib/auth-context";
import { useI18n } from "@/lib/i18n";
import { lazyImport } from "@/lib/lazy-component";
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

const views = ["reports", "lots", "shipments", "expenses"] as const;

export function CostWorkspace({ currency }: { currency: string | null }) {
  const { user } = useAuth();
  const { t } = useI18n();
  const path = usePathname();
  const params = useSearchParams();
  const router = useRouter();
  if (!user?.is_superuser) return null;
  const active = views.find((view) => params.get("view") === view) ?? "reports";
  return (
    // One framed work surface. Its sections are the second navigation level,
    // so they sit on the frame's top rule as a section switcher, never as a
    // second row of framed page tabs under the Statistics tabs.
    <section
      className="@container/costs min-w-0 overflow-hidden rounded-lg border border-border bg-card text-card-foreground"
      aria-label={t("costs.tab")}
    >
      <div className="border-b px-4 @max-[29rem]/costs:px-1">
        <TabBar
          variant="section"
          label={t("costs.tab")}
          className="-mb-px @max-[29rem]/costs:mx-0 @max-[29rem]/costs:gap-0"
          tabClassName="@max-[29rem]/costs:grow @max-[29rem]/costs:justify-center @max-[29rem]/costs:text-field @max-[20rem]/costs:[&>span]:px-1"
          active={active}
          tabs={views.map((key) => ({
            key,
            label:
              key === "lots" ? (
                <>
                  <span className="@max-[29rem]/costs:sr-only">{t("costs.lots")}</span>
                  <span aria-hidden className="hidden @max-[29rem]/costs:inline">
                    {t("costReports.lots")}
                  </span>
                </>
              ) : (
                t(`costs.${key}`)
              ),
          }))}
          onChange={(view) => {
            const next = new URLSearchParams(params);
            next.set("view", view);
            // A tab opens its list; an open lot belongs to the link that opened it.
            next.delete("lot");
            router.replace(`${path}?${next}`, { resetScroll: false });
          }}
        />
      </div>
      <div className="grid min-w-0 grid-cols-1 gap-4 p-4">
        <Suspense fallback={<p role="status">{t("Loading...")}</p>}>
          {active === "reports" && <Reports currency={currency} />}
          {active === "lots" && <Lots />}
          {active === "shipments" && <Shipments />}
          {active === "expenses" && <Expenses />}
        </Suspense>
      </div>
    </section>
  );
}
