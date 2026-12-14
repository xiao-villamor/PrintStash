import type { ProviderPage } from "./provider-adapter.ts";

/** Cults translates the route segments independently of the model's stable slug. */
function routes(model: string, users: string, licenses: string, signIn: string) {
  return {
    model: encodeURIComponent(model),
    users: encodeURIComponent(users),
    licenses: encodeURIComponent(licenses),
    signIn: encodeURIComponent(signIn),
  };
}

export const CULTS_ROUTES: Readonly<Record<string, ReturnType<typeof routes>>> = {
  en: routes("3d-model", "users", "licenses", "log-in-choice"),
  es: routes("modelo-3d", "usuarios", "licencias", "opcion-inicio-sesion"),
  fr: routes("modèle-3d", "utilisateurs", "licences", "choix-connexion"),
  de: routes("modell-3d", "benutzer", "lizenzen", "anmelden-auswahl"),
  it: routes("modello-3d", "utenti", "licenze", "scelta-accesso"),
  pt: routes("modelo-3d", "usuarios", "licencas", "opcao-login"),
  ja: routes("3d-moderu", "yuza", "raisensu", "roguin-sentaku"),
  zh: routes("3d-móxíng", "yònghù", "xǔkě-zhèng", "denglu-youjian"),
  ru: routes("3d-model", "polzovateli", "лицензии", "vhod-po-email"),
  tr: routes("3d-model", "kullanıcılar", "lisanslar", "giriş-yapma-seçimi"),
};

const translated = Object.entries(CULTS_ROUTES)
  .filter(([, route]) => route.model !== "3d-model")
  .map(([locale, route]) => `${locale}/${route.model}`);
export const CULTS_MODEL_PATH = new RegExp(
  `^/(?:(?:[a-z]{2}/)?3d-model|${translated.join("|")})/[^/]+/([^/]+)/?$`,
  "i",
);

/**
 * Released servers accept only the 3d-model path and find previous Cults imports
 * by URL. Use the site's English alternate for both reads and writes. Translating
 * just the route would leave the category in the wrong language.
 */
export async function cultsSourceUrl(page: ProviderPage, itemId: string): Promise<string | null> {
  const { pathname, origin } = new URL(page.url);
  if (/^\/(?:en\/)?3d-model\//.test(pathname)) return page.url;
  const alternate = await page.inPage(
    (expected: string) => {
      if (location.pathname !== expected) return null;
      const links = document.head.querySelectorAll('link[rel="alternate"][hreflang="en"]');
      const href = links.length === 1 ? links[0].getAttribute("href") : null;
      return href && href.length <= 2048 ? href : null;
    },
    [pathname],
  );
  if (typeof alternate !== "string" || alternate.length > 2048) return null;
  const match =
    /^https:\/\/(?:www\.)?cults3d\.com\/en\/3d-model\/[a-z0-9_-]+\/([a-z0-9_-]+)\/?$/i.exec(
      alternate,
    );
  return match?.[1] === itemId && new URL(alternate).origin === origin ? alternate : null;
}
