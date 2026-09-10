import { useEffect, useState } from 'react';
import {
  getOrgHierarchy,
  type OrgHierarchyResult,
  type OrgEmployeeNode,
} from '@/api/geography';
import { CustomSelect } from '@/shared/ui/CustomSelect';
import {
  HiOutlineUserGroup,
  HiOutlineXMark,
  HiOutlineArrowPath,
  HiOutlineIdentification,
  HiOutlineChevronRight,
  HiOutlineArrowDown,
  HiOutlineUser,
} from 'react-icons/hi2';

interface Props {
  open: boolean;
  onClose: () => void;
  employeeId?: string | number;
  scope?: 'console' | 'field' | 'all';
}

export default function OrgHierarchyModal({ open, onClose, employeeId, scope = 'all' }: Props) {
  const [data, setData] = useState<OrgHierarchyResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [selectedId, setSelectedId] = useState<string | number | undefined>(employeeId);
  const [inspectorEmp, setInspectorEmp] = useState<OrgEmployeeNode | null>(null);

  useEffect(() => {
    if (employeeId !== undefined) {
      setSelectedId(employeeId);
    }
  }, [employeeId]);

  useEffect(() => {
    setSelectedId(employeeId);
  }, [scope]);

  useEffect(() => {
    if (!open) return;
    setLoading(true);
    getOrgHierarchy(selectedId, scope)
      .then((res) => {
        setData(res);
        if (res?.target) {
          setInspectorEmp(res.target);
        }
      })
      .catch(() => setData(null))
      .finally(() => setLoading(false));
  }, [open, selectedId, scope]);

  if (!open) return null;

  const target = data?.target;
  const upstream = data?.upstreamChain ?? [];
  const downstream = data?.downstreamTree ?? [];
  const allEmployees = data?.allEmployees ?? [];

  const activeInspect = inspectorEmp || target;

  return (
    <div className="fixed inset-0 bg-slate-950/75 backdrop-blur-xs flex items-center justify-center z-50 p-4 animate-in">
      <div className="bg-white rounded-3xl shadow-2xl border border-slate-200 w-full max-w-6xl max-h-[92vh] flex flex-col overflow-hidden">
        {/* Modal Header */}
        <div className="px-6 py-4 bg-slate-900 text-white flex items-center justify-between shrink-0 shadow-md">
          <div className="flex items-center gap-3">
            <div className="w-10 h-10 rounded-2xl bg-amber-500/20 border border-amber-500/40 flex items-center justify-center text-amber-400">
              <HiOutlineUserGroup className="w-6 h-6 stroke-[2]" />
            </div>
            <div>
              <h3 className="text-base font-bold text-white flex items-center gap-2">
                Organizational Hierarchy
                <span className="px-2 py-0.5 text-[10px] font-bold bg-amber-500 text-slate-950 rounded-full">
                  Live DB ({allEmployees.length} Total Staff)
                </span>
              </h3>
              <p className="text-xs text-slate-400">
                Top-Down Executive Reporting Tree & Real-Time Employee Inspector
              </p>
            </div>
          </div>

          <div className="flex items-center gap-3">
            {/* Searchable Focus Employee Selector */}
            {allEmployees.length > 0 && (
              <div className="w-80">
                <CustomSelect
                  variant="dark"
                  size="sm"
                  searchable
                  value={selectedId ? String(selectedId) : target ? String(target.id) : ''}
                  onChange={(val) => setSelectedId(val)}
                  options={allEmployees.map((emp) => ({
                    value: String(emp.id),
                    label: `${emp.name} (${emp.role_name ?? emp.role_key ?? 'Emp'} - #${emp.sap_id})`,
                    sublabel: [emp.department_key, emp.username].filter(Boolean).join(' · ') || undefined,
                  }))}
                />
              </div>
            )}

            <button
              type="button"
              onClick={onClose}
              className="w-8 h-8 rounded-full bg-slate-800 hover:bg-slate-700 text-slate-400 hover:text-white flex items-center justify-center transition-colors cursor-pointer"
            >
              <HiOutlineXMark className="w-5 h-5" />
            </button>
          </div>
        </div>

        {/* Modal Body: Top-Down Tree Canvas + Right Embedded Inspector */}
        <div className="flex flex-1 overflow-hidden min-h-0 bg-slate-50/60">
          {loading ? (
            <div className="p-16 text-center space-y-3 w-full my-auto">
              <HiOutlineArrowPath className="w-8 h-8 text-amber-500 animate-spin mx-auto" />
              <p className="text-xs font-bold text-slate-600">Building reporting hierarchy from database…</p>
            </div>
          ) : !target ? (
            <div className="p-16 text-center text-slate-400 font-medium w-full my-auto">
              No employee hierarchy data found in database.
            </div>
          ) : (
            <>
              {/* LEFT / CENTER MAIN TREE CANVAS */}
              <div className="flex-1 overflow-y-auto p-6 min-w-0 flex flex-col items-center">
                {/* Active Focus Target Breadcrumb Trail */}
                <div className="mb-6 flex items-center flex-wrap justify-center gap-1.5 text-xs text-slate-500 font-medium bg-white px-4 py-2 rounded-2xl border border-slate-200 shadow-2xs">
                  <span className="text-slate-400">Reporting Line Path:</span>
                  {upstream.map((mgr) => (
                    <span key={mgr.id} className="flex items-center gap-1">
                      <span
                        onClick={() => {
                          setSelectedId(mgr.id);
                          setInspectorEmp(mgr);
                        }}
                        className="font-semibold text-slate-700 hover:text-amber-600 cursor-pointer underline decoration-amber-300"
                      >
                        {mgr.name.split(' ')[0]} ({mgr.role_key ?? 'Mgr'})
                      </span>
                      <HiOutlineChevronRight className="w-3.5 h-3.5 text-slate-400" />
                    </span>
                  ))}
                  <span className="font-extrabold text-amber-600 bg-amber-50 px-2.5 py-0.5 rounded-md border border-amber-200">
                    ⭐ {target.name}
                  </span>
                </div>

                {/* Main Tree Layout */}
                <div className="w-full max-w-4xl flex flex-col items-center space-y-3 pb-8">
                  {/* 1. UPSTREAM MANAGERS CHAIN (Top Manager down to Direct Manager) */}
                  {upstream.map((mgr) => (
                    <div key={mgr.id} className="flex flex-col items-center w-full max-w-md">
                      <ManagerCardNode
                        node={mgr}
                        isSelectedInInspector={activeInspect?.id === mgr.id}
                        onSelect={() => setInspectorEmp(mgr)}
                        onFocus={() => setSelectedId(mgr.id)}
                      />
                      <div className="w-0.5 h-6 bg-slate-300 flex items-center justify-center my-1">
                        <HiOutlineArrowDown className="w-3 h-3 text-slate-400 bg-slate-50" />
                      </div>
                    </div>
                  ))}

                  {/* 2. ACTIVE FOCUS EMPLOYEE HERO CARD */}
                  <div className="w-full max-w-lg">
                    <FocusHeroCardNode
                      node={target}
                      isSelectedInInspector={activeInspect?.id === target.id}
                      onSelect={() => setInspectorEmp(target)}
                    />
                  </div>

                  {/* 3. DIRECT REPORTEES TEAM SECTION */}
                  {downstream.length > 0 && (
                    <div className="w-full flex flex-col items-center pt-2">
                      <div className="w-0.5 h-6 bg-slate-300 flex items-center justify-center my-1">
                        <HiOutlineArrowDown className="w-3 h-3 text-slate-400 bg-slate-50" />
                      </div>

                      <div className="w-full bg-white rounded-3xl p-5 border border-slate-200 shadow-xs space-y-4">
                        <div className="flex items-center justify-between border-b border-slate-100 pb-3">
                          <h4 className="text-xs font-bold text-slate-800 uppercase tracking-wider flex items-center gap-2">
                            <HiOutlineUserGroup className="w-4 h-4 text-amber-500" />
                            Direct Reportees of {target.name.split(' ')[0]}
                          </h4>
                          <span className="text-xs font-bold bg-amber-50 text-amber-900 border border-amber-200 px-2.5 py-0.5 rounded-full">
                            {downstream.length} Direct Leaders · {target.totalReportCount ?? 0} Total Team
                          </span>
                        </div>

                        {/* Team Grid */}
                        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3">
                          {downstream.map((reportee) => (
                            <TeamMemberCardNode
                              key={reportee.id}
                              node={reportee}
                              isSelectedInInspector={activeInspect?.id === reportee.id}
                              onSelect={() => setInspectorEmp(reportee)}
                              onFocus={() => setSelectedId(reportee.id)}
                            />
                          ))}
                        </div>
                      </div>
                    </div>
                  )}
                </div>
              </div>

              {/* RIGHT SIDEBAR: EMBEDDED NON-BLOCKING EMPLOYEE DOSSIER INSPECTOR */}
              {activeInspect && (
                <div className="w-80 border-l border-slate-200 bg-white p-5 flex flex-col justify-between shrink-0 shadow-xs z-10">
                  <div className="space-y-4">
                    {/* Header */}
                    <div className="flex items-center justify-between pb-3 border-b border-slate-100">
                      <span className="text-xs font-bold text-slate-800 uppercase tracking-wider flex items-center gap-1.5">
                        <HiOutlineIdentification className="w-4 h-4 text-amber-500" /> Employee Dossier
                      </span>
                      {activeInspect.id === target.id && (
                        <span className="text-[10px] font-extrabold bg-amber-100 text-amber-900 border border-amber-200 px-2 py-0.5 rounded-full">
                          Current Focus
                        </span>
                      )}
                    </div>

                    {/* Avatar & Main Title */}
                    <div className="text-center space-y-2 py-1">
                      <div className="w-14 h-14 rounded-2xl bg-slate-900 text-amber-400 font-extrabold text-xl flex items-center justify-center mx-auto shadow-md border-2 border-amber-500/40">
                        {activeInspect.name.charAt(0)}
                      </div>
                      <div>
                        <h4 className="text-base font-extrabold text-slate-900">{activeInspect.name}</h4>
                        <span className="inline-block mt-1 px-2.5 py-0.5 text-xs font-bold bg-amber-50 text-amber-800 border border-amber-200 rounded-full">
                          {activeInspect.role_name || activeInspect.role_key || 'Employee'}
                        </span>
                      </div>
                    </div>

                    {/* Detailed Metadata Fields */}
                    <div className="space-y-2 text-xs text-slate-600 pt-1">
                      <div className="flex justify-between py-1.5 border-b border-slate-100">
                        <span className="text-slate-400 font-semibold">Emp Code:</span>
                        <span className="font-mono font-bold text-slate-900">#{activeInspect.sap_id}</span>
                      </div>
                      {activeInspect.username && (
                        <div className="flex justify-between py-1.5 border-b border-slate-100">
                          <span className="text-slate-400 font-semibold">Username:</span>
                          <span className="font-mono text-slate-700">{activeInspect.username}</span>
                        </div>
                      )}
                      {activeInspect.department_key && (
                        <div className="flex justify-between py-1.5 border-b border-slate-100">
                          <span className="text-slate-400 font-semibold">Department:</span>
                          <span className="font-medium text-slate-800 truncate max-w-[150px]">{activeInspect.department_key}</span>
                        </div>
                      )}
                      {activeInspect.email && (
                        <div className="flex justify-between py-1.5 border-b border-slate-100">
                          <span className="text-slate-400 font-semibold">Email:</span>
                          <span className="font-medium text-slate-800 truncate max-w-[150px]">{activeInspect.email}</span>
                        </div>
                      )}
                      {activeInspect.mobile && (
                        <div className="flex justify-between py-1.5 border-b border-slate-100">
                          <span className="text-slate-400 font-semibold">Contact:</span>
                          <span className="font-mono font-bold text-slate-800">{activeInspect.mobile}</span>
                        </div>
                      )}
                      {activeInspect.manager_name && (
                        <div className="flex justify-between py-1.5 border-b border-slate-100">
                          <span className="text-slate-400 font-semibold">Reports To:</span>
                          <span className="font-medium text-amber-700 truncate max-w-[150px]">{activeInspect.manager_name}</span>
                        </div>
                      )}
                      <div className="flex justify-between py-1.5">
                        <span className="text-slate-400 font-semibold">Sub-Reports:</span>
                        <span className="font-bold text-amber-600">
                          {activeInspect.totalReportCount ?? activeInspect.reports?.length ?? 0} Direct & Indirect
                        </span>
                      </div>
                    </div>
                  </div>

                  {/* Actions */}
                  <div className="pt-4 border-t border-slate-100 space-y-2">
                    {activeInspect.id !== target.id ? (
                      <button
                        type="button"
                        onClick={() => setSelectedId(activeInspect.id)}
                        className="w-full py-2 bg-amber-500 hover:bg-amber-400 text-slate-950 font-bold rounded-xl text-xs transition-colors shadow-xs cursor-pointer flex items-center justify-center gap-1.5"
                      >
                        <span>Drill Down / Focus On {activeInspect.name.split(' ')[0]}</span>
                        <span>🎯</span>
                      </button>
                    ) : (
                      <div className="p-2 bg-amber-50 border border-amber-200 rounded-xl text-center text-xs font-bold text-amber-900">
                        Currently Viewing Target Focus Employee
                      </div>
                    )}
                  </div>
                </div>
              )}
            </>
          )}
        </div>

        {/* Modal Footer */}
        <div className="px-6 py-3 bg-slate-100 border-t border-slate-200 flex items-center justify-between text-xs text-slate-500 shrink-0">
          <span>
            Hover or click any card in the hierarchy tree to inspect employee dossier in the sidebar.
          </span>
          <button
            type="button"
            onClick={onClose}
            className="px-4 py-1.5 rounded-xl bg-slate-900 hover:bg-slate-800 text-white font-bold transition-all shadow-xs cursor-pointer"
          >
            Close Hierarchy
          </button>
        </div>
      </div>
    </div>
  );
}

