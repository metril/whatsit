import { json, listen } from "./listen.ts";

export const HOMEBOX_TOKEN = "homebox-key-for-tests";
export const HOMEBOX_ACCOUNT = "Hana Homebox";

/** Just the two reads whatsit makes when someone connects. */
export function startHomebox() {
  return listen((req, res, url) => {
    if (url.pathname === "/api/v1/status") return json(res, 200, { build: { version: "0.27.1" } });
    if (url.pathname === "/api/v1/users/self") {
      if (req.headers.authorization !== `Bearer ${HOMEBOX_TOKEN}`) return json(res, 401, {});
      return json(res, 200, { item: { name: HOMEBOX_ACCOUNT, email: "hana@example.com" } });
    }
    json(res, 404, {});
  });
}
