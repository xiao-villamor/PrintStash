import { useRef, useState } from "react";

import {
  Archive,
  Building2,
  Copy,
  Download,
  FileInput,
  History,
  ListPlus,
  Pencil,
  Plus,
  Printer,
  Scale,
} from "lucide-react";
import { InventoryMenu } from "./inventory-menu";
import { Button, buttonVariants } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";
import { ErrorState } from "@/components/ui/error-state";
import { FilamentSpool } from "@/components/ui/filament-spool";
import { PageContainer } from "@/components/ui/page-container";
import { PageHeader } from "@/components/ui/page-header";
import { Segmented } from "@/components/ui/segmented";
import { isLowSpool, spoolFillPercent } from "@/features/printers/spool-display";
import { userMessage } from "@/lib/errors";
import { formatNumber } from "@/lib/format";
import { useI18n } from "@/lib/i18n";
import { Link } from "@/lib/link";
import { useRouter, useSearchParams } from "@/lib/navigation";
import { toast } from "@/lib/toast";
import { ManufacturersDialog } from "./manufacturers";
import { FieldDefinitionsDialog } from "./field-definitions";
import { NfcScan } from "./nfc-scan";
import { SnapshotDialog } from "./snapshot-dialog";
import { ProductCatalog } from "./product-catalog";
import type { Spool, SpoolOpening } from "@/types/inventory";

import { StockControls, type StockFilters } from "./stock-filters";
import { SpoolLabelDialog } from "./label-dialog";
import { exportInventory } from "./export";
import { SpoolHistoryDialog } from "./history-dialog";
import { useInventoryUpdates } from "./use-inventory-updates";
import { useSpoolWrite, type useInventory } from "./queries";
import { SpoolCatalog, type CatalogSpool } from "./spool-catalog";
import { AddSpoolDialog, EditSpoolDialog } from "./spool-editor";
import {
  InventoryTextContext,
  useInventoryText,
  useLoadedInventoryText,
  type InventoryText,
} from "./text";
import { WeighSpoolDialog } from "./weigh-dialog";

const STOCK_VIEWS = ["all", "low", "archived"] as const;
type StockView = (typeof STOCK_VIEWS)[number];

function fillOf(spool: Spool): number | null {
  return spoolFillPercent({
    remaining_weight: spool.remaining_g,
    used_weight: spool.initial_g - spool.remaining_g,
  });
}

function runsLow(spool: Spool): boolean {
  const fill = fillOf(spool);
  return fill !== null && isLowSpool(fill);
}

function catalogSpool(spool: Spool): CatalogSpool {
  return {
    id: spool.id,
    name: spool.name,
    filament_name: null,
    material: spool.material,
    vendor_name: spool.vendor,
    color_hex: spool.color_hex,
    location: spool.location,
    remaining: spool.remaining_g,
    meters: spool.remaining_m,
    keywords: spool.specifications
      ? [
          spool.specifications.lot,
          spool.specifications.notes,
          ...Object.entries(spool.specifications.extra).flat(),
        ]
          .filter(Boolean)
          .join(" ")
      : undefined,
    fill: fillOf(spool),
  };
}

type SpoolDialog =
  | { kind: "add"; template?: SpoolOpening }
  | { kind: "database" }
  | { kind: "manufacturers" }
  | { kind: "fields" }
  | { kind: "snapshot" }
  | { kind: "label" | "edit" | "weigh" | "history"; spool: Spool };

const SPOOL_DIALOGS = {
  label: SpoolLabelDialog,
  edit: EditSpoolDialog,
  weigh: WeighSpoolDialog,
  history: SpoolHistoryDialog,
};

function useSpoolDialog() {
  const [state, setState] = useState<{
    dialog: SpoolDialog | null;
    open: boolean;
    opened: number;
  }>({ dialog: null, open: false, opened: 0 });
  const show = (dialog: SpoolDialog) =>
    setState(({ opened }) => ({ dialog, open: true, opened: opened + 1 }));
  const controls = {
    open: state.open,
    onClose: () => setState((current) => ({ ...current, open: false })),
  };
  const { dialog, opened } = state;
  const SpoolDialog = dialog && "spool" in dialog ? SPOOL_DIALOGS[dialog.kind] : null;
  const element =
    dialog === null ? null : dialog.kind === "snapshot" ? (
      <SnapshotDialog key={opened} {...controls} />
    ) : dialog.kind === "manufacturers" ? (
      <ManufacturersDialog key={opened} {...controls} />
    ) : dialog.kind === "fields" ? (
      <FieldDefinitionsDialog key={opened} {...controls} />
    ) : dialog.kind === "database" ? (
      <ProductCatalog
        key={opened}
        {...controls}
        choose={(template) => show({ kind: "add", template })}
      />
    ) : dialog.kind === "add" ? (
      <AddSpoolDialog template={dialog.template} key={opened} {...controls} />
    ) : (
      SpoolDialog && <SpoolDialog key={opened} spool={dialog.spool} {...controls} />
    );
  return { show, element };
}

