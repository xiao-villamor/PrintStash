"use client";

import {
  createContext,
  type AriaAttributes,
  type KeyboardEvent,
  type ReactNode,
  type RefObject,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { createPortal } from "react-dom";

import { bottomSheetMotion, DURATION, useMountTransition } from "../lib/overlay";
import { cn } from "../lib/utils";

const GUTTER = 8;
const GAP = 8;
const ITEMS =
  ':is([role="menuitem"], [role="menuitemcheckbox"], [role="menuitemradio"], [role="option"]):not(:disabled):not([aria-disabled="true"])';
const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

type DropdownScope = {
  register: (panel: HTMLElement) => () => void;
  portalHost: HTMLElement | null;
};
const DropdownContext = createContext<DropdownScope | null>(null);

export interface DropdownMenuProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  trigger: ReactNode;
  /** Context menus may open from several controls in a shared trigger surface. */
  returnFocusRef?: RefObject<HTMLElement | null>;
  align?: "start" | "end";
  /** Position a nested menu alongside its trigger when space allows. */
  submenu?: boolean;
  /** A context menu opens at the pointer that asked for it, not at its trigger's edge. */
  anchorPoint?: { x: number; y: number } | null;
  /** A portaled panel can be opened by a control outside its wrapper. */
  anchorElement?: HTMLElement | null;
  role?: "menu" | "listbox" | "dialog";
  "aria-label"?: AriaAttributes["aria-label"];
  /** Escape clipping ancestors. A bottom sheet leaves the trigger bar usable below it. */
  portal?: boolean | "bottom-sheet";
  className?: string;
  contentClassName?: string;
  /** Match a field trigger and place the panel just outside its border. */
  field?: boolean;
  /** Let direct controls show or remove the panel in the opening commit. */
  animate?: boolean;
  children: ReactNode;
}

