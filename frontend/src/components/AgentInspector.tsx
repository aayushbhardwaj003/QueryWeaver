import React, { useState } from 'react';
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Circle,
  Loader2,
  PauseCircle,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Zap,
} from 'lucide-react';
import { ExplainPlanMetrics, PipelineStep, SqlHistoryItem } from '../types/queryweaver';

interface AgentInspectorProps {
  steps: PipelineStep[];
  activeSql: string;
  sqlVerified: boolean;
  limitInjected: boolean;
  sqlHistory: SqlHistoryItem[];
  explainPlan: ExplainPlanMetrics | null;
  executionMs: number | null;
  retryCount: number;
  onOpenAdvisor: () => void;
}

function StepIcon({ status }: { status: PipelineStep['status'] }) {
  switch (status) {
    case 'completed':
      return <CheckCircle2 className="w-4 h-4 text-emerald-400 shrink-0" />;
    case 'running':
      return <Loader2 className="w-4 h-4 text-indigo-400 animate-spin shrink-0" />;
    case 'paused':
      return <PauseCircle className="w-4 h-4 text-amber-400 shrink-0" />;
    case 'retried':
      return <RefreshCw className="w-4 h-4 text-amber-400 shrink-0" />;
    case 'blocked':
    case 'error':
      return <ShieldAlert className="w-4 h-4 text-rose-400 shrink-0" />;
    default:
      return <Circle className="w-4 h-4 text-slate-600 shrink-0" />;
  }
}

