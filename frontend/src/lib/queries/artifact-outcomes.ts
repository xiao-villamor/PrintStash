import { queryOptions, skipToken } from "@tanstack/react-query";
import { getArtifactOutcomes } from "@/lib/api";

/** What the prints of two files of a Model came to. ``null`` reads nothing. */
export function artifactOutcomesOptions(
  session: number,
  modelId: number,
  pair: readonly [number, number] | null,
) {
  return queryOptions({
    queryKey: ["artifact-outcomes", session, modelId, pair],
    queryFn:
      pair === null
        ? skipToken
        : ({ signal }) => getArtifactOutcomes(modelId, [...pair], { signal }),
  });
}