/** Anchored panel with viewport collision handling and shared keyboard ownership. */
export function DropdownMenu({
  open,
  onOpenChange,
  trigger,
  returnFocusRef,
  align = "end",
  submenu = false,
  anchorPoint = null,
  anchorElement = null,
  role = "menu",
  "aria-label": ariaLabel,
  portal = false,
  className,
  contentClassName,
  field = false,
  animate = true,
  children,
}: DropdownMenuProps) {
  const wrapperRef = useRef<HTMLDivElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const descendants = useRef(new Set<HTMLElement>());
  // React delivers a portaled layer's events through this wrapper, so a dialog
  // opened from the panel stays part of it although it renders elsewhere.
  const pointerFromLayer = useRef(false);
  const parent = useContext(DropdownContext);
  const [portalHost, setPortalHost] = useState<HTMLElement | null>(null);
  const sheet = portal === "bottom-sheet";
  const transition = useMountTransition(
    animate && open,
    sheet ? DURATION.slow : field ? DURATION.fast : DURATION.press,
  );
  const mounted = animate ? transition.mounted : open;
  const scope = useMemo<DropdownScope>(
    () => ({
      portalHost,
      register(panel) {
        descendants.current.add(panel);
        const unregister = parent?.register(panel);
        return () => {
          descendants.current.delete(panel);
          unregister?.();
        };
      },
    }),
    [parent, portalHost],
  );

  useLayoutEffect(() => {
    if (!mounted || !portal) return;
    const modal = wrapperRef.current?.closest('[aria-modal="true"]');
    setPortalHost(modal?.parentElement ?? parent?.portalHost ?? document.body);
  }, [mounted, portal, parent?.portalHost]);

  useLayoutEffect(() => {
    const panel = panelRef.current;
    if (mounted && panel) return parent?.register(panel);
  }, [mounted, parent, portalHost]);

  useLayoutEffect(() => {
    const wrapper = wrapperRef.current;
    const panel = panelRef.current;
    if (!mounted || !wrapper || !panel) return;
    const configuredMaxHeight = getComputedStyle(panel).maxHeight;
    let activePointer: number | null = null;
    let sheetHeight = panel.clientHeight;
    function position() {
      if (!wrapper || !panel || activePointer !== null) return;
      const box = wrapper.getBoundingClientRect();
      const viewport = window.visualViewport;
      if (sheet && panel.parentElement) {
        // Clip the whole trip above the trigger. The bar can grow with the
        // bottom safe area or translated labels, including during rotation.
        const top = viewport?.offsetTop ?? 0;
        const frame = panel.parentElement;
        frame.style.top = top + "px";
        frame.style.height =
          Math.max(0, Math.min(box.top - top, viewport?.height ?? innerHeight)) + "px";
        const focused = document.activeElement;
        if (
          panel.clientHeight < sheetHeight &&
          focused instanceof HTMLElement &&
          panel.contains(focused)
        ) {
          focused.scrollIntoView({ block: "nearest", inline: "nearest" });
        }
        sheetHeight = panel.clientHeight;
        return;
      }
      const gap = field ? 4 : GAP;
      const anchor = anchorPoint
        ? {
            left: anchorPoint.x,
            right: anchorPoint.x,
            top: anchorPoint.y - gap,
            bottom: anchorPoint.y - gap,
          }
        : (anchorElement?.getBoundingClientRect() ?? box);
      const leftEdge = (viewport?.offsetLeft ?? 0) + GUTTER;
      const topEdge = (viewport?.offsetTop ?? 0) + GUTTER;
      const rightEdge = leftEdge + (viewport?.width ?? window.innerWidth) - GUTTER * 2;
      const bottomEdge = topEdge + (viewport?.height ?? window.innerHeight) - GUTTER * 2;
      panel.style.maxWidth = Math.max(0, rightEdge - leftEdge) + "px";
      if (field) panel.style.width = box.width + "px";
      const width = panel.offsetWidth;
      const previousHeight = panel.clientHeight;
      const naturalHeight = panel.scrollHeight + panel.offsetHeight - previousHeight;
      const limit = Number.parseFloat(configuredMaxHeight);
      const height = Number.isFinite(limit) ? Math.min(naturalHeight, limit) : naturalHeight;
      const preferredLeft = align === "end" && !anchorPoint ? anchor.right - width : anchor.left;
      let side: "left" | "right" | null = null;
      if (submenu) {
        const rightFits = anchor.right + gap + width <= rightEdge;
        const leftFits = anchor.left - gap - width >= leftEdge;
        if (leftFits && (!rightFits || getComputedStyle(wrapper).direction === "rtl"))
          side = "left";
        else if (rightFits) side = "right";
      }
      const left = side
        ? side === "right"
          ? anchor.right + gap
          : anchor.left - gap - width
        : Math.max(leftEdge, Math.min(preferredLeft, rightEdge - width));
      // Rotating the phone or scrolling a parent menu can move a submenu's
      // trigger beyond the viewport. Only visible space can hold its options.
      const startBelow = Math.max(topEdge, anchor.bottom + gap);
      const endAbove = Math.min(bottomEdge, anchor.top - gap);
      const below = Math.max(0, bottomEdge - startBelow);
      const above = Math.max(0, endAbove - topEdge);
      const upward = height > below && above > below;
      const available = side ? bottomEdge - topEdge : upward ? above : below;
      const top = side
        ? Math.max(topEdge, Math.min(anchor.top, bottomEdge - height))
        : upward
          ? Math.max(topEdge, endAbove - Math.min(height, available))
          : Math.min(startBelow, bottomEdge);
      panel.style.left = left - (portal ? 0 : box.left + wrapper.clientLeft) + "px";
      panel.style.top = top - (portal ? 0 : box.top + wrapper.clientTop) + "px";
      panel.style.right = "auto";
      panel.style.marginTop = "0";
      panel.style.maxHeight = Number.isFinite(limit)
        ? Math.min(available, limit) + "px"
        : available + "px";
      panel.style.overflowY = height > available ? "auto" : "";
      // When the keyboard opens or the phone rotates, the focused item may
      // fall below the new edge. Ordinary scrolling must stay user-controlled.
      const focused = document.activeElement;
      if (
        focused instanceof HTMLElement &&
        focused !== panel &&
        panel.contains(focused) &&
        panel.clientHeight < previousHeight
      ) {
        focused.scrollIntoView({ block: "nearest", inline: "nearest" });
      }
      panel.style.transformOrigin =
        side === "left"
          ? "right top"
          : side === "right"
            ? "left top"
            : (align === "end" && !anchorPoint ? "right" : "left") + (upward ? " bottom" : " top");
    }
    function onResize() {
      // A responsive toolbar can disappear while its portaled menu is open.
      // Check CSS visibility, not layout size: a zero rect is also valid during
      // initial layout and in non-layout renderers such as jsdom.
      for (
        let node: HTMLElement | null = anchorElement ?? wrapper;
        node;
        node = node.parentElement
      ) {
        const style = getComputedStyle(node);
        if (node.hidden || style.display === "none" || style.visibility === "hidden") {
          onOpenChange(false);
          return;
        }
      }
      position();
    }
    position();
    // A panel can change size when its available height changes. Defer the
    // observer's style writes so they cannot invalidate its own delivery frame.
    let resizeFrame = 0;
    function schedulePosition() {
      cancelAnimationFrame(resizeFrame);
      resizeFrame = requestAnimationFrame(onResize);
    }
    // Keep a pending click over its target when the toolbar or viewport moves.
    function holdPosition(event: PointerEvent) {
      if (event.button === 0) activePointer = event.pointerId;
    }
    function releasePosition(event: PointerEvent) {
      if (event.pointerId !== activePointer) return;
      activePointer = null;
      schedulePosition();
    }
    const observer = "ResizeObserver" in globalThis ? new ResizeObserver(schedulePosition) : null;
    observer?.observe(wrapper);
    // Safe-area padding can move the trigger without resizing its content box.
    if (sheet && wrapper.parentElement)
      observer?.observe(wrapper.parentElement, { box: "border-box" });
    if (anchorElement) observer?.observe(anchorElement);
    observer?.observe(panel);
    // A transform on the parent menu moves this anchor without resizing it.
    const parentMenu = submenu ? wrapper.closest('[role="menu"]') : null;
    parentMenu?.addEventListener("transitionend", position);
    panel.addEventListener("pointerdown", holdPosition, true);
    window.addEventListener("pointerup", releasePosition, true);
    window.addEventListener("pointercancel", releasePosition, true);
    window.addEventListener("resize", onResize);
    window.addEventListener("scroll", position, true);
    window.visualViewport?.addEventListener("resize", onResize);
    window.visualViewport?.addEventListener("scroll", position);
    return () => {
      observer?.disconnect();
      cancelAnimationFrame(resizeFrame);
      // The next placement must read the CSS limit, not our last viewport clamp.
      // Treating that clamp as the content height can disable menu scrolling.
      panel.style.removeProperty("max-height");
      panel.style.removeProperty("overflow-y");
      parentMenu?.removeEventListener("transitionend", position);
      panel.removeEventListener("pointerdown", holdPosition, true);
      window.removeEventListener("pointerup", releasePosition, true);
      window.removeEventListener("pointercancel", releasePosition, true);
      window.removeEventListener("resize", onResize);
      window.removeEventListener("scroll", position, true);
      window.visualViewport?.removeEventListener("resize", onResize);
      window.visualViewport?.removeEventListener("scroll", position);
    };
  }, [
    mounted,
    align,
    anchorPoint,
    anchorElement,
    portal,
    portalHost,
    onOpenChange,
    sheet,
    field,
    submenu,
  ]);

  useEffect(() => {
    if (!open) return;
    function onPointerDown(e: PointerEvent) {
      const fromLayer = pointerFromLayer.current;
      pointerFromLayer.current = false;
      if (fromLayer) return;
      const target = e.target;
      if (
        target instanceof Node &&
        (wrapperRef.current?.contains(target) ||
          anchorElement?.contains(target) ||
          panelRef.current?.contains(target) ||
          [...descendants.current].some((panel) => panel.contains(target)))
      )
        return;
      onOpenChange(false);
    }
    window.addEventListener("pointerdown", onPointerDown);
    return () => window.removeEventListener("pointerdown", onPointerDown);
  }, [open, onOpenChange, anchorElement]);

  useEffect(() => {
    if (!open || role === "dialog") return;
    const raf = requestAnimationFrame(() => {
      const panel = panelRef.current;
      (panel?.querySelector<HTMLElement>(ITEMS) ?? panel)?.focus();
    });
    return () => cancelAnimationFrame(raf);
  }, [open, role]);

  function onKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    // A layer this panel opened, such as a confirmation, owns its own keys.
    if (e.target instanceof Node && !ownsNode(e.target)) return;
    if (!open && !submenu) return;
    const triggerElement =
      returnFocusRef?.current ??
      anchorElement ??
      wrapperRef.current?.querySelector<HTMLElement>("[data-menu-trigger]");
    const rtl = submenu && getComputedStyle(e.currentTarget).direction === "rtl";
    if (submenu && e.target === triggerElement && e.key === (rtl ? "ArrowLeft" : "ArrowRight")) {
      e.preventDefault();
      e.stopPropagation();
      if (open) panelRef.current?.querySelector<HTMLElement>(ITEMS)?.focus();
      else onOpenChange(true);
      return;
    }
    // Closed overlays leave Escape and roving focus to their open parent.
    if (!open) return;
    if (e.key === "Escape" || (submenu && e.key === (rtl ? "ArrowRight" : "ArrowLeft"))) {
      e.preventDefault();
      e.stopPropagation();
      onOpenChange(false);
      triggerElement?.focus();
      return;
    }
    if (portal && e.key === "Tab" && triggerElement) {
      // Listbox options can be buttons reached only by arrow keys. Counting
      // them as tab stops would let Tab escape the portal after its last input.
      const fields = [...(panelRef.current?.querySelectorAll<HTMLElement>(FOCUSABLE) ?? [])].filter(
        (field) => field.tabIndex >= 0,
      );
      const first = fields[0];
      const last = fields.at(-1);
      if (!e.shiftKey && e.target === triggerElement && first) {
        e.preventDefault();
        e.stopPropagation();
        first.focus();
        return;
      }
      if ((e.shiftKey && e.target === first) || (!e.shiftKey && e.target === last)) {
        e.stopPropagation();
        onOpenChange(false);
        triggerElement.focus();
        if (e.shiftKey) e.preventDefault();
        else {
          const modal = triggerElement.closest<HTMLElement>('[aria-modal="true"]');
          const controls = [
            ...(modal ?? document.body).querySelectorAll<HTMLElement>(FOCUSABLE),
          ].filter((element) => {
            if (panelRef.current?.contains(element)) return false;
            if ([...descendants.current].some((panel) => panel.contains(element))) return false;
            for (let node: HTMLElement | null = element; node; node = node.parentElement) {
              const style = getComputedStyle(node);
              if (
                node.hidden ||
                node.inert ||
                style.display === "none" ||
                style.visibility === "hidden"
              )
                return false;
            }
            return element.tabIndex >= 0;
          });
          const next =
            controls[controls.indexOf(triggerElement) + 1] ?? (modal ? controls[0] : null);
          if (next) {
            e.preventDefault();
            next.focus();
          }
        }
        return;
      }
    }
    if (role === "dialog" && e.target instanceof Node) {
      if (!panelRef.current?.contains(e.target)) return;
      e.stopPropagation();
      return;
    }
    if (
      (submenu && e.target === triggerElement) ||
      !["ArrowDown", "ArrowUp", "Home", "End"].includes(e.key)
    )
      return;
    const items = Array.from(panelRef.current?.querySelectorAll<HTMLElement>(ITEMS) ?? []);
    if (items.length === 0) return;
    e.preventDefault();
    e.stopPropagation();
    const current = items.findIndex((item) => item === document.activeElement);
    const next =
      e.key === "Home"
        ? 0
        : e.key === "End"
          ? items.length - 1
          : e.key === "ArrowDown"
            ? (current + 1) % items.length
            : (current - 1 + items.length) % items.length;
    items[next]?.focus();
  }

  function ownsNode(node: Node) {
    return (
      !!wrapperRef.current?.contains(node) ||
      !!panelRef.current?.contains(node) ||
      [...descendants.current].some((panel) => panel.contains(node))
    );
  }

  // Keep the visible options in place during exit, even when the search is cleared.
  const [lastOpenChildren, setLastOpenChildren] = useState(children);
  if (field && open && children !== lastOpenChildren) {
    setLastOpenChildren(children);
  }

  const panel = mounted && (
    <div
      ref={panelRef}
      role={role}
      tabIndex={role === "dialog" ? undefined : -1}
      aria-label={ariaLabel}
      data-state={animate ? transition.state : "open"}
      inert={!open || undefined}
      className={cn(
        sheet
          ? "relative mx-auto max-h-full w-full max-w-lg overflow-y-auto overscroll-contain rounded-t-lg"
          : cn(
              portal ? "fixed z-dropdown" : "absolute top-full z-dropdown mt-2",
              align === "end" ? "right-0 origin-top-right" : "left-0 origin-top-left",
            ),
        sheet && animate && bottomSheetMotion,
        !sheet &&
          animate &&
          (field
            ? "transition-[opacity,scale] duration-fast ease-settle data-[state=closed]:opacity-0 data-[state=closed]:scale-content-enter motion-reduce:transition-none motion-reduce:data-[state=closed]:scale-100"
            : "transition-[opacity,scale] duration-press ease-settle data-[state=closed]:opacity-0 data-[state=closed]:scale-95 motion-reduce:transition-opacity motion-reduce:data-[state=closed]:scale-100"),
        contentClassName,
        !sheet && "rounded-lg",
      )}
    >
      {field && !open ? lastOpenChildren : children}
    </div>
  );
  const layer =
    sheet && mounted ? (
      <div
        className="fixed inset-x-0 z-dropdown flex items-end overflow-clip pt-2"
        inert={!open || undefined}
      >
        <div
          aria-hidden
          data-state={animate ? transition.state : "open"}
          className="absolute inset-0 touch-none bg-overlay-scrim transition-opacity duration-fast ease-out data-[state=closed]:opacity-0"
          onClick={() => {
            onOpenChange(false);
            wrapperRef.current?.querySelector<HTMLElement>("[data-menu-trigger]")?.focus();
          }}
        />
        {panel}
      </div>
    ) : (
      panel
    );
  return (
    <DropdownContext.Provider value={scope}>
      <div
        ref={wrapperRef}
        className={cn("relative", className)}
        onKeyDown={onKeyDown}
        onPointerDownCapture={(e) => {
          if (open && e.target instanceof Node && !ownsNode(e.target))
            pointerFromLayer.current = true;
        }}
      >
        {trigger}
        {portal ? portalHost && createPortal(layer, portalHost) : layer}
      </div>
    </DropdownContext.Provider>
  );
}
