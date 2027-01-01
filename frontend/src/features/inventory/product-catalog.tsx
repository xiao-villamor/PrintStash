import { useState } from "react";
import { FilamentSpool } from "@/components/filament-spool";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { userMessage } from "@/lib/errors";
import { formatNumber } from "@/lib/format";
import { useI18n } from "@/lib/i18n";
import type { CatalogProduct, SpoolOpening } from "@/types/inventory";
import { gramsText } from "./balance";
import { useCatalogProducts } from "./queries";
import { useInventoryText } from "./text";

function opening(product: CatalogProduct): SpoolOpening {
  return {
    name: product.name,
    material: product.material,
    vendor: product.vendor,
    color_hex: product.colors[0].slice(0, 6),
    location: null,
    tare_g: product.tare_g,
    initial_g: product.initial_g,
    remaining_g: product.initial_g,
    specifications: {
      product_id: product.id,
      diameter_mm: product.diameter_mm,
      density_g_cm3: product.density_g_cm3,
      lot: null,
      opened_on: null,
      purchased_on: null,
      notes: null,
      price: null,
      extra: {},
    },
  };
}

function ProductRow({
  product,
  choose,
}: {
  product: CatalogProduct;
  choose: (template: SpoolOpening) => void;
}) {
  const text = useInventoryText();
  return (
    <li>
      <button
        type="button"
        className="flex w-full items-center gap-3 rounded-md px-2 py-3 text-start text-sm hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring"
        onClick={() => choose(opening(product))}
      >
        <span aria-hidden className="flex w-10 shrink-0 flex-wrap justify-center">
          {product.colors.map((color, index) => (
            <FilamentSpool
              key={index}
              colorHex={color.slice(0, 6)}
              className={product.colors.length > 1 ? "size-5" : "size-9"}
            />
          ))}
        </span>
        <span className="min-w-0 flex-1 wrap-anywhere">
          <span className="block font-medium">
            {product.vendor} · {product.name}
          </span>
          <span className="text-xs text-muted-foreground">
            {[
              product.material,
              formatNumber(product.diameter_mm) + " mm",
              formatNumber(product.density_g_cm3) + " g/cm³",
              product.spool_type && text(product.spool_type),
              product.finish && text(product.finish),
            ]
              .filter(Boolean)
              .join(" · ")}
          </span>
        </span>
        <span className="text-end tabular-nums">
          {gramsText(product.initial_g)}
          {product.tare_g !== null && (
            <span className="block text-xs text-muted-foreground">
              {text("emptyWeight", { weight: gramsText(product.tare_g) })}
            </span>
          )}
        </span>
      </button>
    </li>
  );
}

export function ProductCatalog({
  open,
  onClose,
  choose,
}: {
  open: boolean;
  onClose: () => void;
  choose: (template: SpoolOpening) => void;
}) {
  const { t } = useI18n();
  const text = useInventoryText();
  const [query, setQuery] = useState("");
  const result = useCatalogProducts(query.trim());
  const items = result.data?.pages.flatMap((page) => page.products) ?? [];
  const total = result.data?.pages[0]?.total;
  return (
    <Modal open={open} onClose={onClose} title={text("database")}>
      <div className="space-y-3">
        <Input
          type="search"
          data-autofocus=""
          aria-label={text("findProduct")}
          placeholder={text("findProduct")}
          maxLength={200}
          value={query}
          onChange={(event) => setQuery(event.target.value)}
        />
        <p className="text-xs text-muted-foreground" role="status">
          {total === undefined
            ? result.isPending && t("Loading…")
            : t("materials.shownCount", {
                shown: formatNumber(items.length),
                count: formatNumber(total),
              })}{" "}
          · {text("databaseSource")}
        </p>
        {total === 0 && <p className="text-sm">{t("materials.noMatches")}</p>}
        <ul className="divide-y">
          {items.map((product) => (
            <ProductRow key={product.id} product={product} choose={choose} />
          ))}
        </ul>
        {result.isError ? (
          <ErrorState
            message={userMessage(result.error)}
            retryLabel={t("Retry")}
            onRetry={() =>
              void (result.isFetchNextPageError ? result.fetchNextPage() : result.refetch())
            }
          />
        ) : (
          result.hasNextPage && (
            <Button
              variant="outline"
              type="button"
              loading={result.isFetchingNextPage}
              onClick={() => void result.fetchNextPage()}
            >
              {t("Show more")}
            </Button>
          )
        )}
      </div>
    </Modal>
  );
}
