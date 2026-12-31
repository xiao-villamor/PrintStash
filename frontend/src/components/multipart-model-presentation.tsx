import "./library-items.css";
import { MultipartSet } from "@/components/ui/multipart-set";
import { formatNumber } from "@/lib/format";
import { useI18n, useUiLocale } from "@/lib/i18n";
import { ProtectedThumbnail } from "@/components/protected-thumbnail";
import { LibraryPreviewPlaceholder } from "@/components/library-card-placeholder";

export function Count({ count, one, many }: { count: number; one: string; many: string }) {
  useUiLocale();
  return <span>{(count === 1 ? one : many).replace("{count}", String(count))}</span>;
}

/** The set's parts, telling the usable ones apart when some are not. */
export function PartCount({ available, total }: { available: number; total: number }) {
  const { t } = useI18n();
  return available < total ? (
    <span>
      {t("multipart.partsAvailable", {
        available: formatNumber(available),
        total: formatNumber(total),
      })}
    </span>
  ) : (
    <Count count={total} one={t("multipart.part")} many={t("multipart.parts")} />
  );
}

export function Cover({ src, alt }: { src: string | null; alt: string }) {
  useUiLocale();
  return (
    <ProtectedThumbnail
      path={src}
      alt={alt}
      fade
      loadingPlaceholder={<LibraryPreviewPlaceholder />}
      className="library-preview h-full w-full"
      imageClassName="h-full w-full object-contain"
      placeholder={
        <div className="flex h-full w-full items-center justify-center text-muted-foreground">
          <MultipartSet className="h-10 w-10" aria-hidden />
        </div>
      }
    />
  );
}
