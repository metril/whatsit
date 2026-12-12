import { createHash, generateKeyPairSync, randomBytes, sign } from "node:crypto";
import { json, listen, readBody } from "./listen.ts";
import type { Stub } from "./listen.ts";

export const OIDC_CLIENT_ID = "whatsit-e2e";
export const OIDC_CLIENT_SECRET = "oidc-secret-for-tests";
export const OIDC_ADMIN_GROUP = "whatsit-admins";
export const OIDC_USER = "Olive Oidc";
export const OIDC_USER_B = "Bea Oidc";

/** Who can sign in. Olive is the admin; Bea is an ordinary person. */
const PEOPLE = {
  olive: { sub: "olive-1", name: OIDC_USER, email: "olive@example.com", groups: [OIDC_ADMIN_GROUP] },
  bea: { sub: "bea-2", name: OIDC_USER_B, email: "bea@example.com", groups: ["whatsit-people"] },
};
export type OidcPerson = keyof typeof PEOPLE;

const b64 = (data: Buffer | string) => Buffer.from(data).toString("base64url");

/**
 * A provider that approves every sign-in on its own (no login page) and signs real RS256 ID
 * tokens, so whatsit's own verification is what is under test.
 */
export async function startOidc(): Promise<Stub & { issuer: string; signInAs: (who: OidcPerson) => void }> {
  const { privateKey, publicKey } = generateKeyPairSync("rsa", { modulusLength: 2048 });
  const jwk = { ...publicKey.export({ format: "jwk" }), use: "sig", alg: "RS256" };
  const kid = createHash("sha256").update(JSON.stringify(jwk)).digest("hex").slice(0, 16);
  const codes = new Map<string, { nonce: string | null; redirect: string; challenge: string; who: OidcPerson }>();
  let next: OidcPerson = "olive";
  let issuer = "";

  const stub = await listen(async (req, res, url) => {
    if (url.pathname === "/.well-known/openid-configuration") {
      return json(res, 200, {
        issuer,
        authorization_endpoint: `${issuer}/authorize`,
        token_endpoint: `${issuer}/token`,
        jwks_uri: `${issuer}/jwks`,
        response_types_supported: ["code"],
        subject_types_supported: ["public"],
        id_token_signing_alg_values_supported: ["RS256"],
        token_endpoint_auth_methods_supported: ["client_secret_basic", "client_secret_post"],
        code_challenge_methods_supported: ["S256"],
      });
    }
    if (url.pathname === "/jwks") return json(res, 200, { keys: [{ ...jwk, kid }] });
    if (url.pathname === "/authorize") {
      const redirect = url.searchParams.get("redirect_uri") ?? "";
      // PKCE is required: a client that does not send an S256 challenge is refused.
      const challenge = url.searchParams.get("code_challenge") ?? "";
      if (!challenge || url.searchParams.get("code_challenge_method") !== "S256") {
        return json(res, 400, { error: "invalid_request", error_description: "PKCE with S256 is required" });
      }
      const code = randomBytes(12).toString("hex");
      codes.set(code, { nonce: url.searchParams.get("nonce"), redirect, challenge, who: next });
      const back = new URL(redirect);
      back.searchParams.set("code", code);
      back.searchParams.set("state", url.searchParams.get("state") ?? "");
      res.writeHead(302, { location: back.toString() });
      return void res.end();
    }
    if (url.pathname === "/token" && req.method === "POST") {
      const form = new URLSearchParams(await readBody(req));
      const basic = req.headers.authorization?.startsWith("Basic ")
        ? Buffer.from(req.headers.authorization.slice(6), "base64").toString().split(":")
        : [];
      const secret = form.get("client_secret") ?? decodeURIComponent(basic[1] ?? "");
      const pending = codes.get(form.get("code") ?? "");
      if (!pending || secret !== OIDC_CLIENT_SECRET) return json(res, 400, { error: "invalid_grant" });
      const verified = createHash("sha256").update(form.get("code_verifier") ?? "").digest("base64url");
      if (verified !== pending.challenge) return json(res, 400, { error: "invalid_grant", error_description: "PKCE check failed" });
      codes.delete(form.get("code") ?? "");
      const now = Math.floor(Date.now() / 1000);
      const header = b64(JSON.stringify({ alg: "RS256", typ: "JWT", kid }));
      const claims = b64(
        JSON.stringify({
          iss: issuer,
          sub: PEOPLE[pending.who].sub,
          aud: OIDC_CLIENT_ID,
          iat: now,
          exp: now + 300,
          nonce: pending.nonce,
          name: PEOPLE[pending.who].name,
          email: PEOPLE[pending.who].email,
          groups: PEOPLE[pending.who].groups,
        }),
      );
      const signature = sign("RSA-SHA256", Buffer.from(`${header}.${claims}`), privateKey);
      return json(res, 200, {
        access_token: randomBytes(16).toString("hex"),
        token_type: "Bearer",
        expires_in: 300,
        id_token: `${header}.${claims}.${b64(signature)}`,
      });
    }
    json(res, 404, {});
  });
  issuer = stub.url;
  return { ...stub, issuer, signInAs: (who) => void (next = who) };
}