/**
 * Upstream Manager Card Node Component
 */
function ManagerCardNode({
  node,
  isSelectedInInspector,
  onSelect,
  onFocus,
}: {
  node: OrgEmployeeNode;
  isSelectedInInspector: boolean;
  onSelect: () => void;
  onFocus: () => void;
}) {
  return (
    <div
      onClick={onSelect}
      onMouseEnter={onSelect}
      className={`w-full p-3 rounded-2xl border transition-all cursor-pointer shadow-xs flex items-center justify-between gap-3 ${
        isSelectedInInspector
          ? 'bg-slate-900 text-white border-amber-400 ring-2 ring-amber-400/50'
          : 'bg-slate-900 text-white border-slate-700 hover:border-amber-400'
      }`}
    >
      <div className="flex items-center gap-3 min-w-0">
        <div className="w-10 h-10 rounded-xl bg-amber-500 text-slate-950 font-extrabold text-sm flex items-center justify-center shrink-0 shadow-2xs">
          {node.name.charAt(0)}
        </div>
        <div className="min-w-0 flex-1">
          <h5 className="font-extrabold text-xs text-white truncate">{node.name}</h5>
          <p className="text-[10px] text-amber-300 font-semibold truncate">
            {node.role_name || node.role_key || 'Manager'} • #{node.sap_id}
          </p>
        </div>
      </div>

      <div className="flex items-center gap-2 shrink-0">
        {(node.totalReportCount ?? 0) > 0 && (
          <span className="text-[10px] font-bold bg-amber-500/20 text-amber-400 border border-amber-500/30 px-2 py-0.5 rounded-full">
            👥 {node.totalReportCount}
          </span>
        )}
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            onFocus();
          }}
          className="text-[10px] font-bold text-amber-400 hover:text-white bg-slate-800 hover:bg-amber-500 hover:text-slate-950 px-2 py-1 rounded-lg transition-colors cursor-pointer"
        >
          Focus 🎯
        </button>
      </div>
    </div>
  );
}

