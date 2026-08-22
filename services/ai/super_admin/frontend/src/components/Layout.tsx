import { NavLink, Outlet } from 'react-router-dom';
import {
  LayoutDashboard,
  Building2,
  Server,
  BarChart3,
  Layers,
  Wallet,
  ScrollText,
  BellRing,
  SlidersHorizontal,
  LogOut,
} from 'lucide-react';
import { useAuth } from '../context/AuthContext';

const NAV = [
  { to: '/', label: 'Overview', end: true, icon: LayoutDashboard },
  { to: '/organizations', label: 'Organizations', icon: Building2 },
  { to: '/services', label: 'Services', icon: Server },
  { to: '/analytics', label: 'Analytics', icon: BarChart3 },
  { to: '/capabilities', label: 'Capabilities', icon: Layers },
  { to: '/billing', label: 'Billing & Margin', icon: Wallet },
  { to: '/audit', label: 'Audit Log', icon: ScrollText },
  { to: '/alerts', label: 'Alerts', icon: BellRing },
  { to: '/settings', label: 'Settings', icon: SlidersHorizontal },
];

export default function Layout() {
  const { admin, logout } = useAuth();
  const initial = admin?.name?.[0]?.toUpperCase() ?? admin?.email?.[0]?.toUpperCase() ?? '?';

  return (
    <div className="flex min-h-screen">
      <aside className="flex w-64 shrink-0 flex-col border-r border-slate-200 bg-white">
        <div className="flex items-center gap-2.5 border-b border-slate-100 px-5 py-5">
          <img src="/hiva-logo.png" alt="HIVA" className="h-9 w-9 object-contain" />
          <div>
            <div className="text-base font-semibold leading-tight text-brand-600">HIVA Admin</div>
            <div className="text-[11px] uppercase tracking-wide text-gold-500">Control plane</div>
          </div>
        </div>

        <nav className="flex-1 space-y-0.5 px-3 py-4">
          {NAV.map((item) => {
            const Icon = item.icon;
            return (
              <NavLink
                key={item.to}
                to={item.to}
                end={item.end}
                className={({ isActive }) =>
                  `flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm font-medium transition-colors ${
                    isActive ? 'bg-brand-50 text-brand-700' : 'text-slate-600 hover:bg-slate-50 hover:text-slate-900'
                  }`
                }
              >
                <Icon className="size-4 shrink-0" strokeWidth={2} />
                {item.label}
              </NavLink>
            );
          })}
        </nav>

        <div className="border-t border-slate-100 px-4 py-4">
          <div className="flex items-center gap-2.5">
            <div className="flex size-8 shrink-0 items-center justify-center rounded-full bg-brand-600 text-xs font-semibold text-white">
              {initial}
            </div>
            <div className="min-w-0 flex-1">
              <div className="truncate text-sm font-medium text-slate-800">{admin?.name || admin?.email}</div>
              {admin?.is_root && <div className="text-[11px] text-gold-600">Root admin</div>}
            </div>
            <button
              onClick={() => void logout()}
              title="Sign out"
              className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
            >
              <LogOut className="size-4" />
            </button>
          </div>
        </div>
      </aside>
      <main className="flex-1 overflow-y-auto bg-slate-50 p-8">
        <div className="mx-auto max-w-6xl">
          <Outlet />
        </div>
      </main>
    </div>
  );
}
