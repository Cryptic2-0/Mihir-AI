import { HiOutlineLockClosed } from 'react-icons/hi2';

// Shown in place of a page (or section) the signed-in employee has no permission for.
// The nav already hides most of these, so this is the belt-and-braces case: a direct URL
// to something ungranted, and the matching backend guard would 403 the data calls anyway.
export default function ForbiddenNotice({ message }: { message?: string }) {
  return (
    <div className="flex flex-col items-center justify-center min-h-[320px] gap-3 text-center px-6">
      <div className="w-12 h-12 rounded-2xl bg-slate-100 text-slate-400 flex items-center justify-center">
        <HiOutlineLockClosed className="w-6 h-6" />
      </div>
      <div>
        <p className="text-sm font-bold text-slate-700">You don't have access to this</p>
        <p className="text-xs text-slate-500 font-medium mt-1 max-w-sm">
          {message ?? 'Ask an administrator to grant you permission for this module.'}
        </p>
      </div>
    </div>
  );
}