export const AgentInspector: React.FC<AgentInspectorProps> = ({
  steps,
  activeSql,
  sqlVerified,
  limitInjected,
  sqlHistory,
  explainPlan,
  executionMs,
  retryCount,
  onOpenAdvisor,
}) => {
  const [showDiff, setShowDiff] = useState(false);

  const isSeqScan = explainPlan?.primary_scan === 'Seq Scan';

  return (
    <aside className="w-[380px] shrink-0 border-l border-slate-800 bg-slate-900 flex flex-col h-full overflow-y-auto p-4 space-y-5">
      {/* 1. Execution Pipeline */}
      <section>
        <div className="flex items-center justify-between mb-2.5">
          <h2 className="text-[11px] font-semibold uppercase tracking-wider text-slate-400 flex items-center gap-1.5">
            <Activity className="w-3.5 h-3.5 text-indigo-400" />
            Execution Pipeline
          </h2>
          {retryCount > 0 && (
            <span className="text-[10px] px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-300 border border-amber-500/30">
              {retryCount} Self-Correction{retryCount > 1 ? 's' : ''}
            </span>
          )}
        </div>
        <div className="rounded-xl border border-slate-800 bg-slate-950/70 divide-y divide-slate-800/60">
          {steps.map((step) => (
            <div key={step.node} className="px-3 py-2 flex items-start justify-between gap-2">
              <div className="flex items-start gap-2 min-w-0">
                <div className="mt-0.5">
                  <StepIcon status={step.status} />
                </div>
                <div className="min-w-0">
                  <div className="text-xs font-medium text-slate-200">{step.label}</div>
                  {step.detail && (
                    <div className="text-[11px] text-slate-400 truncate" title={step.detail}>
                      {step.detail}
                    </div>
                  )}
                </div>
              </div>
              {step.latency_ms !== undefined && (
                <span className="text-[10px] font-mono text-slate-500 shrink-0 mt-0.5">
                  {step.latency_ms} ms
                </span>
              )}
            </div>
          ))}
        </div>
      </section>

      {/* 2. Generated SQL & AST Shield */}
      <section>
        <div className="flex items-center justify-between mb-2">
          <h2 className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
            Generated SQL
          </h2>
          <div className="flex items-center gap-1.5">
            {limitInjected && (
              <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-slate-800 text-slate-300 border border-slate-700">
                LIMIT 500
              </span>
            )}
            {activeSql &&
              (sqlVerified ? (
                <span className="inline-flex items-center gap-1 text-[10px] font-semibold px-2 py-0.5 rounded bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">
                  <ShieldCheck className="w-3 h-3" />
                  READ-ONLY AST VERIFIED
                </span>
              ) : (
                <span className="inline-flex items-center gap-1 text-[10px] font-semibold px-2 py-0.5 rounded bg-rose-500/15 text-rose-300 border border-rose-500/30">
                  <ShieldAlert className="w-3 h-3" />
                  AST POLICY BLOCKED
                </span>
              ))}
          </div>
        </div>

        <pre className="rounded-xl border border-slate-800 bg-slate-950 p-3 text-[11px] font-mono text-indigo-200 overflow-x-auto whitespace-pre-wrap leading-relaxed min-h-[76px]">
          {activeSql || '-- Run a query to inspect AST-verified PostgreSQL SQL'}
        </pre>

        {sqlHistory.length > 1 && (
          <div className="mt-2 rounded-lg border border-slate-800 bg-slate-950/60">
            <button
              onClick={() => setShowDiff(!showDiff)}
              className="w-full px-3 py-1.5 flex items-center justify-between text-[11px] font-medium text-amber-300 hover:bg-slate-900 rounded-lg"
            >
              <span>Self-Correction SQL History ({sqlHistory.length} versions)</span>
              {showDiff ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
            </button>
            {showDiff && (
              <div className="px-3 pb-2.5 space-y-2 border-t border-slate-800/80 pt-2">
                {sqlHistory.map((item, idx) => (
                  <div key={idx}>
                    <div className="text-[10px] uppercase tracking-wider text-slate-400 mb-0.5">
                      {item.stage}
                    </div>
                    <pre className="text-[10px] font-mono text-slate-300 bg-slate-900 p-2 rounded border border-slate-800 overflow-x-auto whitespace-pre-wrap">
                      {item.sql}
                    </pre>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
      </section>

      {/* 3. EXPLAIN Plan Metrics */}
      <section>
        <h2 className="text-[11px] font-semibold uppercase tracking-wider text-slate-400 mb-2">
          EXPLAIN Plan Telemetry
        </h2>
        <div className="rounded-xl border border-slate-800 bg-slate-950/80 p-3.5 space-y-2.5">
          {!explainPlan ? (
            <p className="text-xs text-slate-500">Awaiting PostgreSQL planner telemetry...</p>
          ) : (
            <>
              <div className="flex items-center justify-between text-xs">
                <span className="text-slate-400">Primary Scan</span>
                <span
                  className={`inline-flex items-center gap-1 font-mono font-semibold px-2 py-0.5 rounded border text-[11px] ${
                    isSeqScan
                      ? 'bg-amber-400/15 text-amber-300 border-amber-400/30'
                      : 'bg-emerald-400/15 text-emerald-300 border-emerald-400/30'
                  }`}
                >
                  {isSeqScan && <AlertTriangle className="w-3 h-3" />}
                  {explainPlan.primary_scan}
                </span>
              </div>
              <div className="flex items-center justify-between text-xs">
                <span className="text-slate-400">Planner Cost</span>
                <span className="font-mono text-slate-200">{explainPlan.planner_cost.toFixed(2)}</span>
              </div>
              <div className="flex items-center justify-between text-xs">
                <span className="text-slate-400">Estimated Rows</span>
                <span className="font-mono text-slate-200">
                  {explainPlan.estimated_rows.toLocaleString()}
                </span>
              </div>
              <div className="flex items-center justify-between text-xs">
                <span className="text-slate-400">Execution Time</span>
                <span className="font-mono text-emerald-300">
                  {executionMs !== null ? `${executionMs} ms` : 'Pending'}
                </span>
              </div>
            </>
          )}

          <button
            onClick={onOpenAdvisor}
            className="w-full mt-2 inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded-lg text-xs font-medium bg-slate-800 hover:bg-slate-700 text-indigo-300 border border-slate-700 transition"
          >
            <Zap className="w-3.5 h-3.5" />
            Open Index Advisor
          </button>
        </div>
      </section>
    </aside>
  );
};