function useArchive(onMoved: () => void) {
  const text = useInventoryText();
  const write = useSpoolWrite();
  async function move(spool: Spool, archived: boolean) {
    if (write.isPending) return;
    try {
      await write.mutateAsync({
        kind: "archive",
        id: spool.id,
        revision: spool.revision,
        archived,
      });
      toast.success(text(archived ? "archived" : "restored"));
      onMoved();
    } catch (error) {
      toast.error(error);
    }
  }
  return { move, pending: write.isPending };
}

function useStockView(spools: readonly Spool[]) {
  const params = useSearchParams();
  const asked = params.get("stock");
  const ref = params.get("roll");
  const selected = ref === null ? null : spools.filter((roll) => roll.label_ref === ref);
  const view: StockView = STOCK_VIEWS.find((known) => known === asked) ?? "all";
  const sorted = spools.toSorted((a, b) => a.id - b.id);
  const active = sorted.filter((spool) => !spool.archived);
  const views = {
    all: active,
    low: active.filter(runsLow),
    archived: sorted.filter((spool) => spool.archived),
  } satisfies Record<StockView, Spool[]>;
  const [filters, setFilters] = useState<StockFilters>({});
  const { material, vendor, location } = filters;
  const visible =
    selected ??
    views[view].filter(
      (spool) =>
        (!material || material === spool.material) &&
        (!vendor || vendor === spool.vendor) &&
        (!location || location === spool.location),
    );
  const narrowed = Boolean(material || vendor || location);
  return { view, views, visible, filters, setFilters, narrowed, selected, ref };
}

function RollActions({
  spool,
  archive,
  onShow,
}: {
  spool: Spool;
  archive: ReturnType<typeof useArchive>;
  onShow: (dialog: SpoolDialog) => void;
}) {
  const { t } = useI18n();
  const text = useInventoryText();
  return (
    <div className="flex flex-wrap items-center gap-1 @min-[56rem]/page:justify-end">
      {spool.archived ? (
        <Button
          type="button"
          variant="outline"
          size="xs"
          disabled={archive.pending}
          onClick={() => void archive.move(spool, false)}
        >
          {t("Restore")}
        </Button>
      ) : (
        <Button
          type="button"
          variant="ghost"
          size="sm"
          onClick={() => onShow({ kind: "weigh", spool })}
        >
          <Scale aria-hidden className="size-4" />
          {text("weigh")}
        </Button>
      )}
      <Button
        type="button"
        variant="ghost"
        size="sm"
        onClick={() => onShow({ kind: "history", spool })}
      >
        <History aria-hidden className="size-4" />
        {t("History")}
      </Button>
      {!spool.archived && (
        <InventoryMenu
          compact
          label={t("More actions for {value1}", { value1: spool.name })}
          disabled={archive.pending}
          items={[
            {
              icon: Pencil,
              label: t("Edit"),
              onSelect: () => onShow({ kind: "edit", spool }),
            },
            {
              icon: Copy,
              label: t("Duplicate"),
              onSelect: () => onShow({ kind: "add", template: spool }),
            },
            {
              icon: Printer,
              label: text("label"),
              onSelect: () => onShow({ kind: "label", spool }),
            },
            {
              icon: Archive,
              separate: true,
              label: text("archive"),
              onSelect: () => void archive.move(spool, true),
            },
          ]}
        />
      )}
    </div>
  );
}

function Stock({
  spools,
  problem,
  onShow,
}: {
  spools: readonly Spool[];
  problem: { message: string; retrying: boolean; retry: () => void } | null;
  onShow: (dialog: SpoolDialog) => void;
}) {
  const { t } = useI18n();
  const text = useInventoryText();
  const router = useRouter();
  const heading = useRef<HTMLHeadingElement>(null);
  const archive = useArchive(() => heading.current?.focus());
  const { view, views, visible, filters, setFilters, narrowed, selected, ref } =
    useStockView(spools);
  const { group } = filters;
  const names = {
    all: t("All"),
    low: t("materials.runningLow"),
    archived: t("Archived"),
  } satisfies Record<StockView, string>;
  const empty = {
    all: text("allArchived"),
    low: t("materials.noneLow"),
    archived: text("noneArchived"),
  } satisfies Record<StockView, string>;
  return (
    <SpoolCatalog
      spools={visible}
      total={selected ? visible.length : views[view].length}
      resetFilters={selected ? undefined : () => setFilters({})}
      filtersActive={!selected && (narrowed || Boolean(group))}
      describe={(roll) => ({
        ...catalogSpool(roll),
        liveUsage:
          roll.in_progress_g == null
            ? undefined
            : text("printingUsage", {
                grams: formatNumber(roll.in_progress_g, { maximumFractionDigits: 3 }),
              }),
      })}
      scope={ref ?? "local"}
      view={JSON.stringify([view, filters])}
      controls={
        !selected && (spools.length > 1 || narrowed) ? (
          <StockControls spools={spools} filters={filters} onChange={setFilters} />
        ) : null
      }
      groupBy={!selected && group ? (spool) => spool[group] : undefined}
      loading={false}
      headingRef={heading}
      observation={
        <p className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
          <span>{text("source")}</span>
          {problem && <span className="font-medium text-warning">{t("materials.stale")}</span>}
        </p>
      }
      filter={
        selected ? (
          <Link href="/materials" className={buttonVariants({ variant: "outline", size: "sm" })}>
            {text("allRolls")}
          </Link>
        ) : (
          <Segmented
            label={t("materials.stockLevel")}
            value={view}
            options={STOCK_VIEWS.map((value) => ({
              value,
              label: `${names[value]} ${formatNumber(views[value].length)}`,
            }))}
            onChange={(next) =>
              router.replace(next === "all" ? "/materials" : `/materials?stock=${next}`)
            }
          />
        )
      }
      empty={{
        title: selected ? text("unknownLabel") : narrowed ? t("materials.noMatches") : empty[view],
      }}
      last={{
        label: t("Actions"),
        headClass: "w-40 @min-[72rem]/page:w-64",
        cellClass: "col-span-full",
        render: (spool) => <RollActions spool={spool} archive={archive} onShow={onShow} />,
      }}
    >
      {problem && (
        <ErrorState
          className="m-3"
          title={text("unavailable")}
          message={problem.message}
          retryLabel={t("Retry")}
          retrying={problem.retrying}
          onRetry={problem.retry}
        />
      )}
    </SpoolCatalog>
  );
}

