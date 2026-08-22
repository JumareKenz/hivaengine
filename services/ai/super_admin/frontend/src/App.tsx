import type { ReactElement } from 'react';
import { Navigate, Route, Routes } from 'react-router-dom';
import { useAuth } from './context/AuthContext';
import Layout from './components/Layout';
import { Spinner } from './components/ui';
import Login from './pages/Login';
import Overview from './pages/Overview';
import Organizations from './pages/Organizations';
import OrganizationDetail from './pages/OrganizationDetail';
import Services from './pages/Services';
import Analytics from './pages/Analytics';
import Capabilities from './pages/Capabilities';
import Billing from './pages/Billing';
import AuditLog from './pages/AuditLog';
import Alerts from './pages/Alerts';
import SettingsPage from './pages/Settings';

function RequireAuth({ children }: { children: ReactElement }) {
  const { admin, loading } = useAuth();
  if (loading) return <Spinner />;
  if (!admin) return <Navigate to="/login" replace />;
  return children;
}

export default function App() {
  return (
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route
        path="/"
        element={
          <RequireAuth>
            <Layout />
          </RequireAuth>
        }
      >
        <Route index element={<Overview />} />
        <Route path="organizations" element={<Organizations />} />
        <Route path="organizations/:orgId" element={<OrganizationDetail />} />
        <Route path="services" element={<Services />} />
        <Route path="analytics" element={<Analytics />} />
        <Route path="capabilities" element={<Capabilities />} />
        <Route path="billing" element={<Billing />} />
        <Route path="audit" element={<AuditLog />} />
        <Route path="alerts" element={<Alerts />} />
        <Route path="settings" element={<SettingsPage />} />
      </Route>
    </Routes>
  );
}
