const KEY = "whatsit.oidc-test";

export interface OidcValues {
  issuer: string;
  clientId: string;
  group: string;
  /** Only whether a new secret had been typed; the secret itself is never kept. */
  typedSecret: boolean;
}

/**
 * The OIDC test leaves the page and returns to it, so the non-secret values typed
 * for it are held for that round trip only. The client secret is never stored.
 */
export const oidcStash = {
  save(values: OidcValues) {
    try {
      sessionStorage.setItem(KEY, JSON.stringify(values));
    } catch {
      /* storage can be unavailable; the form simply starts from what is saved */
    }
  },
  read(): OidcValues | null {
    try {
      const raw = sessionStorage.getItem(KEY);
      const v = raw ? (JSON.parse(raw) as Partial<OidcValues>) : null;
      return v && typeof v.issuer === "string" && typeof v.clientId === "string" && typeof v.group === "string" ? { ...(v as OidcValues), typedSecret: v.typedSecret === true } : null;
    } catch {
      return null;
    }
  },
  clear() {
    try {
      sessionStorage.removeItem(KEY);
    } catch {
      /* nothing to forget */
    }
  },
};
