import { lazy } from "react";
import { Navigate, Route, Routes, useLocation } from "react-router-dom";
import { ApiError } from "./api/client.ts";
import { useMe } from "./api/query.ts";
import { person } from "./capture/person.ts";
import { Shell } from "./components/Shell.tsx";
import { Loading, Unreachable } from "./components/Screens.tsx";
import { Setup } from "./pages/Setup.tsx";
import { Shoot } from "./pages/Shoot.tsx";
import type { ShootWho } from "./pages/Shoot.tsx";
import { SignIn } from "./pages/SignIn.tsx";

// Pages load when first opened; the shoot screen and sign-in stay in the main file so they work offline.
const Connections = lazy(() => import("./pages/Connections.tsx").then((m) => ({ default: m.Connections })));
const Ask = lazy(() => import("./pages/Ask.tsx").then((m) => ({ default: m.Ask })));
const Find = lazy(() => import("./pages/Find.tsx").then((m) => ({ default: m.Find })));
const Documents = lazy(() => import("./pages/Documents.tsx").then((m) => ({ default: m.Documents })));
const Receipt = lazy(() => import("./pages/Receipt.tsx").then((m) => ({ default: m.Receipt })));
const Tidy = lazy(() => import("./pages/Tidy.tsx").then((m) => ({ default: m.Tidy })));
const TidyRun = lazy(() => import("./pages/TidyRun.tsx").then((m) => ({ default: m.TidyRun })));
const Labels = lazy(() => import("./pages/Labels.tsx").then((m) => ({ default: m.Labels })));
const Home = lazy(() => import("./pages/Home.tsx").then((m) => ({ default: m.Home })));
const Settings = lazy(() => import("./pages/Settings.tsx").then((m) => ({ default: m.Settings })));
const Sheet = lazy(() => import("./pages/Sheet.tsx").then((m) => ({ default: m.Sheet })));

export function App() {
  const me = useMe();
  const { pathname } = useLocation();
  // The shoot screen opens for the person last signed in on this phone even when the server can't be asked
  // or the sign-in has run out: shooting never waits. With nobody remembered it goes the usual way.
  if (pathname === "/shoot" || pathname.startsWith("/shoot/")) {
    const known = me.data?.state === "signed_in" ? me.data.user : null;
    const kept = person.recall();
    const who: ShootWho | null = known
      ? { id: known.id, name: known.name, sign: "in" }
      : me.data?.state === "setup"
        ? null
        : kept && { ...kept, sign: me.data ? "out" : "unknown" };
    if (who) {
      return (
        <Routes>
          <Route path="/shoot/:sessionId?" element={<Shoot who={who} />} />
        </Routes>
      );
    }
  }
  if (!me.data) {
    if (me.isError) {
      const offline = me.error instanceof ApiError && me.error.status === 0;
      return <Unreachable offline={offline} message={me.error.message} onRetry={() => void me.refetch()} />;
    }
    return <Loading />;
  }
  if (me.data.state === "setup") return <Setup />;
  if (me.data.state === "signed_out" || !me.data.user) return <SignIn />;
  const user = me.data.user;
  return (
    <Routes>
      <Route element={<Shell user={user} />}>
        <Route index element={<Home user={user} />} />
        <Route path="find" element={<Find admin={user.is_admin} />} />
        <Route path="find/ask/:chatId?" element={<Ask admin={user.is_admin} />} />
        <Route path="sessions/:sessionId" element={<Sheet user={user} />} />
        <Route path="sessions/:sessionId/labels" element={<Labels />} />
        <Route path="documents" element={<Documents />} />
        <Route path="documents/:receiptId" element={<Receipt />} />
        <Route path="tidy" element={<Tidy admin={user.is_admin} />} />
        <Route path="tidy/:tidyId" element={<TidyRun admin={user.is_admin} />} />
        <Route path="connections" element={<Connections />} />
        <Route path="settings" element={user.is_admin ? <Settings /> : <Navigate to="/" replace />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
}
