export interface OpsMetrics {
  total_shipments: number;
  contacted: number;
  uncontacted?: number;
  in_progress?: number;
  pending_conversations?: number;
  resolved: number;
  rescued: number;
  rescued_booked?: number;
  delivered?: number | null;
  delivered_tracking_available?: boolean;
  rescue_rate_incl_escalated_pct?: number;
  rto: number;
  escalated: number;
  opted_out: number;
  rescued_pct: number;
  median_time_to_resolve_secs?: number;
  median_time_to_resolve_mins: number;
  estimated_rto_savings_inr: number;
  llm_total_cost_inr: number;
  whatsapp_est_cost_inr: number;
  cost_per_rescued_inr: number;
  llm_cost_per_rescued_inr: number;
  total_llm_tokens: number;
  by_reason_code: Record<string, number>;
  by_status: Record<string, number>;
}

export interface ShipmentSummary {
  id: string;
  awb: string;
  ndr_id: string;
  brand: string;
  item_name?: string;
  reason_code: string;
  courier_remark: string | null;
  attempt_no: number;
  payment_mode: string;
  cod_amount: number;
  customer_name: string;
  customer_phone_masked: string;
  city: string;
  pincode: string;
  resolution_status: string;
  final_action: string | null;
  language: string;
  is_contacted?: boolean;
  conversation_id: string | null;
  conversation_status: string | null;
  conversation_mode: "ai" | "human";
  reminder_sent?: boolean;
  opted_out: boolean;
  waiting_for_reply?: boolean;
  escalation_reason?: string | null;
  last_message_sender?: string | null;
  last_message_at?: string | null;
  updated_at: string | null;
}

export interface ChatMessage {
  id: string;
  sender: "agent" | "customer" | "human_ops" | "system";
  text: string;
  redacted_text?: string;
  language?: string | null;
  metadata?: Record<string, unknown>;
  created_at: string | null;
}

export interface TimelineItem {
  id: string;
  event_type: string;
  actor: string;
  summary: string;
  details: Record<string, unknown>;
  created_at: string | null;
}

export interface OutboxItem {
  idempotency_key: string;
  action_type: string;
  endpoint: string;
  status: string;
  attempts: number;
  last_http_status: number | null;
  created_at: string | null;
}

export interface BrandConfigItem {
  brand_name: string;
  tone: string;
  allowed_actions: string[];
  supported_languages: string[];
  support_contact: string;
  auto_outreach_enabled?: boolean;
}

export interface ShipmentDetail {
  shipment: {
    id: string;
    awb: string;
    ndr_id: string;
    brand: string;
    reason_code: string;
    courier_remark: string | null;
    attempt_no: number;
    attempted_at: string | null;
    payment_mode: string;
    cod_amount: number;
    customer_name: string;
    customer_phone: string;
    phone_masked: boolean;
    address: { line1: string; city: string; pincode: string };
    items: { sku?: string; name: string; qty?: number }[];
    resolution_status: string;
    final_action: string | null;
  };
  brand_config: Omit<BrandConfigItem, "brand_name"> | null;
  conversation: {
    id: string;
    status: string;
    mode: "ai" | "human";
    detected_language: string;
    opted_out: boolean;
    reminder_sent_at: string | null;
    pending_action: Record<string, unknown> | null;
    resolved_at: string | null;
    chat_token?: string;
  } | null;
  messages: ChatMessage[];
  timeline: TimelineItem[];
  tms_outbox: OutboxItem[];
}

export interface VoiceCallResponse {
  conversation_id: string;
  awb: string;
  language: string;
  voice_locale: string;
  script: string;
  customer_phone_masked: string;
}

export interface OpsUser {
  email: string;
  name: string;
  role: string;
  eval_hooks_enabled?: boolean;
}

export interface EvalReport {
  available?: boolean;
  model?: string;
  provider?: string;
  total_conversations?: number;
  passed?: number;
  accuracy_pct?: number;
  rescued_shipments?: number;
  pii_leaks?: number;
  promise_violations?: number;
  cost_per_rescued_shipment_inr?: number;
  llm_only_cost_per_rescued_inr?: number;
  by_language?: Record<string, { passed: number; total: number; accuracy_pct: number }>;
}

export type DeliverySlot = "morning" | "afternoon" | "evening";
