import type { Driver, JobAssignment, Truck } from "./api";
import { displayPhone } from "./PrintDocument";

/** Who has the call, on which truck, and a tap-to-call link so dispatch can phone the driver. */
export function AssignedDriver({ assignment, drivers, trucks }: { assignment: JobAssignment | null; drivers: Driver[]; trucks: Truck[] }) {
  if (!assignment) return null;
  const driver = drivers.find(item => item.id === assignment.driver_id);
  const truck = trucks.find(item => item.id === assignment.truck_id);
  const phone = driver?.phone ?? null;
  return <p className="assigned-driver" aria-label="Assigned driver">
    <span>{assignment.state === "queued" ? "Queued for" : "Driver:"} <strong>{driver?.display_name ?? "Assigned driver"}</strong>{truck ? ` on ${truck.unit_number}` : ""}</span>
    {phone ? <a className="call-driver" href={`tel:${phone}`}>Call {displayPhone(phone)}</a> : <span className="muted"> · No phone on file (add one in Drivers &amp; trucks)</span>}
  </p>;
}
