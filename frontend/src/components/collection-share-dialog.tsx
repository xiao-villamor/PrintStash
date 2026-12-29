import { useEffect, useRef, useState, useSyncExternalStore } from "react";

import { AlertReachNote } from "@/components/alert-reach";
import { NewShareLink, ShareLinkAccess, ShareLinkSwitch } from "@/components/share-link";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { Modal } from "@/components/ui/modal";
import { Skeleton } from "@/components/ui/skeleton";
import { onAuthChange } from "@/lib/auth-store";
import { userMessage } from "@/lib/errors";
import { formatCalendarDate } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { useCollectionShares } from "@/lib/queries/sharing";
import { getSessionVersion } from "@/lib/session-transport";
import { copyReached, shareUrl } from "@/lib/share-link";
import { toast } from "@/lib/toast";
import type { CollectionRead } from "@/types";
import type { CollectionShareRead } from "@/types/sharing";

type SharedFolder = Pick<CollectionRead, "id" | "name">;

export function CollectionShareDialog({
  collection,
  onClose,
}: {
  collection: SharedFolder;
  onClose: () => void;
}) {
  const session = useSyncExternalStore(onAuthChange, getSessionVersion, getSessionVersion);
  return (
    <CollectionShareForm
      key={`${session}:${collection.id}`}
      collection={collection}
      session={session}
      onClose={onClose}
    />
  );
}

function CollectionShareForm({
  collection,
  session,
  onClose,
}: {
  collection: SharedFolder;
  session: number;
  onClose: () => void;
}) {
  useUiLocale();
  const { list, create, revoke } = useCollectionShares(collection.id, session);
  const [expiresInDays, setExpiresInDays] = useState(7);
  const [expiresError, setExpiresError] = useState<string | null>(null);
  const [includeDescendants, setIncludeDescendants] = useState(true);
  const [allowDownload, setAllowDownload] = useState(false);
  const [allowRequests, setAllowRequests] = useState(false);
  const [creating, setCreating] = useState(false);
  const [newLink, setNewLink] = useState<{ id: number; url: string } | null>(null);
  const active = useRef(true);
  useEffect(() => {
    active.current = true;
    return () => {
      active.current = false;
    };
  }, []);
  const current = () => active.current && session === getSessionVersion();

  async function doCreate() {
    if (!Number.isInteger(expiresInDays) || expiresInDays < 1 || expiresInDays > 365) {
      setExpiresError(uiText("Enter a whole number of days from 1 to 365."));
      document.getElementById("share-expires-days")?.focus();
      return;
    }
    setCreating(true);
    try {
      const created = await create({
        expires_in_days: expiresInDays,
        include_descendants: includeDescendants,
        allow_download: allowDownload,
        allow_requests: allowRequests,
      });
      if (!current()) return;
      const url = shareUrl(created.url);
      setNewLink({ id: created.id, url });
      const reached = await copyReached(url);
      if (!current()) return;
      if (reached) toast.success(uiText("Share link created and copied."));
      else
        toast.warning(
          uiText("Share link created."),
          uiText("Copy failed. Select the text and copy it manually."),
        );
    } catch (error) {
      if (current()) toast.error(error);
    } finally {
      if (active.current) setCreating(false);
    }
  }

  async function doRevoke(id: number) {
    try {
      await revoke(id);
      if (current()) setNewLink((link) => (link?.id === id ? null : link));
    } catch (error) {
      if (current()) toast.error(error);
    }
  }

  return (
    <Modal
      open
      onClose={onClose}
      title={uiText("Share {value1}", { value1: collection.name })}
      description={uiText("sharing.dialogHelp")}
      footer={
        <>
          <Button type="button" variant="outline" onClick={onClose}>
            {uiText("Close")}
          </Button>
          <Button type="button" loading={creating} onClick={() => void doCreate()}>
            {uiText("Create link")}
          </Button>
        </>
      }
    >
      <div className="space-y-5">
        <div className="space-y-4">
          <ShareLinkAccess
            expiresInDays={expiresInDays}
            expiresError={expiresError}
            onExpiryChange={(days) => {
              setExpiresInDays(days);
              setExpiresError(null);
            }}
            allowDownload={allowDownload}
            onDownloadChange={setAllowDownload}
          />
          <ShareLinkSwitch
            label={uiText("Include subcollections")}
            checked={includeDescendants}
            onChange={setIncludeDescendants}
          />
          <ShareLinkSwitch
            label={uiText("sharing.allowRequests")}
            hint={uiText("sharing.allowRequestsHelp")}
            checked={allowRequests}
            onChange={setAllowRequests}
          />
          {allowRequests && <AlertReachNote event="print_request_received" printer={null} />}
        </div>
        {newLink && <NewShareLink key={newLink.id} url={newLink.url} current={current} />}
        <section>
          <h3 className="mb-2 text-sm font-semibold">{uiText("Active links")}</h3>
          {list.isPending && <Skeleton className="h-14 w-full" />}
          {list.error && (
            <ErrorState
              message={userMessage(list.error)}
              retryLabel={uiText("Retry")}
              retrying={list.isFetching}
              onRetry={() => void list.refetch()}
            />
          )}
          {list.data?.length === 0 && (
            <p className="text-field text-muted-foreground">{uiText("No share links yet.")}</p>
          )}
          {list.data && list.data.length > 0 && (
            <ul className="divide-y divide-border border-y border-border">
              {list.data.map((link) => (
                <SharedLinkRow key={link.id} link={link} onRevoke={() => doRevoke(link.id)} />
              ))}
            </ul>
          )}
        </section>
      </div>
    </Modal>
  );
}

function SharedLinkRow({
  link,
  onRevoke,
}: {
  link: CollectionShareRead;
  onRevoke: () => Promise<void>;
}) {
  const [revoking, setRevoking] = useState(false);
  const allowed = [
    link.is_active ? uiText("Active") : uiText("Expired"),
    link.include_descendants ? uiText("sharing.withSubcollections") : null,
    link.allow_download ? uiText("sharing.withDownloads") : null,
    link.allow_requests ? uiText("sharing.withRequests") : null,
  ].filter(Boolean);
  return (
    <li className="flex items-center justify-between gap-4 py-3">
      <div className="min-w-0">
        <p className="text-sm font-medium">{allowed.join(" · ")}</p>
        <p className="mt-0.5 text-xs text-muted-foreground">
          {uiText("expires {value1} · {value2} views", {
            value1: formatCalendarDate(link.expires_at),
            value2: String(link.access_count),
          })}
        </p>
      </div>
      <Button
        type="button"
        variant="danger"
        size="sm"
        className="shrink-0"
        loading={revoking}
        onClick={() => {
          setRevoking(true);
          void onRevoke().finally(() => setRevoking(false));
        }}
      >
        {uiText("Revoke")}
      </Button>
    </li>
  );
}
