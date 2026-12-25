import { useRef, useState, type ComponentProps } from "react";
import { SlidersHorizontal } from "lucide-react";
import { LibraryFilterPicker } from "@/components/library-filter-picker";
import { filterResults } from "@/components/library-filter-results-loader";
import { Button } from "@/components/ui/button";
import { Drawer } from "@/components/ui/drawer";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { useI18n } from "@/lib/i18n";
import { warmImport } from "@/lib/lazy-component";
import { useMediaQuery } from "@/lib/use-media-query";

/** Opening the picker is local to the toolbar. Applied filters still belong to the Library. */
export function LibraryFilterControl({
  className,
  activeCount,
  onOpen,
  ...picker
}: {
  className: string;
  onOpen: () => void;
} & Omit<ComponentProps<typeof LibraryFilterPicker>, "onClose" | "inDrawer">) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const compact = useMediaQuery("(max-width: 767px), (max-height: 31rem)");
  function close() {
    setOpen(false);
    trigger.current?.focus({ preventScroll: true });
  }
  const warm = () => warmImport(filterResults.load);
  const button = (
    <Button
      ref={trigger}
      type="button"
      variant="ghost"
      size="xs"
      data-menu-trigger
      onPointerEnter={warm}
      onFocus={warm}
      onClick={() => {
        if (!open) onOpen();
        setOpen(!open);
      }}
      aria-label={t("Filters")}
      aria-haspopup="dialog"
      aria-expanded={open}
      aria-controls="library-filter-panel"
      className="h-8 w-full gap-2 aria-expanded:bg-accent aria-expanded:text-accent-foreground"
    >
      <SlidersHorizontal className="h-3.5 w-3.5 shrink-0" aria-hidden />
      <span className="library-toolbar-filter-label">{t("Filters")}</span>
      {activeCount > 0 && (
        <span className="text-xs tabular-nums text-muted-foreground">{activeCount}</span>
      )}
    </Button>
  );
  const content = (
    <LibraryFilterPicker {...picker} activeCount={activeCount} inDrawer={compact} onClose={close} />
  );

  if (compact) {
    return (
      <div className={className}>
        {button}
        <Drawer
          open={open}
          onClose={close}
          side="bottom"
          ariaLabel={t("Filter Models")}
          className="mx-auto flex max-h-dvh max-w-lg flex-col rounded-t-lg border bg-popover pb-[env(safe-area-inset-bottom)] text-popover-foreground"
        >
          {content}
        </Drawer>
      </div>
    );
  }

  return (
    <DropdownMenu
      open={open}
      onOpenChange={setOpen}
      animate={false}
      portal
      align="start"
      role="dialog"
      aria-label={t("Filter Models")}
      className={className}
      contentClassName="w-[352px] overflow-hidden border border-border bg-popover text-popover-foreground shadow-lg"
      trigger={button}
    >
      {open && content}
    </DropdownMenu>
  );
}
