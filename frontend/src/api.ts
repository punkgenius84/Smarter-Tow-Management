export class ApiError extends Error {
  status: number;
  code?: string;
  retryAfterSeconds: number;
  requestId?: string;

  constructor(message: string, status: number, code?: string, retryAfterSeconds = 0, requestId?: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.retryAfterSeconds = retryAfterSeconds;
    this.requestId = requestId;
  }
}

async function request<T>(path: string, options: {
  method?: string;
  body?: unknown;
  csrf?: string;
} = {}): Promise<T> {
  const headers = new Headers();
  if (options.body !== undefined) headers.set("Content-Type", "application/json");
  if (options.csrf) headers.set("X-CSRF-Token", options.csrf);
  const response = await fetch(`/api/v1${path}`, {
    method: options.method ?? "GET",
    credentials: "include",
    headers,
    body: options.body === undefined ? undefined : JSON.stringify(options.body)
  });
  if (response.status === 204) return undefined as T;
  const payload = await response.json().catch(() => ({})) as Record<string, unknown>;
  if (!response.ok) {
    const detail = payload.detail ?? (Array.isArray(payload.problems) ? payload.problems.join("; ") : `Request failed (${response.status})`);
    const retryAfter = Number(response.headers.get("Retry-After") ?? 0);
    const requestId = response.headers.get("X-Request-ID") ?? undefined;
    // On a server error, show the reference so support can find the matching log lines.
    const message = response.status >= 500 && requestId ? `${String(detail)} Reference: ${requestId}.` : String(detail);
    throw new ApiError(message, response.status, typeof payload.code === "string" ? payload.code : undefined, Number.isFinite(retryAfter) ? Math.max(0, Math.ceil(retryAfter)) : 0, requestId);
  }
  return payload as T;
}

export type DownloadedFile = { filename: string; blob: Blob };

/** A POST that answers with a file (for example a zip) instead of JSON. */
async function download(path: string, body: unknown, csrf: string, fallbackName: string): Promise<DownloadedFile> {
  const response = await fetch(`/api/v1${path}`, {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
    body: JSON.stringify(body)
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({})) as Record<string, unknown>;
    const retryAfter = Number(response.headers.get("Retry-After") ?? 0);
    const requestId = response.headers.get("X-Request-ID") ?? undefined;
    const detail = String(payload.detail ?? `Request failed (${response.status})`);
    throw new ApiError(response.status >= 500 && requestId ? `${detail} Reference: ${requestId}.` : detail, response.status, typeof payload.code === "string" ? payload.code : undefined, Number.isFinite(retryAfter) ? Math.max(0, Math.ceil(retryAfter)) : 0, requestId);
  }
  const named = /filename="([^"]+)"/.exec(response.headers.get("Content-Disposition") ?? "")?.[1];
  return { filename: named ?? fallbackName, blob: await response.blob() };
}