/**
 * Focus Target Hero Card Component
 */
function FocusHeroCardNode({
  node,
  isSelectedInInspector,
  onSelect,
}: {
  node: OrgEmployeeNode;
  isSelectedInInspector: boolean;
  onSelect: () => void;
}) {
  return (
    <div
      onClick={onSelect}
      onMouseEnter={onSelect}
      className={`w-full p-4 rounded-3xl bg-gradient-to-r from-amber-500 to-amber-600 text-white border-2 border-amber-400 shadow-lg ring-4 ring-amber-300/60 cursor-pointer transition-all ${
        isSelectedInInspector ? 'scale-[1.02]' : ''
      }`}
    >
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-3.5 min-w-0">
          <div className="w-12 h-12 rounded-2xl bg-white text-amber-600 font-black text-lg flex items-center justify-center shrink-0 shadow-md">
            {node.name.charAt(0)}
          </div>
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <h4 className="font-extrabold text-sm text-white truncate">{node.name}</h4>
              <span className="text-[10px] font-black bg-white/20 text-white px-2 py-0.5 rounded-full border border-white/30 shrink-0">
                ⭐ Focus Target
              </span>
            </div>
            <p className="text-xs text-amber-100 font-bold truncate mt-0.5">
              {node.role_name || node.role_key || 'Employee'} • #{node.sap_id}
            </p>
          </div>
        </div>

        <div className="shrink-0 text-right pl-2">
          <span className="inline-block text-xs font-black bg-slate-950/80 text-amber-400 px-3 py-1 rounded-xl shadow-xs border border-amber-400/40">
            👥 {node.totalReportCount ?? node.reports?.length ?? 0} Staff
          </span>
        </div>
      </div>
    </div>
  );
}

