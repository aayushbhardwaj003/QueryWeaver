import React, { useMemo, useState } from 'react';
import {
  ArrowUpDown,
  BarChart3,
  Download,
  FileCode2,
  Search,
  Table as TableIcon,
} from 'lucide-react';
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { QueryResultPayload } from '../types/queryweaver';

interface ResultVisualizerProps {
  result: QueryResultPayload;
}

const CHART_COLORS = ['#6366f1', '#10b981', '#f59e0b', '#ec4899', '#06b6d4'];

function isDateLikeColumn(col: string, rows: Record<string, unknown>[]): boolean {
  const name = col.toLowerCase();
  if (name.includes('month') || name.includes('date') || name.includes('day') || name.includes('year')) {
    return true;
  }
  const sample = rows[0]?.[col];
  return typeof sample === 'string' && /^\d{4}-\d{2}/.test(sample);
}

export const ResultVisualizer: React.FC<ResultVisualizerProps> = ({ result }) => {
  const [view, setView] = useState<'chart' | 'table'>('chart');
  const [search, setSearch] = useState('');
  const [sortCol, setSortCol] = useState<string | null>(null);
  const [sortAsc, setSortAsc] = useState(true);

  const chartAnalysis = useMemo(() => {
    if (!result.rows.length || result.columns.length < 2) {
      return { canChart: false as const };
    }

    const numericCols = result.columns.filter((col) =>
      result.rows.some((r) => typeof r[col] === 'number' && !Number.isNaN(r[col]))
    );
    const nonNumericCols = result.columns.filter((col) => !numericCols.includes(col));

    if (!numericCols.length || !nonNumericCols.length) {
      return { canChart: false as const };
    }

    const xCol = nonNumericCols[0];
    const isLine = isDateLikeColumn(xCol, result.rows);

    // If there's a second categorical column (e.g. month + status + order_count), pivot for multi-series chart
    if (nonNumericCols.length >= 2) {
      const seriesCol = nonNumericCols[1];
      const valueCol = numericCols[0];
      const seriesKeys = Array.from(
        new Set(result.rows.map((r) => String(r[seriesCol] ?? 'Other')))
      ).slice(0, 5);

      const grouped = new Map<string, Record<string, unknown>>();
      for (const row of result.rows) {
        const xVal = String(row[xCol] ?? '').slice(0, 10);
        const sVal = String(row[seriesCol] ?? 'Other');
        const entry = grouped.get(xVal) ?? { [xCol]: xVal };
        entry[sVal] = Number(row[valueCol] ?? 0);
        grouped.set(xVal, entry);
      }

      return {
        canChart: true as const,
        type: isLine ? ('line' as const) : ('bar' as const),
        xCol,
        seriesKeys,
        data: Array.from(grouped.values()).slice(0, 40),
      };
    }

    const data = result.rows.slice(0, 25).map((r) => {
      const xRaw = String(r[xCol] ?? '');
      return {
        ...r,
        [xCol]: isLine ? xRaw.slice(0, 10) : xRaw.length > 22 ? `${xRaw.slice(0, 20)}…` : xRaw,
      };
    });

    return {
      canChart: true as const,
      type: isLine ? ('line' as const) : ('bar' as const),
      xCol,
      seriesKeys: numericCols.slice(0, 2),
      data,
    };
  }, [result]);

  const filteredSortedRows = useMemo(() => {
    let rows = result.rows;
    if (search.trim()) {
      const q = search.toLowerCase();
      rows = rows.filter((row) =>
        Object.values(row).some((val) => String(val ?? '').toLowerCase().includes(q))
      );
    }
    if (sortCol) {
      rows = [...rows].sort((a, b) => {
        const av = a[sortCol];
        const bv = b[sortCol];
        if (typeof av === 'number' && typeof bv === 'number') {
          return sortAsc ? av - bv : bv - av;
        }
        return sortAsc
          ? String(av ?? '').localeCompare(String(bv ?? ''))
          : String(bv ?? '').localeCompare(String(av ?? ''));
      });
    }
    return rows;
  }, [result.rows, search, sortCol, sortAsc]);

  const downloadCsv = () => {
    const header = result.columns.join(',');
    const lines = result.rows.map((r) =>
      result.columns
        .map((c) => {
          const val = String(r[c] ?? '');
          return val.includes(',') || val.includes('"') ? `"${val.replace(/"/g, '""')}"` : val;
        })
        .join(',')
    );
    const blob = new Blob([[header, ...lines].join('\n')], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `queryweaver-${result.thread_id}.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const downloadSql = () => {
    const blob = new Blob([result.final_sql], { type: 'application/sql;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `queryweaver-${result.thread_id}.sql`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const activeView = chartAnalysis.canChart ? view : 'table';

  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900 overflow-hidden">
      <div className="px-3.5 py-2.5 border-b border-slate-800 bg-slate-950/60 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1.5">
          {chartAnalysis.canChart && (
            <button
              onClick={() => setView('chart')}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md text-xs font-medium transition ${
                activeView === 'chart'
                  ? 'bg-indigo-500 text-white'
                  : 'bg-slate-800/80 text-slate-300 hover:bg-slate-800'
              }`}
            >
              <BarChart3 className="w-3.5 h-3.5" />
              Chart View
            </button>
          )}
          <button
            onClick={() => setView('table')}
            className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md text-xs font-medium transition ${
              activeView === 'table'
                ? 'bg-indigo-500 text-white'
                : 'bg-slate-800/80 text-slate-300 hover:bg-slate-800'
            }`}
          >
            <TableIcon className="w-3.5 h-3.5" />
            Table View ({result.row_count})
          </button>
        </div>

        <div className="flex items-center gap-2">
          {activeView === 'table' && (
            <div className="relative">
              <Search className="w-3 h-3 text-slate-500 absolute left-2.5 top-2" />
              <input
                type="text"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Filter rows..."
                className="pl-7 pr-2.5 py-1 rounded-md bg-slate-900 border border-slate-800 text-xs text-slate-200 placeholder-slate-500 focus:outline-none focus:border-indigo-500 w-36"
              />
            </div>
          )}
          <button
            onClick={downloadCsv}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md text-xs bg-slate-800 hover:bg-slate-700 text-slate-200 border border-slate-700 transition"
          >
            <Download className="w-3 h-3" />
            CSV
          </button>
          <button
            onClick={downloadSql}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md text-xs bg-slate-800 hover:bg-slate-700 text-slate-200 border border-slate-700 transition"
          >
            <FileCode2 className="w-3 h-3" />
            SQL
          </button>
        </div>
      </div>

      {activeView === 'chart' && chartAnalysis.canChart ? (
        <div className="p-4 h-72 w-full">
          <ResponsiveContainer width="100%" height="100%">
            {chartAnalysis.type === 'line' ? (
              <LineChart data={chartAnalysis.data} margin={{ top: 8, right: 16, left: 8, bottom: 8 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
                <XAxis dataKey={chartAnalysis.xCol} tick={{ fill: '#94a3b8', fontSize: 11 }} />
                <YAxis tick={{ fill: '#94a3b8', fontSize: 11 }} />
                <Tooltip
                  contentStyle={{
                    backgroundColor: '#0f172a',
                    borderColor: '#334155',
                    borderRadius: '8px',
                    fontSize: '12px',
                    color: '#f1f5f9',
                  }}
                />
                <Legend wrapperStyle={{ fontSize: '11px' }} />
                {chartAnalysis.seriesKeys.map((key, idx) => (
                  <Line
                    key={key}
                    type="monotone"
                    dataKey={key}
                    stroke={CHART_COLORS[idx % CHART_COLORS.length]}
                    strokeWidth={2}
                    dot={{ r: 2.5 }}
                  />
                ))}
              </LineChart>
            ) : (
              <BarChart data={chartAnalysis.data} margin={{ top: 8, right: 16, left: 8, bottom: 18 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
                <XAxis
                  dataKey={chartAnalysis.xCol}
                  tick={{ fill: '#94a3b8', fontSize: 11 }}
                  interval={0}
                  angle={-15}
                  textAnchor="end"
                />
                <YAxis tick={{ fill: '#94a3b8', fontSize: 11 }} />
                <Tooltip
                  contentStyle={{
                    backgroundColor: '#0f172a',
                    borderColor: '#334155',
                    borderRadius: '8px',
                    fontSize: '12px',
                    color: '#f1f5f9',
                  }}
                />
                <Legend wrapperStyle={{ fontSize: '11px' }} />
                {chartAnalysis.seriesKeys.map((key, idx) => (
                  <Bar
                    key={key}
                    dataKey={key}
                    fill={CHART_COLORS[idx % CHART_COLORS.length]}
                    radius={[4, 4, 0, 0]}
                  />
                ))}
              </BarChart>
            )}
          </ResponsiveContainer>
        </div>
      ) : (
        <div className="max-h-80 overflow-auto">
          <table className="w-full text-left border-collapse text-xs">
            <thead className="bg-slate-950 sticky top-0 z-10 border-b border-slate-800">
              <tr>
                {result.columns.map((col) => (
                  <th
                    key={col}
                    onClick={() => {
                      if (sortCol === col) {
                        setSortAsc(!sortAsc);
                      } else {
                        setSortCol(col);
                        setSortAsc(true);
                      }
                    }}
                    className="px-3 py-2 font-mono font-semibold text-slate-300 cursor-pointer hover:text-white select-none whitespace-nowrap"
                  >
                    <span className="inline-flex items-center gap-1">
                      {col}
                      <ArrowUpDown className="w-3 h-3 text-slate-500" />
                    </span>
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/60">
              {filteredSortedRows.map((row, idx) => (
                <tr key={idx} className="hover:bg-slate-800/40">
                  {result.columns.map((col) => {
                    const val = row[col];
                    return (
                      <td key={col} className="px-3 py-2 font-mono text-slate-300 whitespace-nowrap">
                        {typeof val === 'number'
                          ? val.toLocaleString(undefined, { maximumFractionDigits: 2 })
                          : String(val ?? '—')}
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
};
