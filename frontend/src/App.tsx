import { Navigate, Route, Routes } from "react-router-dom";
import { ApiError } from "./api/client.ts";
import { useMe } from "./api/query.ts";
import { Shell } from "./components/Shell.tsx";
import { Loading, Unreachable } from "./components/Screens.tsx";
import { Connections } from "./pages/Connections.tsx";
import { Home } from "./pages/Home.tsx";
import { Settings } from "./pages/Settings.tsx";
import { Setup } from "./pages/Setup.tsx";
import { SignIn } from "./pages/SignIn.tsx";

export function App() {
  const me = useMe();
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
        <Route path="connections" element={<Connections />} />
        <Route path="settings" element={user.is_admin ? <Settings /> : <Navigate to="/" replace />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
}
