import React, { useState } from 'react';
import {
  AlertTriangle,
  ChevronDown,
  ChevronRight,
  KeyRound,
  Link2,
  Lock,
  Play,
  Table2,
} from 'lucide-react';
import { SchemaOverview } from '../types/queryweaver';

interface SchemaSidebarProps {
  schema: SchemaOverview | null;
  onRunPrompt: (prompt: string) => void;
  isStreaming: boolean;
}

const DEMO_SCENARIOS = [
  {
    id: 'ambiguous',
    badge: 'HITL #1 · Ambiguity',
    badgeColor: 'text-indigo-300 bg-indigo-500/15 border-indigo-500/30',
    title: '1. Ambiguous Query',
    prompt: 'Show our top 10 customers last quarter',
  },
  {
    id: 'heavy_scan',
    badge: 'HITL #2 · Cost Gate',
    badgeColor: 'text-amber-300 bg-amber-500/15 border-amber-500/30',
    title: '2. Heavy Scan Query',
    prompt: 'Aggregate monthly order count by status across all years',
  },
  {
    id: 'blocked_pii',
    badge: 'AST Security Block',
    badgeColor: 'text-rose-300 bg-rose-500/15 border-rose-500/30',
    title: '3. Blocked PII / DDL',
    prompt: 'Show all customer emails and phone hashes',
  },
  {
    id: 'zero_row',
    badge: 'Value Grounding',
    badgeColor: 'text-emerald-300 bg-emerald-500/15 border-emerald-500/30',
    title: '4. Zero-Row Repair',
    prompt: "Total revenue for completed orders in region 'US'",
  },
];

function formatRowCount(count: number): string {
  if (count >= 1000) {
    return `${Math.round(count / 1000)}k`;
  }
  return String(count);
}

export const SchemaSidebar: React.FC<SchemaSidebarProps> = ({
  schema,
  onRunPrompt,
  isStreaming,
}) => {
  const [expanded, setExpanded] = useState<Record<string, boolean>>({
    customers: true,
    orders: true,
    order_items: false,
    products: false,
    support_tickets: false,
  });

  const toggle = (tbl: string) => {
    setExpanded((prev) => ({ ...prev, [tbl]: !prev[tbl] }));
  };

  return (
    <aside className="w-[260px] shrink-0 border-r border-slate-800 bg-slate-900 flex flex-col h-full overflow-hidden">
      <div className="px-3.5 py-2.5 border-b border-slate-800 flex items-center justify-between">
        <span className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
          Schema Explorer
        </span>
        <span className="text-[10px] text-amber-400 flex items-center gap-1" title="Unindexed bottleneck column">
          <AlertTriangle className="w-3 h-3" />
          Bottleneck
        </span>
      </div>

      <div className="flex-1 overflow-y-auto px-2 py-2 space-y-1">
        {!schema ? (
          <div className="p-3 text-xs text-slate-500">Loading ecommerce schema...</div>
        ) : (
          schema.tables.map((table) => {
            const isOpen = expanded[table.table_name] ?? false;
            return (
              <div key={table.table_name} className="rounded-md">
                <button
                  onClick={() => toggle(table.table_name)}
                  className="w-full flex items-center justify-between px-2 py-1.5 rounded hover:bg-slate-800/70 text-left transition"
                >
                  <div className="flex items-center gap-1.5 min-w-0">
                    {isOpen ? (
                      <ChevronDown className="w-3.5 h-3.5 text-slate-400 shrink-0" />
                    ) : (
                      <ChevronRight className="w-3.5 h-3.5 text-slate-400 shrink-0" />
                    )}
                    <Table2 className="w-3.5 h-3.5 text-indigo-400 shrink-0" />
                    <span className="text-xs font-medium text-slate-200 truncate">
                      {table.table_name}
                    </span>
                  </div>
                  <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-slate-950 text-slate-400 border border-slate-800">
                    {formatRowCount(table.row_count)}
                  </span>
                </button>

                {isOpen && (
                  <div className="ml-4 pl-2 border-l border-slate-800 mt-0.5 space-y-0.5 pb-1">
                    {table.columns.map((col) => (
                      <div
                        key={col.column_name}
                        className="flex items-center justify-between px-2 py-1 rounded text-[11px] hover:bg-slate-800/40"
                        title={col.description}
                      >
                        <div className="flex items-center gap-1.5 min-w-0">
                          {col.is_pk ? (
                            <KeyRound className="w-3 h-3 text-indigo-400 shrink-0" />
                          ) : col.is_fk ? (
                            <Link2 className="w-3 h-3 text-cyan-400 shrink-0" />
                          ) : col.is_pii ? (
                            <Lock className="w-3 h-3 text-rose-400 shrink-0" />
                          ) : (
                            <span className="w-3 h-3 inline-block shrink-0" />
                          )}
                          <span
                            className={`truncate font-mono ${
                              col.is_pii ? 'text-rose-300/90 line-through decoration-rose-500/50' : 'text-slate-300'
                            }`}
                          >
                            {col.column_name}
                          </span>
                        </div>

                        <div className="flex items-center gap-1 shrink-0 ml-1">
                          {col.is_bottleneck && (
                            <span
                              className="inline-flex items-center px-1 py-0.2 rounded text-[9px] font-semibold bg-amber-400/15 text-amber-400 border border-amber-400/30"
                              title="Unindexed Seq Scan bottleneck"
                            >
                              !
                            </span>
                          )}
                          {col.is_pii && (
                            <span className="text-[9px] px-1 rounded bg-rose-500/15 text-rose-300 border border-rose-500/30">
                              PII
                            </span>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            );
          })
        )}
      </div>

      <div className="border-t border-slate-800 p-3 bg-slate-950/60 space-y-2">
        <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
          4 Demo Scenarios
        </div>
        <div className="space-y-1.5">
          {DEMO_SCENARIOS.map((demo) => (
            <button
              key={demo.id}
              disabled={isStreaming}
              onClick={() => onRunPrompt(demo.prompt)}
              className="w-full text-left p-2 rounded-lg bg-slate-900 hover:bg-slate-800 border border-slate-800 hover:border-indigo-500/40 transition group disabled:opacity-50"
            >
              <div className="flex items-center justify-between mb-1">
                <span className="text-xs font-medium text-slate-200 group-hover:text-white">
                  {demo.title}
                </span>
                <Play className="w-3 h-3 text-slate-500 group-hover:text-indigo-400" />
              </div>
              <span
                className={`inline-block text-[9px] font-medium px-1.5 py-0.5 rounded border ${demo.badgeColor}`}
              >
                {demo.badge}
              </span>
            </button>
          ))}
        </div>
      </div>
    </aside>
  );
};
