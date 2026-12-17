import { FolderClosed, Search, Upload } from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import { buttonVariants } from "@/components/ui/button";
import { PageContainer } from "@/components/ui/page-container";
import { Link } from "@/lib/link";
import { useI18n, type MessageKey } from "@/lib/i18n";
import { currentLocale } from "@/lib/locale";
import { useAuth } from "@/lib/auth-context";
import { formatNumber } from "@/lib/format";
import { searchCollections } from "@/lib/api/taxonomy";
import { HomeDashboard, HomeEditActions } from "@/features/workshop-home/home-dashboard";
import { useHomeEditor } from "@/features/workshop-home/use-home-editor";
import { MemberWelcome, SetupChecklist } from "@/features/workshop-home/guides";
import { useExplicitLibraryHref } from "@/features/workshop-home/library-navigation";
import { ReadError } from "@/features/workshop-home/panel";
import { useWorkshopFleet, useWorkshopModels } from "@/features/workshop-home/reads";

const actionStyle = buttonVariants({ variant: "outline", size: "sm" });

/** The greeting follows the viewer's clock, as the date beside it does. */
function greetingKey(hour: number): MessageKey {
  if (hour >= 5 && hour < 12) return "workshop.goodMorning";
  if (hour >= 12 && hour < 18) return "workshop.goodAfternoon";
  return "workshop.goodEvening";
}

export default function WorkshopHome() {
  const { t } = useI18n();
  const { user, verified, refresh } = useAuth();
  const libraryHref = useExplicitLibraryHref();
  const fleet = useWorkshopFleet();
  const library = useWorkshopModels("added");
  const editor = useHomeEditor();
  const canEdit = useQuery({
    queryKey: ["collections", "workshop-upload-access", user?.id],
    queryFn: ({ signal }) => searchCollections("", "edit", null, 1, { signal }),
    enabled: user !== null && verified === true && !user.is_superuser,
  });
  const canImport = !!(
    verified === true &&
    user &&
    (user.is_superuser || (!canEdit.isError && !!canEdit.data?.items.length))
  );
  if (verified !== true || !user) {
    return (
      <PageContainer>
        <h1 className="text-2xl font-semibold">{t("workshop.home")}</h1>
        <ReadError
          message={t("workshop.sessionUnavailable")}
          retry={() => void refresh().catch(() => undefined)}
        />
      </PageContainer>
    );
  }
  const fleetData = fleet.isError || !fleet.isFetchedAfterMount ? undefined : fleet.data;
  const libraryTotal = library.isSuccess && library.isFetchedAfterMount ? library.data.total : null;
  const now = new Date();

  const facts = [
    new Intl.DateTimeFormat(currentLocale(), {
      weekday: "long",
      day: "numeric",
      month: "long",
    }).format(now),
    libraryTotal !== null &&
      t("workshop.modelCount", { value1: formatNumber(libraryTotal), count: libraryTotal }),
  ].filter(Boolean);

  return (
    <PageContainer className="mx-auto max-w-7xl 2xl:max-w-none">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div className="min-w-0 wrap-anywhere">
          <h1 className="text-2xl font-semibold tracking-tight">
            {t(greetingKey(now.getHours()), { name: user.username })}
          </h1>
          <p className="mt-1 text-sm text-muted-foreground">{facts.join(" · ")}</p>
        </div>
        <div className="flex flex-wrap items-center gap-2 @max-[24rem]/page:w-full @max-[24rem]/page:[&>a]:h-10 @max-[24rem]/page:[&>a]:flex-auto @max-[24rem]/page:[&>a]:px-2 @max-[24rem]/page:[&>a>svg]:hidden">
          {!editor.editing && (
            <>
              <Link href={libraryHref} className={actionStyle}>
                <FolderClosed className="size-4" aria-hidden />
                {t("Library")}
              </Link>
              <Link href="/search" className={actionStyle}>
                <Search className="size-4" aria-hidden />
                {t("Search")}
              </Link>
              {canImport && (
                <Link href="/?upload=1" className={buttonVariants({ size: "sm" })}>
                  <Upload className="size-4" aria-hidden />
                  {t("workshop.import")}
                </Link>
              )}
            </>
          )}
          <HomeEditActions editor={editor} />
        </div>
      </header>
      <SetupChecklist
        hasModels={library.isError ? null : libraryTotal === null ? undefined : libraryTotal > 0}
        hasPrinters={fleet.isError ? null : fleetData?.has_printers}
      />
      <MemberWelcome
        libraryHref={libraryHref}
        canImport={canImport}
        hasPrinters={!!fleetData?.has_printers}
        emptyLibrary={libraryTotal === 0}
      />
      <HomeDashboard editor={editor} />
    </PageContainer>
  );
}