export type User = { user_id: string; email: string; email_verified?: boolean; csrf_token: string };
export type Company = { company_id: string; membership_id: string; name: string; timezone: string };
export type MfaStatus = { enrolled: boolean; recovery_codes_left: number; session_verified: boolean };
export type Job = {
  id: string; number: number; version: number; source: string; service_type: string;
  status: string; held_from_status?: string | null; tow_authority?: string | null; urgency: string | null; customer_id?: string | null; billing_customer_id?: string | null; pickup_address: string; pickup_notes: string | null;
  destination_address: string | null; destination_notes: string | null; created_at: string;
  /** Map points, as decimal strings; null until the address is looked up. */
  pickup_lat?: string | null; pickup_lng?: string | null; destination_lat?: string | null; destination_lng?: string | null;
  /** When the call was received; earlier than created_at for a back-entered paper call. */
  received_at?: string; paper_ref?: string | null;
};
export type LocateResult = { job: Job; located: string[]; not_found: string[]; geocoder_label: string | null };
export type StorageRate = { daily_rate_minor: number | null };
/** A tow request from the company's website form. Unconfirmed until a dispatcher calls back. */
export type WebRequest = {
  id: string; status: "new" | "accepted" | "dismissed"; lead: "service" | "quote" | "shop";
  customer_name: string; phone: string; email: string | null;
  pickup_address: string; pickup_lat: string | null; pickup_lng: string | null; destination_address: string | null;
  service: string | null; service_label: string | null; vehicle: string | null; problem: string | null; when_needed: string | null;
  site_origin: string | null; received_at: string; reviewed_at: string | null; job_id: string | null; dismiss_reason: string | null;
};
export type WebIntake = { enabled: boolean; key_hint: string | null; alert_email: string | null; updated_at: string | null };
export type Branding = { company_id: string; name: string; phone: string | null; email: string | null; address: string | null; website: string | null; logo_sha256: string | null };
export type JobVehicle = {
  id: string; job_id: string; vin: string | null; model_year: number | null; make: string | null; model: string | null;
  color: string | null; plate: string | null; plate_state: string | null; drivable: boolean | null; keys_present: boolean | null;
  condition_notes: string | null; vehicle_class: string | null; weight_lbs: number | null; low_clearance: boolean | null;
};
export type CustomerHistoryRow = {
  job_id: string; job_number: number; received_at: string; service_type: string; status: string;
  tow_authority: string | null; pickup_address: string; roles: string[]; invoiced_on: string | null;
  total_minor: number | null; paid_minor: number | null; balance_minor: number | null; payment_status: string | null;
};
export type CustomerHistory = { customer_id: string; display_name: string; shows_money: boolean; can_print_statement?: boolean; owed_minor: number | null; jobs: CustomerHistoryRow[]; imported_calls?: ImportedCall[] };
export type RouteOption = { token: string; miles: string; minutes: number; summary: string; differs_from_quote: boolean };
export type RouteOptions = { provider_label: string; quoted_miles: string | null; options: RouteOption[] };
export type RouteStatus = {
  job_id: string; routing_available: boolean; provider_label: string | null; quoted_miles: string | null;
  routed_miles: string | null; routed_by: string | null; needs_approval: boolean;
};
export type Customer = { id: string; customer_type: string; display_name: string; created_at: string };
export type Contact = { id: string; customer_id: string; kind: "phone" | "email"; value: string; label: string | null; sms_consent: boolean; created_at: string };
export type ImportMapping = Record<string, number | null | undefined>;
export type ImportFile = { filename: string; content_base64: string };
export type ImportRead = { file_kind: string; headers: string[]; row_count: number; sample: string[][]; suggested: ImportMapping; fields: { field: string; label: string }[] };
export type ImportPlanRow = { row: number; name: string; customer_type: string | null; phones: string[]; email: string | null; action: "create" | "exists" | "repeat" | "skip"; problems: string[] };
export type ImportCounts = { create: number; exists: number; repeat: number; skip: number };
export type ImportPreview = { file_sha256: string; plan_sha256: string; counts: ImportCounts; rows: ImportPlanRow[]; shown: number; total: number };
export type ImportResult = { created: number; counts: ImportCounts };
export type CallPlanRow = {
  row: number; call_date: string | null; call_ref: string | null; customer: string | null; customer_action: "matched" | "new" | "none";
  phone: string | null; customer_type: string; service: string | null; pickup: string | null; destination: string | null; vehicle: string | null;
  plate: string | null; vin: string | null; truck: string | null; driver: string | null; reason: string | null; status: string | null;
  total_minor: number | null; paid_minor: number | null; action: "create" | "exists" | "repeat" | "skip"; problems: string[]; notes: string[];
};
export type CallImportCounts = ImportCounts & { new_customers: number };
export type CallImportPreview = { file_sha256: string; plan_sha256: string; counts: CallImportCounts; rows: CallPlanRow[]; shown: number; total: number };
export type CallImportResult = { created: number; customers_created: number; counts: CallImportCounts };
export type ImportedCall = {
  id: string; source_system: string; call_ref: string | null; call_date: string; service: string | null; pickup: string | null; destination: string | null;
  vehicle: string | null; plate: string | null; truck: string | null; driver: string | null; reason: string | null; status: string | null;
  total_minor: number | null; paid_minor: number | null;
};
export type JobEvent = { id: string; seq: number; event_type: string; from_status: string | null; to_status: string | null; actor_user_id: string | null; occurred_at: string; reported_at: string | null; payload: Record<string, unknown> };
export type Driver = { id: string; membership_id: string; display_name: string; duty_status: string; phone?: string | null; license_class?: string | null; license_expires_on?: string | null; can_operate_light: boolean; can_operate_medium: boolean; can_operate_heavy: boolean };
export type JobAssignment = { id: string; job_id: string; driver_id: string; truck_id: string; state: string; queue_position: number | null };
export type Truck = {
  id: string; unit_number: string; truck_class: string; body_type: string; status: string;
  has_winch?: boolean; has_dollies?: boolean; has_go_jacks?: boolean; low_clearance_capable?: boolean;
  max_tow_weight_lbs?: number | null; plate?: string | null; vin?: string | null;
};
export type TruckInput = {
  unit_number: string; truck_class: string; body_type: string; has_winch: boolean; has_dollies: boolean;
  has_go_jacks: boolean; low_clearance_capable: boolean; max_tow_weight_lbs: number | null; plate: string | null; vin: string | null;
  allow_unverified_vin?: boolean;
};
export type ImpoundVehicle = {
  vin: string | null; model_year: number | null; make: string | null; model: string | null; color: string | null;
  plate: string | null; plate_state: string | null; drivable: boolean | null; keys_present: boolean | null; condition_notes: string | null;
};
export type ImpoundRow = {
  id: string; job_id: string; job_number: number; vehicle: ImpoundVehicle; location: string; intake_at: string;
  days_held: number; active_holds: number; released_at: string | null;
};
export type ImpoundHold = {
  id: string; hold_kind: string | null; reason: string | null; requested_by: string | null; reference: string | null;
  placed_by: string; placed_at: string; active: boolean; lifted_at: string | null; lifted_by: string | null; lift_reason: string | null;
};
export type ImpoundEventRow = { id: string; kind: string; details: Record<string, unknown>; by: string; at: string };
export type JobParty = {
  id: string; role: string; name: string; address_line1: string | null; address_line2: string | null; city: string | null;
  state: string | null; postal_code: string | null; phone: string | null; email: string | null; source: string;
  has_mailing_address: boolean; recorded_by: string; recorded_at: string; changed: boolean;
};
export type PartyInput = {
  role: string; name: string; source: string; address_line1?: string | null; address_line2?: string | null; city?: string | null;
  state?: string | null; postal_code?: string | null; phone?: string | null; email?: string | null;
};
export type ImpoundStorage = { daily_rate_minor: number; days: number; total_minor: number };
export type ImpoundDetail = {
  id: string; job_id: string; job_number: number | null; vehicle: ImpoundVehicle; intake_location: string; location: string;
  condition_notes: string | null; keys_present: boolean | null; intake_by: string; intake_at: string; days_held: number;
  released_at: string | null; released: Record<string, unknown> | null; holds: ImpoundHold[]; events: ImpoundEventRow[];
  parties: JobParty[]; can_manage: boolean; can_release: boolean;
  /** The tow bill: not_invoiced, unpaid, partial or paid; the amount only with payments.view. */
  bill_status?: string; bill_balance_minor?: number | null;
  /** The owner's daily rate × days stored (kept as it was at release); null with no rate or without payments.view. */
  storage?: ImpoundStorage | null;
};
export type IntakeInput = { location: string; condition_notes?: string | null; keys_present?: boolean | null };
export type HoldInput = { kind: string; reason: string; requested_by?: string | null; reference?: string | null };
export type ReleaseInput = { released_to_name: string; released_to_role: string; id_checked: boolean; note?: string | null; unpaid_acknowledged?: boolean };
export type ChecklistItem = { item: string; label: string };
export type InspectableTruck = {
  id: string; unit_number: string; truck_class: string; body_type: string; status: string;
  open_defects: number; out_of_service_defects: number;
};
export type InspectionAnswer = { item: string; ok: boolean; note?: string; severity?: "minor" | "out_of_service" };
export type InspectionInput = { kind: "pre_trip" | "post_trip"; items: InspectionAnswer[]; odometer?: number | null; notes?: string | null };
export type InspectionResult = { inspection_id: string; defects: number; truck_status: string };
export type TruckDefectRow = {
  id: string; inspection_id: string | null; item: string | null; description: string; severity: string;
  reported_by: string; created_at: string; resolved_at: string | null; resolved_by: string | null; resolution_note: string | null;
};
export type MaintenanceRow = {
  id: string; performed_on: string; work: string; odometer: number | null; vendor: string | null; cost_minor: number | null;
  notes: string | null; next_due_on: string | null; next_due_odometer: number | null; recorded_by: string; created_at: string;
};
export type MaintenanceInput = {
  performed_on: string; work: string; odometer?: number | null; vendor?: string | null; cost_minor?: number | null;
  notes?: string | null; next_due_on?: string | null; next_due_odometer?: number | null;
};
export type TruckDocumentRow = {
  id: string; kind: string; reference: string; label: string | null; expires_on: string; current: boolean; recorded_by: string; created_at: string;
};
export type TruckDocumentInput = { kind: "insurance" | "registration" | "other"; reference: string; expires_on: string; label?: string | null };
export type InspectionRow = {
  id: string; kind: string; odometer: number | null; items: InspectionAnswer[]; notes: string | null; inspected_by: string; created_at: string;
};
export type TruckUpkeep = {
  truck: Truck; inspections: InspectionRow[]; defects: TruckDefectRow[]; maintenance: MaintenanceRow[]; documents: TruckDocumentRow[];
};
export type FleetReminder = {
  kind: string; subject: string; truck_id: string | null; driver_id: string | null; detail: string; due_on: string | null; overdue: boolean;
};
export type DriverUpdate = {
  phone?: string | null; license_class?: string | null; license_expires_on?: string | null;
  can_operate_light?: boolean; can_operate_medium?: boolean; can_operate_heavy?: boolean; reason: string;
};
export type DriverInput = {
  membership_id: string; phone?: string | null; license_class: string | null; license_expires_on: string | null;
  can_operate_light: boolean; can_operate_medium: boolean; can_operate_heavy: boolean;
};
export type Member = {
  membership_id: string; user_id: string; display_name: string; email: string; status: string; roles: string[]; driver_id: string | null;
};
export type CompanyRole = { key: string; name: string; description: string | null };
export type Approver = { user_id: string; display_name: string; has_pin: boolean };
export type DiscountRequest = { percent: string; reason: string; approval: { approver_user_id: string; pin: string } };
export type ReportMethod = "phone" | "radio" | "in_person";
export type RateSheet = { name: string; title: string; schedule_key: string; service_types: string[]; notes: string };
export type Attachment = {
  id: string; job_id: string; kind: "photo" | "signature"; content_type: string; byte_size: number; sha256: string;
  caption: string | null; job_status: string; signer_name: string | null; uploaded_by_user_id: string; created_at: string;
};
export type AttachmentInput = { kind: "photo" | "signature"; content_type: string; data_base64: string; caption?: string | null; signer_name?: string | null };
export type LiveLocation = {
  driver_id: string; display_name: string; job_id: string; job_number: number; job_status: string;
  latitude: number; longitude: number; accuracy_m: number | null; recorded_at: string; received_at: string;
};
export type Invite = { id: string; email: string; display_name: string; role: string; created_at: string; expires_at: string };
export type CreatedInvite = Invite & { token: string };
export type InvitePreview = { company_name: string; email: string; display_name: string; role: string; expires_at: string; existing_account: boolean };
export type Snapshot = { id: string; job_id: string; document_type: string; total_minor: number; currency: string };
export type PricingLine = { code: string; amount_minor: number; explain?: string };
export type PricingDocument = Snapshot & {
  source_snapshot_id: string | null; created_at: string;
  payload?: { lines?: PricingLine[]; totals?: { subtotal_minor?: number; adjustments_minor?: number; total_minor?: number } };
};
export type Measurement = {
  id: string; job_id: string; kind: string; value: string; provider: string | null; source: string | null;
  on_behalf_reason: string | null; recorded_by_user_id: string | null; recorded_at: string; reported_at: string | null;
  reported_by_user_id: string | null; report_method: string | null; supersedes_id: string | null; correction_reason: string | null;
};
export type OdometerStage = "loaded" | "at_dest";
export type DriverReportKind = "winch_feet" | "skates_dollies";
export type RateRule = {
  id: string; charge_code?: string; computation: string; mode?: string; description?: string;
  amount?: string | null; rate?: string | null; quantity_key?: string | null; included_qty?: string | null;
  tiers?: { up_to: string | null; rate: string }[]; basis_points?: number | null; targets?: string[];
  applies_when?: Record<string, unknown>;
};
export type RateSchedule = {
  id: string; schedule_key: string; version: number; layer: string; currency: string; service_types: string[];
  effective_from: string; status: string; definition: { rules?: RateRule[]; time_windows?: unknown[] } & Record<string, unknown>;
  content_sha256: string; created_at: string; published_at: string | null;
};
export type ScheduleRevision = {
  schedule_key: string; rule_id: string; effective_from: string; reason: string;
  amount?: string; rate?: string; included_qty?: string;
};
export type InvoiceRequest = {
  expected_version: number; idempotency_key: string; miles_source?: "odometer" | "routing_estimate"; discount?: DiscountRequest;
};

