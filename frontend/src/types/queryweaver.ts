export interface SchemaColumn {
  column_name: string;
  data_type: string;
  is_pk: boolean;
  is_fk: boolean;
  fk_target: string | null;
  is_indexed: boolean;
  is_bottleneck: boolean;
  is_pii: boolean;
  description: string;
  sample_values: string[];
}

export interface SchemaTable {
  table_name: string;
  row_count: number;
  columns: SchemaColumn[];
}

export interface SchemaOverview {
  schema_name: string;
  mode: string;
  tables: SchemaTable[];
}

export interface ExplainPlanMetrics {
  planner_cost: number;
  estimated_rows: number;
  max_seq_scan_rows: number;
  seq_scan_tables: string[];
  scan_types: string[];
  primary_scan: string;
}

export interface PipelineStep {
  node: string;
  label: string;
  status: 'pending' | 'running' | 'completed' | 'paused' | 'retried' | 'blocked' | 'error';
  latency_ms?: number;
  detail?: string;
}

export interface SqlHistoryItem {
  stage: string;
  sql: string;
}

export interface ClarificationPrompt {
  thread_id: string;
  type: 'ambiguity' | 'cost_warning';
  question: string;
  options: string[];
  explain_plan?: ExplainPlanMetrics;
  answered?: string;
}

export interface QueryResultPayload {
  thread_id: string;
  final_sql: string;
  sql_history: SqlHistoryItem[];
  columns: string[];
  rows: Record<string, unknown>[];
  row_count: number;
  execution_ms: number;
  explain_plan: ExplainPlanMetrics;
  retry_count: number;
}

export interface WorkbenchMessage {
  id: string;
  role: 'user' | 'assistant' | 'system';
  text: string;
  clarification?: ClarificationPrompt;
  result?: QueryResultPayload;
  error?: string;
  selfCorrectionNote?: string;
  timestamp: string;
}

export interface IndexRecommendation {
  id: number;
  table_name: string;
  columns_list: string[];
  ddl_statement: string;
  affected_query_count: number;
  avg_latency_ms: number;
  status: 'recommended' | 'applied';
  before_ms: number | null;
  after_ms: number | null;
  speedup_pct: number | null;
  sample_sql: string | null;
}

export interface BenchmarkApplyResult {
  id: number;
  ddl_statement: string;
  before_ms: number;
  after_ms: number;
  speedup_pct: number;
  plan_change: string;
}
