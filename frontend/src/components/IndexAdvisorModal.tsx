import React, { useState } from 'react';
import { ArrowRight, CheckCircle2, Loader2, X, Zap } from 'lucide-react';
import { BenchmarkApplyResult, IndexRecommendation } from '../types/queryweaver';

interface IndexAdvisorModalProps {
  isOpen: boolean;
  recommendations: IndexRecommendation[];
  onClose: () => void;
  onBenchmarkApply: (id: number) => Promise<BenchmarkApplyResult>;
}

export const IndexAdvisorModal: React.FC<IndexAdvisorModalProps> = ({
  isOpen,
  recommendations,
  onClose,
  onBenchmarkApply,
}) => {
  const [applyingId, setApplyingId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  if (!isOpen) return null;

  const handleApply = async (id: number) => {
    setApplyingId(id);
    setError(null);
    try {
      await onBenchmarkApply(id);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setApplyingId(null);
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-slate-950/80 backdrop-blur-sm flex items-center justify-center p-4">
      <div className="w-full max-w-3xl rounded-2xl border border-slate-800 bg-slate-900 shadow-2xl overflow-hidden flex flex-col max-h-[85vh]">
        <div className="px-5 py-4 border-b border-slate-800 flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <div className="w-8 h-8 rounded-lg bg-indigo-500/20 border border-indigo-500/40 flex items-center justify-center">
              <Zap className="w-4 h-4 text-indigo-400" />
            </div>
            <div>
              <h2 className="text-sm font-semibold text-slate-100">
                Workload-Driven Index Advisor
              </h2>
              <p className="text-xs text-slate-400">
                Aggregated slow sequential scan predicates with live EXPLAIN ANALYZE benchmarking
              </p>
            </div>
          </div>
          <button
            onClick={onClose}
            className="p-1.5 rounded-lg text-slate-400 hover:text-white hover:bg-slate-800 transition"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="flex-1 overflow-y-auto p-5 space-y-3">
          {error && (
            <div className="p-3 rounded-lg bg-rose-950/40 border border-rose-500/40 text-xs text-rose-200">
              {error}
            </div>
          )}

          {recommendations.map((rec) => {
            const isApplied = rec.status === 'applied';
            const isApplying = applyingId === rec.id;

            return (
              <div
                key={rec.id}
                className="rounded-xl border border-slate-800 bg-slate-950/70 p-4 space-y-3"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className="text-xs font-mono font-semibold text-indigo-300">
                      ecommerce.{rec.table_name} ({rec.columns_list.join(', ')})
                    </span>
                    <span className="text-[11px] px-2 py-0.5 rounded bg-slate-900 border border-slate-800 text-slate-300">
                      {rec.affected_query_count} quer{rec.affected_query_count === 1 ? 'y' : 'ies'} · avg{' '}
                      {rec.avg_latency_ms} ms
                    </span>
                  </div>

                  {isApplied ? (
                    <span className="inline-flex items-center gap-1 text-xs font-semibold px-2.5 py-1 rounded-lg bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">
                      <CheckCircle2 className="w-3.5 h-3.5" />
                      Applied
                    </span>
                  ) : (
                    <button
                      onClick={() => handleApply(rec.id)}
                      disabled={isApplying}
                      className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-indigo-500 hover:bg-indigo-400 text-white disabled:opacity-50 transition"
                    >
                      {isApplying ? (
                        <>
                          <Loader2 className="w-3.5 h-3.5 animate-spin" />
                          Benchmarking...
                        </>
                      ) : (
                        <>
                          <Zap className="w-3.5 h-3.5" />
                          Benchmark &amp; Apply Index
                        </>
                      )}
                    </button>
                  )}
                </div>

                <pre className="text-[11px] font-mono text-slate-200 bg-slate-900 border border-slate-800 rounded-lg p-2.5 overflow-x-auto">
                  {rec.ddl_statement}
                </pre>

                {isApplied && rec.before_ms !== null && rec.after_ms !== null && (
                  <div className="flex flex-wrap items-center gap-3 text-xs bg-emerald-950/25 border border-emerald-500/30 rounded-lg px-3 py-2 text-emerald-200">
                    <span className="font-mono">
                      Before: <strong>{rec.before_ms} ms</strong> (Seq Scan)
                    </span>
                    <ArrowRight className="w-3.5 h-3.5 text-emerald-400" />
                    <span className="font-mono">
                      After: <strong>{rec.after_ms} ms</strong> (Index Scan)
                    </span>
                    <span className="ml-auto font-semibold text-emerald-300">
                      {rec.speedup_pct}% faster
                    </span>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
};
