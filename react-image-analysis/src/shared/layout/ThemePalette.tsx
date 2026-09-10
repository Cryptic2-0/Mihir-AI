import { THEMES, useTheme } from '@/context/ThemeContext';
import { HiOutlinePaintBrush, HiXMark } from 'react-icons/hi2';

export default function ThemePalette() {
  const { theme, setTheme, showPalette, togglePalette } = useTheme();

  return (
    <>
      <button
        type="button"
        onClick={togglePalette}
        className="fixed bottom-6 right-6 z-50 w-11 h-11 rounded-full shadow-xl flex items-center justify-center text-white transition-all hover:scale-110 active:scale-95 cursor-pointer border-2 border-white/40"
        style={{ background: theme.primary }}
        title="Change color theme"
      >
        {showPalette ? <HiXMark className="w-5 h-5" /> : <HiOutlinePaintBrush className="w-5 h-5" />}
      </button>

      {showPalette && (
        <>
          <div className="fixed inset-0 z-40 bg-slate-900/10 backdrop-blur-[1px]" onClick={togglePalette} />
          <div className="fixed bottom-20 right-6 z-50 bg-white rounded-2xl shadow-2xl border border-slate-200 p-4 w-72 animate-in">
            <div className="flex items-center justify-between pb-2.5 mb-3 border-b border-slate-100">
              <p className="text-xs font-bold text-slate-700 uppercase tracking-wider">Color Theme</p>
              <span className="text-[10px] font-semibold text-slate-400">Select active palette</span>
            </div>
            <div className="grid grid-cols-3 gap-2.5">
              {THEMES.map((t) => (
                <button
                  key={t.name}
                  type="button"
                  onClick={() => {
                    setTheme(t.name);
                  }}
                  className="group flex flex-col items-center gap-1.5 p-1.5 rounded-xl hover:bg-slate-50 transition-all cursor-pointer"
                >
                  <div
                    className="w-10 h-10 rounded-full border-2 transition-transform group-hover:scale-110 shadow-xs"
                    style={{
                      background: t.gradient,
                      borderColor: theme.name === t.name ? t.primary : 'transparent',
                      boxShadow: theme.name === t.name ? `0 0 0 2px ${t.primaryLight}` : 'none',
                    }}
                  />
                  <span
                    className={`text-[10px] leading-tight text-center ${
                      theme.name === t.name ? 'font-bold text-slate-900' : 'font-medium text-slate-500'
                    }`}
                  >
                    {t.label}
                  </span>
                </button>
              ))}
            </div>
          </div>
        </>
      )}
    </>
  );
}

