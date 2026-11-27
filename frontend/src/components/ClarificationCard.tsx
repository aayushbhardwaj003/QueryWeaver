import React, { useState } from 'react';
import { AlertTriangle, CheckCircle2, HelpCircle, Send } from 'lucide-react';
import { ClarificationPrompt } from '../types/queryweaver';

interface ClarificationCardProps {
  clarification: ClarificationPrompt;
  isStreaming: boolean;
  onSubmitAnswer: (threadId: string, answer: string) => void;
}

export const ClarificationCard: React.FC<ClarificationCardProps> = ({
  clarification,
  isStreaming,
  onSubmitAnswer,
}) => {
  const [customText, setCustomText] = useState('');
  const isCostWarning = clarification.type === 'cost_warning';
  const isAnswered = Boolean(clarification.answered);

  const handleCustomSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!customText.trim() || isAnswered || isStreaming) return;
    onSubmitAnswer(clarification.thread_id, customText.trim());
    setCustomText('');
  };

  return (
    <div
      className={`rounded-xl border p-4 ${
        isCostWarning
          ? 'bg-amber-950/20 border-amber-500/40'
          : 'bg-indigo-950/25 border-indigo-500/40'
      }`}
    >
      <div className="flex items-start gap-2.5 mb-3">
        {isCostWarning ? (
          <AlertTriangle className="w-5 h-5 text-amber-400 shrink-0 mt-0.5" />
        ) : (
          <HelpCircle className="w-5 h-5 text-indigo-400 shrink-0 mt-0.5" />
        )}
        <div className="flex-1">
          <div className="flex items-center gap-2 mb-1">
            <span
              className={`text-xs font-semibold uppercase tracking-wider ${
                isCostWarning ? 'text-amber-300' : 'text-indigo-300'
              }`}
            >
              {isCostWarning ? 'Cost & Sequential Scan Gate' : 'Clarification Needed'}
            </span>
            <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-slate-900 text-slate-400 border border-slate-800">
              LangGraph Interrupt
            </span>
          </div>
          <p className="text-sm text-slate-100">{clarification.question}</p>
        </div>
      </div>

      {isAnswered ? (
        <div className="inline-flex items-center gap-1.5 text-xs px-3 py-1.5 rounded-lg bg-emerald-500/15 border border-emerald-500/30 text-emerald-300">
          <CheckCircle2 className="w-3.5 h-3.5" />
          <span>
            Resumed with: <strong>{clarification.answered}</strong>
          </span>
        </div>
      ) : (
        <div className="space-y-3">
          <div className="flex flex-wrap gap-2">
            {clarification.options.map((opt) => (
              <button
                key={opt}
                disabled={isStreaming}
                onClick={() => onSubmitAnswer(clarification.thread_id, opt)}
                className={`px-3 py-1.5 rounded-lg text-xs font-medium border transition disabled:opacity-50 ${
                  isCostWarning
                    ? 'bg-slate-900 hover:bg-amber-500/20 text-amber-200 border-amber-500/40'
                    : 'bg-slate-900 hover:bg-indigo-500/25 text-indigo-200 border-indigo-500/40'
                }`}
              >
                {opt}
              </button>
            ))}
          </div>

          <form onSubmit={handleCustomSubmit} className="flex gap-2">
            <input
              type="text"
              value={customText}
              onChange={(e) => setCustomText(e.target.value)}
              placeholder="Or type a custom clarification..."
              disabled={isStreaming}
              className="flex-1 bg-slate-950 border border-slate-800 rounded-lg px-3 py-1.5 text-xs text-slate-100 placeholder-slate-500 focus:outline-none focus:border-indigo-500"
            />
            <button
              type="submit"
              disabled={!customText.trim() || isStreaming}
              className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs font-medium bg-indigo-500 hover:bg-indigo-400 text-white disabled:opacity-40 transition"
            >
              <Send className="w-3 h-3" />
              Resume
            </button>
          </form>
        </div>
      )}
    </div>
  );
};
