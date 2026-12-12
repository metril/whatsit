import { useQueryClient } from "@tanstack/react-query";
import { NavLink, Outlet } from "react-router-dom";
import { api } from "../api/client.ts";
import { signedOut } from "../api/query.ts";
import type { User } from "../api/types.ts";
import { Button } from "./Button.tsx";
import { Wordmark } from "./Film.tsx";

const icon = {
  home: <path d="M4 11.5 12 5l8 6.5V20h-5v-5H9v5H4z" />,
  link: <path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3A4 4 0 0 0 11 18.700l1-1" />,
  gear: (
    <>
      <circle cx="12" cy="12" r="3" />
      <path d="M12 3v3M12 18v3M3 12h3M18 12h3M5.600 5.600l2.100 2.100M16.300 16.300l2.100 2.100M18.400 5.600l-2.100 2.100M7.700 16.300l-2.100 2.100" />
    </>
  ),
};

function Item({ to, label, glyph }: { to: string; label: string; glyph: keyof typeof icon }) {
  return (
    <NavLink to={to} end={to === "/"}>
      <svg viewBox="0 0 24 24" aria-hidden="true">{icon[glyph]}</svg>
      {label}
    </NavLink>
  );
}

export function Shell({ user }: { user: User }) {
  const client = useQueryClient();
  async function signOut() {
    try {
      await api.logout();
    } finally {
      client.clear();
      client.setQueryData(["me"], signedOut);
    }
  }
  return (
    <div className="shell">
      <a className="skip" href="#main">Skip to content</a>
      <header className="rail">
        <Wordmark />
        <nav className="nav" aria-label="Main">
          <Item to="/" label="Home" glyph="home" />
          <Item to="/connections" label="Connections" glyph="link" />
          {user.is_admin && <Item to="/settings" label="Settings" glyph="gear" />}
        </nav>
        <div className="acct">
          <span className="acct-name">{user.name}</span>
          <Button variant="quiet" onClick={signOut}>Sign out</Button>
        </div>
      </header>
      <main className="main" id="main" tabIndex={-1}>
        <Outlet />
      </main>
    </div>
  );
}
