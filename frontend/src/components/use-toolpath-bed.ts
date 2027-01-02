import { useLayoutEffect, type RefObject } from "react";
import type { Group } from "three";
import { useDarkTheme } from "@/lib/theme-tokens";

export type MountBed = (target: Group, grid: boolean) => () => void;

export function useToolpathBed(
  group: RefObject<Group | null>,
  mount: MountBed,
  grid: boolean,
  invalidate: () => void,
) {
  const dark = useDarkTheme();
  useLayoutEffect(() => {
    if (!group.current) return;
    const unmount = mount(group.current, grid);
    invalidate();
    return unmount;
  }, [group, mount, grid, dark, invalidate]);
}
