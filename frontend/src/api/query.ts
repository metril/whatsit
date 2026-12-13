import { QueryClient, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef } from "react";
import { api, ApiError, hooks } from "./client.ts";
import type { Draft, DraftsOut, LabelsOut, PromptName, PromptView } from "./types.ts";

export function createQueryClient(): QueryClient {
  const client = new QueryClient({
    defaultOptions: {
      // Failures are shown with a Retry button instead of being retried silently, and
      // "offline" must be tried rather than paused forever.
      queries: { retry: false, refetchOnWindowFocus: false, networkMode: "always" },
      mutations: { networkMode: "always" },
    },
  });
  // After a 401 the server decides what comes next (sign-in, or setup before sign-in exists).
  hooks.onUnauthorized = () => {
    client.removeQueries({ predicate: (q) => q.queryKey[0] !== "me" });
    void client.resetQueries({ queryKey: ["me"] });
  };
  return client;
}

export const useMe = () => useQuery({ queryKey: ["me"], queryFn: api.me });
export const useConnections = () => useQuery({ queryKey: ["connections"], queryFn: api.connections });
export const useSettings = (enabled = true) => useQuery({ queryKey: ["settings"], queryFn: api.settings, enabled });
export const usePrices = () => useQuery({ queryKey: ["prices"], queryFn: api.prices });
export const useUsage = () => useQuery({ queryKey: ["usage"], queryFn: api.usage });
export const useHealth = () => useQuery({ queryKey: ["health"], queryFn: api.health });
export const useCollections = () => useQuery({ queryKey: ["collections"], queryFn: api.collections });
export const usePlaces = (collectionId: string) =>
  useQuery({ queryKey: ["places", collectionId], queryFn: () => api.places(collectionId) });
/** How often an open session is read again while it is unfinished and the page is shown. Tests shorten it. */
export const sheetPoll = { ms: 3000 };
/** How long a removed photo can be brought back. Tests shorten it. */
export const undoWindow = { ms: 10_000 };
export const useSession = (sessionId: string) =>
  useQuery({
    queryKey: ["session", sessionId],
    queryFn: () => api.session(sessionId),
    // The desktop fills up while the phone shoots; nothing is asked of the server for a page nobody can see.
    refetchInterval: (q) => {
      const e = q.state.error;
      if (e instanceof ApiError && e.status === 404) return false; // someone else's sheet: asking again won't change it
      return q.state.data?.finished ? false : sheetPoll.ms;
    },
    refetchIntervalInBackground: false,
  });

/** Results are still on their way: a group is waiting, reading or held. */
export const resultsPending = (d: DraftsOut | undefined) =>
  Object.values(d?.groups ?? {}).some((g) => g.state === "waiting" || g.state === "reading" || g.state === "paused") ||
  (d?.drafts ?? []).some((x) => x.state === "saving"); // saving goes on after the person leaves it alone

/** Puts an answer from the server into the list at once, so nothing waits for the next poll. */
export function putDraft(client: QueryClient, sessionId: string, made: Draft) {
  client.setQueryData<DraftsOut>(["drafts", sessionId], (old) => (old ? { ...old, drafts: old.drafts.map((d) => (d.id === made.id ? made : d)) } : old));
}
/** The collection's tags, for the tag picker. */
export const useSessionTags = (sessionId: string, enabled: boolean) =>
  useQuery({ queryKey: ["session-tags", sessionId], queryFn: () => api.sessionTags(sessionId), enabled, staleTime: 60_000 });
/**
 * What the AI found, a request of its own: photos never wait for it and it never waits for photos.
 * It goes on while the session is open or a group is still being read, even after the session is finished.
 * `lenient`: the session may not be on the server yet (the shoot screen), so a 404 is tried again.
 * `quiet`: a refusal never changes sign-in state, and it is never retried (the shoot screen).
 */
export const useDrafts = (sessionId: string, opts: { finished?: boolean; enabled?: boolean; lenient?: boolean; quiet?: boolean } = {}) =>
  useQuery({
    queryKey: ["drafts", sessionId],
    queryFn: () => api.drafts(sessionId, opts.quiet),
    enabled: opts.enabled ?? true,
    retry: false,
    refetchInterval: (q) => {
      const e = q.state.error;
      if (e instanceof ApiError && (e.status === 401 || (e.status === 404 && !opts.lenient))) return false;
      return opts.finished && q.state.data && !resultsPending(q.state.data) ? false : sheetPoll.ms;
    },
    refetchIntervalInBackground: false,
  });
/** Whether AI is on and what holds it; read again while results are pending. */
export const useAiStatus = (poll = false) =>
  useQuery({ queryKey: ["ai-status"], queryFn: api.aiStatus, refetchInterval: poll ? sheetPoll.ms : false, refetchIntervalInBackground: false });

/** How often labels are read again while any is being designed or a print is running. Tests shorten it. */
export const labelPoll = { ms: 2000 };
export const livePrint = (o: LabelsOut | undefined) => o?.prints.findLast((p) => p.state === "sending" || p.state === "printing");
const labelsBusy = (o: LabelsOut | undefined) => !!o && (o.labels.some((l) => l.state === "designing") || !!livePrint(o));
/**
 * The session's labels. Opening asks for the missing designs once (and fits stale ones); after that
 * it only reads. While a print is running, its status is read too: that is what moves a big print along.
 */
