/**
 * The adapter for each supported marketplace.
 *
 * A fresh adapter is made for each publication the popup reads: an adapter may
 * keep what it discovered (Thingiverse's file links) until it resolves them.
 */
import { crealityCloudProvider } from "./crealitycloud-capture.ts";
import { cultsProvider } from "./cults-capture.ts";
import { makerOnlineProvider } from "./makeronline-capture.ts";
import { MAKERWORLD_CHINA, makerWorldProvider } from "./makerworld-capture.ts";
import { myMiniFactoryProvider } from "./myminifactory-capture.ts";
import { printablesProvider } from "./printables-capture.ts";
import type { ProviderAdapter } from "./provider-adapter.ts";
import type { SourceProviderLabel } from "./source-providers.ts";
import { thangsProvider } from "./thangs-capture.ts";
import { thingiverseProvider } from "./thingiverse-capture.ts";

const PROVIDERS: Record<SourceProviderLabel, () => ProviderAdapter> = {
  Printables: () => printablesProvider(),
  MakerWorld: () => makerWorldProvider(),
  "MakerWorld China": () => makerWorldProvider(MAKERWORLD_CHINA),
  Thingiverse: () => thingiverseProvider(),
  Cults: () => cultsProvider(),
  MyMiniFactory: () => myMiniFactoryProvider(),
  Thangs: () => thangsProvider(),
  "Creality Cloud": () => crealityCloudProvider(),
  MakerOnline: () => makerOnlineProvider(),
};

export function providerAdapter(label: SourceProviderLabel): ProviderAdapter {
  return PROVIDERS[label]();
}
