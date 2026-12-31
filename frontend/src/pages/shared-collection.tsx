import { useState } from "react";
import { QueryClientProvider, useQuery } from "@tanstack/react-query";
import { useParams } from "@tanstack/react-router";

import { SharedCollectionModel } from "@/components/shared-collection/collection-model";
import { SharedCollectionView } from "@/components/shared-collection/collection-view";
import { SharedLinkFailure, SharedLinkLoading } from "@/components/shared-collection/link-state";
import { useUiLocale } from "@/lib/i18n";
import { sharedCollectionOptions } from "@/lib/queries/sharing";
import { usePageQueryClient } from "@/lib/use-page-query-client";

export default function SharedCollectionPage() {
  const { token = "", model } = useParams({ strict: false });
  return <SharedCollectionScope key={token} token={token} model={model ?? null} />;
}

function SharedCollectionScope({ token, model }: { token: string; model: string | null }) {
  const client = usePageQueryClient();
  return (
    <QueryClientProvider client={client}>
      <SharedCollectionContent token={token} model={model} />
    </QueryClientProvider>
  );
}

function SharedCollectionContent({ token, model }: { token: string; model: string | null }) {
  useUiLocale();
  const [list, setList] = useState(false);
  const [place, setPlace] = useState({ search: "", top: 0 });
  const collection = useQuery(sharedCollectionOptions(token));
  if (collection.isPending) return <SharedLinkLoading />;
  if (collection.isError)
    return (
      <SharedLinkFailure
        error={collection.error}
        retrying={collection.isFetching}
        onRetry={() => void collection.refetch()}
      />
    );
  return model === null ? (
    <SharedCollectionView
      token={token}
      collection={collection.data}
      list={list}
      onListChange={setList}
      top={place.top}
      onLeave={setPlace}
    />
  ) : (
    <SharedCollectionModel
      key={model}
      token={token}
      model={model}
      collection={collection.data}
      listSearch={place.search}
    />
  );
}
