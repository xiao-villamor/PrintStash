import { useQuery } from "@tanstack/react-query";
import { getFleetOverview } from "@/lib/api/fleet";
import { listInboxAttention } from "@/lib/api/inbox";
import { listLibraryPage } from "@/lib/api/library-browse";
import { useAuth } from "@/lib/auth-context";
import { useWorkshopCollection } from "./library-navigation";

export function useWorkshopFleet(enabled = true) {
  const { user, verified } = useAuth();
  return useQuery({
    queryKey: ["fleet", "overview", user?.id],
    queryFn: ({ signal }) => getFleetOverview({ signal }),
    enabled: enabled && user !== null && verified === true,
    refetchInterval: 5_000,
    staleTime: 0,
    refetchOnMount: "always",
  });
}

export function useWorkshopReads() {
  const { user, verified } = useAuth();
  const userId = user?.id;
  const enabled = userId !== undefined && verified === true;
  const last = useWorkshopCollection(true);
  const inbox = useQuery({
    queryKey: ["inbox", "attention", userId],
    queryFn: ({ signal }) => listInboxAttention({ signal }),
    enabled,
    refetchInterval: 15_000,
    staleTime: 0,
    refetchOnMount: "always",
  });
  const recent = useQuery({
    queryKey: ["models", "workshop-recent", userId],
    queryFn: ({ signal }) =>
      listLibraryPage({ view: "all", sort: "date-desc", limit: 4, direct: false }, { signal }),
    enabled,
    staleTime: 0,
    refetchOnMount: "always",
  });
  return {
    inbox,
    recent,
    collection: last.query,
    collectionUnavailable: last.unavailable,
    lastCollection: last.collection,
  };
}
