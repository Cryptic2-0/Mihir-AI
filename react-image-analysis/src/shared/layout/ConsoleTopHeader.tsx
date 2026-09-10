import { useEffect, useRef, useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { useAuth } from '@/context/AuthContext';
import { useTheme } from '@/context/ThemeContext';
import { useBreadcrumbs } from '@/context/BreadcrumbContext';
import { titleCase } from '@/lib/fields';
import {
  HiOutlineArrowRightOnRectangle,
  HiOutlineChevronRight,
  HiOutlineUserCircle,
} from 'react-icons/hi2';

export default function ConsoleTopHeader({ onShowOrgModal }: { onShowOrgModal: () => void }) {
  const { user, signOut } = useAuth();
  const { theme } = useTheme();
  const { crumbs } = useBreadcrumbs();
  const location = useLocation();
  const navigate = useNavigate();
  const [profileOpen, setProfileOpen] = useState(false);
  const profileRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    function handleClickOutside(event: MouseEvent) {
      if (profileRef.current && !profileRef.current.contains(event.target as Node)) {
        setProfileOpen(false);
      }
    }
    document.addEventListener('mousedown', handleClickOutside);
    return () => document.removeEventListener('mousedown', handleClickOutside);
  }, []);

  const fallbackTitle = location.pathname === '/account' ? 'My Account' : 'Fraud detection';
  const trail = crumbs.length ? crumbs : [{ label: fallbackTitle }];
  const pageTitle = trail[trail.length - 1].label;
  const parents = trail.slice(0, -1);
  const userInitial = (user?.name || user?.username || 'U').trim().charAt(0).toUpperCase();

  return (
    <header className="sticky top-0 z-30 w-full bg-white/95 backdrop-blur-md border-b border-slate-200/90 shadow-2xs px-4 sm:px-6 py-3 flex items-center justify-between gap-4 transition-all">
      <div className="min-w-0">
        <h1 className="text-base sm:text-lg font-bold text-slate-900 tracking-tight truncate max-w-[52vw]">
          {pageTitle}
        </h1>
        <div className="hidden sm:flex items-center gap-1.5 text-[11px] text-slate-400 font-medium min-w-0 mt-0.5">
          <button
            type="button"
            className="hover:text-slate-600 transition-colors cursor-pointer shrink-0"
            onClick={() => navigate('/fraud/rules')}
          >
            Console
          </button>
          {parents.map((crumb, index) => (
            <span key={index} className="flex items-center gap-1.5 min-w-0">
              <HiOutlineChevronRight className="w-3 h-3 text-slate-300 shrink-0" />
              {crumb.to ? (
                <button
                  type="button"
                  className="hover:text-slate-600 transition-colors cursor-pointer truncate max-w-[200px]"
                  onClick={() => navigate(crumb.to!)}
                >
                  {crumb.label}
                </button>
              ) : (
                <span className="truncate max-w-[200px]">{crumb.label}</span>
              )}
            </span>
          ))}
        </div>
      </div>

      <div className="relative ml-auto" ref={profileRef}>
        <button
          type="button"
          onClick={() => setProfileOpen((open) => !open)}
          className="flex items-center gap-2.5 p-1 sm:p-1.5 rounded-xl hover:bg-slate-100/80 transition-all cursor-pointer focus:outline-none"
          aria-label="User profile menu"
        >
          <div
            className="w-8 h-8 rounded-xl flex items-center justify-center text-white text-xs font-bold shadow-xs transition-transform active:scale-95"
            style={{ background: theme.gradient }}
          >
            {userInitial}
          </div>
          <div className="hidden md:block text-left pr-1">
            <p className="text-xs font-bold text-slate-800 leading-tight truncate max-w-[120px]">
              {user?.name || user?.username || 'User'}
            </p>
            <p className="text-[10px] font-semibold text-slate-500 uppercase tracking-wider truncate max-w-[120px]">
              {user?.roleKey ? titleCase(user.roleKey) : 'Employee'}
            </p>
          </div>
        </button>

        {profileOpen && (
          <div className="absolute right-0 mt-2 w-64 bg-white rounded-2xl border border-slate-200 shadow-2xl z-50 overflow-hidden animate-in">
            <div className="p-4 bg-slate-50 border-b border-slate-100 flex items-center gap-3">
              <div
                className="w-10 h-10 rounded-xl flex items-center justify-center text-white text-sm font-bold shadow-xs shrink-0"
                style={{ background: theme.gradient }}
              >
                {userInitial}
              </div>
              <div className="min-w-0 flex-1">
                <h4 className="text-xs font-bold text-slate-900 truncate">
                  {user?.name || user?.username || 'Signed in user'}
                </h4>
                <p className="text-[11px] text-slate-500 font-mono truncate">{user?.username}</p>
                {user?.roleKey && (
                  <span className="inline-block mt-1 text-[9px] font-extrabold uppercase tracking-wider bg-amber-100 text-amber-800 border border-amber-200 px-2 py-0.5 rounded-md">
                    {titleCase(user.roleKey)}
                  </span>
                )}
              </div>
            </div>

            <div className="p-1.5 space-y-0.5">
              <Link
                to="/account"
                onClick={() => setProfileOpen(false)}
                className="flex items-center gap-2.5 px-3 py-2 rounded-xl text-xs font-semibold text-slate-700 hover:bg-slate-100 transition-colors"
              >
                <HiOutlineUserCircle className="w-4 h-4 text-slate-500" />
                <span>Account settings</span>
              </Link>
              <button
                type="button"
                onClick={() => {
                  setProfileOpen(false);
                  onShowOrgModal();
                }}
                className="w-full flex items-center gap-2.5 px-3 py-2 rounded-xl text-xs font-semibold text-slate-700 hover:bg-slate-100 transition-colors text-left"
              >
                <span className="text-sm">🌳</span>
                <span>View Org Hierarchy</span>
              </button>
            </div>

            <div className="p-1.5 border-t border-slate-100 bg-slate-50/50">
              <button
                type="button"
                onClick={() => {
                  setProfileOpen(false);
                  signOut();
                  navigate('/login');
                }}
                className="w-full flex items-center gap-2.5 px-3 py-2 rounded-xl text-xs font-bold text-red-600 hover:bg-red-50 transition-colors text-left"
              >
                <HiOutlineArrowRightOnRectangle className="w-4 h-4 text-red-500" />
                <span>Sign out</span>
              </button>
            </div>
          </div>
        )}
      </div>
    </header>
  );
}