const nothing = () => null;

function LoadingInventory() {
  const { t } = useI18n();
  return (
    <PageContainer className="space-y-4">
      <PageHeader title={t("nav.materials")} />
      <SpoolCatalog<Spool>
        spools={null}
        total={0}
        describe={catalogSpool}
        scope={null}
        view="all"
        loading
        empty={{ title: t("materials.empty") }}
        last={{ label: t("Actions"), headClass: "", cellClass: "", render: nothing }}
      />
    </PageContainer>
  );
}

function LoadedInventory({ read }: { read: ReturnType<typeof useInventory> }) {
  const { t } = useI18n();
  const text = useInventoryText();
  useInventoryUpdates();
  const dialog = useSpoolDialog();
  const problem = read.isError
    ? {
        message: userMessage(read.error),
        retrying: read.isFetching,
        retry: () => void read.refetch(),
      }
    : null;
  return (
    <PageContainer className="space-y-4">
      <PageHeader
        title={t("nav.materials")}
        actions={
          read.data && (
            <>
              {read.data.spools.length > 0 && <NfcScan />}
              <InventoryMenu
                label={text("manage")}
                disabled={read.isError}
                items={[
                  {
                    icon: Building2,
                    label: text("manufacturers"),
                    onSelect: () => dialog.show({ kind: "manufacturers" }),
                  },
                  {
                    icon: ListPlus,
                    label: text("fieldDefinitions"),
                    onSelect: () => dialog.show({ kind: "fields" }),
                  },
                  {
                    icon: FileInput,
                    label: text("importTitle"),
                    separate: true,
                    onSelect: () => dialog.show({ kind: "snapshot" }),
                  },
                  ...(read.data.spools.length
                    ? [
                        {
                          icon: Download,
                          label: text("exportCsv"),
                          onSelect: () => exportInventory(read.data.spools),
                        },
                      ]
                    : []),
                ]}
              />
              <Button
                variant="outline"
                type="button"
                size="sm"
                onClick={() => dialog.show({ kind: "database" })}
              >
                <FilamentSpool aria-hidden className="size-4" />
                {text("database")}
              </Button>
              <Button type="button" size="sm" onClick={() => dialog.show({ kind: "add" })}>
                <Plus aria-hidden className="size-4" />
                {text("add")}
              </Button>
            </>
          )
        }
      />
      {read.data && read.data.spools.length > 0 ? (
        <Stock spools={read.data.spools} problem={problem} onShow={dialog.show} />
      ) : problem ? (
        <ErrorState
          title={text("unavailable")}
          message={problem.message}
          retryLabel={t("Retry")}
          retrying={problem.retrying}
          onRetry={problem.retry}
        />
      ) : (
        <Card>
          <EmptyState
            icon={FilamentSpool}
            title={t("materials.empty")}
            description={text(read.data?.source === "unconfigured" ? "startHelp" : "emptyHelp")}
            action={
              read.data?.source === "unconfigured" && (
                <div className="flex flex-wrap justify-center gap-2">
                  <Button
                    type="button"
                    variant="outline"
                    onClick={() => dialog.show({ kind: "snapshot" })}
                  >
                    {text("importTitle")}
                  </Button>
                  <Link
                    href="/settings?section=spoolman"
                    className={buttonVariants({ variant: "outline" })}
                  >
                    {t("materials.connect")}
                  </Link>
                </div>
              )
            }
          />
        </Card>
      )}
      {dialog.element}
    </PageContainer>
  );
}

/** Materials for an installation that keeps its own spools, or has not chosen yet. */
export function LocalInventory({ read }: { read: ReturnType<typeof useInventory> }) {
  const text: InventoryText | null = useLoadedInventoryText();
  if (!text || read.isPending) return <LoadingInventory />;
  return (
    <InventoryTextContext value={text}>
      <LoadedInventory read={read} />
    </InventoryTextContext>
  );
}
