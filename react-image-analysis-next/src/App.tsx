import { BrowserRouter, Navigate, Outlet, Route, Routes } from 'react-router-dom';
import { AuthProvider, useAuth } from '@/context/AuthContext';
import { AbilityProvider } from '@/context/AbilityContext';
import ConsoleLayout from '@/shared/layout/ConsoleLayout';
import Login from '@/modules/auth/pages/Login';
import ResetPassword from '@/modules/auth/pages/ResetPassword';
import Signup from '@/modules/auth/pages/Signup';
import Account from '@/modules/account/pages/Account';
import FraudModule from '@/modules/fraud/FraudModule';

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

export default function App() {
  return (
    <AuthProvider>
      <BrowserRouter>
        <Routes>
          <Route path="/login" element={<Login />} />
          <Route path="/signup" element={<Signup />} />
          <Route path="/reset-password" element={<ResetPassword />} />
          <Route element={<RequireAuth />}>
            <Route element={<ConsoleShell />}>
              <Route index element={<Navigate to="/fraud/rules" replace />} />
              <Route path="account" element={<Account />} />
              <Route path="fraud/*" element={<FraudModule />} />
              <Route path="*" element={<Navigate to="/fraud/rules" replace />} />
            </Route>
          </Route>
        </Routes>
      </BrowserRouter>
    </AuthProvider>
  );
}
