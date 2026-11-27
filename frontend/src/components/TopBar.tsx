import React from 'react';
import { Database, RefreshCw, Sparkles, Zap } from 'lucide-react';

interface TopBarProps {
  dbMode: string;
  llmProvider: string;
  recommendationCount: number;
  isSyncing: boolean;
  onSyncSchema: () => void;
  onOpenAdvisor: () => void;
}

export const TopBar: React.FC<TopBarProps> = ({
  dbMode,
  llmProvider,
  recommendationCount,
  isSyncing,
  onSyncSchema,
  onOpenAdvisor,
}) => {
  return (
    <header className="h-14 shrink-0 border-b border-slate-800 bg-slate-900/95 px-4 flex items-center justify-between">
      <div className="flex items-center gap-3">
        <div className="flex items-center gap-2">
          <div className="w-8 h-8 rounded-lg bg-indigo-500/20 border border-indigo-500/40 flex items-center justify-center text-indigo-400 font-bold text-xs tracking-wider">
            QW
          </div>
          <div>
            <div className="flex items-center gap-2">
              <span className="font-semibold text-slate-100 text-sm tracking-tight">QueryWeaver</span>
              <span className="text-[10px] uppercase tracking-wider px-1.5 py-0.5 rounded bg-indigo-500/15 text-indigo-300 border border-indigo-500/30">
                LangGraph HITL
              </span>
            </div>
            <p className="text-[11px] text-slate-400 leading-none">
              Stateful Self-Correcting Text-to-SQL Workbench
            </p>
          </div>
        </div>

        <div className="hidden md:flex items-center gap-2 ml-4 pl-4 border-l border-slate-800">
          <span className="inline-flex items-center gap-1.5 text-xs px-2.5 py-1 rounded-md bg-slate-950 border border-slate-800 text-slate-300">
            <Database className="w-3.5 h-3.5 text-emerald-400" />
            <span>
              DB: <strong className="text-slate-100">ecommerce</strong> (
              {dbMode === 'postgres' ? 'PostgreSQL 16 + pgvector' : 'Local Analytical Mirror'})
            </span>
          </span>
          <span className="inline-flex items-center gap-1 text-[11px] px-2 py-1 rounded-md bg-slate-950 border border-slate-800 text-slate-400">
            <Sparkles className="w-3 h-3 text-indigo-400" />
            LLM: {llmProvider}
          </span>
        </div>
      </div>

      <div className="flex items-center gap-2.5">
        <button
          onClick={onSyncSchema}
          disabled={isSyncing}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs font-medium bg-slate-800 hover:bg-slate-700 text-slate-200 border border-slate-700 transition disabled:opacity-50"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${isSyncing ? 'animate-spin text-indigo-400' : ''}`} />
          {isSyncing ? 'Syncing...' : 'Sync Schema'}
        </button>

        <button
          onClick={onOpenAdvisor}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs font-medium bg-indigo-500 hover:bg-indigo-400 text-white shadow-sm shadow-indigo-500/20 transition"
        >
          <Zap className="w-3.5 h-3.5" />
          <span>Index Advisor</span>
          {recommendationCount > 0 && (
            <span className="ml-0.5 px-1.5 py-0.2 rounded-full text-[10px] font-bold bg-amber-400 text-slate-950">
              {recommendationCount}
            </span>
          )}
        </button>
      </div>
    </header>
  );
};
