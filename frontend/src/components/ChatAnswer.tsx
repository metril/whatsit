import type { ChatMessage, Cited } from "../api/types.ts";
import { showPath } from "../lib/places.ts";
import { ProposalCard } from "./ProposalCard.tsx";

/** A link only when the server gave a web address; anything else is left out. */
const web = (url: string | null) => (url && /^https?:\/\//i.test(url) ? url : null);

function Cards({ cited }: { cited: Cited[] }) {
  if (cited.length === 0) return null;
  return (
    <ul className="found-list ask-cards" aria-label="Items mentioned">
      {cited.map((c) => {
        const href = web(c.url);
        return (
          <li key={c.id} className="found-card">
            <p className="found-path">{c.place.length > 0 ? showPath(c.place) : "Place unknown"}</p>
            <p className="found-name"><strong>{c.name}</strong></p>
            {href && (
              <a className="btn" href={href} target="_blank" rel="noreferrer noopener">
                Open in Homebox<span className="sr-only"> ({c.name}, opens in a new tab)</span>
              </a>
            )}
          </li>
        );
      })}
    </ul>
  );
}

/** One message. Every word is plain text: nothing from the AI or from Homebox is read as markup or as a link. */
export function ChatAnswer({ message, chatId }: { message: ChatMessage; chatId: string }) {
  if (message.role === "person") {
    return (
      <li className="ask-msg ask-person">
        <p className="ask-text">{message.text}</p>
      </li>
    );
  }
  const known = new Map(message.cited.map((c) => [c.id, c]));
  return (
    <li className="ask-msg ask-answer">
      <h2 id={`ans-${message.id}`} tabIndex={-1} className="ask-head">Answer</h2>
      <p className="ask-text">
        {message.parts.map((p, n) => {
          if (p.text) return <span key={n}>{p.text}</span>;
          const c = p.item ? known.get(p.item) : undefined;
          return c ? <span key={n} className="ask-chip">{c.name}</span> : null;
        })}
      </p>
      <Cards cited={message.cited} />
      {message.proposal && <ProposalCard proposal={message.proposal} chatId={chatId} />}
    </li>
  );
}
