import React, { useCallback, useEffect, useState } from 'react';
import { AgentInspector } from './components/AgentInspector';
import { IndexAdvisorModal } from './components/IndexAdvisorModal';
import { QueryWorkbench } from './components/QueryWorkbench';
import { SchemaSidebar } from './components/SchemaSidebar';
import { TopBar } from './components/TopBar';
import { useAgentStream } from './hooks/useAgentStream';
import {
  BenchmarkApplyResult,
  IndexRecommendation,
  SchemaOverview,
} from './types/queryweaver';

const API_BASE = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000';

export function App() {
  const [schema, setSchema] = useState<SchemaOverview | null>(null);
  const [llmProvider, setLlmProvider] = useState<string>('deterministic');
  const [recommendations, setRecommendations] = useState<IndexRecommendation[]>([]);
  const [isSyncing, setIsSyncing] = useState(false);
  const [advisorOpen, setAdvisorOpen] = useState(false);

  const fetchMetadata = useCallback(async () => {
    try {
      const [healthRes, schemaRes, advRes] = await Promise.all([
        fetch(`${API_BASE}/api/v1/health`),
        fetch(`${API_BASE}/api/v1/schema`),
        fetch(`${API_BASE}/api/v1/advisor/indexes`),
      ]);
      if (healthRes.ok) {
        const h = await healthRes.json();
        setLlmProvider(h.llm_provider || 'deterministic');
      }
      if (schemaRes.ok) {
        setSchema(await schemaRes.json());
      }
      if (advRes.ok) {
        const a = await advRes.json();
        setRecommendations(a.recommendations || []);
      }
    } catch {
      // Backend still starting up
    }
  }, []);

  useEffect(() => {
    fetchMetadata();
  }, [fetchMetadata]);

  const {
    messages,
    steps,
    activeSql,
    sqlVerified,
    limitInjected,
    sqlHistory,
    explainPlan,
    executionMs,
    retryCount,
    isStreaming,
    runQuery,
    resumeQuery,
  } = useAgentStream(fetchMetadata);

  const handleSyncSchema = async () => {
    setIsSyncing(true);
    try {
      const res = await fetch(`${API_BASE}/api/v1/schema/sync`, { method: 'POST' });
      if (res.ok) {
        setSchema(await res.json());
      }
    } finally {
      setIsSyncing(false);
    }
  };

  const handleBenchmarkApply = async (id: number): Promise<BenchmarkApplyResult> => {
    const res = await fetch(`${API_BASE}/api/v1/advisor/benchmark-apply`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ recommendation_id: id }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || `Failed to apply index (${res.status})`);
    }
    const result = (await res.json()) as BenchmarkApplyResult;
    await fetchMetadata();
    return result;
  };

  const pendingRecCount = recommendations.filter((r) => r.status === 'recommended').length;

  return (
    <div className="h-screen w-screen flex flex-col bg-slate-950 text-slate-100 overflow-hidden">
      <TopBar
        dbMode={schema?.mode || 'postgres'}
        llmProvider={llmProvider}
        recommendationCount={pendingRecCount}
        isSyncing={isSyncing}
        onSyncSchema={handleSyncSchema}
        onOpenAdvisor={() => setAdvisorOpen(true)}
      />

      <div className="flex-1 min-h-0 flex overflow-hidden">
        <SchemaSidebar
          schema={schema}
          onRunPrompt={runQuery}
          isStreaming={isStreaming}
        />

        <QueryWorkbench
          messages={messages}
          isStreaming={isStreaming}
          onRunQuery={runQuery}
          onResumeQuery={resumeQuery}
        />

        <AgentInspector
          steps={steps}
          activeSql={activeSql}
          sqlVerified={sqlVerified}
          limitInjected={limitInjected}
          sqlHistory={sqlHistory}
          explainPlan={explainPlan}
          executionMs={executionMs}
          retryCount={retryCount}
          onOpenAdvisor={() => setAdvisorOpen(true)}
        />
      </div>

      <IndexAdvisorModal
        isOpen={advisorOpen}
        recommendations={recommendations}
        onClose={() => setAdvisorOpen(false)}
        onBenchmarkApply={handleBenchmarkApply}
      />
    </div>
  );
}

export default App;
