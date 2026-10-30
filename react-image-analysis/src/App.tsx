import { BrowserRouter, Navigate, Outlet, Route, Routes } from 'react-router-dom';
import { AuthProvider, useAuth } from '@/context/AuthContext';
import { AbilityProvider } from '@/context/AbilityContext';
import ConsoleLayout from '@/shared/layout/ConsoleLayout';
import Login from '@/modules/auth/pages/Login';
import ResetPassword from '@/modules/auth/pages/ResetPassword';
import Signup from '@/modules/auth/pages/Signup';
import Account from '@/modules/account/pages/Account';
import { ModuleRoute } from '@/modules/fraud/FraudModule';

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
  return (
    <AbilityProvider>
      <ConsoleLayout />
    </AbilityProvider>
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
          <Route index element={<Navigate to="/rules" replace />} />
          <Route path="account" element={<Account />} />
          <Route path="fraud/*" element={<ModuleRoute />} />
          <Route path="report/*" element={<ModuleRoute />} />
          <Route path="rules" element={<ModuleRoute />} />
          <Route path="workflow/*" element={<ModuleRoute />} />
          <Route path="history/*" element={<ModuleRoute />} />
          <Route path="decoy" element={<ModuleRoute />} />
          <Route path="dealer-run/*" element={<ModuleRoute />} />
          <Route path="*" element={<Navigate to="/rules" replace />} />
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
