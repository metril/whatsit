import { useQueryClient } from "@tanstack/react-query";
import { Suspense, useEffect, useState } from "react";
import { NavLink, Outlet } from "react-router-dom";
import { api, ApiError } from "../api/client.ts";
import { useReceipts, useTidies } from "../api/query.ts";
import type { User } from "../api/types.ts";
import { person } from "../capture/person.ts";
import { uploader } from "../capture/uploader.ts";
import { useOutbox } from "../capture/useOutbox.ts";
import { Button } from "./Button.tsx";
import { Dialog } from "./Dialog.tsx";
import { OutboxBar } from "./OutboxBar.tsx";
import { PageBoundary } from "./PageBoundary.tsx";
import { Notice } from "./Notice.tsx";
import { Wordmark } from "./Film.tsx";
import { TIDY_KEY, useChosenCollection } from "../lib/useChosenCollection.ts";

const icon = {
  home: <path d="M4 11.5 12 5l8 6.5V20h-5v-5H9v5H4z" />,
  search: (
    <>
      <circle cx="10.500" cy="10.500" r="6" />
      <path d="m15 15 5 5" />
    </>
  ),
  doc: <path d="M7 3h7l4 4v14H7zM14 3v4h4M10 12h5M10 16h5" />,
  broom: <path d="M14 3l-3 7M8.500 10h8l2 4H6.500zM6.500 14 5 21h14l-.5-7M10 14l-.5 7M14 14l.5 7" />,
  link: <path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3A4 4 0 0 0 11 18.700l1-1" />,
  gear: (
    <>
      <circle cx="12" cy="12" r="3" />
      <path d="M12 3v3M12 18v3M3 12h3M18 12h3M5.600 5.600l2.100 2.100M16.300 16.300l2.100 2.100M18.400 5.600l-2.100 2.100M7.700 16.300l-2.100 2.100" />
    </>
  ),
};

function Item({ to, label, short, glyph, count }: { to: string; label: string; short?: string; glyph: keyof typeof icon; count?: number }) {
  return (
    <NavLink to={to} end={to === "/"}>
      <svg viewBox="0 0 24 24" aria-hidden="true">{icon[glyph]}</svg>
      {short ? (
        <>
          {/* On a phone the short word is shown; the full name stays for everyone who listens. */}
          <span className="nav-full">{label}</span>
          <span className="nav-short" aria-hidden="true">{short}</span>
        </>
      ) : (
        label
      )}
      {!!count && (
        <span className="nav-count">
          <span aria-hidden="true">{count}</span>
          <span className="sr-only">, {count} ready</span>
        </span>
      )}
    </NavLink>
  );
}

export function Shell({ user }: { user: User }) {
  const client = useQueryClient();
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [warn, setWarn] = useState(false);
  const ready = useReceipts().data?.receipts.filter((r) => r.state === "ready").length;
  const tidyFor = useChosenCollection(TIDY_KEY).chosen?.id ?? null;
  const tidyReady = useTidies(tidyFor).data?.reduce((n, t) => n + t.items.filter((i) => i.state === "ready").length, 0);
  const { count, unreadable } = useOutbox(user.id);
  useEffect(() => {
    person.remember(user);
    // If the cookie turns out to belong to someone else, the screen reads who is signed in again.
    return uploader.start(user.id, { onPersonChanged: () => void client.resetQueries({ queryKey: ["me"] }) });
  }, [user, client]);
  async function signOut() {
    setWarn(false);
    setFailure(null);
    setBusy(true);
    try {
      await api.logout();
    } catch (e) {
      // No session any more is as good as signed out; anything else means we still are.
      if (!(e instanceof ApiError && e.status === 401)) {
        setFailure(e instanceof Error ? e.message : "Sign-out didn't work. Try again.");
        setBusy(false);
        return;
      }
    }
    person.forget(); // the photos stay; they upload when this person signs in again
    client.removeQueries({ predicate: (q) => q.queryKey[0] !== "me" });
    // Reset, not invalidate: if the state can't be read now, the screen must say so, not keep showing the old one.
    await client.resetQueries({ queryKey: ["me"] });
    setBusy(false);
  }
  return (
    <div className="shell">
      <a className="skip" href="#main">Skip to content</a>
      <header className="rail">
        <Wordmark />
        <nav className="nav" aria-label="Main">
          <Item to="/" label="Home" glyph="home" />
          <Item to="/find" label="Find" glyph="search" />
          <Item to="/documents" label="Documents" short="Docs" glyph="doc" count={ready} />
          <Item to="/tidy" label="Tidy" glyph="broom" count={tidyReady} />
          <Item to="/connections" label="Connections" short="Links" glyph="link" />
          {user.is_admin && <Item to="/settings" label="Settings" glyph="gear" />}
        </nav>
        <div className="acct">
          <span className="acct-name">{user.name}</span>
          <Button variant="quiet" busy={busy} onClick={() => (count > 0 || unreadable ? setWarn(true) : void signOut())}>Sign out</Button>
        </div>
      </header>
      <main className="main" id="main" tabIndex={-1}>
        {failure && (
          <div className="page notice-gap">
            <Notice tone="error">{failure}</Notice>
          </div>
        )}
        <OutboxBar me={user.id} />
        <PageBoundary>
          <Suspense fallback={<div className="page"><div className="skeleton" role="status" aria-label="Loading"><div className="bar lg" /><div className="bar" /></div></div>}>
            <Outlet />
          </Suspense>
        </PageBoundary>
      </main>
      {warn && (
        <Dialog title="Sign out?" onClose={() => setWarn(false)}>
          {count > 0 ? (
            <p>
              {count} {count === 1 ? "photo hasn't" : "photos haven't"} uploaded. They stay on this phone until you sign in again.
            </p>
          ) : (
            <p>This phone's photo storage can't be read, so there may be photos here that haven't uploaded. They stay on this phone until you sign in again.</p>
          )}
          <div className="outbox-actions">
            <Button variant="danger" onClick={() => void signOut()}>Sign out</Button>
            <Button onClick={() => setWarn(false)}>Stay signed in</Button>
          </div>
        </Dialog>
      )}
    </div>
  );
}