/**
 * Direct Team Member Card Component
 */
function TeamMemberCardNode({
  node,
  isSelectedInInspector,
  onSelect,
  onFocus,
}: {
  node: OrgEmployeeNode;
  isSelectedInInspector: boolean;
  onSelect: () => void;
  onFocus: () => void;
}) {
  const reportCount = node.totalReportCount ?? node.reports?.length ?? 0;

  return (
    <div
      onClick={onSelect}
      onMouseEnter={onSelect}
      className={`p-3 rounded-2xl border transition-all cursor-pointer shadow-2xs flex items-center justify-between gap-2.5 ${
        isSelectedInInspector
          ? 'bg-amber-500 text-slate-950 border-amber-600 ring-2 ring-amber-400/60 shadow-xs'
          : 'bg-white hover:bg-amber-50/60 text-slate-900 border-slate-200 hover:border-amber-300'
      }`}
    >
      <div className="flex items-center gap-2.5 min-w-0">
        <div
          className={`w-9 h-9 rounded-xl font-bold flex items-center justify-center text-xs shrink-0 shadow-2xs ${
            isSelectedInInspector ? 'bg-slate-950 text-amber-400' : 'bg-slate-800 text-white'
          }`}
        >
          {node.name.charAt(0)}
        </div>
        <div className="min-w-0 flex-1">
          <h5 className="font-extrabold text-xs truncate">{node.name}</h5>
          <p
            className={`text-[10px] truncate font-medium ${
              isSelectedInInspector ? 'text-slate-900 font-bold' : 'text-slate-500'
            }`}
          >
            {node.role_name || node.role_key || 'Employee'}
          </p>
        </div>
      </div>

      <div className="flex items-center gap-1.5 shrink-0">
        {reportCount > 0 && (
          <span
            className={`text-[10px] font-extrabold px-2 py-0.5 rounded-full border ${
              isSelectedInInspector
                ? 'bg-slate-950 text-amber-400 border-slate-900'
                : 'bg-amber-100 text-amber-900 border-amber-200'
            }`}
          >
            👥 {reportCount}
          </span>
        )}
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            onFocus();
          }}
          className={`text-[10px] font-bold px-2 py-1 rounded-lg transition-colors cursor-pointer ${
            isSelectedInInspector
              ? 'bg-slate-950 text-amber-400 hover:bg-slate-900'
              : 'bg-slate-100 hover:bg-amber-500 hover:text-slate-950 text-slate-700'
          }`}
          title="Drill down hierarchy on this person"
        >
          Focus 🎯
        </button>
      </div>
    </div>
  );
}
