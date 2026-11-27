import { useCallback, useRef, useState } from 'react';
import {
  ClarificationPrompt,
  ExplainPlanMetrics,
  PipelineStep,
  QueryResultPayload,
  SqlHistoryItem,
  WorkbenchMessage,
} from '../types/queryweaver';

const API_BASE = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000';

const INITIAL_PIPELINE: PipelineStep[] = [
  { node: 'schema_linker', label: '1. Schema Linker', status: 'pending' },
  { node: 'ambiguity_gate', label: '2. Ambiguity Gate', status: 'pending' },
  { node: 'sql_generator', label: '3. SQL Generator', status: 'pending' },
  { node: 'ast_guardrail', label: '4. SQLGlot AST Check', status: 'pending' },
  { node: 'cost_and_plan_gate', label: '5. EXPLAIN Cost Gate', status: 'pending' },
  { node: 'safe_executor', label: '6. Safe Executor', status: 'pending' },
  { node: 'workload_logger', label: '7. Workload Logger', status: 'pending' },
];

export function useAgentStream(onQueryComplete?: () => void) {
  const [messages, setMessages] = useState<WorkbenchMessage[]>([]);
  const [steps, setSteps] = useState<PipelineStep[]>(INITIAL_PIPELINE);
  const [activeSql, setActiveSql] = useState<string>('');
  const [sqlVerified, setSqlVerified] = useState<boolean>(false);
  const [limitInjected, setLimitInjected] = useState<boolean>(false);
  const [sqlHistory, setSqlHistory] = useState<SqlHistoryItem[]>([]);
  const [explainPlan, setExplainPlan] = useState<ExplainPlanMetrics | null>(null);
  const [executionMs, setExecutionMs] = useState<number | null>(null);
  const [isStreaming, setIsStreaming] = useState<boolean>(false);
  const [retryCount, setRetryCount] = useState<number>(0);

  const abortRef = useRef<AbortController | null>(null);

  const resetInspector = useCallback(() => {
    setSteps(
      INITIAL_PIPELINE.map((s, idx) => ({
        ...s,
        status: idx === 0 ? 'running' : 'pending',
        latency_ms: undefined,
        detail: undefined,
      }))
    );
    setActiveSql('');
    setSqlVerified(false);
    setLimitInjected(false);
    setSqlHistory([]);
    setExplainPlan(null);
    setExecutionMs(null);
    setRetryCount(0);
  }, []);

  const updateStep = useCallback(
    (
      nodeName: string,
      status: PipelineStep['status'],
      latency_ms?: number,
      detail?: string
    ) => {
      setSteps((prev) => {
        const exists = prev.some((s) => s.node === nodeName);
        if (!exists && nodeName === 'self_corrector') {
          const idx = prev.findIndex((s) => s.node === 'safe_executor');
          const inserted: PipelineStep = {
            node: 'self_corrector',
            label: 'Self-Corrector',
            status,
            latency_ms,
            detail,
          };
          const next = [...prev];
          next.splice(idx + 1, 0, inserted);
          return next;
        }
        return prev.map((s) =>
          s.node === nodeName
            ? { ...s, status, latency_ms: latency_ms ?? s.latency_ms, detail: detail ?? s.detail }
            : s
        );
      });
    },
    []
  );

  const consumeSSE = useCallback(
    async (response: Response) => {
      if (!response.ok || !response.body) {
        throw new Error(`HTTP ${response.status}: Failed to connect to QueryWeaver stream`);
      }

      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });

        const frames = buffer.split('\n\n');
        buffer = frames.pop() ?? '';

        for (const frame of frames) {
          if (!frame.trim()) continue;
          let eventName = 'message';
          const dataLines: string[] = [];

          for (const line of frame.split('\n')) {
            if (line.startsWith('event:')) {
              eventName = line.slice(6).trim();
            } else if (line.startsWith('data:')) {
              dataLines.push(line.slice(5).trim());
            }
          }

          if (!dataLines.length) continue;
          const payload = JSON.parse(dataLines.join('\n'));

          if (eventName === 'node_update') {
            const step = payload.step || {};
            updateStep(
              payload.node,
              (step.status as PipelineStep['status']) || 'completed',
              step.latency_ms,
              step.detail
            );
          } else if (eventName === 'sql_ready') {
            setActiveSql(payload.sql || '');
            setSqlVerified(Boolean(payload.ast_verified));
            setLimitInjected(Boolean(payload.limit_injected));
          } else if (eventName === 'explain_metrics') {
            setExplainPlan(payload.explain_plan);
          } else if (eventName === 'self_correction') {
            setRetryCount(payload.retry_count || 1);
            setActiveSql(payload.repaired_sql || '');
            setSqlHistory(payload.sql_history || []);
            updateStep('self_corrector', 'retried', undefined, payload.detail);
          } else if (eventName === 'clarification_required') {
            const clar: ClarificationPrompt = {
              thread_id: payload.thread_id,
              type: payload.type,
              question: payload.question,
              options: payload.options || [],
              explain_plan: payload.explain_plan,
            };
            if (payload.explain_plan) {
              setExplainPlan(payload.explain_plan);
            }
            const pausedNode =
              payload.type === 'cost_warning' ? 'cost_and_plan_gate' : 'ambiguity_gate';
            updateStep(pausedNode, 'paused', undefined, 'Awaiting user input...');
            setMessages((prev) => [
              ...prev,
              {
                id: `${Date.now()}-clar`,
                role: 'assistant',
                text: payload.question,
                clarification: clar,
                timestamp: new Date().toLocaleTimeString(),
              },
            ]);
          } else if (eventName === 'query_result') {
            const res = payload as QueryResultPayload;
            setActiveSql(res.final_sql);
            setSqlHistory(res.sql_history || []);
            setExplainPlan(res.explain_plan);
            setExecutionMs(res.execution_ms);
            setRetryCount(res.retry_count || 0);
            setSqlVerified(true);

            setMessages((prev) => [
              ...prev,
              {
                id: `${Date.now()}-res`,
                role: 'assistant',
                text: `Executed verified query returning ${res.row_count} row${res.row_count === 1 ? '' : 's'} in ${res.execution_ms} ms.`,
                result: res,
                selfCorrectionNote:
                  res.retry_count > 0
                    ? `Self-corrected automatically (${res.retry_count} retry) via grounded distinct value lookup.`
                    : undefined,
                timestamp: new Date().toLocaleTimeString(),
              },
            ]);
            onQueryComplete?.();
          } else if (eventName === 'error') {
            if (payload.sql) {
              setActiveSql(payload.sql);
              setSqlVerified(false);
            }
            setMessages((prev) => [
              ...prev,
              {
                id: `${Date.now()}-err`,
                role: 'assistant',
                text: 'Execution halted by QueryWeaver security guardrail or runtime gate.',
                error: payload.message || 'Unknown error',
                timestamp: new Date().toLocaleTimeString(),
              },
            ]);
            onQueryComplete?.();
          }
        }
      }
    },
    [onQueryComplete, updateStep]
  );

  const runQuery = useCallback(
    async (question: string) => {
      const trimmed = question.trim();
      if (!trimmed || isStreaming) return;

      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;

      const threadId = `qw-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
      resetInspector();
      setIsStreaming(true);

      setMessages((prev) => [
        ...prev,
        {
          id: `${Date.now()}-user`,
          role: 'user',
          text: trimmed,
          timestamp: new Date().toLocaleTimeString(),
        },
      ]);

      try {
        const res = await fetch(`${API_BASE}/api/v1/query/stream`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ question: trimmed, thread_id: threadId }),
          signal: controller.signal,
        });
        await consumeSSE(res);
      } catch (err) {
        if ((err as Error).name !== 'AbortError') {
          setMessages((prev) => [
            ...prev,
            {
              id: `${Date.now()}-neterr`,
              role: 'assistant',
              text: 'Stream interrupted.',
              error: (err as Error).message,
              timestamp: new Date().toLocaleTimeString(),
            },
          ]);
        }
      } finally {
        setIsStreaming(false);
      }
    },
    [consumeSSE, isStreaming, resetInspector]
  );

  const resumeQuery = useCallback(
    async (threadId: string, answer: string) => {
      const trimmed = answer.trim();
      if (!trimmed || isStreaming) return;

      setMessages((prev) =>
        prev.map((m) =>
          m.clarification && m.clarification.thread_id === threadId && !m.clarification.answered
            ? { ...m, clarification: { ...m.clarification, answered: trimmed } }
            : m
        )
      );

      setIsStreaming(true);
      try {
        const res = await fetch(`${API_BASE}/api/v1/query/resume`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ thread_id: threadId, answer: trimmed }),
        });
        await consumeSSE(res);
      } catch (err) {
        setMessages((prev) => [
          ...prev,
          {
            id: `${Date.now()}-resumeerr`,
            role: 'assistant',
            text: 'Resume failed.',
            error: (err as Error).message,
            timestamp: new Date().toLocaleTimeString(),
          },
        ]);
      } finally {
        setIsStreaming(false);
      }
    },
    [consumeSSE, isStreaming]
  );

  return {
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
  };
}
