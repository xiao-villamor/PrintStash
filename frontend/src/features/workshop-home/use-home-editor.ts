import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import {
  HOME_WIDGETS,
  resetHomeLayout,
  saveHomeLayout,
  type HomeLayout,
  type HomeLayoutPreview,
  type HomeWidget,
  type Placement,
} from "@/lib/api/home";
import { useAuth } from "@/lib/auth-context";
import { useMediaQuery } from "@/lib/use-media-query";
import { homeLayoutKey, useHomeLayout } from "./reads";
import { WIDGETS } from "./widgets/registry";
import { inReadingOrder, removeWidget } from "./grid/layout";

/** Editing needs room for twelve columns; narrower screens stack the widgets instead. */
const WIDE = "(min-width: 64rem)";

/** The page's view of Home's arrangement: what is shown, and the draft while it is edited. */
export function useHomeEditor() {
  const { user } = useAuth();
  const client = useQueryClient();
  const layout = useHomeLayout();
  const wide = useMediaQuery(WIDE);
  const [draft, setDraft] = useState<Placement[] | null>(null);
  const [leftOut, setLeftOut] = useState<HomeWidget[] | null>(null);
  const [announcement, setAnnouncement] = useState("");
  const key = homeLayoutKey(user?.id);
  const close = () => {
    setDraft(null);
    setLeftOut(null);
  };
  const stored = (next: HomeLayout) => {
    client.setQueryData(key, next);
    close();
  };
  const save = useMutation({ mutationFn: saveHomeLayout, onSuccess: stored });
  const reset = useMutation({ mutationFn: resetHomeLayout, onSuccess: stored });
  const shown = draft ?? layout.data?.widgets ?? [];
  const admin = !!user?.is_superuser;
  return {
    layout,
    wide,
    shown,
    editing: draft !== null,
    announcement,
    announce: setAnnouncement,
    customized: layout.data?.customized ?? false,
    admin,
    addable: HOME_WIDGETS.filter(
      (widget) => (admin || !WIDGETS[widget].admin) && !shown.some((one) => one.widget === widget),
    ),
    save,
    reset,
    start: () => {
      save.reset();
      if (layout.data) setDraft(layout.data.widgets);
    },
    propose: ({ widgets, unavailable }: HomeLayoutPreview) => {
      save.reset();
      setDraft(widgets);
      setLeftOut(unavailable);
    },
    leftOut,
    cancel: () => {
      save.reset();
      close();
    },
    finish: () => {
      if (draft === null) return;
      if (layout.data && same(draft, layout.data.widgets)) close();
      else save.mutate(draft);
    },
    change: (next: Placement[]) => setDraft(next),
    remove: (widget: HomeWidget) => setDraft((current) => current && removeWidget(current, widget)),
  };
}

export type HomeEditor = ReturnType<typeof useHomeEditor>;

function same(a: readonly Placement[], b: readonly Placement[]) {
  const key = (items: readonly Placement[]) =>
    JSON.stringify(inReadingOrder(items).map(({ widget, x, y, w, h }) => [widget, x, y, w, h]));
  return key(a) === key(b);
}
