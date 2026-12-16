/** Every widget Home can draw: its name in menus, who may place it, and what draws it. */
import type { ComponentType } from "react";
import type { HomeWidget } from "@/lib/api/home";
import type { MessageKey } from "@/lib/i18n";
import { SpoolsWidget, StorageWidget } from "./admin";
import {
  CollectionsWidget,
  HeaviestModelsWidget,
  InboxWidget,
  LibraryFiguresWidget,
} from "./library";
import { ContinueWidget, RecentModelsWidget } from "./models";
import { PrintersWidget } from "./printers";
import { UtilizationWidget } from "./utilization";
import {
  AttentionWidget,
  MostPrintedWidget,
  PrinterActivityWidget,
  PrintMonthWidget,
} from "./workshop";

export interface WidgetEntry {
  title: MessageKey;
  /** Mirrors the server's `ADMIN_WIDGETS`: only an administrator may place it. */
  admin: boolean;
  Component: ComponentType;
}

export const WIDGETS = {
  recent_models: {
    title: "workshop.widget.recent_models",
    admin: false,
    Component: RecentModelsWidget,
  },
  continue: { title: "workshop.widget.continue", admin: false, Component: ContinueWidget },
  attention: { title: "workshop.widget.attention", admin: false, Component: AttentionWidget },
  library_figures: {
    title: "workshop.widget.library_figures",
    admin: false,
    Component: LibraryFiguresWidget,
  },
  collections: { title: "workshop.widget.collections", admin: false, Component: CollectionsWidget },
  heaviest_models: {
    title: "workshop.widget.heaviest_models",
    admin: false,
    Component: HeaviestModelsWidget,
  },
  inbox: { title: "workshop.widget.inbox", admin: false, Component: InboxWidget },
  printers: { title: "workshop.widget.printers", admin: false, Component: PrintersWidget },
  storage: { title: "workshop.widget.storage", admin: true, Component: StorageWidget },
  print_month: { title: "workshop.widget.print_month", admin: true, Component: PrintMonthWidget },
  utilization: { title: "workshop.widget.utilization", admin: true, Component: UtilizationWidget },
  most_printed: {
    title: "workshop.widget.most_printed",
    admin: true,
    Component: MostPrintedWidget,
  },
  printer_activity: {
    title: "workshop.widget.printer_activity",
    admin: true,
    Component: PrinterActivityWidget,
  },
  spools: { title: "workshop.widget.spools", admin: true, Component: SpoolsWidget },
} satisfies Record<HomeWidget, WidgetEntry>;
