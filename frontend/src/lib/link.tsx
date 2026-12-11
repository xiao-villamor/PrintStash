"use client";

/** Internal anchors retain native gestures while TanStack owns same-tab history. */
import { Link as RouterLink, useRouter, type HistoryState } from "@tanstack/react-router";
import type { AnchorHTMLAttributes, ReactNode } from "react";
import { parseAppSearch } from "@/lib/router-search";

export type LinkProps = {
  href: string;
  children?: ReactNode;
  replace?: boolean;
  state?: HistoryState;
} & Omit<AnchorHTMLAttributes<HTMLAnchorElement>, "href">;

export function Link({ href, replace, state, ...rest }: LinkProps) {
  const target = new URL(href, window.location.origin);
  if (target.origin !== window.location.origin) return <a href={href} {...rest} />;
  return (
    <RouterLink
      to={target.pathname}
      search={parseAppSearch(target.search)}
      hash={target.hash.slice(1)}
      replace={replace}
      state={state}
      preload={false}
      {...rest}
    />
  );
}

/**
 * A same-origin anchor for links rendered many times at once, such as grid
 * cards. It reads no router state while rendering, so mounting a row of cards
 * neither builds a location per link nor re-renders them on every navigation.
 * A plain click navigates through the router with the state current at that
 * moment; every other gesture stays native.
 */
export function StaticLink({
  href,
  replace,
  state,
  onClick,
  ...rest
}: Omit<LinkProps, "state"> & { state?: () => HistoryState | undefined }) {
  const router = useRouter();
  return (
    <a
      {...rest}
      href={href}
      onClick={(event) => {
        onClick?.(event);
        if (
          event.defaultPrevented ||
          event.button !== 0 ||
          event.metaKey ||
          event.ctrlKey ||
          event.shiftKey ||
          event.altKey ||
          (rest.target && rest.target !== "_self")
        )
          return;
        event.preventDefault();
        const target = new URL(href, window.location.origin);
        void router.navigate({
          to: target.pathname,
          search: parseAppSearch(target.search),
          hash: target.hash.slice(1),
          replace,
          state: state?.(),
        });
      }}
    />
  );
}
