import { useRef, useState, type ReactNode } from 'react';
import { Link, Outlet, useLocation, useNavigate } from 'react-router-dom';
import { useTheme } from '@/context/ThemeContext';
import { useAuth } from '@/context/AuthContext';
import { useAbility } from '@/context/AbilityContext';
import ForbiddenNotice from '@/shared/ui/ForbiddenNotice';
import { BreadcrumbProvider } from '@/context/BreadcrumbContext';
import { ChromeVisibilityProvider, useChromeVisibility } from '@/context/ChromeVisibilityContext';
import { titleCase } from '@/lib/fields';
import ThemePalette from '@/shared/layout/ThemePalette';
import ConsoleTopHeader from './ConsoleTopHeader';
import { useScrollMemory } from './useScrollMemory';
import OrgHierarchyModal from '@/modules/org/components/OrgHierarchyModal';
import WatcherLight from '@/modules/fraud/components/WatcherLight.jsx';
import ScreenBoundary from '@/modules/fraud/components/ScreenBoundary.jsx';
import { NAV, screenAt } from '@/modules/fraud/routes.js';
import {
  HiBars3,
  HiOutlineArrowRightOnRectangle,
  HiOutlineChevronDown,
  HiOutlineChevronLeft,
  HiOutlineChevronRight,
  HiOutlineShieldCheck,
  HiOutlineSquare2Stack,
  HiXMark,
} from 'react-icons/hi2';

// The Buildyn panel's shell (v1.0.0): a 56px icon rail that is always on screen, and the
// full menu sliding out beside it on hover. This build serves one section of that panel,
// so the rail carries the fraud section alone.
type NavItem = { label: string; to: string; screens: string[] };
type NavSection = { key: string; label: string; icon: ReactNode; items: NavItem[] };

// The DB mark leaves this app for the Buildyn CRM panel's own dashboard. A plain
// anchor, not a router Link: the panel is a different SPA at the domain root, and
// a Link would resolve inside this app's /image-analysis basename. Same origin on
// stage and prod, so '/' is the panel; VITE_CRM_CONSOLE_URL overrides it (local dev).
const CRM_HOME = import.meta.env.VITE_CRM_CONSOLE_URL || '/';

// The CRM's grant for this console: "View Visit Verification" on an employee's
// Module Permissions in buildyn-crm (module VISIT_VERIFICATION, seeded by its
// sync-authz-modules.ts). Without it every screen here is closed, typed URL or
// not; a SUPER_ADMIN passes as they do in the CRM.
const CONSOLE_MODULE = 'VISIT_VERIFICATION';

export default function ConsoleLayout() {
  return (
    <ChromeVisibilityProvider>
      <ConsoleLayoutInner />
    </ChromeVisibilityProvider>
  );
}

