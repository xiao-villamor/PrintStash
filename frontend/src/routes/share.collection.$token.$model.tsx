import { createFileRoute } from "@tanstack/react-router";

/** The collection page shows the Model named here, and so keeps its list while one is open. */
export const Route = createFileRoute("/share/collection/$token/$model")({});
