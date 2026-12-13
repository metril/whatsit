import { http, HttpResponse } from "msw";
import type { Chat, ChatMessage, ChatSummary } from "../api/types.ts";
import { server } from "./server.ts";
import type { Failure } from "./tidy.ts";

export const CHAT = "h0000000-0000-4000-8000-000000000001";
export const CID = "c0000000-0000-4000-8000-000000000001";

export const answerMsg = (over: Partial<ChatMessage> = {}): ChatMessage => ({
  id: "m2",
  role: "whatsit",
  text: "It is on Shelf A.",
  parts: [{ text: "It is on Shelf A." }],
  cited: [],
  proposal: null,
  created_at: "2026-12-13T10:00:01Z",
  ...over,
});
export const personMsg = (text = "Where is the hot glue gun?"): ChatMessage => ({ id: "m1", role: "person", text, parts: [{ text }], cited: [], proposal: null, created_at: "2026-12-13T10:00:00Z" });

export interface FakeChat {
  chat: Chat;
  chats: ChatSummary[];
  calls: { method: string; path: string; body: unknown }[];
  /** Answers for the next sends, in order; a Failure is an error. */
  replies: (ChatMessage | Failure)[];
  deleteFails: Failure[];
}

export function fakeChat(messages: ChatMessage[] = []): FakeChat {
  const f: FakeChat = { chat: { id: CHAT, collection_id: CID, created_at: "2026-12-13T10:00:00Z", messages }, chats: [], calls: [], replies: [], deleteFails: [] };
  const base = "/api/v1";
  const note = async (request: Request, path: string) => {
    const text = await request.clone().text();
    f.calls.push({ method: request.method, path, body: text ? JSON.parse(text) : undefined });
  };
  const err = (e: Failure) => HttpResponse.json({ error: { code: e.code, message: e.message } }, { status: e.status });
  server.use(
    http.get(`${base}/collections/:cid/chats`, () => HttpResponse.json(structuredClone(f.chats))),
    http.post(`${base}/collections/:cid/chats`, async ({ request }) => {
      await note(request, "start");
      return HttpResponse.json(structuredClone({ ...f.chat, messages: [] }), { status: 201 });
    }),
    http.get(`${base}/chats/:id`, () => HttpResponse.json(structuredClone(f.chat))),
    http.delete(`${base}/chats/:id`, async ({ request }) => {
      await note(request, "delete");
      const fail = f.deleteFails.shift();
      if (fail) return err(fail);
      return new HttpResponse(null, { status: 204 });
    }),
    http.post(`${base}/chats/:id/messages`, async ({ request }) => {
      await note(request, "send");
      const next = f.replies.shift();
      if (!next) return err({ status: 500, code: "x", message: "No reply set" });
      if ("status" in next) return err(next);
      const body = f.calls.at(-1)!.body as { text: string };
      f.chat.messages.push(personMsg(body.text), next);
      return HttpResponse.json(structuredClone(next));
    }),
  );
  return f;
}
