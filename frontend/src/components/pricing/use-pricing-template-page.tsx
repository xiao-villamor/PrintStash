import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { pricingTemplatesOptions } from "@/features/library/model-detail";
import { pricingPageSize } from "@/lib/api/production-costing";
import { uiText } from "@/lib/locale";

/** One page of the saved templates, with its own paging controls. */
export function usePricingTemplatePage() {
  const [offset, setOffset] = useState(0);
  const query = useQuery(pricingTemplatesOptions(offset));
  const rows = query.data?.slice(0, pricingPageSize) ?? [];
  const hasNext = (query.data?.length ?? 0) > pricingPageSize;
  const navigation = (offset > 0 || hasNext) && (
    <div className="flex flex-wrap gap-2">
      <Button
        type="button"
        size="xs"
        variant="outline"
        disabled={offset === 0}
        onClick={() => setOffset(offset - pricingPageSize)}
      >
        {uiText("Previous")}
      </Button>
      <Button
        type="button"
        size="xs"
        variant="outline"
        disabled={!hasNext}
        onClick={() => setOffset(offset + pricingPageSize)}
      >
        {uiText("Next")}
      </Button>
    </div>
  );
  return { query, rows, navigation, returnToFirstPage: () => setOffset(0) };
}
