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
    // One framed work surface: the Costs sections are the frame's own toolbar,
    // so the section below reads as inside them rather than as another row of
    // tabs under the Statistics tabs.
    <section
      className="overflow-hidden rounded-lg border border-border bg-card text-card-foreground"
      aria-label={t("costs.tab")}
    >
      <div className="border-b bg-muted/30 px-4 py-3">
        <TabBar
          variant="framed"
          active={active}
          tabs={views.map((key) => ({ key, label: t(`costs.${key}`) }))}
          onChange={(view) => {
            const next = new URLSearchParams(params);
            next.set("view", view);
            // A tab opens its list; an open lot belongs to the link that opened it.
            next.delete("lot");
            router.replace(`${path}?${next}`, { resetScroll: false });
          }}
        />
      </div>
      <div className="grid min-w-0 gap-4 p-4">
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