export function useLabels(sessionId: string) {
  const made = useRef(false);
  return useQuery({
    queryKey: ["labels", sessionId],
    queryFn: async () => {
      let out: LabelsOut;
      if (made.current) out = await api.labels(sessionId);
      else {
        out = await api.makeLabels(sessionId);
        made.current = true;
      }
      const live = livePrint(out);
      if (live) {
        const now = await api.printStatus(live.id).catch(() => live);
        if (now.state !== live.state) out = await api.labels(sessionId);
        else out = { ...out, prints: out.prints.map((p) => (p.id === now.id ? now : p)) };
      }
      return out;
    },
    // One failed poll does not stop the work: it is tried again, a little later each time.
    refetchInterval: (q) => (!q.state.data || !labelsBusy(q.state.data) ? false : labelPoll.ms * 2 ** Math.min(q.state.fetchFailureCount + q.state.errorUpdateCount, 4)),
    refetchIntervalInBackground: false,
  });
}

/** How often documents are read again while any is being checked, matched or saved. Tests shorten it. */
export const docPoll = { ms: 5000, idleMs: 60_000 };
const docBusy = (s: string) => s === "matching" || s === "saving";
const stopped = (e: unknown) => e instanceof ApiError && (e.status === 401 || e.status === 404);
export const useDocChoices = (enabled = true) => useQuery({ queryKey: ["doc-choices"], queryFn: api.documentChoices, enabled });
export const useReceipts = () =>
  useQuery({
    queryKey: ["documents"],
    queryFn: api.receipts,
    // Queued receipts may wait a long time (AI paused), so they are only looked at now and then.
    refetchInterval: (q) => {
      const d = q.state.data;
      if (stopped(q.state.error) || !d) return false;
      if (d.checking || d.receipts.some((r) => docBusy(r.state))) return docPoll.ms;
      return d.receipts.some((r) => r.state === "queued") ? docPoll.idleMs : false;
    },
    refetchIntervalInBackground: false,
  });
export const useReceipt = (id: string) =>
  useQuery({
    queryKey: ["document", id],
    queryFn: () => api.receipt(id),
    refetchInterval: (q) => {
      const st = q.state.data?.state;
      if (stopped(q.state.error) || !st) return false;
      return docBusy(st) ? docPoll.ms : st === "queued" ? docPoll.idleMs : false;
    },
    refetchIntervalInBackground: false,
  });

/** How often a tidy is read again while something in it is waiting or being suggested. Tests shorten it. */
export const tidyPoll = { ms: 5000 };
const tidyBusy = (state: string) => state === "queued" || state === "suggesting" || state === "saving";
export const useTidies = (collectionId: string | null) =>
  useQuery({ queryKey: ["tidies", collectionId], queryFn: () => api.tidies(collectionId!), enabled: !!collectionId });
export const useTidy = (id: string) =>
  useQuery({
    queryKey: ["tidy", id],
    queryFn: () => api.tidy(id),
    refetchInterval: (q) => {
      const e = q.state.error;
      if (e instanceof ApiError && (e.status === 401 || e.status === 404)) return false;
      return q.state.data?.items.some((i) => tidyBusy(i.state)) ? tidyPoll.ms : false;
    },
    refetchIntervalInBackground: false,
  });

export const useChats = (collectionId: string | null) =>
  useQuery({ queryKey: ["chats", collectionId], queryFn: () => api.chats(collectionId!), enabled: !!collectionId });
export const useChat = (id: string | null) =>
  useQuery({
    queryKey: ["chat", id],
    queryFn: () => api.chat(id!),
    enabled: !!id,
  });

/** The editable prompts, one view each. */
export const usePrompts = (enabled = true) => useQuery({ queryKey: ["prompts"], queryFn: api.prompts, enabled });
export const usePromptHistory = (name: PromptName) => useQuery({ queryKey: ["prompt-history", name], queryFn: () => api.promptHistory(name) });
/** Each write answers with the new view; it goes into the cache and the history is read again. */
export function useSavePrompt() {
  const client = useQueryClient();
  const took = async (view: PromptView) => {
    client.setQueryData<PromptView[]>(["prompts"], (all) => all?.map((v) => (v.name === view.name ? view : v)));
    await client.invalidateQueries({ queryKey: ["prompt-history", view.name] });
    return view;
  };
  return {
    save: (name: PromptName, text: string, version: number) => api.savePrompt(name, text, version).then(took),
    reset: (name: PromptName, version: number) => api.resetPrompt(name, version).then(took),
    keep: (name: PromptName, version: number) => api.keepPrompt(name, version).then(took),
    restore: (name: PromptName, id: number, version: number) => api.restorePrompt(name, id, version).then(took),
  };
}
/** A try spends and saves nothing, so it is not cached. */
export const useTryPrompt = () => api.tryPrompt;
/** The Homebox fields the AI may fill, for anyone reviewing a draft. */
export const useCustomFields = () => useQuery({ queryKey: ["custom-fields"], queryFn: api.customFields, staleTime: 60_000 });
