import { useEffectEvent, useLayoutEffect, useRef, useState } from "react";
import { useDarkTheme } from "@/lib/theme-tokens";
import type { ViewCubeHandle } from "./view-cube";
import { plate, type Tool, type View } from "./plate";
import type { SurfaceTools } from "./plate-objects";
import type { EditPlate, Plate } from "./plate-state";
import type { Pose } from "@/types/slicing";
import type { PrintableBed } from "./placement";

export function usePlate(
  bed: PrintableBed,
  plateNumber: number,
  layout: Plate,
  tool: Tool | null,
  disabled: boolean,
  edit: (action: EditPlate) => void,
  tools: SurfaceTools,
  showMenu: (index: number, anchor: HTMLElement, point: { x: number; y: number }) => void,
) {
  const element = useRef<HTMLDivElement>(null);
  const cube = useRef<ViewCubeHandle>(null);
  const scene = useRef<ReturnType<typeof plate> | null>(null);
  const [movement, setMovement] = useState<Pose | null>(null);
  const [unavailable, setUnavailable] = useState(false);
  const onEdit = useEffectEvent(edit);
  const onMenu = useEffectEvent((index: number, x: number, y: number) => {
    if (element.current) showMenu(index, element.current, { x, y });
  });
  const dark = useDarkTheme();
  const { width, depth, height, exclusions } = bed;
  useLayoutEffect(() => {
    const target = element.current;
    if (!target) return;
    const lost = () => {
      scene.current?.cancel();
      setUnavailable(true);
    };
    if (!("WebGL2RenderingContext" in window)) {
      lost();
      return;
    }
    try {
      scene.current = plate(
        target,
        { width, depth, height, exclusions },
        onEdit,
        setMovement,
        (camera) => cube.current?.update(camera),
        onMenu,
      );
      target.addEventListener("webglcontextlost", lost, true);
    } catch {
      lost();
    }
    return () => {
      target.removeEventListener("webglcontextlost", lost, true);
      scene.current?.dispose();
      scene.current = null;
    };
  }, [width, depth, height, exclusions, dark]);
  useLayoutEffect(() => {
    scene.current?.update(plateNumber, layout, tool, disabled, tools);
  }, [plateNumber, layout, tool, disabled, width, depth, height, exclusions, dark, tools]);
  function view(name: View) {
    scene.current?.view(name);
  }
  return { element, cube, view, unavailable, movement };
}
