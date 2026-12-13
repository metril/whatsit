import type { Page } from "@playwright/test";
import type { RealHomebox, RealPerson } from "../stubs/realHomebox.ts";
import { expect } from "./fixtures.ts";
import type { Env } from "./fixtures.ts";
import { quickStart, resultsOf, seedSession, useAi } from "./journey.ts";

// Helpers for the tests that save to a real Homebox.

/** One call to the real Homebox as a person, outside whatsit. */
export async function homebox(hb: RealHomebox, who: RealPerson, method: string, path: string, body?: unknown) {
  const res = await fetch(`${hb.url}/api/v1${path}`, {
    method,
    headers: { authorization: `Bearer ${who.key}`, "x-tenant": who.collectionId, ...(body ? { "content-type": "application/json" } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  const text = await res.text();
  let json: any;
  try {
    json = JSON.parse(text);
  } catch {
    json = text;
  }
  return { status: res.status, json };
}

export interface Row {
  id: string;
  name: string;
  state: string;
  revision: number;
  homebox_url: string | null;
  problem: string | null;
}
export const rows = async (page: Page, env: Env, sid: string) => ((await resultsOf(page, env, sid)) as unknown as { drafts: Row[] }).drafts;

/** whatsit with the first person's key, a place made through it, and a session of `n` large photos read by the stub AI. */
export async function readyToSave(page: Page, env: Env, who: RealPerson, via: string, n: number) {
  await quickStart(page, env, { url: via, key: who.key });
  await useAi(page, env);
  env.ai.boxShare = [0.25, 0.25, 0.75, 0.75];
  const made = await page.request.post(`${env.url}/api/v1/collections/${who.collectionId}/places`, { data: { name: `Shelf ${Date.now()}`, parent_id: null } });
  expect(made.status(), await made.text()).toBe(201);
  const place = (await made.json()) as { id: string; name: string };
  const shot = await seedSession(page, env, Array(n).fill(1), { collection: who.collectionId, place: [place.name], placeId: place.id, large: true });
  await expect.poll(async () => (await rows(page, env, shot.sid)).length, { timeout: 60_000 }).toBe(n);
  return { shot, place };
}

export async function approveAndSave(page: Page, env: Env, sid: string) {
  for (const d of await rows(page, env, sid)) {
    const r = await page.request.post(`${env.url}/api/v1/drafts/${d.id}/approve`, { data: { revision: d.revision } });
    expect(r.status(), await r.text()).toBe(200);
  }
  expect((await page.request.post(`${env.url}/api/v1/sessions/${sid}/save`)).status()).toBe(202);
}
