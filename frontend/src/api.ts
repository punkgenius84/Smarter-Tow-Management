export type ApiError = Error & { status: number; code?: string };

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
    const error = new Error(String(payload.detail ?? `Request failed (${response.status})`)) as ApiError;
    error.status = response.status;
    if (typeof payload.code === "string") error.code = payload.code;
    throw error;
  }
  return payload as T;
}

export type User = { user_id: string; email: string; csrf_token: string };
export type Company = { company_id: string; membership_id: string; name: string; timezone: string };
export type MfaStatus = { enrolled: boolean; recovery_codes_left: number; session_verified: boolean };
export type Job = {
  id: string; number: number; version: number; source: string; service_type: string;
  status: string; urgency: string | null; pickup_address: string; pickup_notes: string | null;
  destination_address: string | null; destination_notes: string | null; created_at: string;
};
export type Driver = { id: string; duty_status: string; can_operate_light: boolean; can_operate_medium: boolean; can_operate_heavy: boolean };
export type Truck = { id: string; unit_number: string; truck_class: string; body_type: string; status: string };

export const api = {
  preAuthCsrf: () => request<{ csrf_token: string }>("/auth/csrf"),
  login: (email: string, password: string, token: string) =>
    request<{ csrf_token: string; user_id: string; email: string; mfa_required: boolean }>(
      "/auth/login", { method: "POST", body: { email, password }, csrf: undefined }
    ).then(async result => {
      // The pre-auth token uses its own header rather than the session CSRF header.
      return result;
    }),
  loginWithPreAuth: async (email: string, password: string, token: string) => {
    const response = await fetch("/api/v1/auth/login", {
      method: "POST", credentials: "include",
      headers: { "Content-Type": "application/json", "X-Pre-Auth-CSRF": token },
      body: JSON.stringify({ email, password })
    });
    const payload = await response.json().catch(() => ({})) as Record<string, unknown>;
    if (!response.ok) {
      const error = new Error(String(payload.detail ?? "Sign in failed.")) as ApiError;
      error.status = response.status;
      if (typeof payload.code === "string") error.code = payload.code;
      throw error;
    }
    return payload as { csrf_token: string; user_id: string; email: string; mfa_required: boolean };
  },
  me: () => request<User>("/auth/me"),
  companies: () => request<Company[]>("/auth/companies"),
  mfaStatus: (csrf: string) => request<MfaStatus>("/auth/mfa", { csrf }),
  verifyMfa: (csrf: string, body: { code?: string; recovery_code?: string }) =>
    request<{ csrf_token: string; user_id: string; email: string }>("/auth/mfa/verify", { method: "POST", body, csrf }),
  beginMfa: (csrf: string, current_password: string) =>
    request<{ secret: string; otpauth_uri: string }>("/auth/mfa/totp/setup", { method: "POST", body: { current_password }, csrf }),
  confirmMfa: (csrf: string, code: string) =>
    request<{ recovery_codes: string[] }>("/auth/mfa/totp/confirm", { method: "POST", body: { code }, csrf }),
  logout: (csrf: string) => request<void>("/auth/logout", { method: "POST", csrf }),
  jobs: (companyId: string) => request<Job[]>(`/companies/${companyId}/jobs?limit=200`),
  myJobs: (companyId: string) => request<Job[]>(`/companies/${companyId}/me/jobs`),
  drivers: (companyId: string) => request<Driver[]>(`/companies/${companyId}/drivers`),
  trucks: (companyId: string) => request<Truck[]>(`/companies/${companyId}/trucks`),
  createJob: (companyId: string, csrf: string, body: {
    source: string; service_type: string; pickup_address: string;
    destination_address?: string; pickup_notes?: string;
  }) => request<Job>(`/companies/${companyId}/jobs`, { method: "POST", body: { ...body, idempotency_key: crypto.randomUUID() }, csrf }),
  changeStatus: (companyId: string, csrf: string, job: Job, to_status: string) =>
    request<Job>(`/companies/${companyId}/jobs/${job.id}/status`, {
      method: "POST", csrf, body: { expected_version: job.version, to_status, idempotency_key: crypto.randomUUID() }
    })
};

export function nextDriverStatus(job: Job): string | null {
  const common: Record<string, string> = {
    dispatched: "accepted",
    accepted: "en_route",
    en_route: "on_scene"
  };
  if (common[job.status]) return common[job.status];
  const roadside = ["jump_start", "lockout", "tire_change", "fuel_delivery"].includes(job.service_type);
  if (job.status === "on_scene") return roadside ? "completed" : "loaded";
  if (job.status === "loaded") return "en_route_to_dest";
  if (job.status === "en_route_to_dest") return "at_dest";
  if (job.status === "at_dest") return "completed";
  return null;
}
