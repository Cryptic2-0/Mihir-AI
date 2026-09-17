import { useState, type ReactNode } from 'react';
import { Link, Outlet, useLocation, useNavigate } from 'react-router-dom';
import { useTheme } from '@/context/ThemeContext';
import { useAuth } from '@/context/AuthContext';
import { BreadcrumbProvider } from '@/context/BreadcrumbContext';
import { titleCase } from '@/lib/fields';
import ThemePalette from '@/shared/layout/ThemePalette';
import ConsoleTopHeader from './ConsoleTopHeader';
import OrgHierarchyModal from '@/modules/org/components/OrgHierarchyModal';
import {
  HiBars3,
  HiOutlineArrowRightOnRectangle,
  HiOutlineChevronDown,
  HiOutlineChevronRight,
  HiOutlineShieldCheck,
  HiXMark,
} from 'react-icons/hi2';

type NavItem = { label: string; to: string; exact?: boolean; match?: () => boolean };
type NavSection = { key: string; label: string; icon: ReactNode; items: NavItem[] };

export default function ConsoleLayout() {
  const { theme } = useTheme();
  const { user, signOut } = useAuth();
  const location = useLocation();
  const navigate = useNavigate();
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const [showOrgModal, setShowOrgModal] = useState(false);
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});

  const activeStyle = (active: boolean) =>
    active
      ? { background: theme.accentLight, color: theme.primary, fontWeight: 600 }
      : { color: '#4b5563' };

  const isItemActive = (item: NavItem) =>
    item.match
      ? item.match()
      : item.exact
        ? location.pathname === item.to
        : location.pathname.startsWith(item.to);

  const sections: NavSection[] = [
    {
      key: 'fraud',
      label: 'Fraud detection',
      icon: <HiOutlineShieldCheck className="h-4 w-4" />,
      items: [
        { label: 'Stage rules', to: '/fraud/rules', exact: true },
        { label: 'Pipeline', to: '/fraud/report/pipeline', exact: true },
        // Flagged pairs and Turned away are one tab inside the module, so they
        // are one entry here: the screen's own toggle moves between the two, and
        // a nav that offered both would disagree with it.
        { label: 'Detection', to: '/fraud/report/verdict', match: () => location.pathname.startsWith('/fraud/report/verdict') || location.pathname.startsWith('/fraud/report/intake') || location.pathname.startsWith('/fraud/report/detection') },
        { label: 'Stage detection', to: '/fraud/report/stage', exact: true },
        { label: 'Decoy upload', to: '/fraud/decoy', exact: true },
        { label: 'History', to: '/fraud/history', exact: true },
      ],
    },
  ];

  return (
    <BreadcrumbProvider>
      <div className="min-h-screen flex flex-col md:flex-row bg-slate-100/90 text-slate-800 antialiased">
        <div className="md:hidden flex items-center justify-between px-4 py-3 bg-white border-b border-gray-200 sticky top-0 z-30 shadow-xs">
          <Link to="/fraud/rules" className="flex items-center space-x-2">
            <div
              className="text-white font-bold px-2.5 py-1 rounded-lg text-xs"
              style={{ background: theme.gradient }}
            >
              AG
            </div>
            <span className="font-bold text-gray-900 text-sm">Visit Verification</span>
          </Link>
          <button
            type="button"
            onClick={() => setMobileMenuOpen((open) => !open)}
            className="p-2 rounded-lg text-gray-600 hover:bg-gray-100"
            aria-label="Toggle navigation menu"
          >
            {mobileMenuOpen ? <HiXMark className="w-6 h-6" /> : <HiBars3 className="w-6 h-6" />}
          </button>
        </div>

        {mobileMenuOpen && (
          <button
            type="button"
            aria-label="Close navigation menu"
            onClick={() => setMobileMenuOpen(false)}
            className="fixed inset-0 bg-slate-900/40 backdrop-blur-xs z-40 md:hidden"
          />
        )}

        <aside
          className={
            'fixed md:sticky top-0 left-0 bottom-0 z-40 w-64 bg-white shadow-sm border-r border-gray-200 flex flex-col h-screen overflow-hidden transition-transform duration-200 ' +
            (mobileMenuOpen ? 'translate-x-0' : '-translate-x-full md:translate-x-0')
          }
        >
          <div className="px-4 py-3 border-b border-gray-200 flex items-center justify-between">
            <Link to="/fraud/rules" className="flex items-center space-x-2">
              <div
                className="text-white font-bold px-3 py-1.5 rounded-lg text-sm"
                style={{ background: theme.gradient }}
              >
                AG
              </div>
              <span className="font-bold text-gray-900">Visit Verification</span>
            </Link>
            <button
              type="button"
              onClick={() => setMobileMenuOpen(false)}
              className="md:hidden text-gray-400 hover:text-gray-600 p-1"
              aria-label="Close navigation menu"
            >
              <HiXMark className="w-5 h-5" />
            </button>
          </div>

          <nav className="flex-1 min-h-0 overflow-y-auto px-3 pb-3 pt-1 space-y-1">
            {sections.map((section) => {
              const isCollapsed = collapsed[section.key];
              return (
                <div key={section.key}>
                  <button
                    type="button"
                    onClick={() =>
                      setCollapsed((current) => ({
                        ...current,
                        [section.key]: !current[section.key],
                      }))
                    }
                    className="w-full flex items-center justify-between px-3 pt-3 pb-1 text-xs font-semibold uppercase tracking-wider text-gray-400 hover:text-gray-600"
                  >
                    <span className="flex items-center gap-2">
                      {section.icon} {section.label}
                    </span>
                    {isCollapsed ? (
                      <HiOutlineChevronRight className="w-4 h-4" />
                    ) : (
                      <HiOutlineChevronDown className="w-4 h-4" />
                    )}
                  </button>
                  {!isCollapsed &&
                    section.items.map((item) => (
                      <Link
                        key={item.to}
                        to={item.to}
                        onClick={() => setMobileMenuOpen(false)}
                        className="block px-3 py-2 rounded-lg text-sm transition-colors"
                        style={activeStyle(isItemActive(item))}
                      >
                        {item.label}
                      </Link>
                    ))}
                </div>
              );
            })}
          </nav>

          <div className="border-t border-gray-200 p-3 space-y-2">
            <Link
              to="/account"
              onClick={() => setMobileMenuOpen(false)}
              title="Account settings"
              className="flex items-center gap-2 px-2 py-1 rounded-lg hover:bg-gray-50 transition-colors"
              style={activeStyle(location.pathname === '/account')}
            >
              <div
                className="w-7 h-7 rounded-full flex items-center justify-center text-white text-xs font-bold shrink-0"
                style={{ background: theme.primary }}
              >
                {(user?.name || user?.username || '?').trim().charAt(0).toUpperCase()}
              </div>
              <div className="min-w-0">
                <p className="text-xs font-bold text-gray-800 truncate">
                  {user?.name || user?.username || 'Signed in'}
                </p>
                <p className="text-[10px] text-gray-400 font-mono truncate">
                  {user?.username}
                  {user?.roleKey ? ' • ' + titleCase(user.roleKey) : ''}
                </p>
              </div>
            </Link>

            <button
              type="button"
              onClick={() => setShowOrgModal(true)}
              className="w-full flex items-center gap-2 px-3 py-2 rounded-xl text-xs font-bold text-slate-700 bg-amber-50 hover:bg-amber-100 border border-amber-200 transition-all shadow-2xs"
            >
              <span className="text-sm">🌳</span>
              <span>View Org Hierarchy</span>
            </button>

            <button
              type="button"
              onClick={() => {
                signOut();
                navigate('/login');
              }}
              className="w-full flex items-center gap-2 px-3 py-2 rounded-lg text-xs font-semibold text-gray-500 hover:text-red-600 hover:bg-red-50 transition"
            >
              <HiOutlineArrowRightOnRectangle className="w-4 h-4" />
              <span>Sign out</span>
            </button>
          </div>
        </aside>

        <div className="flex-1 flex flex-col min-w-0 h-screen overflow-hidden">
          <ConsoleTopHeader onShowOrgModal={() => setShowOrgModal(true)} />
          <main className="flex-1 min-w-0 p-4 sm:p-6 lg:p-8 overflow-y-auto overflow-x-hidden">
            <Outlet />
          </main>
        </div>

        <OrgHierarchyModal
          open={showOrgModal}
          onClose={() => setShowOrgModal(false)}
          employeeId={user?.employeeId || user?.userId}
        />
        <ThemePalette />
      </div>
    </BreadcrumbProvider>
  );
}
