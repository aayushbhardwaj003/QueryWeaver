import React, { useEffect, useRef, useState } from 'react';
import { Bot, RefreshCw, Send, ShieldAlert, Sparkles, User } from 'lucide-react';
import { WorkbenchMessage } from '../types/queryweaver';
import { ClarificationCard } from './ClarificationCard';
import { ResultVisualizer } from './ResultVisualizer';

interface QueryWorkbenchProps {
  messages: WorkbenchMessage[];
  isStreaming: boolean;
  onRunQuery: (question: string) => void;
  onResumeQuery: (threadId: string, answer: string) => void;
}

export const QueryWorkbench: React.FC<QueryWorkbenchProps> = ({
  messages,
  isStreaming,
  onRunQuery,
  onResumeQuery,
}) => {
  const [input, setInput] = useState('');
  const bottomRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages, isStreaming]);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!input.trim() || isStreaming) return;
    onRunQuery(input);
    setInput('');
  };

  return (
    <main className="flex-1 min-w-0 bg-slate-950 flex flex-col h-full overflow-hidden">
      <div className="flex-1 overflow-y-auto p-5 space-y-5">
        {messages.length === 0 ? (
          <div className="h-full flex flex-col items-center justify-center text-center max-w-xl mx-auto">
            <div className="w-12 h-12 rounded-2xl bg-indigo-500/15 border border-indigo-500/30 flex items-center justify-center mb-4">
              <Sparkles className="w-6 h-6 text-indigo-400" />
            </div>
            <h1 className="text-lg font-semibold text-slate-100 mb-2">
              Ask any analytics question over <span className="text-indigo-400 font-mono">ecommerce</span>
            </h1>
            <p className="text-sm text-slate-400 leading-relaxed mb-5">
              QueryWeaver links relevant foreign keys, pauses for ambiguous metrics or heavy sequential scans,
              validates every query via SQLGlot AST guardrails, self-corrects zero-row filters, and recommends
              indexes from live workload telemetry.
            </p>
            <div className="grid grid-cols-2 gap-2.5 w-full text-left text-xs">
              <div className="p-3 rounded-lg bg-slate-900 border border-slate-800 text-slate-300">
                <strong className="text-indigo-300 block mb-0.5">Mid-Execution HITL</strong>
                Suspends LangGraph state in PostgreSQL checkpoints before running ambiguous or 120k-row scans.
              </div>
              <div className="p-3 rounded-lg bg-slate-900 border border-slate-800 text-slate-300">
                <strong className="text-emerald-300 block mb-0.5">AST + Role Sandbox</strong>
                Blocks DML/DDL and PII (`email`, `phone_hash`) while executing on `qw_readonly` with 5s timeout.
              </div>
            </div>
          </div>
        ) : (
          messages.map((msg) => (
            <div key={msg.id} className="space-y-2.5">
              {msg.role === 'user' ? (
                <div className="flex items-start gap-3">
                  <div className="w-7 h-7 rounded-lg bg-slate-800 border border-slate-700 flex items-center justify-center shrink-0 mt-0.5">
                    <User className="w-4 h-4 text-slate-300" />
                  </div>
                  <div className="bg-slate-900 border border-slate-800 rounded-xl px-4 py-2.5 text-sm text-slate-100">
                    {msg.text}
                  </div>
                </div>
              ) : (
                <div className="flex items-start gap-3">
                  <div className="w-7 h-7 rounded-lg bg-indigo-500/20 border border-indigo-500/40 flex items-center justify-center shrink-0 mt-0.5">
                    <Bot className="w-4 h-4 text-indigo-400" />
                  </div>
                  <div className="flex-1 min-w-0 space-y-3">
                    {msg.clarification ? (
                      <ClarificationCard
                        clarification={msg.clarification}
                        isStreaming={isStreaming}
                        onSubmitAnswer={onResumeQuery}
                      />
                    ) : msg.error ? (
                      <div className="rounded-xl border border-rose-500/40 bg-rose-950/25 p-4">
                        <div className="flex items-center gap-2 text-rose-300 font-semibold text-xs uppercase tracking-wider mb-1">
                          <ShieldAlert className="w-4 h-4" />
                          Security / Execution Guardrail Triggered
                        </div>
                        <p className="text-sm text-rose-100 font-mono">{msg.error}</p>
                      </div>
                    ) : (
                      <>
                        <div className="flex flex-wrap items-center gap-2 text-xs text-slate-300">
                          <span>{msg.text}</span>
                          {msg.selfCorrectionNote && (
                            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-emerald-500/15 text-emerald-300 border border-emerald-500/30 text-[11px]">
                              <RefreshCw className="w-3 h-3" />
                              {msg.selfCorrectionNote}
                            </span>
                          )}
                        </div>
                        {msg.result && <ResultVisualizer result={msg.result} />}
                      </>
                    )}
                  </div>
                </div>
              )}
            </div>
          ))
        )}

        {isStreaming && (
          <div className="flex items-center gap-2 text-xs text-indigo-300 pl-10">
            <span className="w-2 h-2 rounded-full bg-indigo-400 animate-ping" />
            Running LangGraph SQL verification pipeline...
          </div>
        )}
        <div ref={bottomRef} />
      </div>

      <form
        onSubmit={handleSubmit}
        className="p-4 border-t border-slate-800 bg-slate-900/80 shrink-0"
      >
        <div className="flex gap-2.5">
          <input
            type="text"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            placeholder="Ask a question about your data (or pick a Demo Scenario on the left)..."
            disabled={isStreaming}
            className="flex-1 bg-slate-950 border border-slate-800 rounded-xl px-4 py-2.5 text-sm text-slate-100 placeholder-slate-500 focus:outline-none focus:border-indigo-500"
          />
          <button
            type="submit"
            disabled={!input.trim() || isStreaming}
            className="inline-flex items-center gap-1.5 px-4 py-2.5 rounded-xl text-sm font-medium bg-indigo-500 hover:bg-indigo-400 text-white shadow-sm shadow-indigo-500/20 disabled:opacity-40 transition"
          >
            <Send className="w-4 h-4" />
            Run
          </button>
        </div>
      </form>
    </main>
  );
};