async function preAuthPost<T>(path: string, body: unknown, preAuth: string): Promise<T> {
  const response = await fetch(`/api/v1${path}`, {
    method: "POST", credentials: "include",
    headers: { "Content-Type": "application/json", "X-Pre-Auth-CSRF": preAuth },
    body: JSON.stringify(body)
  });
  const payload = await response.json().catch(() => ({})) as Record<string, unknown>;
  if (!response.ok) {
    const retryAfter = Number(response.headers.get("Retry-After") ?? 0);
    throw new ApiError(String(payload.detail ?? `Request failed (${response.status})`), response.status, typeof payload.code === "string" ? payload.code : undefined, Number.isFinite(retryAfter) ? Math.max(0, Math.ceil(retryAfter)) : 0);
  }
  return payload as T;
}

/**
 * A password reset or email verification link (`/reset-password#token=...`,
 * `/verify-email#token=...`). The token sits after `#`, so it never reaches a server log.
 */
export type AccountLink = { kind: "reset" | "verify"; token: string };
export function accountLinkFromLocation(pathname: string, hash: string): AccountLink | null {
  const match = /^#token=([A-Za-z0-9_-]{20,200})$/.exec(hash);
  if (!match) return null;
  const path = pathname.replace(/\/+$/, "");
  if (path === "/reset-password") return { kind: "reset", token: match[1] };
  if (path === "/verify-email") return { kind: "verify", token: match[1] };
  return null;
}

/** The invite token from a link like `https://host/#invite=<token>` (kept out of server logs). */
export function inviteTokenFromHash(hash: string): string | null {
  const match = /^#invite=([A-Za-z0-9_-]{40,64})$/.exec(hash);
  return match ? match[1] : null;
}

