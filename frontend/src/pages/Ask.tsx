import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, ApiError } from "../api/client.ts";
import { useAiStatus, useChat, useChats } from "../api/query.ts";
import type { Chat } from "../api/types.ts";
import { newId } from "../capture/outbox.ts";
import { AiPause } from "../components/AiPause.tsx";
import { Button } from "../components/Button.tsx";
import { ChatAnswer } from "../components/ChatAnswer.tsx";
import { Dialog } from "../components/Dialog.tsx";
import { Film } from "../components/Film.tsx";
import { FindTabs } from "../components/FindTabs.tsx";
import { Notice } from "../components/Notice.tsx";
import { Problem } from "../components/Problem.tsx";
import { spoken } from "../lib/spoken.ts";
import { useChosenCollection } from "../lib/useChosenCollection.ts";
import { useOnline } from "../lib/useOnline.ts";

const FIND_KEY = "whatsit.findCollection";
const MAX = 500;
const LASTING = new Set(["ai_off", "limit", "no_price", "bad_key", "no_credit", "unsupported"]);
const EXAMPLES = ["Where is the hot glue gun?", "What's in the garage?", "Do I have M3 screws?"];

export function Ask({ admin = false }: { admin?: boolean }) {
  const { chatId = null } = useParams();
  const navigate = useNavigate();
  const client = useQueryClient();
  const { query, list, chosen, choose } = useChosenCollection(FIND_KEY);
  const status = useAiStatus();
  const online = useOnline();
  const chat = useChat(chatId);
  // An open chat belongs to its own collection, whatever was chosen last.
  const active = (chatId && chat.data && list?.find((c) => c.id === chat.data.collection_id)) || chosen;
  const chats = useChats(active?.id ?? null);
  const [text, setText] = useState("");
  const [sending, setSending] = useState(false);
  const [problem, setProblem] = useState<{ message: string; full?: boolean; code?: string } | null>(null);
  const [said, setSaid] = useState("");
  const [focusId, setFocusId] = useState<string | null>(null);
  const [asking, setAsking] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [removeProblem, setRemoveProblem] = useState<string | null>(null);
  const [listOpen, setListOpen] = useState(false);
  const request = useRef<{ text: string; id: string } | null>(null); // one per question, kept until it works
  const box = useRef<HTMLTextAreaElement>(null);

  const pause = status.data?.paused ?? null;
  const held = !!pause && LASTING.has(pause.reason);
  const gone = chat.error instanceof ApiError && chat.error.status === 404;
  const blocked = !online || held || !active || gone;
  const trimmed = text.trim();
  const messages = chat.data?.messages ?? [];

  // Focus follows the reply: to its heading, once it is on the page.
  useEffect(() => {
    if (!focusId) return;
    const t = setTimeout(() => {
      const el = document.getElementById(`ans-${focusId}`);
      if (el) {
        el.focus();
        setFocusId(null);
      }
    }, 0);
    return () => clearTimeout(t);
  }, [focusId, messages.length]);

  async function send(words = trimmed) {
    if (sending || blocked || !words || words.length > MAX) return;
    if (!request.current || request.current.text !== words) request.current = { text: words, id: newId() };
    setSending(true);
    setProblem(null);
    try {
      let id = chatId;
      if (!id) {
        const made = await api.startChat(active!.id);
        id = made.id;
        client.setQueryData<Chat>(["chat", id], made);
        void navigate(`/find/ask/${id}`, { replace: true });
      }
      const answer = await api.sendChat(id, { text: words, request_id: request.current.id });
      client.setQueryData<Chat>(["chat", id], (old) =>
        old && !old.messages.some((m) => m.id === answer.id)
          ? { ...old, messages: [...old.messages, { id: `you-${answer.id}`, role: "person", text: words, parts: [{ text: words }], cited: [], proposal: null, created_at: answer.created_at }, answer] }
          : old,
      );
      void client.invalidateQueries({ queryKey: ["chat", id] });
      void client.invalidateQueries({ queryKey: ["chats"] });
      request.current = null;
      setText("");
      setSaid(""); // cleared first so an identical answer is announced again
      setTimeout(() => setSaid(spoken(answer)), 100);
      setFocusId(answer.id);
    } catch (e) {
      if (e instanceof ApiError && e.code === "ai_paused") void status.refetch();
      if (e instanceof ApiError && e.status === 404) void chat.refetch();
      const full = e instanceof ApiError && e.code === "chat_full";
      setProblem({ message: e instanceof Error ? e.message : "That didn't work. Try again.", full, code: e instanceof ApiError ? e.code : undefined });
      setTimeout(() => box.current?.focus(), 0); // the question is still in the box
    }
    setSending(false);
  }

  async function remove() {
    if (!chatId || removing) return;
    setRemoving(true);
    setRemoveProblem(null);
    try {
      await api.deleteChat(chatId);
    } catch (e) {
      if (!(e instanceof ApiError && e.status === 404)) {
        setRemoveProblem(e instanceof Error ? e.message : "That didn't work. Try again.");
        setRemoving(false);
        return;
      }
    }
    client.removeQueries({ queryKey: ["chat", chatId] });
    void client.invalidateQueries({ queryKey: ["chats"] });
    void client.invalidateQueries({ queryKey: ["tidies"] });
    setAsking(false);
    setRemoving(false);
    setSaid("");
    void navigate("/find/ask");
  }

  const fresh = () => {
    setProblem(null);
    setListOpen(false);
    void navigate("/find/ask");
    setTimeout(() => box.current?.focus(), 0);
  };

  return (
    <div className="page ask">
      <div className="page-head">
        <h1>Find</h1>
        <p className="lede">Ask about what&apos;s in Homebox. Answers come from your items; nothing is changed until you approve it.</p>
      </div>
      <FindTabs />

      {query.isError && <Problem error={query.error} onRetry={() => void query.refetch()} />}
      {list?.length === 0 && <Notice tone="error">There is no collection in Homebox yet. Make one there first.</Notice>}
      {!list && !query.isError && <p className="state" role="status">Loading your collections.</p>}
      {list && list.length > 1 && (
        <div className="field find-collection">
          <label htmlFor="ask-collection">Collection</label>
          <select id="ask-collection" value={active?.id ?? ""} disabled={!!chatId || sending} onChange={(e) => choose(e.target.value)}>
            {!active && <option value="">Choose a collection</option>}
            {list.map((c) => (
              <option key={c.id} value={c.id}>{c.name}</option>
            ))}
          </select>
        </div>
      )}
      {pause && held && <AiPause pause={pause} admin={admin} />}
      {!online && <Notice>Ask needs a connection.</Notice>}

      <div className="ask-layout">
        <aside className="ask-side" aria-label="Your chats" data-open={listOpen || undefined}>
          <button type="button" className="btn ask-toggle" aria-expanded={listOpen} aria-controls="ask-chats" onClick={() => setListOpen(!listOpen)}>
            Chats{chats.data && chats.data.length > 0 ? ` (${chats.data.length})` : ""}
          </button>
          <div id="ask-chats" className="ask-chats">
            <Button onClick={fresh}>New chat</Button>
            {chats.isError && <Problem error={chats.error} onRetry={() => void chats.refetch()} />}
            <ul className="ask-list">
              {(chats.data ?? []).map((c) => (
                <li key={c.id}>
                  <Link to={`/find/ask/${c.id}`} aria-current={c.id === chatId ? "page" : undefined} onClick={() => setListOpen(false)}>
                    {c.title || "New chat"}<span className="muted"> · {c.count} {c.count === 1 ? "message" : "messages"}</span>
                  </Link>
                </li>
              ))}
            </ul>
          </div>
        </aside>

        <Film small frame="Ask" label={active?.name}>
          {gone ? (
            <div className="ask-empty">
              <p>This chat isn&apos;t here any more.</p>
              <Button variant="primary" onClick={fresh}>New chat</Button>
            </div>
          ) : (
            <>
              {chatId && chat.isError && <Problem error={chat.error} onRetry={() => void chat.refetch()} />}
              {chatId && !chat.data && !chat.isError && <p className="state" role="status">Loading the chat.</p>}
              {messages.length === 0 && !(chatId && !chat.data) && !chat.isError && (
                <div className="ask-empty">
                  <p>Ask where something is, or what&apos;s in a place.</p>
                  <ul className="ask-examples">
                    {EXAMPLES.map((x) => (
                      <li key={x}>
                        <Button unavailable={sending} onClick={() => { setText(x); box.current?.focus(); }}>{x}</Button>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              {messages.length > 0 && (
                <ol className="ask-log" aria-label="Conversation">
                  {messages.map((m) => (
                    <ChatAnswer key={m.id} message={m} chatId={chatId!} />
                  ))}
                </ol>
              )}
              {sending && <p className="state ask-wait" role="status">Looking in Homebox…</p>}
              <div className="sr-only" role="status" aria-label="Latest answer">{said}</div>
              {problem && !(problem.code === "ai_paused" && pause && held) && ( // the pause notice above says it
                <div className="ask-problem">
                  <Notice tone="error">{problem.message}{!problem.full && trimmed && " Your question is still in the box."}</Notice>
                  {problem.full && <Button onClick={fresh}>New chat</Button>}
                </div>
              )}
              <form className="ask-form" onSubmit={(e) => { e.preventDefault(); void send(); }}>
                <label htmlFor="ask-box">Your question</label>
                <textarea
                  id="ask-box"
                  ref={box}
                  rows={2}
                  maxLength={MAX}
                  value={text}
                  disabled={sending}
                  aria-describedby="ask-count"
                  onChange={(e) => setText(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                      e.preventDefault();
                      void send();
                    }
                  }}
                />
                <div className="ask-bar">
                  <span id="ask-count" className="muted">{text.length}/{MAX}</span>
                  <Button type="submit" variant="primary" busy={sending} unavailable={blocked || !trimmed}>Send</Button>
                  {chatId && <Button variant="quiet" unavailable={sending} onClick={() => { setRemoveProblem(null); setAsking(true); }}>Delete chat</Button>}
                </div>
              </form>
            </>
          )}
        </Film>
      </div>

      {asking && (
        <Dialog title="Delete this chat?" onClose={() => setAsking(false)}>
          <p>The conversation is removed. Suggestions you haven&apos;t decided on are put aside; anything already saved to Homebox stays as it is.</p>
          {removeProblem && <p className="field-error" role="alert">{removeProblem}</p>}
          <div className="outbox-actions">
            <Button variant="danger" busy={removing} onClick={() => void remove()}>Delete</Button>
            <Button data-autofocus onClick={() => setAsking(false)}>Keep it</Button>
          </div>
        </Dialog>
      )}
    </div>
  );
}