function ConsoleLayoutInner() {
  // The panel that scrolls; Back puts it where it was (see useScrollMemory).
  const mainRef = useRef<HTMLElement | null>(null);
  useScrollMemory(mainRef);
  const { theme } = useTheme();
  const { user, signOut } = useAuth();
  const { topHeaderHidden } = useChromeVisibility();
  const location = useLocation();
  const navigate = useNavigate();
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const [showOrgModal, setShowOrgModal] = useState(false);
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});
  const [sidebarExpanded, setSidebarExpanded] = useState(false);
  const { can, ready: grantsReady } = useAbility();
  const granted = grantsReady && can('VIEW', CONSOLE_MODULE);
  // The employee's own account page stays open: it is theirs, not the module's.
  const ownPage = location.pathname === '/account';

  const activeStyle = (active: boolean) =>
    active
      ? { background: theme.accentLight, color: theme.primary, fontWeight: 600 }
      : { color: '#4b5563' };

  // An entry is lit while one of its screens is on show, read by the same route
  // table that picks the screen, so the two cannot disagree. Its own match rules
  // once left History unlit on one person and Detection unlit on Challenged.
  const shown = screenAt(location.pathname)?.screen;
  const isItemActive = (item: NavItem) => shown !== undefined && item.screens.includes(shown);
  const isSectionActive = (section: NavSection) => section.items.some(isItemActive);

  const sections: NavSection[] = !granted ? [] : [
    {
      key: 'fraud',
      label: 'Fraud detection',
      icon: <HiOutlineShieldCheck className="w-4 h-4" />,
      items: NAV.filter((item) => item.group === 'fraud'),
    },
    {
      key: 'crmit',
      label: 'CRMIT Fraud',
      icon: <HiOutlineSquare2Stack className="w-4 h-4" />,
      items: NAV.filter((item) => item.group === 'crmit'),
    },
  ];

  const closeMenus = () => {
    setMobileMenuOpen(false);
    setSidebarExpanded(false);
  };
  const userInitial = (user?.name || user?.username || '?').trim().charAt(0).toUpperCase();

  return (
    <BreadcrumbProvider>
      <div className="min-h-screen flex flex-col md:flex-row bg-slate-100/90 text-slate-800 antialiased">
        {/* Mobile top bar */}
        <div className="md:hidden flex items-center justify-between px-4 py-3 bg-white border-b border-gray-200 sticky top-0 z-30 shadow-xs">
          <a href={CRM_HOME} title="Buildyn console" className="flex items-center space-x-2">
            <div className="text-white font-bold px-2.5 py-1 rounded-lg text-xs" style={{ background: theme.gradient }}>
              DB
            </div>
            <span className="font-bold text-gray-900 text-sm">Console</span>
          </a>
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
          <div
            onClick={() => setMobileMenuOpen(false)}
            className="fixed inset-0 bg-slate-900/40 backdrop-blur-xs z-40 md:hidden"
          />
        )}

        {/* Desktop: a click outside the expanded menu closes it. */}
        {sidebarExpanded && (
          <div
            onClick={() => setSidebarExpanded(false)}
            className="hidden md:block fixed inset-0 z-30"
            aria-hidden="true"
          />
        )}

        {/* Desktop icon rail — always visible; hovering it expands the full menu. */}
        <div
          onMouseEnter={() => setSidebarExpanded(true)}
          className="hidden md:flex fixed top-0 left-0 bottom-0 z-40 w-14 bg-white border-r border-gray-200 flex-col items-center py-3 gap-1"
        >
          <a href={CRM_HOME} title="Buildyn console" className="mb-2">
            <div className="text-white font-bold px-2 py-1 rounded-lg text-xs" style={{ background: theme.gradient }}>
              DB
            </div>
          </a>
          {sections.map((section) => (
            <button
              key={section.key}
              type="button"
              title={section.label}
              onClick={() => setSidebarExpanded(true)}
              className="w-10 h-10 flex items-center justify-center rounded-lg transition-colors hover:bg-gray-100"
              style={activeStyle(isSectionActive(section))}
            >
              {section.icon}
            </button>
          ))}
          {/* Auto watch: blinks while the watcher runs, and a press flips it. */}
          {granted && <WatcherLight variant="rail" />}
          <div className="mt-auto flex flex-col items-center gap-1">
            <button
              type="button"
              title="Expand menu"
              onClick={() => setSidebarExpanded((open) => !open)}
              className="w-10 h-10 flex items-center justify-center rounded-lg hover:bg-gray-100 text-gray-500"
            >
              {sidebarExpanded ? <HiOutlineChevronLeft className="w-4 h-4" /> : <HiOutlineChevronRight className="w-4 h-4" />}
            </button>
            <button
              type="button"
              title={user?.name || 'Account'}
              onClick={() => { navigate('/account'); setSidebarExpanded(false); }}
              className="w-8 h-8 rounded-full flex items-center justify-center text-white text-xs font-bold"
              style={{ background: theme.primary }}
            >
              {userInitial}
            </button>
          </div>
        </div>

        {/* The full menu: beside the rail on desktop, over the page on mobile. Closes when
            the pointer leaves the rail + menu together. */}
        <aside
          onMouseLeave={() => setSidebarExpanded(false)}
          className={`fixed top-0 bottom-0 z-[35] w-64 bg-white border-r border-gray-200 flex flex-col h-screen overflow-hidden transition-transform duration-200 left-0 md:left-14 ${
            mobileMenuOpen || sidebarExpanded ? 'translate-x-0 shadow-lg' : '-translate-x-full'
          }`}
        >
          <div className="px-4 py-3 border-b border-gray-200 flex items-center justify-between">
            <a href={CRM_HOME} title="Buildyn console" className="flex items-center space-x-2">
              <div className="text-white font-bold px-3 py-1.5 rounded-lg text-sm" style={{ background: theme.gradient }}>
                DB
              </div>
              <span className="font-bold text-gray-900">Console</span>
            </a>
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
                    onClick={() => setCollapsed((current) => ({ ...current, [section.key]: !current[section.key] }))}
                    className="w-full flex items-center justify-between px-3 pt-3 pb-1 text-xs font-semibold uppercase tracking-wider text-gray-400 hover:text-gray-600"
                  >
                    <span className="flex items-center gap-2">{section.icon} {section.label}</span>
                    {isCollapsed ? <HiOutlineChevronRight className="w-4 h-4" /> : <HiOutlineChevronDown className="w-4 h-4" />}
                  </button>
                  {!isCollapsed && section.key === 'fraud' && <WatcherLight variant="menu" />}
                  {!isCollapsed &&
                    section.items.map((item) => (
                      <Link
                        key={item.to}
                        to={item.to}
                        onClick={closeMenus}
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
              onClick={closeMenus}
              title="Account settings"
              className="flex items-center gap-2 px-2 py-1 rounded-lg hover:bg-gray-50 transition-colors"
              style={activeStyle(location.pathname === '/account')}
            >
              <div
                className="w-7 h-7 rounded-full flex items-center justify-center text-white text-xs font-bold shrink-0"
                style={{ background: theme.primary }}
              >
                {userInitial}
              </div>
              <div className="min-w-0">
                <p className="text-xs font-bold text-gray-800 truncate">{user?.name || user?.username || 'Signed in'}</p>
                <p className="text-[10px] text-gray-400 font-mono truncate">
                  {user?.username}{user?.roleKey ? ` • ${titleCase(user.roleKey)}` : ''}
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

        {/* Main column, offset by the rail on desktop. */}
        <div className="flex-1 flex flex-col min-w-0 h-screen overflow-hidden md:ml-14">
          {/* Collapses only when a page sets topHeaderHidden (ChromeVisibilityContext); none
              does today. Clipped only while collapsed, so the header's own dropdowns are not
              cut off the rest of the time. */}
          <div
            className="shrink-0 transition-[max-height] duration-200 ease-in-out"
            style={{ maxHeight: topHeaderHidden ? 0 : 200, overflow: topHeaderHidden ? 'hidden' : 'visible' }}
          >
            <ConsoleTopHeader onShowOrgModal={() => setShowOrgModal(true)} />
          </div>
          <main ref={mainRef} className="flex-1 min-w-0 p-4 sm:p-6 lg:p-8 overflow-y-auto overflow-x-hidden">
            <ScreenBoundary resetKey={location.pathname + location.search}>
              {granted || ownPage ? (
                <Outlet />
              ) : grantsReady ? (
                <ForbiddenNotice message="Ask an administrator to grant you View Visit Verification in the CRM's Module Permissions." />
              ) : null}
            </ScreenBoundary>
          </main>
        </div>

        <OrgHierarchyModal open={showOrgModal} onClose={() => setShowOrgModal(false)} employeeId={user?.employeeId || user?.userId} />
        <ThemePalette />
      </div>
    </BreadcrumbProvider>
  );
}