export type NoticeEvent = {
  id: string; kind: "mailed" | "delivered" | "returned" | "cancelled" | "note"; happened_on: string | null;
  tracking_number: string | null; note: string | null; recorded_by: string; recorded_at: string;
};
export type NoticeRow = {
  id: string; kind: "notice" | "letter"; method: string; subject: string; reference: string | null;
  status: "prepared" | "mailed" | "delivered" | "returned" | "cancelled";
  recipient: { party_id: string; role: string; name: string; address_line1: string; address_line2: string | null; city: string; state: string; postal_code: string };
  mailed_on: string | null; tracking_number: string | null; prepared_by: string; prepared_at: string; events: NoticeEvent[];
};
export type JobNotices = { job_id: string; notices: NoticeRow[]; can_manage: boolean };
export type NoticeInput = { party_id: string; kind: string; method: string; subject: string; reference: string | null; idempotency_key: string };
export type NoticeEventInput = { kind: string; happened_on: string | null; tracking_number: string | null; note: string | null; idempotency_key: string };

export type PaymentEntry = {
  id: string;
  kind: "payment" | "refund" | "void";
  amount_minor: number;
  method: string | null;
  reference: string | null;
  payer_name: string | null;
  received_on: string;
  note: string | null;
  voids_id: string | null;
  voided: boolean;
  voided_reason: string | null;
  recorded_by: string;
  recorded_at: string;
};
export type JobPayments = {
  job_id: string;
  invoice_id: string | null;
  total_minor: number;
  paid_minor: number;
  refunded_minor: number;
  balance_minor: number;
  status: "unpaid" | "partial" | "paid" | "not_invoiced";
  entries: PaymentEntry[];
  can_record: boolean;
  can_adjust: boolean;
};
export type MoneyInput = {
  amount: string;
  method: string;
  reference: string | null;
  payer_name: string | null;
  received_on: string | null;
  note: string | null;
  idempotency_key: string;
};
export type ReceivableRow = {
  job_id: string;
  job_number: number;
  invoice_id: string;
  /** Who the invoice is billed to: the billing customer, or the job's customer. */
  customer_id?: string | null;
  customer: string | null;
  issued_on: string;
  days_outstanding: number;
  bucket: "0_30" | "31_60" | "61_90" | "over_90";
  total_minor: number;
  paid_minor: number;
  balance_minor: number;
  status: string;
};
export type Receivables = {
  as_of: string;
  rows: ReceivableRow[];
  bucket_totals_minor: Record<string, number>;
  total_outstanding_minor: number;
};

export type CompanyReport = {
  start: string; end: string;
  calls: { total: number; completed: number; cancelled: number; unable_to_service: number; open: number; by_service: Record<string, number> };
  money: { invoiced_minor: number; invoice_count: number; paid_minor: number; refunded_minor: number; collected_minor: number; outstanding_now_minor: number };
  drivers: { driver_id: string; name: string; completed_calls: number; invoiced_minor: number; uninvoiced_calls: number }[];
  days: { date: string; calls: number; invoiced_minor: number; collected_minor: number }[];
};

export type CustomerStatement = {
  customer_id: string; display_name: string; customer_type: string;
  contacts: { kind: string; value: string }[];
  as_of: string;
  rows: {
    job_id: string; job_number: number; invoice_id: string; issued_on: string; days_outstanding: number;
    bucket: string; vehicle: string | null; total_minor: number; paid_minor: number; balance_minor: number;
  }[];
  bucket_totals_minor: Record<string, number>;
  total_due_minor: number;
};

