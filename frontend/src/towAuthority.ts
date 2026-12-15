/**
 * Who authorized a tow. The server refuses a towing job without one
 * (backend/app/jobs.py, TowAuthority in job_models.py), so the New call
 * form asks for it whenever the service moves a vehicle.
 */
export const TOW_AUTHORITIES = [
  ["consent", "Owner or driver asked for the tow"],
  ["private_property_nonconsent", "Private property tow (no owner consent)"],
  ["law_enforcement", "Law enforcement request"],
  ["rotation", "Police rotation call"]
] as const;

export type TowAuthority = (typeof TOW_AUTHORITIES)[number][0];

const TOWING_SERVICES = new Set(["tow", "transport", "accident_recovery"]);

export function needsTowAuthority(serviceType: string): boolean {
  return TOWING_SERVICES.has(serviceType);
}

/** The job field to send, or nothing when the service doesn't need one. */
export function towAuthorityField(serviceType: string, authority: string): { tow_authority?: TowAuthority } {
  if (!needsTowAuthority(serviceType) || !authority) return {};
  const match = TOW_AUTHORITIES.find(([value]) => value === authority);
  return match ? { tow_authority: match[0] } : {};
}
