import { json, listen } from "./listen.ts";

export const PAPERLESS_TOKEN = "paperless-token-for-tests";
export const PAPERLESS_ACCOUNT = "pavel";

export function startPaperless() {
  return listen((req, res, url) => {
    if (url.pathname === "/api/ui_settings/") {
      if (req.headers.authorization !== `Token ${PAPERLESS_TOKEN}`) return json(res, 403, {});
      return json(res, 200, { user: { username: PAPERLESS_ACCOUNT } });
    }
    json(res, 404, {});
  });
}
