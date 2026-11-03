import { BrowserRouter, Navigate, Outlet, Route, Routes, useLocation } from 'react-router-dom';
import { AuthProvider, useAuth } from '@/context/AuthContext';
import { AbilityProvider } from '@/context/AbilityContext';
import ConsoleLayout from '@/shared/layout/ConsoleLayout';
import Login from '@/modules/auth/pages/Login';
import ResetPassword from '@/modules/auth/pages/ResetPassword';
import Signup from '@/modules/auth/pages/Signup';
import Account from '@/modules/account/pages/Account';
import { ModuleRoute } from '@/modules/fraud/FraudModule';
import ScreenBoundary from '@/modules/fraud/components/ScreenBoundary.jsx';

// The app is served from a path, not a domain root (/image-analysis on the
// console domain), so the router has to strip that prefix before matching —
// without it every route is a miss and the SPA renders its catch-all. Read off
// Vite's `base` rather than repeated here, and '/' in dev, where base is '/'.
const BASENAME = import.meta.env.BASE_URL.replace(/\/+$/, '') || '/';

function RequireAuth() {
  const { user } = useAuth();
  return user ? <Outlet /> : <Navigate to="/login" replace />;
}

function ConsoleShell() {
  const { pathname, search } = useLocation();
  // The boundaries inside only hold a screen's own crash. The menu, the header
  // and the watcher light are drawn outside them, so a crash there used to blank
  // the whole page. The address resets it, as it does the screen slot's: a
  // different query string is a different screen state.
  return (
    <ScreenBoundary
      resetKey={pathname + search}
      title="The console hit an error"
      detail="Part of the menu or header failed to draw. Try again, or reload the page."
    >
      <AbilityProvider>
        <ConsoleLayout />
      </AbilityProvider>
    </ScreenBoundary>
  );
}

export function ConsoleRoutes() {
  return (
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route path="/signup" element={<Signup />} />
      <Route path="/reset-password" element={<ResetPassword />} />
      <Route element={<RequireAuth />}>
        <Route element={<ConsoleShell />}>
          <Route path="account" element={<Account />} />
          {/* Every other path is the fraud module's. Its route table
              (modules/fraud/routes.js) is the only list of what the console
              serves: a second list of prefixes here once dropped
              /history/user/… on the catch-all. The module redirects old
              bookmarks, and sends a path no screen serves to /rules. */}
          <Route path="*" element={<ModuleRoute />} />
        </Route>
      </Route>
    </Routes>
  );
}

export default function App() {
  return (
    <AuthProvider>
      <BrowserRouter basename={BASENAME}>
        <ConsoleRoutes />
      </BrowserRouter>
    </AuthProvider>
  );
}
