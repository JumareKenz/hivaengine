// Mirrors services/ai/super_admin/app/schemas/*.py — kept hand-in-sync since this backend has no
// OpenAPI-to-TS generation step today.

export interface Paginated<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
  pages: number;
}

export interface Organization {
  id: string;
  name: string;
  slug: string;
  state_code: string;
  contact_email: string;
  is_active: boolean;
  max_chatbots: number;
  org_role: string;
  created_at: string;
  updated_at: string;
}

export interface OrgDetail extends Organization {
  chatbot_count: number;
  active_chatbot_count: number;
  conversation_count_30d: number;
  message_count_30d: number;
  api_key_count: number;
}

export interface OrgActivityRow {
  date: string;
  conversation_count: number;
  message_count: number;
  channel_breakdown: Record<string, number>;
}

export interface HiuTransaction {
  id: string;
  delta: number;
  balance_after: number;
  reason: string;
  scope: string | null;
  reference: string | null;
  created_at: string;
}

export interface OrgHiuDetail {
  org_id: string;
  balance: number;
  recent_transactions: HiuTransaction[];
}

export interface GeneratedApiKey {
  raw_key: string;
  prefix: string;
  message: string;
}

export interface ServiceStatus {
  name: string;
  display_name: string;
  port: number;
  systemd_unit: string;
  systemd_state: string;
  systemd_sub_state: string;
  http_healthy: boolean;
  http_status_code: number | null;
  memory_mb: number | null;
  cpu_percent: number | null;
  uptime_seconds: number | null;
  error: string | null;
}

export interface ServicesOverview {
  services: ServiceStatus[];
  all_healthy: boolean;
  healthy_count: number;
  total_count: number;
}

export interface OverviewStats {
  period_days: number;
  total_conversations: number;
  total_messages: number;
  total_organizations: number;
  active_organizations: number;
  total_chatbots: number;
  active_chatbots: number;
  avg_satisfaction: number | null;
  avg_response_time_ms: number | null;
  channel_breakdown: Record<string, number>;
  state_breakdown: Record<string, number>;
}

export interface DailyStats {
  date: string;
  conversation_count: number;
  message_count: number;
  unique_chatbots: number;
  avg_response_time_ms: number | null;
  channel_breakdown: Record<string, number>;
}

export interface TopQuery {
  content: string;
  count: number;
  avg_confidence: number | null;
}

export interface ResponseTimeStats {
  period_days: number;
  avg_retrieval_ms: number | null;
  avg_generation_ms: number | null;
  p50_total_ms: number | null;
  p95_total_ms: number | null;
  fast_responses_pct: number;
  slow_responses_pct: number;
}

export interface StateAnalytics {
  state_code: string;
  org_count: number;
  chatbot_count: number;
  conversation_count: number;
  message_count: number;
}

export interface BillingOverview {
  period_days: number;
  hius_sold: number;
  hius_consumed: number;
  revenue_usd: number;
  consumption_by_scope: Record<string, number>;
  estimated_cost_per_hiu: number;
  estimated_cost_usd: number;
  estimated_margin_usd: number;
  estimated_margin_pct: number | null;
}

export interface OrgBillingRow {
  org_id: string;
  org_name: string;
  hius_sold: number;
  hius_consumed: number;
  revenue_usd: number;
  estimated_cost_usd: number;
  estimated_margin_usd: number;
  current_balance: number;
}

export interface CapabilityOrgUsage {
  org_id: string;
  org_name: string;
  hius_consumed: number;
  estimated_spend_usd: number;
}

export interface CapabilityStats {
  scope: string;
  display_name: string;
  hius_consumed: number;
  estimated_spend_usd: number;
  distinct_orgs: number;
  top_orgs: CapabilityOrgUsage[];
}

export interface AnswerQualityStats {
  scored_message_count: number;
  total_message_count: number;
  avg_confidence_score: number | null;
  grounded_message_count: number;
  grounded_pct: number | null;
  satisfaction_ratings_collected: number;
  avg_satisfaction_rating: number | null;
  note: string;
}

export interface HivaAskStats {
  period_days: number;
  conversation_count: number;
  message_count: number;
  empty_response_count: number;
  empty_response_rate_pct: number | null;
  avg_response_chars: number | null;
  note: string;
}

export interface HealthCheckFinding {
  severity: string;
  service: string;
  title: string;
  message: string;
  created: boolean;
}

export interface HealthCheckResult {
  checked_at: string;
  findings: HealthCheckFinding[];
  healthy: boolean;
}

export interface AuditLogEntry {
  id: string;
  admin_id: string | null;
  admin_email: string;
  action: string;
  resource_type: string;
  resource_id: string | null;
  request_method: string;
  request_path: string;
  ip_address: string | null;
  old_value: Record<string, unknown> | null;
  new_value: Record<string, unknown> | null;
  success: boolean;
  error_message: string | null;
  created_at: string;
}

export interface Alert {
  id: string;
  severity: string;
  service: string;
  title: string;
  message: string;
  details: Record<string, unknown> | null;
  is_resolved: boolean;
  resolved_at: string | null;
  resolved_by_email: string | null;
  created_at: string;
}

export interface PlatformSetting {
  id: string;
  key: string;
  value: string;
  value_type: string;
  description: string | null;
  updated_by_email: string | null;
  updated_at: string;
}

export interface AdminProfile {
  id: string;
  email: string;
  name: string;
  is_root: boolean;
  last_login_at: string | null;
  created_at: string;
}