export const api = {
  preAuthCsrf: () => request<{ csrf_token: string }>("/auth/csrf"),
  loginWithPreAuth: async (email: string, password: string, token: string) => {
    const response = await fetch("/api/v1/auth/login", {
      method: "POST", credentials: "include",
      headers: { "Content-Type": "application/json", "X-Pre-Auth-CSRF": token },
      body: JSON.stringify({ email, password })
    });
    const payload = await response.json().catch(() => ({})) as Record<string, unknown>;
    if (!response.ok) {
      const retryAfter = Number(response.headers.get("Retry-After") ?? 0);
      throw new ApiError(String(payload.detail ?? "Sign in failed."), response.status, typeof payload.code === "string" ? payload.code : undefined, Number.isFinite(retryAfter) ? Math.max(0, Math.ceil(retryAfter)) : 0);
    }
    return payload as { csrf_token: string; user_id: string; email: string; mfa_required: boolean };
  },
  me: () => request<User>("/auth/me"),
  requestPasswordReset: (email: string, preAuth: string) =>
    preAuthPost<{ detail: string }>("/auth/password-reset/request", { email }, preAuth),
  completePasswordReset: (token: string, newPassword: string, preAuth: string) =>
    preAuthPost<{ detail: string }>("/auth/password-reset/complete", { token, new_password: newPassword }, preAuth),
  verifyEmail: (token: string, preAuth: string) => preAuthPost<{ detail: string }>("/auth/email/verify", { token }, preAuth),
  requestEmailVerification: (csrf: string) => request<{ detail: string }>("/auth/email/verify-request", { method: "POST", csrf }),
  companies: () => request<Company[]>("/auth/companies"),
  myPermissions: (companyId: string) => request<{ permissions: string[] }>(`/companies/${companyId}/me/permissions`),
  branding: (companyId: string) => request<Branding>(`/companies/${companyId}/branding`),
  updateBranding: (companyId: string, csrf: string, changes: Partial<Record<"phone" | "email" | "address" | "website", string | null>>) =>
    request<Branding>(`/companies/${companyId}/branding`, { method: "PATCH", body: { changes }, csrf }),
  setLogo: (companyId: string, csrf: string, contentType: string, dataBase64: string) =>
    request<Branding>(`/companies/${companyId}/branding/logo`, { method: "PUT", body: { content_type: contentType, data_base64: dataBase64 }, csrf }),
  removeLogo: (companyId: string, csrf: string) => request<Branding>(`/companies/${companyId}/branding/logo`, { method: "DELETE", csrf }),
  storageRate: (companyId: string) => request<StorageRate>(`/companies/${companyId}/storage-rate`),
  setStorageRate: (companyId: string, csrf: string, dailyRate: string | null) =>
    request<StorageRate>(`/companies/${companyId}/storage-rate`, { method: "PUT", body: { daily_rate: dailyRate }, csrf }),
  webRequests: (companyId: string, status: WebRequest["status"] = "new", queue?: "dispatch" | "quote") =>
    request<WebRequest[]>(`/companies/${companyId}/web-requests?status=${status}${queue ? `&queue=${queue}` : ""}`),
  dismissWebRequest: (companyId: string, csrf: string, requestId: string, reason: string) =>
    request<WebRequest>(`/companies/${companyId}/web-requests/${requestId}/dismiss`, { method: "POST", body: { reason }, csrf }),
  acceptWebRequest: (companyId: string, csrf: string, requestId: string, jobId: string) =>
    request<WebRequest>(`/companies/${companyId}/web-requests/${requestId}/accept`, { method: "POST", body: { job_id: jobId }, csrf }),
  webIntake: (companyId: string) => request<WebIntake>(`/companies/${companyId}/web-intake`),
  createWebIntakeKey: (companyId: string, csrf: string) =>
    request<WebIntake & { key: string }>(`/companies/${companyId}/web-intake/key`, { method: "POST", csrf }),
  removeWebIntakeKey: (companyId: string, csrf: string) =>
    request<WebIntake>(`/companies/${companyId}/web-intake/key/remove`, { method: "POST", csrf }),
  setWebIntakeAlertEmail: (companyId: string, csrf: string, email: string | null) =>
    request<WebIntake>(`/companies/${companyId}/web-intake/alert-email`, { method: "PUT", body: { email }, csrf }),
  renameCompany: (companyId: string, csrf: string, name: string) =>
    request<{ company_id: string; name: string; timezone: string }>(`/companies/${companyId}/profile`, { method: "PATCH", body: { name }, csrf }),
  mfaStatus: (csrf: string) => request<MfaStatus>("/auth/mfa", { csrf }),
  verifyMfa: (csrf: string, body: { code?: string; recovery_code?: string }) =>
    request<{ csrf_token: string; user_id: string; email: string }>("/auth/mfa/verify", { method: "POST", body, csrf }),
  beginMfa: (csrf: string, current_password: string) =>
    request<{ secret: string; otpauth_uri: string }>("/auth/mfa/totp/setup", { method: "POST", body: { current_password }, csrf }),
  confirmMfa: (csrf: string, code: string) =>
    request<{ recovery_codes: string[] }>("/auth/mfa/totp/confirm", { method: "POST", body: { code }, csrf }),
  regenerateRecoveryCodes: (csrf: string, code: string) =>
    request<{ recovery_codes: string[] }>("/auth/mfa/recovery-codes", { method: "POST", body: { code }, csrf }),
  disableMfa: (csrf: string, current_password: string, code: string) =>
    request<void>("/auth/mfa/totp/disable", { method: "POST", body: { current_password, code }, csrf }),
  logout: (csrf: string) => request<void>("/auth/logout", { method: "POST", csrf }),
  jobs: (companyId: string) => request<Job[]>(`/companies/${companyId}/jobs?limit=200`),
  customers: (companyId: string, search?: string) => request<Customer[]>(`/companies/${companyId}/customers?limit=200${search ? `&search=${encodeURIComponent(search)}` : ""}`),
  createCustomer: (companyId: string, csrf: string, body: {
    customer_type: string; display_name: string;
    contacts: { kind: "phone" | "email"; value: string; label?: string; sms_consent?: boolean }[];
  }, idempotencyKey: string) => request<Customer>(`/companies/${companyId}/customers`, { method: "POST", body: { ...body, idempotency_key: idempotencyKey }, csrf }),
  importRead: (companyId: string, csrf: string, file: ImportFile) =>
    request<ImportRead>(`/companies/${companyId}/customers/import/read`, { method: "POST", body: file, csrf }),
  importPreview: (companyId: string, csrf: string, file: ImportFile, mapping: ImportMapping) =>
    request<ImportPreview>(`/companies/${companyId}/customers/import/preview`, { method: "POST", body: { ...file, mapping }, csrf }),
  callImportRead: (companyId: string, csrf: string, file: ImportFile) =>
    request<ImportRead>(`/companies/${companyId}/calls/import/read`, { method: "POST", body: file, csrf }),
  callImportPreview: (companyId: string, csrf: string, file: ImportFile, mapping: ImportMapping, source: string) =>
    request<CallImportPreview>(`/companies/${companyId}/calls/import/preview`, { method: "POST", body: { ...file, mapping, source }, csrf }),
  importCalls: (companyId: string, csrf: string, file: ImportFile, mapping: ImportMapping, fileSha256: string, planSha256: string, source: string) =>
    request<CallImportResult>(`/companies/${companyId}/calls/import`, { method: "POST", body: { ...file, mapping, source, file_sha256: fileSha256, plan_sha256: planSha256 }, csrf }),
  importCustomers: (companyId: string, csrf: string, file: ImportFile, mapping: ImportMapping, fileSha256: string, planSha256: string) =>
    request<ImportResult>(`/companies/${companyId}/customers/import`, { method: "POST", body: { ...file, mapping, file_sha256: fileSha256, plan_sha256: planSha256 }, csrf }),
  customerHistory: (companyId: string, customerId: string) => request<CustomerHistory>(`/companies/${companyId}/customers/${customerId}/history`),
  contacts: (companyId: string, customerId: string) => request<Contact[]>(`/companies/${companyId}/customers/${customerId}/contacts`),
  history: (companyId: string, jobId: string) => request<JobEvent[]>(`/companies/${companyId}/jobs/${jobId}/history`),
  addNote: (companyId: string, csrf: string, jobId: string, note: string, idempotencyKey: string) =>
    request<JobEvent>(`/companies/${companyId}/jobs/${jobId}/notes`, { method: "POST", body: { note, idempotency_key: idempotencyKey }, csrf }),
  job: (companyId: string, jobId: string) => request<Job>(`/companies/${companyId}/jobs/${jobId}`),
  updateJob: (companyId: string, csrf: string, jobId: string, expectedVersion: number, changes: Record<string, unknown>, reason: string | null, reprice = false) =>
    request<Job>(`/companies/${companyId}/jobs/${jobId}`, { method: "PATCH", body: { expected_version: expectedVersion, changes, reason, reprice }, csrf }),
  locateJob: (companyId: string, csrf: string, jobId: string, expectedVersion: number) =>
    request<LocateResult>(`/companies/${companyId}/jobs/${jobId}/locate`, { method: "POST", body: { expected_version: expectedVersion }, csrf }),
  jobVehicle: (companyId: string, jobId: string) => request<JobVehicle | null>(`/companies/${companyId}/jobs/${jobId}/vehicle`),
  setJobVehicle: (companyId: string, csrf: string, jobId: string, expectedVersion: number, vehicle: Record<string, unknown>, reason: string | null, reprice = false) =>
    request<JobVehicle>(`/companies/${companyId}/jobs/${jobId}/vehicle`, { method: "PUT", body: { expected_version: expectedVersion, vehicle, reason, reprice }, csrf }),
  myJobs: (companyId: string) => request<Job[]>(`/companies/${companyId}/me/jobs`),
  drivers: (companyId: string) => request<Driver[]>(`/companies/${companyId}/drivers`),
  trucks: (companyId: string) => request<Truck[]>(`/companies/${companyId}/trucks`),
  truckSuitability: (companyId: string, jobId: string, truckId: string) => request<{ verdict: string; reasons: string[]; missing: string[] }>(`/companies/${companyId}/jobs/${jobId}/trucks/${truckId}/suitability`),
  driverQueue: (companyId: string, driverId: string) => request<{ id: string; job_id: string; state: string }[]>(`/companies/${companyId}/drivers/${driverId}/queue`),
  createJob: (companyId: string, csrf: string, body: {
    source: string; service_type: string; pickup_address: string;
    destination_address?: string; pickup_notes?: string; vehicle?: Record<string, unknown>; customer_id?: string;
    received_at?: string; paper_ref?: string; tow_authority?: string;
  }, idempotencyKey: string) => request<Job>(`/companies/${companyId}/jobs`, { method: "POST", body: { ...body, idempotency_key: idempotencyKey }, csrf }),
  estimate: (companyId: string, csrf: string, jobId: string, body: {
    loaded_miles?: string;
    loaded_miles_source?: string;
    measurements: Record<string, { value: string; source: string }>;
  }, idempotencyKey: string) => request<Snapshot>(`/companies/${companyId}/jobs/${jobId}/estimates`, { method: "POST", body: { ...body, idempotency_key: idempotencyKey }, csrf }),
  acceptQuote: (companyId: string, csrf: string, jobId: string, estimateId: string, version: number) =>
    request<Snapshot>(`/companies/${companyId}/jobs/${jobId}/quote`, {
      method: "POST", body: { estimate_id: estimateId, expected_version: version }, csrf
    }),
  pricingHistory: (companyId: string, jobId: string) =>
    request<PricingDocument[]>(`/companies/${companyId}/jobs/${jobId}/pricing`),
  // A discount carries a manager's or owner's PIN approval inline; the server checks it in the same call.
  issueInvoice: (companyId: string, csrf: string, jobId: string, body: InvoiceRequest) =>
    request<PricingDocument>(`/companies/${companyId}/jobs/${jobId}/invoice`, { method: "POST", body, csrf }),
  routeStatus: (companyId: string, jobId: string) => request<RouteStatus>(`/companies/${companyId}/jobs/${jobId}/routes`),
  routeLookup: (companyId: string, csrf: string, jobId: string) =>
    request<RouteOptions>(`/companies/${companyId}/jobs/${jobId}/routes/lookup`, { method: "POST", body: {}, csrf }),
  routeChoose: (companyId: string, csrf: string, jobId: string, token: string) =>
    request<RouteStatus>(`/companies/${companyId}/jobs/${jobId}/routes/choose`, { method: "POST", body: { token }, csrf }),
  measurements: (companyId: string, jobId: string) =>
    request<Measurement[]>(`/companies/${companyId}/jobs/${jobId}/measurements`),
  // Values are decimal strings end to end; the server rejects JSON numbers for measurements.
  recordOdometer: (companyId: string, csrf: string, jobId: string, body: { stage: OdometerStage; reading: string }) =>
    request<Measurement>(`/companies/${companyId}/jobs/${jobId}/measurements/odometer`, { method: "POST", body, csrf }),
  recordDriverReport: (companyId: string, csrf: string, jobId: string, body: { kind: DriverReportKind; value: string }) =>
    request<Measurement>(`/companies/${companyId}/jobs/${jobId}/measurements/driver-reports`, {
      method: "POST", body: { ...body, report_method: "driver_app" }, csrf
    }),
  // Dispatch entering a reading for the driver: the server requires a reason and keeps both people.
  recordOdometerForDriver: (companyId: string, csrf: string, jobId: string, body: { stage: OdometerStage; reading: string; reason: string }) =>
    request<Measurement>(`/companies/${companyId}/jobs/${jobId}/measurements/odometer`, { method: "POST", body, csrf }),
  // Dispatch relaying what the driver said; the server attributes it to the job's driver.
  relayDriverReport: (companyId: string, csrf: string, jobId: string, body: { kind: DriverReportKind; value: string; report_method: ReportMethod }) =>
    request<Measurement>(`/companies/${companyId}/jobs/${jobId}/measurements/driver-reports`, { method: "POST", body, csrf }),
  correctOdometer: (companyId: string, csrf: string, jobId: string, body: { stage: OdometerStage; corrects_id: string; reading: string; reason: string }) =>
    request<Measurement>(`/companies/${companyId}/jobs/${jobId}/measurements/odometer/corrections`, { method: "POST", body, csrf }),
  recordDeadhead: (companyId: string, csrf: string, jobId: string, body: { miles: string; source: "dispatcher_entered" }) =>
    request<Measurement>(`/companies/${companyId}/jobs/${jobId}/measurements/deadhead`, { method: "POST", body, csrf }),
  recordRoutingEstimate: (companyId: string, csrf: string, jobId: string, body: { loaded_miles: string; provider: string }) =>
    request<Measurement>(`/companies/${companyId}/jobs/${jobId}/measurements/routing-estimate`, { method: "POST", body, csrf }),
  approvers: (companyId: string) => request<Approver[]>(`/companies/${companyId}/approvers`),
  roles: (companyId: string) => request<CompanyRole[]>(`/companies/${companyId}/roles`),
  changeRole: (companyId: string, csrf: string, membershipId: string, role: string, grant: boolean) =>
    request<{ changed: boolean }>(`/companies/${companyId}/members/${membershipId}/roles${grant ? "" : "/remove"}`, { method: "POST", body: { role }, csrf }),
  setMemberStatus: (companyId: string, csrf: string, membershipId: string, status: "active" | "suspended", reason: string) =>
    request<{ changed: boolean }>(`/companies/${companyId}/members/${membershipId}/status`, { method: "POST", body: { status, reason }, csrf }),
  rateSchedules: (companyId: string) => request<RateSchedule[]>(`/companies/${companyId}/rate-schedules`),
  rateSheets: (companyId: string) => request<RateSheet[]>(`/companies/${companyId}/rate-sheets`),
  draftFromSheet: (companyId: string, csrf: string, name: string, effectiveFrom: string) =>
    request<RateSchedule>(`/companies/${companyId}/rate-schedules/from-sheet`, { method: "POST", body: { name, effective_from: effectiveFrom }, csrf }),
  members: (companyId: string) => request<Member[]>(`/companies/${companyId}/members`),
  reportLocation: (companyId: string, csrf: string, body: { latitude: number; longitude: number; accuracy_m: number | null; recorded_at: string }) =>
    request<{ stored: boolean }>(`/companies/${companyId}/me/location`, { method: "POST", body, csrf }),
  liveLocations: (companyId: string) => request<LiveLocation[]>(`/companies/${companyId}/fleet/locations`),
  attachments: (companyId: string, jobId: string) => request<Attachment[]>(`/companies/${companyId}/jobs/${jobId}/attachments`),
  addAttachment: (companyId: string, csrf: string, jobId: string, body: AttachmentInput) =>
    request<Attachment>(`/companies/${companyId}/jobs/${jobId}/attachments`, { method: "POST", body, csrf }),
  attachmentUrl: (companyId: string, jobId: string, attachmentId: string) =>
    `/api/v1/companies/${companyId}/jobs/${jobId}/attachments/${attachmentId}/content`,
  invites: (companyId: string) => request<Invite[]>(`/companies/${companyId}/invites`),
  createInvite: (companyId: string, csrf: string, body: { email: string; display_name: string; role: string; ttl_hours: number }) =>
    request<CreatedInvite>(`/companies/${companyId}/invites`, { method: "POST", body, csrf }),
  revokeInvite: (companyId: string, csrf: string, inviteId: string) =>
    request<void>(`/companies/${companyId}/invites/${inviteId}/revoke`, { method: "POST", csrf }),
  // Before the invitee has an account: the pre-auth CSRF pair, like sign-in. The token stays in the body.
  previewInvite: (token: string, preAuth: string) => preAuthPost<InvitePreview>("/invites/preview", { token }, preAuth),
  acceptInvite: (token: string, password: string, displayName: string | null, preAuth: string) =>
    preAuthPost<{ email: string; company_id: string }>("/invites/accept", { token, password, display_name: displayName }, preAuth),
  inspectionSetup: (companyId: string) =>
    request<{ checklist: ChecklistItem[]; trucks: InspectableTruck[] }>(`/companies/${companyId}/trucks/for-inspection`),
  submitInspection: (companyId: string, csrf: string, truckId: string, body: InspectionInput) =>
    request<InspectionResult>(`/companies/${companyId}/trucks/${truckId}/inspections`, { method: "POST", body, csrf }),
  reportDefect: (companyId: string, csrf: string, truckId: string, body: { description: string; severity: "minor" | "out_of_service" }) =>
    request<{ id: string; truck_status: string }>(`/companies/${companyId}/trucks/${truckId}/defects`, { method: "POST", body, csrf }),
  resolveDefect: (companyId: string, csrf: string, defectId: string, note: string) =>
    request<{ defect_id: string; resolved_at: string }>(`/companies/${companyId}/defects/${defectId}/resolve`, { method: "POST", body: { note }, csrf }),
  truckUpkeep: (companyId: string, truckId: string) => request<TruckUpkeep>(`/companies/${companyId}/trucks/${truckId}/upkeep`),
  recordMaintenance: (companyId: string, csrf: string, truckId: string, body: MaintenanceInput) =>
    request<{ id: string }>(`/companies/${companyId}/trucks/${truckId}/maintenance`, { method: "POST", body, csrf }),
  recordTruckDocument: (companyId: string, csrf: string, truckId: string, body: TruckDocumentInput) =>
    request<{ id: string }>(`/companies/${companyId}/trucks/${truckId}/documents`, { method: "POST", body, csrf }),
  impounds: (companyId: string, state: "in_custody" | "released" | "all" = "in_custody") =>
    request<ImpoundRow[]>(`/companies/${companyId}/impounds?state=${state}`),
  impound: (companyId: string, impoundId: string) => request<ImpoundDetail>(`/companies/${companyId}/impounds/${impoundId}`),
  jobImpound: (companyId: string, jobId: string) => request<{ impound_id: string | null }>(`/companies/${companyId}/jobs/${jobId}/impound`),
  takeIntoImpound: (companyId: string, csrf: string, jobId: string, body: IntakeInput) =>
    request<ImpoundDetail>(`/companies/${companyId}/jobs/${jobId}/impound`, { method: "POST", body, csrf }),
  moveImpound: (companyId: string, csrf: string, impoundId: string, location: string, note: string | null) =>
    request<ImpoundDetail>(`/companies/${companyId}/impounds/${impoundId}/move`, { method: "POST", body: { location, note }, csrf }),
  placeHold: (companyId: string, csrf: string, impoundId: string, body: HoldInput) =>
    request<ImpoundDetail>(`/companies/${companyId}/impounds/${impoundId}/holds`, { method: "POST", body, csrf }),
  liftHold: (companyId: string, csrf: string, impoundId: string, holdId: string, reason: string) =>
    request<ImpoundDetail>(`/companies/${companyId}/impounds/${impoundId}/holds/${holdId}/lift`, { method: "POST", body: { reason }, csrf }),
  impoundNote: (companyId: string, csrf: string, impoundId: string, note: string) =>
    request<ImpoundDetail>(`/companies/${companyId}/impounds/${impoundId}/notes`, { method: "POST", body: { note }, csrf }),
  releaseImpound: (companyId: string, csrf: string, impoundId: string, body: ReleaseInput) =>
    request<ImpoundDetail>(`/companies/${companyId}/impounds/${impoundId}/release`, { method: "POST", body, csrf }),
  jobPayments: (companyId: string, jobId: string) => request<JobPayments>(`/companies/${companyId}/jobs/${jobId}/payments`),
  recordPayment: (companyId: string, csrf: string, jobId: string, body: MoneyInput) =>
    request<JobPayments>(`/companies/${companyId}/jobs/${jobId}/payments`, { method: "POST", body, csrf }),
  recordRefund: (companyId: string, csrf: string, jobId: string, body: MoneyInput) =>
    request<JobPayments>(`/companies/${companyId}/jobs/${jobId}/refunds`, { method: "POST", body, csrf }),
  voidPayment: (companyId: string, csrf: string, entryId: string, reason: string, idempotency_key: string) =>
    request<JobPayments>(`/companies/${companyId}/payments/${entryId}/void`, { method: "POST", body: { reason, idempotency_key }, csrf }),
  reportSummary: (companyId: string, start: string, end: string) =>
    request<CompanyReport>(`/companies/${companyId}/reports/summary?start=${encodeURIComponent(start)}&end=${encodeURIComponent(end)}`),
  quickbooksExport: (companyId: string, csrf: string, start: string, end: string) =>
    download(`/companies/${companyId}/reports/quickbooks-export`, { start, end }, csrf, `smarter-tow-quickbooks-${start}-to-${end}.zip`),
  customerStatement: (companyId: string, customerId: string) =>
    request<CustomerStatement>(`/companies/${companyId}/customers/${customerId}/statement`),
  receivables: (companyId: string, asOf?: string) =>
    request<Receivables>(`/companies/${companyId}/receivables${asOf ? `?as_of=${asOf}` : ""}`),
  jobNotices: (companyId: string, jobId: string) => request<JobNotices>(`/companies/${companyId}/jobs/${jobId}/notices`),
  prepareNotice: (companyId: string, csrf: string, jobId: string, body: NoticeInput) =>
    request<JobNotices>(`/companies/${companyId}/jobs/${jobId}/notices`, { method: "POST", body, csrf }),
  recordNoticeEvent: (companyId: string, csrf: string, noticeId: string, body: NoticeEventInput) =>
    request<JobNotices>(`/companies/${companyId}/notices/${noticeId}/events`, { method: "POST", body, csrf }),
  jobParties: (companyId: string, jobId: string) => request<JobParty[]>(`/companies/${companyId}/jobs/${jobId}/parties`),
  addParty: (companyId: string, csrf: string, jobId: string, body: PartyInput) =>
    request<JobParty[]>(`/companies/${companyId}/jobs/${jobId}/parties`, { method: "POST", body, csrf }),
  changeParty: (companyId: string, csrf: string, partyId: string, body: PartyInput & { change_reason: string }) =>
    request<JobParty[]>(`/companies/${companyId}/parties/${partyId}/change`, { method: "POST", body, csrf }),
  withdrawParty: (companyId: string, csrf: string, partyId: string, reason: string) =>
    request<JobParty[]>(`/companies/${companyId}/parties/${partyId}/withdraw`, { method: "POST", body: { reason }, csrf }),
  fleetReminders: (companyId: string, withinDays = 30) =>
    request<FleetReminder[]>(`/companies/${companyId}/fleet/reminders?within_days=${withinDays}`),
  createTruck: (companyId: string, csrf: string, body: TruckInput) =>
    request<Truck>(`/companies/${companyId}/trucks`, { method: "POST", body, csrf }),
  setTruckStatus: (companyId: string, csrf: string, truckId: string, status: string, reason: string) =>
    request<Truck>(`/companies/${companyId}/trucks/${truckId}/status`, { method: "POST", body: { status, reason }, csrf }),
  createDriver: (companyId: string, csrf: string, body: DriverInput) =>
    request<Driver>(`/companies/${companyId}/drivers`, { method: "POST", body, csrf }),
  updateDriver: (companyId: string, csrf: string, driverId: string, body: DriverUpdate) =>
    request<Driver>(`/companies/${companyId}/drivers/${driverId}`, { method: "PATCH", body, csrf }),
  setDuty: (companyId: string, csrf: string, driverId: string, status: string) =>
    request<Driver>(`/companies/${companyId}/drivers/${driverId}/duty`, { method: "POST", body: { status }, csrf }),
  // Draft the next version with one rule's amount, rate or included quantity changed (decimal strings).
  reviseSchedule: (companyId: string, csrf: string, body: ScheduleRevision) =>
    request<RateSchedule>(`/companies/${companyId}/rate-schedules/revisions`, { method: "POST", body, csrf }),
  publishSchedule: (companyId: string, csrf: string, versionId: string, approval: { approver_user_id: string; pin: string }) =>
    request<RateSchedule>(`/companies/${companyId}/rate-schedules/${versionId}/publish`, { method: "POST", body: { approval }, csrf }),
  setApprovalPin: (companyId: string, csrf: string, pin: string, currentPassword: string, emailCode?: string) =>
    request<void>(`/companies/${companyId}/me/approval-pin`, { method: "PUT", body: { pin, current_password: currentPassword, ...(emailCode ? { email_code: emailCode } : {}) }, csrf }),
  pinRequirements: (companyId: string) =>
    request<{ email_code_required: boolean }>(`/companies/${companyId}/me/approval-pin/requirements`),
  sendPinCode: (companyId: string, csrf: string) =>
    request<{ detail: string }>(`/companies/${companyId}/me/approval-pin/code`, { method: "POST", csrf }),
  jobAssignment: (companyId: string, jobId: string) => request<JobAssignment | null>(`/companies/${companyId}/jobs/${jobId}/assignment`),
  assignJob: (companyId: string, csrf: string, jobId: string, driverId: string, truckId: string, idempotencyKey: string, overrideReason?: string) =>
    request<{ id: string; state: string; queue_position: number | null }>(`/companies/${companyId}/jobs/${jobId}/assignment`, {
      method: "POST", body: {
        driver_id: driverId, truck_id: truckId,
        ...(overrideReason?.trim() ? { override_reason: overrideReason.trim() } : {}),
        idempotency_key: idempotencyKey
      }, csrf
    }),
  changeStatus: (companyId: string, csrf: string, job: Job, to_status: string, idempotencyKey: string, reason?: string) =>
    request<Job>(`/companies/${companyId}/jobs/${job.id}/status`, {
      method: "POST", csrf, body: { expected_version: job.version, to_status, idempotency_key: idempotencyKey, ...(reason?.trim() ? { reason: reason.trim() } : {}) }
    })
};

/** Mirrors backend `TOWING_SERVICES` (job_models.py): these jobs bill loaded miles and need a miles source. */
export const TOWING_SERVICES: ReadonlySet<string> = new Set(["tow", "transport", "accident_recovery"]);
export const isTowingService = (serviceType: string) => TOWING_SERVICES.has(serviceType);

export function nextDriverStatus(job: Job): string | null {
  const common: Record<string, string> = {
    dispatched: "accepted",
    accepted: "en_route",
    en_route: "on_scene"
  };
  if (common[job.status]) return common[job.status];
  const towing = ["tow", "transport", "accident_recovery"].includes(job.service_type);
  if (job.status === "on_scene") return towing ? "loaded" : "completed";
  if (job.status === "loaded") return "en_route_to_dest";
  if (job.status === "en_route_to_dest") return "at_dest";
  if (job.status === "at_dest") return "completed";
  return null;
}

/** The company's logo image; the hash in the URL makes a new logo a new URL. */
export const logoUrl = (branding: Pick<Branding, "company_id" | "logo_sha256">): string | null =>
  branding.logo_sha256 ? `/api/v1/companies/${branding.company_id}/branding/logo?v=${branding.logo_sha256}` : null;
