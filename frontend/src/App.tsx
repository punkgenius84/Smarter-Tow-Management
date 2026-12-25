import { CALL_TABS, type CallTab, inCallTab } from "./callTabs";
import { brandParts } from "./brand";
import { needsTowAuthority, TOW_AUTHORITIES, towAuthorityField } from "./towAuthority";
import { EditCall, EditCallApi, isClosed } from "./EditCall";
import { FormEvent, useCallback, useEffect, useMemo, useState } from "react";
import QRCode from "qrcode";
import { api, ApiError, accountLinkFromLocation, type AccountLink, inviteTokenFromHash, Branding, Company, Contact, Customer, Driver, Job, JobAssignment, JobEvent, InvoiceRequest, DriverReportKind, MfaStatus, nextDriverStatus, OdometerStage, ScheduleRevision, Snapshot, Truck, User, type WebRequest } from "./api";
import { findExistingCustomers } from "./customers";
import { customerActionName, estimateActionName, noteActionName } from "./retryKeys";
import { emptyPaperCall, paperBadge, paperCallFields, type PaperCallDraft } from "./paperCall";
import { PaperCallFields } from "./PaperCallFields";
import { JobHistoryList } from "./JobHistory";
import { FinishSteps, JobStatusControls, statusLabel } from "./JobStatusControls";
import { InvoicePanel } from "./InvoicePanel";
import { RateSchedules } from "./RateSchedules";
import { FleetSetup, type FleetApi } from "./FleetSetup";
import type { UpkeepApi } from "./FleetUpkeep";
import { ImpoundLot, JobImpound, type ImpoundApi } from "./Impound";
import { JobNoticesPanel, type NoticesApi } from "./Notices";
import { JobPaymentsPanel, ReceivablesPage, type PaymentsApi } from "./Payments";
import { TruckInspection, type InspectionApi } from "./TruckInspection";
import { ReportsPage, type ReportsApi } from "./Reports";
import { EmailVerificationPanel, ForgotPassword, ResetPassword, VerifyEmailLink } from "./AccountLinks";
import { AcceptInvite, Team, type TeamApi } from "./Team";
import { directionsUrl, JobEvidence, type EvidenceApi } from "./JobEvidence";
import { LocationSharing, type LocationReport } from "./LocationSharing";
import { LiveMap } from "./LiveMap";
import { DriverMeasurements } from "./DriverMeasurements";
import { DispatchMeasurements, type DispatchMeasurementsApi } from "./DispatchMeasurements";
import { formatMoney } from "./money";
import { CustomerDirectory } from "./CustomerDirectory";
import { CallImport, CustomerImport, type CallImportApi, type ImportApi } from "./CustomerImport";
import { BrandingSettings, CompanyProfile, StorageRateSettings, type BrandingApi, type StorageRateApi } from "./CompanyProfile";
import { WebIntakeSettings, WebRequestsPanel, webRequestPrefill, type WebIntakeApi, type WebRequestsApi } from "./WebRequests";
import { RoutePicker, type RoutesApi } from "./RoutePicker";
import { AssignedDriver } from "./AssignedDriver";
import { CustomerIntakeFields, NEW_CUSTOMER, type IntakeDraft } from "./CustomerIntakeFields";

type Screen = "loading" | "login" | "forgot" | "account-link" | "verify" | "enroll" | "recovery" | "workspace" | "invite";
type Page = "dispatch" | "customers" | "rates" | "fleet" | "impound" | "receivables" | "reports" | "team" | "company" | "security" | "driver";
type Enrollment = { secret: string; otpauth_uri: string };

/** True while an open call has an address that isn't on the map yet. */
function needsMapPoint(job: Job): boolean {
  return (!!job.pickup_address && job.pickup_lat == null) || (!!job.destination_address && job.destination_lat == null);
}

const explain = (error: unknown) => error instanceof Error ? error.message : "Something went wrong.";

function Brand({ name }: { name?: string | null }) {
  const brand = brandParts(name);
  return <a className="brand" href="/" aria-label={`${brand.label} home`}><span className="brand-mark">{brand.mark}</span><span className="brand-name"><strong>{brand.lead}</strong>{brand.rest ? ` ${brand.rest}` : ""}</span></a>;
}

/** Evidence loaders for one job, stable across renders so the panel doesn't reload. */
function Evidence({ companyId, csrf, jobId, canAdd }: { companyId: string; csrf: string; jobId: string; canAdd: boolean }) {
  const evidence = useMemo<EvidenceApi>(() => ({
    list: () => api.attachments(companyId, jobId),
    add: body => api.addAttachment(companyId, csrf, jobId, body),
    contentUrl: id => api.attachmentUrl(companyId, jobId, id)
  }), [companyId, csrf, jobId]);
  return <JobEvidence evidence={evidence} canAdd={canAdd} />;
}

const FIELD_EVIDENCE_STATUSES = new Set(["accepted", "en_route", "on_scene", "loaded", "en_route_to_dest", "at_dest", "completed"]);

export default function App() {
  const [screen, setScreen] = useState<Screen>("loading");
  const [page, setPage] = useState<Page>("dispatch");
  const [user, setUser] = useState<User | null>(null);
  const [csrf, setCsrf] = useState("");
  const [companies, setCompanies] = useState<Company[]>([]);
  const [companyId, setCompanyId] = useState("");
  const [error, setError] = useState("");
  const [retryAfter, setRetryAfter] = useState(0);
  const [actionKeys, setActionKeys] = useState<Record<string, string>>({});
  const [paperCall, setPaperCall] = useState<PaperCallDraft>(emptyPaperCall);
  const [busy, setBusy] = useState(false);
  const [pendingEmail, setPendingEmail] = useState("");
  const [code, setCode] = useState("");
  const [recoveryMode, setRecoveryMode] = useState(false);
  const [password, setPassword] = useState("");
  const [enrollment, setEnrollment] = useState<Enrollment | null>(null);
  const [qr, setQr] = useState("");
  const [recoveryCodes, setRecoveryCodes] = useState<string[]>([]);
  const [recoverySaved, setRecoverySaved] = useState(false);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [customers, setCustomers] = useState<Customer[]>([]);
  const [customerSelection, setCustomerSelection] = useState("");
  const [customerType, setCustomerType] = useState("individual");
  const [customerName, setCustomerName] = useState("");
  const [customerPhone, setCustomerPhone] = useState("");
  const [customerEmail, setCustomerEmail] = useState("");
  const [smsConsent, setSmsConsent] = useState(false);
  const [customerContacts, setCustomerContacts] = useState<Contact[]>([]);
  const [jobHistory, setJobHistory] = useState<JobEvent[]>([]);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyFailed, setHistoryFailed] = useState(false);
  const [noteText, setNoteText] = useState("");
  const [drivers, setDrivers] = useState<Driver[]>([]);
  const [trucks, setTrucks] = useState<Truck[]>([]);
  const [driverMode, setDriverMode] = useState(false);
  const [newCallOpen, setNewCallOpen] = useState(false);
  // The website request being taken as a call, if the New call form was opened from one.
  const [webRequest, setWebRequest] = useState<WebRequest | null>(null);
  const [webRequestsRound, setWebRequestsRound] = useState(0);
  const [callTab, setCallTab] = useState<CallTab>("active");
  const [serviceType, setServiceType] = useState("");
  const [towAuthority, setTowAuthority] = useState("");
  const [pickup, setPickup] = useState("");
  const [destination, setDestination] = useState("");
  const [pickupNotes, setPickupNotes] = useState("");
  const [vehicleClass, setVehicleClass] = useState("");
  const [vehicleWeight, setVehicleWeight] = useState("");
  const [lowClearance, setLowClearance] = useState("");
  const [selectedJobId, setSelectedJobId] = useState("");
  const [loadedMiles, setLoadedMiles] = useState("");
  const [loadedMilesRoute, setLoadedMilesRoute] = useState("");
  const [branding, setBranding] = useState<Branding | null>(null);
  const [deadheadMiles, setDeadheadMiles] = useState("");
  const [serviceDistanceMiles, setServiceDistanceMiles] = useState("");
  const [winchFeet, setWinchFeet] = useState("");
  const [skatesDollies, setSkatesDollies] = useState("");
  const [selectedDriverId, setSelectedDriverId] = useState("");
  const [selectedTruckId, setSelectedTruckId] = useState("");
  const [overrideReason, setOverrideReason] = useState("");
  const [requoteOpen, setRequoteOpen] = useState(false);
  const [editOpen, setEditOpen] = useState(false);
  const [truckCheck, setTruckCheck] = useState<{ verdict: string; reasons: string[]; missing: string[] } | null>(null);
  const [jobActionMessage, setJobActionMessage] = useState("");
  const [pendingEstimate, setPendingEstimate] = useState<Snapshot | null>(null);
  const [customerAccepted, setCustomerAccepted] = useState(false);
  const [mfaStatus, setMfaStatus] = useState<MfaStatus | null>(null);
  // An invite link (`/#invite=<token>`) opens the join screen instead of sign-in.
  const [inviteToken, setInviteToken] = useState<string | null>(() => inviteTokenFromHash(window.location.hash));
  const [loginNotice, setLoginNotice] = useState("");
  // A password reset or email verification link opens its own screen before anything else.
  const [accountLink, setAccountLink] = useState<AccountLink | null>(() => accountLinkFromLocation(window.location.pathname, window.location.hash));

  const company = useMemo(() => companies.find(item => item.company_id === companyId) ?? null, [companies, companyId]);
  // Driver mode is forced when the user can't see the company's job list (a driver-only
  // account); otherwise it's the optional "My driver jobs" page for users with a profile.
  const forcedDriverMode = driverMode && page !== "driver";
  const visibleJobs = jobs.filter(job => inCallTab(job, callTab));
  useEffect(() => { if (newCallOpen) document.getElementById("new-call-dialog")?.focus(); }, [newCallOpen]);
  const openCall = (jobId: string) => { setSelectedJobId(jobId); setPendingEstimate(null); if (jobId !== selectedJobId) { setLoadedMiles(""); setLoadedMilesRoute(""); } setRequoteOpen(false); setEditOpen(false); setTruckCheck(null); setCustomerAccepted(false); setJobActionMessage(""); setError(""); window.setTimeout(() => document.querySelector(".job-actions")?.scrollIntoView?.({ behavior: "smooth", block: "start" }), 0); };
  const hasOwnDriverProfile = Boolean(company && drivers.some(driver => driver.membership_id === company.membership_id));
  const selectedJob = useMemo(() => jobs.find(item => item.id === selectedJobId) ?? null, [jobs, selectedJobId]);
  const selectedJobVersion = selectedJob?.version;
  useEffect(() => {
    setTruckCheck(null);
    if (!companyId || !selectedJobId || !selectedTruckId) return;
    let live = true;
    api.truckSuitability(companyId, selectedJobId, selectedTruckId).then(result => { if (live) setTruckCheck(result); }, () => { if (live) setTruckCheck(null); });
    return () => { live = false; };
  }, [companyId, selectedJobId, selectedTruckId, selectedJobVersion]);
  const intakeDraft: IntakeDraft = { selection: customerSelection, customerType, name: customerName, phone: customerPhone, email: customerEmail, smsConsent };
  const updateIntake = (patch: Partial<IntakeDraft>) => {
    if (patch.selection !== undefined) setCustomerSelection(patch.selection);
    if (patch.customerType !== undefined) setCustomerType(patch.customerType);
    if (patch.name !== undefined) setCustomerName(patch.name);
    if (patch.phone !== undefined) setCustomerPhone(patch.phone);
    if (patch.email !== undefined) setCustomerEmail(patch.email);
    if (patch.smsConsent !== undefined) setSmsConsent(patch.smsConsent);
  };
  const loadMeasurements = useCallback((jobId: string) => api.measurements(companyId, jobId), [companyId]);
  const recordOdometer = useCallback((jobId: string, body: { stage: OdometerStage; reading: string }) => api.recordOdometer(companyId, csrf, jobId, body), [companyId, csrf]);
  const recordReport = useCallback((jobId: string, body: { kind: DriverReportKind; value: string }) => api.recordDriverReport(companyId, csrf, jobId, body), [companyId, csrf]);
  const listSchedules = useCallback(() => api.rateSchedules(companyId), [companyId]);
  const reviseSchedule = useCallback((body: ScheduleRevision) => api.reviseSchedule(companyId, csrf, body), [companyId, csrf]);
  const publishSchedule = useCallback((versionId: string, pin: string) =>
    api.publishSchedule(companyId, csrf, versionId, { approver_user_id: user?.user_id ?? "", pin }), [companyId, csrf, user]);
  const setApprovalPin = useCallback((pin: string, currentPassword: string, emailCode?: string) => api.setApprovalPin(companyId, csrf, pin, currentPassword, emailCode), [companyId, csrf]);
  const pinCode = useMemo(() => ({
    required: () => api.pinRequirements(companyId).then(result => result.email_code_required),
    send: () => api.sendPinCode(companyId, csrf).then(result => result.detail)
  }), [companyId, csrf]);
  useEffect(() => {
    // Each company's own branding; cleared first so another company's never shows.
    setBranding(null);
    if (!companyId) return;
    let live = true;
    api.branding(companyId).then(result => { if (live && result.company_id === companyId) setBranding(result); }).catch(() => undefined);
    return () => { live = false; };
  }, [companyId]);
  // What this member may do here, to hide controls they can't use. Display only: the
  // server checks every action. Until it loads (or if it can't), nothing extra is hidden.
  const [permissions, setPermissions] = useState<Set<string> | null>(null);
  useEffect(() => {
    setPermissions(null);
    if (!companyId) return;
    let live = true;
    api.myPermissions(companyId).then(result => { if (live) setPermissions(new Set(result.permissions)); }).catch(() => undefined);
    return () => { live = false; };
  }, [companyId]);
  const can = useCallback((permission: string) => permissions === null || permissions.has(permission), [permissions]);
  const loadLiveLocations = useCallback(() => api.liveLocations(companyId), [companyId]);
  const reportLocation = useCallback((body: LocationReport) => api.reportLocation(companyId, csrf, body), [companyId, csrf]);
  const listRateSheets = useCallback(() => api.rateSheets(companyId), [companyId]);
  const draftFromSheet = useCallback((name: string, effectiveFrom: string) => api.draftFromSheet(companyId, csrf, name, effectiveFrom), [companyId, csrf]);
  const teamApi = useMemo<TeamApi>(() => ({
    members: () => api.members(companyId),
    invites: () => api.invites(companyId),
    createInvite: body => api.createInvite(companyId, csrf, body),
    revokeInvite: inviteId => api.revokeInvite(companyId, csrf, inviteId),
    roles: () => api.roles(companyId),
    changeRole: (membershipId, role, grant) => api.changeRole(companyId, csrf, membershipId, role, grant),
    setStatus: (membershipId, status, reason) => api.setMemberStatus(companyId, csrf, membershipId, status, reason)
  }), [companyId, csrf]);
  const loadPreAuth = useCallback(async () => (await api.preAuthCsrf()).csrf_token, []);
  const finishInvite = useCallback((email: string | null) => {
    window.history.replaceState(null, "", window.location.pathname + window.location.search);
    setLoginNotice(email ? `You're in. Sign in as ${email} with the password you just chose.` : "");
    setInviteToken(null);
  }, []);
  const finishAccountLink = useCallback((notice: string) => {
    // Take the token out of the address bar and history once the screen is done with it.
    window.history.replaceState(null, "", "/");
    setLoginNotice(notice);
    setAccountLink(null);
    setError("");
    // Back through the session check: to sign in, or straight to the workspace if this
    // browser is still signed in (a password reset signs every session out).
    setScreen("loading");
  }, []);
  const requestEmailVerification = useCallback(() => api.requestEmailVerification(csrf), [csrf]);
  const fleetApi = useMemo<FleetApi>(() => ({
    trucks: () => api.trucks(companyId),
    drivers: () => api.drivers(companyId),
    members: () => api.members(companyId),
    createTruck: body => api.createTruck(companyId, csrf, body),
    setTruckStatus: (truckId, status, reason) => api.setTruckStatus(companyId, csrf, truckId, status, reason),
    createDriver: body => api.createDriver(companyId, csrf, body),
    setDuty: (driverId, status) => api.setDuty(companyId, csrf, driverId, status),
    updateDriver: (driverId, body) => api.updateDriver(companyId, csrf, driverId, body)
  }), [companyId, csrf]);
  const upkeepApi = useMemo<UpkeepApi>(() => ({
    reminders: withinDays => api.fleetReminders(companyId, withinDays),
    load: truckId => api.truckUpkeep(companyId, truckId),
    resolveDefect: (defectId, note) => api.resolveDefect(companyId, csrf, defectId, note),
    recordMaintenance: (truckId, body) => api.recordMaintenance(companyId, csrf, truckId, body),
    recordDocument: (truckId, body) => api.recordTruckDocument(companyId, csrf, truckId, body)
  }), [companyId, csrf]);
  const impoundApi = useMemo<ImpoundApi>(() => ({
    list: state => api.impounds(companyId, state),
    load: impoundId => api.impound(companyId, impoundId),
    forJob: jobId => api.jobImpound(companyId, jobId),
    intake: (jobId, body) => api.takeIntoImpound(companyId, csrf, jobId, body),
    move: (impoundId, location, note) => api.moveImpound(companyId, csrf, impoundId, location, note),
    hold: (impoundId, body) => api.placeHold(companyId, csrf, impoundId, body),
    lift: (impoundId, holdId, reason) => api.liftHold(companyId, csrf, impoundId, holdId, reason),
    note: (impoundId, note) => api.impoundNote(companyId, csrf, impoundId, note),
    release: (impoundId, body) => api.releaseImpound(companyId, csrf, impoundId, body),
    addParty: (jobId, body) => api.addParty(companyId, csrf, jobId, body),
    changeParty: (partyId, body) => api.changeParty(companyId, csrf, partyId, body),
    withdrawParty: (partyId, reason) => api.withdrawParty(companyId, csrf, partyId, reason)
  }), [companyId, csrf]);
  const paymentsApi = useMemo<PaymentsApi>(() => ({
    load: jobId => api.jobPayments(companyId, jobId),
    pay: (jobId, body) => api.recordPayment(companyId, csrf, jobId, body),
    refund: (jobId, body) => api.recordRefund(companyId, csrf, jobId, body),
    voidEntry: (entryId, reason, key) => api.voidPayment(companyId, csrf, entryId, reason, key),
    receivables: () => api.receivables(companyId)
  }), [companyId, csrf]);
  const reportsApi = useMemo<ReportsApi>(() => ({
    summary: (start, end) => api.reportSummary(companyId, start, end),
    quickbooks: (start, end) => api.quickbooksExport(companyId, csrf, start, end)
  }), [companyId, csrf]);
  const statements = useMemo(() => branding && branding.company_id === companyId
    ? { branding, load: (customerId: string) => api.customerStatement(companyId, customerId) }
    : undefined, [branding, companyId]);
  const noticesApi = useMemo<NoticesApi>(() => ({
    load: jobId => api.jobNotices(companyId, jobId),
    parties: jobId => api.jobParties(companyId, jobId),
    prepare: (jobId, body) => api.prepareNotice(companyId, csrf, jobId, body),
    record: (noticeId, body) => api.recordNoticeEvent(companyId, csrf, noticeId, body)
  }), [companyId, csrf]);
  const inspectionApi = useMemo<InspectionApi>(() => ({
    setup: () => api.inspectionSetup(companyId),
    submit: (truckId, body) => api.submitInspection(companyId, csrf, truckId, body)
  }), [companyId, csrf]);
  const loadPricing = useCallback(() => api.pricingHistory(companyId, selectedJobId), [companyId, selectedJobId]);
  const dispatchMeasurementsApi = useMemo<DispatchMeasurementsApi>(() => ({
    load: () => api.measurements(companyId, selectedJobId),
    odometerForDriver: body => api.recordOdometerForDriver(companyId, csrf, selectedJobId, body),
    relayReport: body => api.relayDriverReport(companyId, csrf, selectedJobId, body),
    correctOdometer: body => api.correctOdometer(companyId, csrf, selectedJobId, body),
    deadhead: body => api.recordDeadhead(companyId, csrf, selectedJobId, body),
    routingEstimate: body => api.recordRoutingEstimate(companyId, csrf, selectedJobId, body)
  }), [companyId, csrf, selectedJobId]);
  const routesApi = useMemo<RoutesApi>(() => ({
    status: jobId => api.routeStatus(companyId, jobId),
    lookup: jobId => api.routeLookup(companyId, csrf, jobId),
    choose: (jobId, token) => api.routeChoose(companyId, csrf, jobId, token)
  }), [companyId, csrf]);
  const issueInvoice = useCallback((body: InvoiceRequest) => api.issueInvoice(companyId, csrf, selectedJobId, body), [companyId, csrf, selectedJobId]);
  const loadApprovers = useCallback(() => api.approvers(companyId), [companyId]);
  const searchCustomers = useCallback((query: string) => api.customers(companyId, query || undefined), [companyId]);
  const loadCustomerContacts = useCallback((customerId: string) => api.contacts(companyId, customerId), [companyId]);
  const importApi = useMemo<ImportApi>(() => ({
    read: file => api.importRead(companyId, csrf, file),
    preview: (file, mapping) => api.importPreview(companyId, csrf, file, mapping),
    run: (file, mapping, sha, plan) => api.importCustomers(companyId, csrf, file, mapping, sha, plan)
  }), [companyId, csrf]);
  const callImportApi = useMemo<CallImportApi>(() => ({
    read: file => api.callImportRead(companyId, csrf, file),
    preview: (file, mapping, source) => api.callImportPreview(companyId, csrf, file, mapping, source),
    run: (file, mapping, sha, plan, source) => api.importCalls(companyId, csrf, file, mapping, sha, plan, source)
  }), [companyId, csrf]);
  const [customerListRound, setCustomerListRound] = useState(0);
  const loadCustomerHistory = useCallback((customerId: string) => api.customerHistory(companyId, customerId), [companyId]);
  const selectedJobCustomer = useMemo(() => selectedJob?.customer_id ? customers.find(item => item.id === selectedJob.customer_id) ?? null : null, [customers, selectedJob]);
  const [selectedAssignment, setSelectedAssignment] = useState<JobAssignment | null>(null);
  // Bumped after every assign or queue check, so a queued assignment (which changes neither
  // the job's version nor its status) still shows who has the call.
  const [assignmentRound, setAssignmentRound] = useState(0);
  useEffect(() => {
    setSelectedAssignment(null);
    if (!companyId || !selectedJob || driverMode) return;
    let live = true;
    // Office view only; a role without it (403) simply shows no driver line.
    api.jobAssignment(companyId, selectedJob.id).then(found => { if (live) setSelectedAssignment(found ?? null); }).catch(() => undefined);
    return () => { live = false; };
  }, [companyId, selectedJob?.id, selectedJob?.version, selectedJob?.status, driverMode, assignmentRound]);

  function actionKey(action: string): string {
    const existing = actionKeys[action];
    if (existing) return existing;
    const created = crypto.randomUUID();
    setActionKeys(current => current[action] ? current : { ...current, [action]: created });
    return created;
  }

  function clearActionKey(action: string) {
    setActionKeys(current => {
      const next = { ...current };
      delete next[action];
      return next;
    });
  }

  function clearRejectedActionKey(error: unknown, action: string) {
    if (error instanceof ApiError && [400, 409, 422].includes(error.status)) clearActionKey(action);
  }

  const reportError = useCallback((err: unknown) => {
    setError(explain(err));
    if (err instanceof ApiError) {
      if (err.retryAfterSeconds > 0) setRetryAfter(err.retryAfterSeconds);
      if (err.code === "mfa_enrollment_required") setScreen("enroll");
      if (err.code === "mfa_verification_required") {
        setUser(null); setCsrf(""); setScreen("login");
      }
    }
  }, []);
  const openFromHistory = useCallback(async (jobId: string) => {
    if (!jobs.some(row => row.id === jobId)) {
      try {
        const found = await api.job(companyId, jobId);
        setJobs(current => [found, ...current.filter(row => row.id !== jobId)]);
      } catch (err) { reportError(err); return; }
    }
    setPage("dispatch");
    openCall(jobId);
  }, [jobs, companyId, reportError]);
  const editCallApi: EditCallApi = useMemo(() => ({
    vehicle: jobId => api.jobVehicle(companyId, jobId),
    saveDetails: (job, changes, reason, reprice) => api.updateJob(companyId, csrf, job.id, job.version, changes, reason, reprice),
    saveVehicle: async (jobId, version, vehicle, reason, reprice) => { await api.setJobVehicle(companyId, csrf, jobId, version, vehicle, reason, reprice); },
    reload: jobId => api.job(companyId, jobId)
  }), [companyId, csrf]);
  /** Look up map points for a call's addresses. Quiet unless asked: a call works without a pin. */
  const placeOnMap = useCallback(async (job: Job, quiet: boolean) => {
    try {
      const result = await api.locateJob(companyId, csrf, job.id, job.version);
      setJobs(current => current.map(row => row.id === result.job.id ? { ...row, ...result.job } : row));
      if (!quiet) {
        const missed = result.not_found.map(kind => kind === "pickup" ? "the pickup" : "the destination");
        setJobActionMessage(missed.length
          ? `Couldn't find ${missed.join(" or ")} on the map. Check the street address, city and state.`
          : result.located.length ? "The call is on the map." : "The call's addresses are already on the map.");
      }
    } catch (err) {
      if (!quiet) reportError(err);
    }
  }, [companyId, csrf, reportError]);
  const callEdited = useCallback((job: Job, message: string) => {
    setJobs(current => current.map(row => row.id === job.id ? { ...row, ...job } : row));
    if (message) { setEditOpen(false); setJobActionMessage(message); }
    if (needsMapPoint(job)) void placeOnMap(job, true);
  }, [placeOnMap]);
  const refreshJobs = useCallback(async () => {
    try { setJobs(await api.jobs(companyId)); } catch (err) { reportError(err); }
  }, [companyId, reportError]);

  useEffect(() => {
    if (retryAfter <= 0) return;
    const timer = window.setTimeout(() => setRetryAfter(value => Math.max(0, value - 1)), 1000);
    return () => window.clearTimeout(timer);
  }, [retryAfter]);

  useEffect(() => {
    // Never carry a customer picked in one company into another company's call form.
    setCustomers([]); setCustomerSelection(""); setCustomerContacts([]);
  }, [companyId]);

  useEffect(() => {
    if (screen !== "workspace" || !companyId || page === "security") return;
    let live = true;
    api.customers(companyId).then(rows => { if (live) setCustomers(rows); }).catch(err => {
      if (live && (!(err instanceof ApiError) || err.status !== 403)) reportError(err);
    });
    return () => { live = false; };
  }, [screen, companyId, page, reportError]);

  useEffect(() => {
    if (screen !== "workspace" || !companyId || page === "security" || !customerSelection || customerSelection === NEW_CUSTOMER) {
      setCustomerContacts([]);
      return;
    }
    let live = true;
    api.contacts(companyId, customerSelection).then(rows => { if (live) setCustomerContacts(rows); }).catch(err => {
      if (live) reportError(err);
    });
    return () => { live = false; };
  }, [screen, companyId, page, customerSelection, reportError]);

  useEffect(() => {
    if (screen !== "workspace" || !companyId || page === "security" || !selectedJobId) {
      setJobHistory([]);
      return;
    }
    let live = true;
    setJobHistory([]); setHistoryFailed(false); setHistoryLoading(true);
    api.history(companyId, selectedJobId).then(rows => { if (live) setJobHistory(rows); }).catch(err => {
      if (live) { setHistoryFailed(true); reportError(err); }
    }).finally(() => { if (live) setHistoryLoading(false); });
    return () => { live = false; };
  }, [screen, companyId, page, selectedJobId, reportError]);

  useEffect(() => {
    if (screen !== "workspace" || !csrf) return;
    let live = true;
    api.mfaStatus(csrf).then(status => { if (live) setMfaStatus(status); }).catch(err => { if (live) reportError(err); });
    return () => { live = false; };
  }, [screen, csrf, reportError]);

  const enterWorkspace = useCallback(async () => {
    const [profile, memberships] = await Promise.all([api.me(), api.companies()]);
    setCsrf(profile.csrf_token);
    setUser(profile);
    setCompanies(memberships);
    const preferred = localStorage.getItem("stm.company_id");
    const chosen = memberships.find(item => item.company_id === preferred) ?? memberships[0];
    setCompanyId(chosen?.company_id ?? "");
    setScreen("workspace");
  }, []);

  useEffect(() => {
    if (accountLink) { setScreen("account-link"); return; }
    if (inviteToken) { setScreen("invite"); return; }
    let live = true;
    api.me().then(async profile => {
      if (!live) return;
      setUser(profile);
      setCsrf(profile.csrf_token);
      const memberships = await api.companies();
      if (!live) return;
      setCompanies(memberships);
      const preferred = localStorage.getItem("stm.company_id");
      setCompanyId((memberships.find(item => item.company_id === preferred) ?? memberships[0])?.company_id ?? "");
      setScreen("workspace");
    }).catch(() => { if (live) setScreen("login"); });
    return () => { live = false; };
  }, [inviteToken, accountLink]);

  useEffect(() => {
    if (screen !== "workspace" || !companyId || !csrf || page === "security") return;
    let live = true;
    setError("");
    if (page === "driver") {
      // A dispatcher or owner who also has a driver profile can work their own assigned jobs
      // in the phone view. The server still decides which jobs are theirs (/me/jobs).
      api.myJobs(companyId).then(rows => { if (live) { setJobs(rows); setDriverMode(true); } })
        .catch(err => { if (live) reportError(err); });
      return () => { live = false; };
    }
    api.jobs(companyId).then(async rows => {
      if (!live) return;
      setJobs(rows);
      setDriverMode(false);
      try {
        const [driverRows, truckRows] = await Promise.all([api.drivers(companyId), api.trucks(companyId)]);
        if (live) {
          setDrivers(driverRows); setTrucks(truckRows);
          setSelectedDriverId("");
          setSelectedTruckId("");
        }
      } catch { /* Fleet permissions are separate from job-list access. */ }
    }).catch(async err => {
      if (!live) return;
      if (err instanceof ApiError && err.code === "mfa_enrollment_required") {
        try { setMfaStatus(await api.mfaStatus(csrf)); setScreen("enroll"); }
        catch { reportError(err); }
      } else if (err instanceof ApiError && err.code === "mfa_verification_required") {
        setError("This session predates your current authenticator setup. Sign in again and complete two-factor verification."); setUser(null); setCsrf(""); setScreen("login");
      } else if (err instanceof ApiError && err.status === 403) {
        try { setJobs(await api.myJobs(companyId)); setDriverMode(true); }
        catch { reportError(err); }
      } else reportError(err);
    });
    return () => { live = false; };
  }, [screen, companyId, csrf, reportError, page]);

  useEffect(() => {
    if (!enrollment) { setQr(""); return; }
    let live = true;
    QRCode.toDataURL(enrollment.otpauth_uri, { width: 220, margin: 2, errorCorrectionLevel: "M" })
      .then(value => { if (live) setQr(value); })
      .catch(() => { if (live) setError("QR generation failed. Use the manual setup key below."); });
    return () => { live = false; };
  }, [enrollment]);

  async function signIn(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (retryAfter > 0) return;
    const form = event.currentTarget;
    const email = (form.elements.namedItem("email") as HTMLInputElement).value;
    const secret = (form.elements.namedItem("password") as HTMLInputElement).value;
    setBusy(true); setError("");
    try {
      const preAuth = await api.preAuthCsrf();
      const result = await api.loginWithPreAuth(email, secret, preAuth.csrf_token);
      setPendingEmail(result.email);
      setCsrf(result.csrf_token);
      if (result.mfa_required) setScreen("verify");
      else await enterWorkspace();
    } catch (err) { reportError(err); }
    finally { setBusy(false); }
  }

  async function verify(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); if (retryAfter > 0) return; setBusy(true); setError("");
    try {
      await api.verifyMfa(csrf, recoveryMode ? { recovery_code: code.trim() } : { code: code.trim() });
      await enterWorkspace();
    } catch (err) { reportError(err); }
    finally { setBusy(false); }
  }

  async function beginEnrollment(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); if (retryAfter > 0) return; setBusy(true); setError("");
    try { setEnrollment(await api.beginMfa(csrf, password)); setPassword(""); }
    catch (err) { reportError(err); }
    finally { setBusy(false); }
  }

  async function confirmEnrollment(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); if (retryAfter > 0) return; setBusy(true); setError("");
    try {
      const result = await api.confirmMfa(csrf, code.trim());
      setRecoveryCodes(result.recovery_codes);
      setRecoverySaved(false);
      setCode("");
      setScreen("recovery");
    } catch (err) { reportError(err); }
    finally { setBusy(false); }
  }

  async function signOut() {
    setBusy(true);
    try { await api.logout(csrf); } catch { /* An expired session is already unusable. */ }
    setUser(null); setCompanies([]); setCompanyId(""); setCsrf(""); setJobs([]);
    setRecoveryCodes([]); setEnrollment(null); setError(""); setScreen("login"); setBusy(false);
  }

  async function chooseCompany(id: string) {
    setCompanyId(id); localStorage.setItem("stm.company_id", id);
    setJobs([]); setDrivers([]); setTrucks([]); setSelectedJobId(""); setPendingEstimate(null); setCustomerAccepted(false);
  }

  async function createCall(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); if (!companyId || retryAfter > 0) return;
    const paper = paperCallFields(paperCall);
    if ("error" in paper) { setError(paper.error); return; }
    setBusy(true); setError("");
    try {
      let customerId = customerSelection && customerSelection !== NEW_CUSTOMER ? customerSelection : "";
      if (customerSelection === NEW_CUSTOMER) {
        if (!customerName.trim() || !customerPhone.trim()) {
          setError("Enter the customer's name and phone number.");
          return;
        }
        const matches = await findExistingCustomers({
          customers: search => api.customers(companyId, search),
          contacts: id => api.contacts(companyId, id)
        }, customerName, customerPhone);
        if (matches.length > 1) {
          setError("More than one customer matches that name and phone. Select the correct existing customer instead.");
          return;
        }
        if (matches.length === 1) {
          customerId = matches[0].id;
        } else {
          const contacts: { kind: "phone" | "email"; value: string; label: string; sms_consent?: boolean }[] = [
            { kind: "phone", value: customerPhone.trim(), label: "Primary", sms_consent: smsConsent }
          ];
          if (customerEmail.trim()) contacts.push({ kind: "email", value: customerEmail.trim(), label: "Primary" });
          const customerBody = { customer_type: customerType, display_name: customerName.trim(), contacts };
          const customerAction = customerActionName(companyId, customerBody);
          let createdCustomer: Customer;
          try {
            createdCustomer = await api.createCustomer(companyId, csrf, customerBody, actionKey(customerAction));
          } catch (err) { clearRejectedActionKey(err, customerAction); throw err; }
          clearActionKey(customerAction);
          customerId = createdCustomer.id;
        }
        setCustomerSelection(customerId);
        setCustomers(await api.customers(companyId));
        setCustomerContacts(await api.contacts(companyId, customerId));
      }

      const vehicle: Record<string, unknown> = {};
      if (serviceType === "tow") {
        if (vehicleClass) vehicle.vehicle_class = vehicleClass;
        if (vehicleWeight.trim()) vehicle.weight_lbs = Number(vehicleWeight);
        if (lowClearance) vehicle.low_clearance = lowClearance === "yes";
      }
      const idempotencyKey = actionKey(`create-job:${companyId}`);
      const created = await api.createJob(companyId, csrf, {
        source: webRequest ? "web" : "phone", service_type: serviceType, pickup_address: pickup.trim(),
        // The website's GPS pin, only while the pickup is still the address they sent with it.
        ...(webRequest?.pickup_lat && webRequest.pickup_lng && pickup.trim() === webRequest.pickup_address
          ? { pickup_lat: webRequest.pickup_lat, pickup_lng: webRequest.pickup_lng } : {}),
        ...(customerId ? { customer_id: customerId } : {}),
        ...(destination.trim() ? { destination_address: destination.trim() } : {}),
        ...(pickupNotes.trim() ? { pickup_notes: pickupNotes.trim() } : {}),
        ...towAuthorityField(serviceType, towAuthority),
        ...(Object.keys(vehicle).length ? { vehicle } : {}),
        ...paper.fields
      }, idempotencyKey);
      if (webRequest) {
        try {
          await api.acceptWebRequest(companyId, csrf, webRequest.id, created.id);
        } catch (err) {
          setJobActionMessage(`Call #${created.number} was created, but the website request couldn't be marked as taken (${err instanceof Error ? err.message : "error"}). Dismiss it from Web tow requests.`);
        }
        setWebRequest(null); setWebRequestsRound(round => round + 1);
      }
      setNewCallOpen(false); setServiceType(""); setTowAuthority(""); setPickup(""); setDestination(""); setPickupNotes(""); setVehicleClass(""); setVehicleWeight(""); setLowClearance("");
      setCustomerSelection(""); setCustomerName(""); setCustomerPhone(""); setCustomerEmail(""); setSmsConsent(false); setCustomerContacts([]);
      setPaperCall(emptyPaperCall);
      clearActionKey(`create-job:${companyId}`);
      if (created.paper_ref) setJobActionMessage(`Paper call ${created.paper_ref} entered as job #${created.number}. Write #${created.number} next to it on the run sheet.`);
      setSelectedJobId(created.id); setPendingEstimate(null); setCustomerAccepted(false); setLoadedMiles(""); setLoadedMilesRoute("");
      setJobs(await api.jobs(companyId));
      void placeOnMap(created, true);
    } catch (err) { clearRejectedActionKey(err, `create-job:${companyId}`); reportError(err); }
    finally { setBusy(false); }
  }

  async function addJobNote(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!companyId || !selectedJobId || !noteText.trim() || busy || retryAfter > 0) return;
    setBusy(true); setError("");
    const noteAction = noteActionName(companyId, selectedJobId, noteText.trim());
    try {
      // Same key on retry: a lost response can't append the note twice.
      await api.addNote(companyId, csrf, selectedJobId, noteText.trim(), actionKey(noteAction));
      clearActionKey(noteAction);
      setNoteText("");
      setJobHistory(await api.history(companyId, selectedJobId)); setHistoryFailed(false);
      setJobActionMessage("Dispatch note added to the job history.");
    } catch (err) { clearRejectedActionKey(err, noteAction); reportError(err); }
    finally { setBusy(false); }
  }

  async function createEstimate(job: Job) {
    if (!companyId || retryAfter > 0) return;
    if (!["tow", "jump_start", "lockout", "tire_change"].includes(job.service_type)) {
      setError("This service does not have an active company rate schedule yet.");
      return;
    }
    setBusy(true); setError(""); setJobActionMessage("");
    try {
      const towMeasurements: Record<string, { value: string; source: string }> = {
        deadhead_miles: { value: deadheadMiles.trim(), source: "dispatcher_entered" }
      };
      if (Number(winchFeet) > 0) {
        towMeasurements.winch_feet = { value: winchFeet.trim(), source: "dispatcher_entered" };
      }
      if (skatesDollies === "1") {
        towMeasurements.skates_dollies = { value: skatesDollies, source: "dispatcher_entered" };
      }
      const body = job.service_type === "tow"
        ? { loaded_miles: loadedMiles.trim(), loaded_miles_source: loadedMilesRoute ? "routing_estimate" : "dispatcher_entered", measurements: towMeasurements }
        : { measurements: { service_distance_miles: { value: serviceDistanceMiles.trim(), source: "dispatcher_entered" } } };
      const estimateAction = estimateActionName(companyId, job.id, body);
      let estimate: Snapshot;
      try {
        // Same key on retry: a lost response can't leave two sent estimates on the job.
        estimate = await api.estimate(companyId, csrf, job.id, body, actionKey(estimateAction));
      } catch (err) { clearRejectedActionKey(err, estimateAction); throw err; }
      clearActionKey(estimateAction);
      setPendingEstimate(estimate);
      setCustomerAccepted(false);
      setJobActionMessage(`Estimate prepared: ${new Intl.NumberFormat("en-US", { style: "currency", currency: estimate.currency }).format(estimate.total_minor / 100)}. Record acceptance only after the customer agrees.`);
    } catch (err) { reportError(err); }
    finally { setBusy(false); }
  }

  async function acceptEstimate(job: Job) {
    if (!companyId || !pendingEstimate || !customerAccepted || retryAfter > 0) return;
    setBusy(true); setError(""); setJobActionMessage("");
    try {
      const fresh = await api.job(companyId, job.id);
      const quote = await api.acceptQuote(companyId, csrf, job.id, pendingEstimate.id, fresh.version);
      setPendingEstimate(null); setCustomerAccepted(false); setRequoteOpen(false);
      const total = new Intl.NumberFormat("en-US", { style: "currency", currency: quote.currency }).format(quote.total_minor / 100);
      setJobActionMessage(["new", "quoted"].includes(fresh.status)
        ? `Customer acceptance recorded. Accepted quote: ${total}. You can now assign a driver and truck.`
        : `Customer acceptance recorded. The call's new accepted quote is ${total}.`);
      setJobs(await api.jobs(companyId));
    } catch (err) { reportError(err); }
    finally { setBusy(false); }
  }

  async function assignAndDispatch(job: Job) {
    if (!companyId || !selectedDriverId || !selectedTruckId || retryAfter > 0) return;
    setBusy(true); setError(""); setJobActionMessage("");
    const assignmentKey = `assignment:${job.id}`;
    const dispatchKey = `status:${job.id}:dispatched`;
    try {
      let assignment: { state: string };
      try {
        assignment = await api.assignJob(companyId, csrf, job.id, selectedDriverId, selectedTruckId, actionKey(assignmentKey), overrideReason);
      } catch (err) {
        // An earlier try may have assigned the driver and then failed to dispatch.
        // Pick that assignment up instead of leaving the job stuck.
        if (!(err instanceof ApiError && err.status === 409)) throw err;
        clearRejectedActionKey(err, assignmentKey);
        const existing = (await api.driverQueue(companyId, selectedDriverId)).find(item => item.job_id === job.id);
        if (!existing) throw err;
        assignment = existing;
      }
      if (assignment.state !== "active") {
        setJobActionMessage("Assignment added to the driver's queue. It will become dispatch-ready when the driver is free.");
        return;
      }
      const fresh = await api.job(companyId, job.id);
      await api.changeStatus(companyId, csrf, fresh, "dispatched", actionKey(dispatchKey));
      clearActionKey(dispatchKey);
      setJobActionMessage("Driver and truck assigned. Job dispatched successfully.");
      setJobs(await api.jobs(companyId));
      setOverrideReason("");
    } catch (err) {
      clearRejectedActionKey(err, assignmentKey); clearRejectedActionKey(err, dispatchKey); reportError(err);
      if (err instanceof ApiError && err.code === "quote_required") setRequoteOpen(true);
    }
    finally { setBusy(false); setAssignmentRound(round => round + 1); }
  }

  async function putOnDuty(driverId: string) {
    if (!companyId || retryAfter > 0) return;
    setBusy(true); setError(""); setJobActionMessage("");
    try {
      await api.setDuty(companyId, csrf, driverId, "on_duty");
      setDrivers(await api.drivers(companyId));
      setSelectedDriverId(driverId);
    } catch (err) { reportError(err); }
    finally { setBusy(false); }
  }

  async function checkQueueAndDispatch(job: Job) {
    if (!companyId || !selectedDriverId || retryAfter > 0) return;
    setBusy(true); setError(""); setJobActionMessage("");
    try {
      const queue = await api.driverQueue(companyId, selectedDriverId);
      const assignment = queue.find(item => item.job_id === job.id);
      if (!assignment) {
        setJobActionMessage("No active or queued assignment for this job and driver was found.");
        return;
      }
      if (assignment.state !== "active") {
        setJobActionMessage("The assignment is still queued. It will promote automatically when the driver's current job ends.");
        return;
      }
      const fresh = await api.job(companyId, job.id);
      const dispatchKey = `status:${job.id}:dispatched`;
      await api.changeStatus(companyId, csrf, fresh, "dispatched", actionKey(dispatchKey));
      clearActionKey(dispatchKey);
      setJobActionMessage("The queued assignment is now active and the job has been dispatched.");
      setJobs(await api.jobs(companyId));
    } catch (err) {
      clearRejectedActionKey(err, `status:${job.id}:dispatched`); reportError(err);
      if (err instanceof ApiError && err.code === "quote_required") setRequoteOpen(true);
    }
    finally { setBusy(false); setAssignmentRound(round => round + 1); }
  }

  async function regenerateCodes() {
    if (retryAfter > 0 || code.trim().length !== 6) return;
    setBusy(true); setError(""); setJobActionMessage("");
    try {
      const result = await api.regenerateRecoveryCodes(csrf, code.trim());
      setRecoveryCodes(result.recovery_codes); setRecoverySaved(false); setCode("");
      setMfaStatus(await api.mfaStatus(csrf));
      setJobActionMessage("New recovery codes generated. All previous recovery codes are now invalid.");
    } catch (err) { reportError(err); }
    finally { setBusy(false); }
  }

  async function disableMfa() {
    if (retryAfter > 0 || !password || code.trim().length !== 6) return;
    setBusy(true); setError(""); setJobActionMessage("");
    try {
      await api.disableMfa(csrf, password, code.trim());
      setPassword(""); setCode(""); setRecoveryCodes([]); setRecoverySaved(false);
      setMfaStatus(await api.mfaStatus(csrf));
      setJobs([]); setDrivers([]); setTrucks([]); setSelectedJobId("");
      setPage("security");
      setJobActionMessage("Two-factor has been disabled. All signed-in sessions have had their previous verification cleared.");
    } catch (err) { reportError(err); }
    finally { setBusy(false); }
  }

  const renameCompany = useCallback(async (name: string) => {
    const updated = await api.renameCompany(companyId, csrf, name);
    setCompanies(current => current.map(item => item.company_id === updated.company_id ? { ...item, name: updated.name } : item));
    setBranding(current => current && current.company_id === updated.company_id ? { ...current, name: updated.name } : current);
    return updated.name;
  }, [companyId, csrf]);
  const brandingApi = useMemo<BrandingApi>(() => ({
    update: changes => api.updateBranding(companyId, csrf, changes),
    setLogo: (contentType, data) => api.setLogo(companyId, csrf, contentType, data),
    removeLogo: () => api.removeLogo(companyId, csrf)
  }), [companyId, csrf]);
  const storageRateApi = useMemo<StorageRateApi>(() => ({
    load: () => api.storageRate(companyId),
    save: dailyRate => api.setStorageRate(companyId, csrf, dailyRate)
  }), [companyId, csrf]);
  const webRequestsApi = useMemo<WebRequestsApi>(() => ({
    list: queue => api.webRequests(companyId, "new", queue),
    dismiss: (id, reason) => api.dismissWebRequest(companyId, csrf, id, reason)
  }), [companyId, csrf]);
  const webIntakeApi = useMemo<WebIntakeApi>(() => ({
    load: () => api.webIntake(companyId),
    createKey: () => api.createWebIntakeKey(companyId, csrf),
    removeKey: () => api.removeWebIntakeKey(companyId, csrf),
    setAlertEmail: email => api.setWebIntakeAlertEmail(companyId, csrf, email)
  }), [companyId, csrf]);

  function takeWebRequest(request: WebRequest) {
    const fill = webRequestPrefill(request);
    setCustomerSelection(NEW_CUSTOMER); setCustomerType("individual");
    setCustomerName(fill.name); setCustomerPhone(fill.phone); setCustomerEmail(fill.email); setSmsConsent(false);
    setPickup(fill.pickup); setDestination(fill.destination); setPickupNotes(fill.pickupNotes);
    setServiceType(fill.serviceType); setTowAuthority("");
    setVehicleClass(""); setVehicleWeight(""); setLowClearance(""); setPaperCall(emptyPaperCall);
    setWebRequest(request); setError(""); setNewCallOpen(true);
  }
  function openNewCall() { setWebRequest(null); setNewCallOpen(true); }
  function closeNewCall() {
    if (webRequest) {
      // Don't leave one customer's details sitting in the next New call.
      setServiceType(""); setTowAuthority(""); setPickup(""); setDestination(""); setPickupNotes("");
      setCustomerSelection(""); setCustomerName(""); setCustomerPhone(""); setCustomerEmail(""); setSmsConsent(false);
    }
    setWebRequest(null); setNewCallOpen(false);
  }

  async function advance(job: Job) {
    const next = nextDriverStatus(job);
    if (!next || !companyId || retryAfter > 0) return;
    setBusy(true); setError("");
    try {
      const statusKey = `status:${job.id}:${next}`;
      const updated = await api.changeStatus(companyId, csrf, job, next, actionKey(statusKey));
      clearActionKey(statusKey);
      setJobs(current => current.map(item => item.id === updated.id ? updated : item));
    } catch (err) { clearRejectedActionKey(err, `status:${job.id}:${next}`); reportError(err); }
    finally { setBusy(false); }
  }

  async function officeStatusChange(job: Job, toStatus: string, reason: string): Promise<boolean> {
    if (!companyId || retryAfter > 0) return false;
    setBusy(true); setError(""); setJobActionMessage("");
    const statusKey = `office-status:${job.id}:${job.version}:${toStatus}`;
    try {
      const updated = await api.changeStatus(companyId, csrf, job, toStatus, actionKey(statusKey), reason);
      clearActionKey(statusKey);
      setJobs(current => current.map(item => item.id === updated.id ? updated : item));
      setJobActionMessage(`Job #${updated.number} is now ${statusLabel(updated.status).toLowerCase()}.`);
      return true;
    } catch (err) { clearRejectedActionKey(err, statusKey); reportError(err); return false; }
    finally { setBusy(false); }
  }

  if (screen === "loading") return <main className="loading-screen"><span className="brand-mark">{brandParts(null).mark}</span><p>Checking your secure session…</p></main>;

  if (screen === "invite" && inviteToken) return <main className="auth-screen"><section className="auth-card">
    <Brand />
    <AcceptInvite token={inviteToken} preAuth={loadPreAuth} preview={api.previewInvite} accept={api.acceptInvite} done={finishInvite} />
  </section></main>;

  if (screen === "account-link" && accountLink) return <main className="auth-screen"><section className="auth-card">
    <Brand />
    {accountLink.kind === "reset"
      ? <ResetPassword token={accountLink.token} preAuth={loadPreAuth} complete={api.completePasswordReset} done={finishAccountLink} />
      : <VerifyEmailLink token={accountLink.token} preAuth={loadPreAuth} verify={api.verifyEmail} done={finishAccountLink} />}
  </section></main>;

  if (screen === "forgot") return <main className="auth-screen"><section className="auth-card">
    <Brand />
    <ForgotPassword preAuth={loadPreAuth} request={api.requestPasswordReset} back={() => { setError(""); setScreen("login"); }} />
  </section></main>;

  if (screen === "login") return <main className="auth-screen"><section className="auth-card">
    <Brand /><p className="eyebrow">SECURE WORKSPACE</p><h1>Welcome back.</h1>
    <p className="muted">Sign in to your towing operations workspace.</p>
    {loginNotice && <p className="success-note" role="status">{loginNotice}</p>}
    <form onSubmit={signIn}>
      <label>Email address<input name="email" type="email" autoComplete="username" required /></label>
      <label>Password<input name="password" type="password" autoComplete="current-password" required /></label>
      {error && <p className="error" role="alert">{error}{retryAfter > 0 ? ` Try again in ${retryAfter} seconds.` : ""}</p>}
      <button className="primary full" disabled={busy || retryAfter > 0}>{busy ? "Signing in…" : "Sign in"}</button>
    </form>
    <button type="button" className="text-button" onClick={() => { setError(""); setLoginNotice(""); setScreen("forgot"); }}>Forgot your password?</button>
    <p className="fine-print">Access is provided by your company administrator. Self-service sign-up is not enabled.</p>
  </section></main>;

  if (screen === "verify") return <main className="auth-screen"><section className="auth-card">
    <Brand /><p className="eyebrow">TWO-FACTOR AUTHENTICATION</p><h1>Verify it’s you.</h1>
    <p className="muted">Enter a code from your authenticator app{pendingEmail ? ` for ${pendingEmail}` : ""}.</p>
    <form onSubmit={verify}>
      <label>{recoveryMode ? "Recovery code" : "6-digit authenticator code"}
        <input value={code} onChange={event => setCode(event.target.value)} inputMode={recoveryMode ? "text" : "numeric"} autoComplete="one-time-code" required />
      </label>
      {error && <p className="error" role="alert">{error}{retryAfter > 0 ? ` Try again in ${retryAfter} seconds.` : ""}</p>}
      <button className="primary full" disabled={busy || retryAfter > 0 || !code.trim()}>{busy ? "Verifying…" : "Verify and continue"}</button>
    </form>
    <button className="text-button" onClick={() => { setRecoveryMode(value => !value); setCode(""); setError(""); }}>{recoveryMode ? "Use authenticator app instead" : "Use a recovery code"}</button>
    <button className="text-button subdued" onClick={() => { setScreen("login"); setError(""); }}>Back to sign in</button>
  </section></main>;

  if (screen === "enroll") return <main className="auth-screen"><section className="auth-card enroll-card">
    <Brand /><p className="eyebrow">ACCOUNT SECURITY</p><h1>Set up your authenticator.</h1>
    {!enrollment ? <>
      <p className="muted">Company administrators must enroll before accessing company operations. You’ll need an authenticator app and your account password.</p>
      <form onSubmit={beginEnrollment}>
        <label>Current password<input type="password" value={password} onChange={event => setPassword(event.target.value)} autoComplete="current-password" required /></label>
        {error && <p className="error" role="alert">{error}{retryAfter > 0 ? ` Try again in ${retryAfter} seconds.` : ""}</p>}
        <button className="primary full" disabled={busy || retryAfter > 0}>{busy ? "Preparing setup…" : "Generate setup QR code"}</button>
      </form>
    </> : <>
      <p className="muted">Scan with Google Authenticator, Microsoft Authenticator, 1Password or another TOTP app.</p>
      {qr && <img className="qr-code" src={qr} alt="Authenticator setup QR code" />}
      <div className="secret-box"><span>Manual setup key</span><code>{enrollment.secret}</code></div>
      <form onSubmit={confirmEnrollment}>
        <label>Enter the 6-digit code from your app<input value={code} onChange={event => setCode(event.target.value)} inputMode="numeric" autoComplete="one-time-code" maxLength={6} required /></label>
        {error && <p className="error" role="alert">{error}</p>}
        <button className="primary full" disabled={busy || retryAfter > 0 || code.trim().length !== 6}>{busy ? "Confirming…" : "Confirm authenticator"}</button>
      </form>
    </>}
  </section></main>;

  if (screen === "recovery") return <main className="auth-screen"><section className="auth-card enroll-card">
    <Brand /><p className="eyebrow">SAVE THESE BEFORE CONTINUING</p><h1>Your recovery codes.</h1>
    <p className="muted">Each code works once. They are shown only this time. Store them somewhere private and secure, separate from your phone.</p>
    <div className="recovery-grid">{recoveryCodes.map(item => <code key={item}>{item}</code>)}</div>
    <button className="secondary full" onClick={() => navigator.clipboard?.writeText(recoveryCodes.join("\n"))}>Copy recovery codes</button>
    <label className="check-row"><input type="checkbox" checked={recoverySaved} onChange={event => setRecoverySaved(event.target.checked)} /> I saved these recovery codes somewhere safe.</label>
    <button className="primary full" disabled={!recoverySaved} onClick={() => { setRecoveryCodes([]); setRecoverySaved(false); setEnrollment(null); setScreen("workspace"); }}>Continue to workspace</button>
  </section></main>;

  const settingsPages: Page[] = ["rates", "fleet", "team", "company", "security"];
  const inSettings = settingsPages.includes(page);
  const go = (next: Page) => { setPage(next); setError(""); };
  const navLink = (target: Page, label: string, className: string, active = page === target) =>
    <button type="button" className={active ? `${className} active` : className} aria-current={active ? "page" : undefined} onClick={() => go(target)}>{label}</button>;
  const pageTitle = page === "security" ? "Account security" : page === "customers" && !driverMode ? "Customers" : page === "rates" && !driverMode ? "Rate schedules" : page === "fleet" && !driverMode ? "Drivers & fleet" : page === "impound" && !driverMode ? "Impound lot" : page === "receivables" && !driverMode ? "Receivables" : page === "reports" && !driverMode ? "Reports" : page === "team" && !driverMode ? "Team" : page === "company" && !driverMode ? "Company profile" : driverMode ? "My jobs" : "Dispatch board";

  return <div className={driverMode ? "app-shell driver-shell" : "app-shell"}>
    <header className="app-topbar">
      <Brand name={company?.name} />
      <nav className="top-nav" aria-label="Main">
        {navLink("dispatch", forcedDriverMode ? "My jobs" : "Dispatching", "top-link")}
        {!forcedDriverMode && (hasOwnDriverProfile || page === "driver") && navLink("driver", "My driver jobs", "top-link")}
        {!forcedDriverMode && navLink("customers", "Customers", "top-link")}
        {!forcedDriverMode && navLink("impound", "Impounds", "top-link")}
        {!forcedDriverMode && navLink("receivables", "Accounts", "top-link")}
        {!forcedDriverMode && navLink("reports", "Reports", "top-link")}
        {navLink(forcedDriverMode ? "security" : "rates", "Settings", "top-link", inSettings)}
      </nav>
      <div className="topbar-actions">
        {companies.length > 1 && <select aria-label="Company" value={companyId} onChange={event => chooseCompany(event.target.value)}>{companies.map(item => <option key={item.company_id} value={item.company_id}>{item.name}</option>)}</select>}
        <span className="user-pill">{company && companies.length <= 1 && <strong>{company.name}</strong>}{user?.email}</span>
        <button type="button" className="topbar-button" onClick={signOut} disabled={busy}>Sign out</button>
      </div>
    </header>
    <div className={inSettings ? "workspace with-side-menu" : "workspace"}>
      {inSettings && <nav className="side-menu" aria-label="Settings">
        {!forcedDriverMode && navLink("rates", "Pricing", "side-link")}
        {!forcedDriverMode && navLink("fleet", "Drivers & trucks", "side-link")}
        {!forcedDriverMode && navLink("team", "Users", "side-link")}
        {!forcedDriverMode && navLink("company", "Company", "side-link")}
        {navLink("security", "Security & 2FA", "side-link")}
      </nav>}
      <main className="workspace-main">
      <div className="page-heading"><h1>{pageTitle}</h1></div>
      {page === "security" ? <div className="content-area">
        {user && <EmailVerificationPanel email={user.email} verified={user.email_verified === true} request={requestEmailVerification} />}
        <section className="panel security-panel">
          <div className="section-title"><div><p className="eyebrow">ACCOUNT PROTECTION</p><h2>Authenticator app</h2><p className="muted">Company administrators must enable two-factor authentication before managing company operations.</p></div></div>
          <p className="security-status">Status: <strong>{mfaStatus === null ? "Checking…" : mfaStatus.enrolled ? "Enabled" : "Not enabled"}</strong>{mfaStatus?.enrolled ? ` · ${mfaStatus.recovery_codes_left} unused recovery codes` : ""}</p>
          {mfaStatus === null ? <p className="muted">Loading your account security status…</p> : mfaStatus.enrolled ? <>
            <div className="security-form">
              <label>Current authenticator code<input value={code} onChange={event => setCode(event.target.value)} inputMode="numeric" autoComplete="one-time-code" maxLength={6} placeholder="6-digit code" /></label>
              <button className="secondary" disabled={busy || retryAfter > 0 || code.trim().length !== 6} onClick={regenerateCodes}>Replace recovery codes</button>
            </div>
            <div className="divider" />
            <h3>Turn off two-factor</h3>
            <p className="muted">This clears two-factor verification from every signed-in session. Re-enabling it will require fresh verification on each browser.</p>
            <label>Account password<input type="password" autoComplete="current-password" value={password} onChange={event => setPassword(event.target.value)} /></label>
            <button className="danger" disabled={busy || retryAfter > 0 || !password || code.trim().length !== 6} onClick={disableMfa}>Turn off two-factor</button>
          </> : <>
            <p className="muted">Set up an authenticator app and confirm it with a current six-digit code. Recovery codes are shown only once.</p>
            {!enrollment ? <form onSubmit={beginEnrollment}>
              <label>Current password<input type="password" value={password} onChange={event => setPassword(event.target.value)} autoComplete="current-password" required /></label>
              <button className="primary" disabled={busy || retryAfter > 0 || !password}>Begin setup</button>
            </form> : <>
              {qr && <img className="qr-code" src={qr} alt="Authenticator enrollment QR code" />}
              <div className="secret-box"><span>Manual setup key</span><code>{enrollment.secret}</code><button className="secondary" onClick={() => navigator.clipboard?.writeText(enrollment.secret)}>Copy key</button></div>
              <form onSubmit={confirmEnrollment}>
                <label>Six-digit authenticator code<input value={code} onChange={event => setCode(event.target.value)} inputMode="numeric" autoComplete="one-time-code" maxLength={6} required /></label>
                <button className="primary" disabled={busy || retryAfter > 0 || code.trim().length !== 6}>Confirm and enable</button>
              </form>
            </>}
          </>}
          {recoveryCodes.length > 0 && <div className="recovery-save">
            <h3>Save your recovery codes</h3><p className="muted">Each code works once. These codes replace any previous set and cannot be viewed again.</p>
            <div className="recovery-grid">{recoveryCodes.map(item => <code key={item}>{item}</code>)}</div>
            <button className="secondary" onClick={() => navigator.clipboard?.writeText(recoveryCodes.join("\n"))}>Copy all codes</button>
            <label className="check-row"><input type="checkbox" checked={recoverySaved} onChange={event => setRecoverySaved(event.target.checked)} /> I saved these recovery codes somewhere safe.</label>
            <button className="primary" disabled={!recoverySaved} onClick={() => { setRecoveryCodes([]); setRecoverySaved(false); }}>I saved them</button>
          </div>}
          {jobActionMessage && <p className="success-note" role="status">{jobActionMessage}</p>}
          {error && <p className="error" role="alert">{error}{retryAfter > 0 ? ` Try again in ${retryAfter} seconds.` : ""}</p>}
        </section>
      </div> : page === "rates" && company && !driverMode ? <div className="content-area">
        <RateSchedules key={company.company_id} list={listSchedules} revise={reviseSchedule} publish={publishSchedule} setPin={setApprovalPin} pinCode={pinCode} approverLabel={user?.email ?? "you"} sheets={listRateSheets} draftFromSheet={draftFromSheet} />
      </div> : page === "team" && company && !driverMode ? <div className="content-area">
        <Team key={company.company_id} team={teamApi} origin={window.location.origin} selfUserId={user?.user_id ?? ""} />
      </div> : page === "fleet" && company && !driverMode ? <div className="content-area">
        <FleetSetup key={company.company_id} fleet={fleetApi} upkeep={upkeepApi} />
      </div> : page === "impound" && company && !driverMode ? <div className="content-area">
        <ImpoundLot key={company.company_id} api={impoundApi} />
      </div> : page === "reports" && company && !driverMode ? <div className="content-area">
        <ReportsPage key={company.company_id} api={reportsApi} />
      </div> : page === "receivables" && company && !driverMode ? <div className="content-area">
        <ReceivablesPage key={company.company_id} api={paymentsApi} statements={statements} openJob={openFromHistory} />
      </div> : page === "company" && company && !driverMode ? <div className="content-area">
        <CompanyProfile key={company.company_id} company={company} rename={renameCompany} />
        {branding && branding.company_id === company.company_id && <BrandingSettings key={`${company.company_id}:branding`} branding={branding} api={brandingApi} onChange={setBranding} />}
        <StorageRateSettings key={`${company.company_id}:storage-rate`} api={storageRateApi} />
        <WebIntakeSettings key={`${company.company_id}:web-intake`} api={webIntakeApi} />
      </div> : page === "customers" && company && !driverMode ? <div className="content-area">
        <CustomerDirectory key={`${company.company_id}:${customerListRound}`} search={searchCustomers} contacts={loadCustomerContacts} history={loadCustomerHistory} openJob={openFromHistory} statements={statements} />
        <CustomerImport key={`${company.company_id}:import`} api={importApi} onImported={result => { if (result.created) setCustomerListRound(round => round + 1); }} />
        <CallImport key={`${company.company_id}:call-import`} api={callImportApi} onImported={result => { if (result.created) setCustomerListRound(round => round + 1); }} />
      </div> : <>
      {!company && <section className="panel empty-state"><h2>No company workspace yet</h2><p>Your account has no active company membership. Ask the platform administrator to finish company setup.</p></section>}
      {company && <div className="content-area">
        <div className="page-toolbar">
          {!driverMode && can("jobs.create") && <button className="primary" onClick={openNewCall}>+ New call</button>}
          <p className="fine-print">{company.name} · times in {company.timezone}</p>
        </div>
        {error && !(selectedJob && !driverMode && !newCallOpen) && <p className="error banner" role="alert">{error}{retryAfter > 0 ? ` Try again in ${retryAfter} seconds.` : ""}</p>}
        {driverMode ? <section className="driver-jobs">
          <TruckInspection key={`${companyId}:inspection`} api={inspectionApi} />
          <LocationSharing report={reportLocation} geo={typeof navigator !== "undefined" && "geolocation" in navigator ? navigator.geolocation : null} hasActiveJob={jobs.some(job => FIELD_EVIDENCE_STATUSES.has(job.status) && job.status !== "completed")} />
          {!jobs.length ? <div className="panel empty-state"><h2>No assigned jobs</h2><p>Your active and queued assignments will appear here.</p></div> : jobs.map(job => {
            const next = nextDriverStatus(job);
            return <article className="driver-job panel" key={job.id}>
              <div className="job-card-top"><span className="job-number">#{job.number}</span><span className={`status-chip status-${job.status}`}>{job.status.replaceAll("_", " ")}</span></div>
              <h2>{job.service_type.replaceAll("_", " ")}</h2><p><strong>Pickup</strong><br />{job.pickup_address}<br /><a className="nav-out" href={directionsUrl(job.pickup_address)} target="_blank" rel="noreferrer">Navigate to pickup</a></p>
              {job.destination_address && <p><strong>Destination</strong><br />{job.destination_address}<br /><a className="nav-out" href={directionsUrl(job.destination_address)} target="_blank" rel="noreferrer">Navigate to destination</a></p>}
              {job.pickup_notes && <p className="muted">{job.pickup_notes}</p>}
              <FinishSteps job={job} forDriver />
              {next && <button className="primary full touch-button" disabled={busy || retryAfter > 0} onClick={() => advance(job)}>Mark {next.replaceAll("_", " ")}</button>}
              {job.service_type === "tow" && job.destination_address && <RoutePicker key={`${companyId}:${job.id}:${job.status}:route`} jobId={job.id} mode="record" api={routesApi} forDriver />}
              <DriverMeasurements key={`${companyId}:${job.id}:${job.status}`} job={job} load={loadMeasurements} recordOdometer={recordOdometer} recordReport={recordReport} />
              <Evidence key={`${companyId}:${job.id}:evidence`} companyId={companyId} csrf={csrf} jobId={job.id} canAdd={FIELD_EVIDENCE_STATUSES.has(job.status)} />
            </article>;
          })}
        </section> : <>
          {newCallOpen && <div className="modal-backdrop"><div id="new-call-dialog" tabIndex={-1} className="modal" role="dialog" aria-modal="true" aria-labelledby="new-call-title" onKeyDown={event => { if (event.key === "Escape") closeNewCall(); }}><form className="new-call-form" onSubmit={createCall}>
            <div className="section-title"><h2 id="new-call-title">{webRequest ? "Take website request as a call" : "New call"}</h2><button type="button" className="quiet-button" onClick={closeNewCall}>Close</button></div>
            {webRequest && <p className="fine-print">Filled in from {webRequest.customer_name}'s website request. Check each detail with the customer on the phone before you create the call.</p>}
            <div className="form-grid">
              <CustomerIntakeFields customers={customers} contacts={customerContacts} draft={intakeDraft} onChange={updateIntake} />
              <PaperCallFields draft={paperCall} onChange={patch => setPaperCall(current => ({ ...current, ...patch }))} />
              <label>Service type<select value={serviceType} onChange={event => setServiceType(event.target.value)} required><option value="">Select service</option>{["tow","jump_start","lockout","tire_change"].map(item => <option key={item} value={item}>{item.replaceAll("_", " ")}</option>)}</select></label>
              <label className="span-two">Pickup address<input value={pickup} onChange={event => setPickup(event.target.value)} required placeholder="Street address, city, state" /></label>
              {needsTowAuthority(serviceType) && <label className="span-two">Who authorized this tow?<select value={towAuthority} onChange={event => setTowAuthority(event.target.value)} required><option value="">Select one</option>{TOW_AUTHORITIES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>}
              {serviceType === "tow" && <>
                <label>Vehicle class<select value={vehicleClass} onChange={event => setVehicleClass(event.target.value)}><option value="">Unknown</option><option value="light">Light</option><option value="medium">Medium</option><option value="heavy">Heavy</option></select></label>
                <label>Approximate vehicle weight (lbs)<input type="number" min="1" step="1" value={vehicleWeight} onChange={event => setVehicleWeight(event.target.value)} placeholder="If known" /></label>
                <label>Low-clearance vehicle?<select value={lowClearance} onChange={event => setLowClearance(event.target.value)}><option value="">Unknown</option><option value="yes">Yes</option><option value="no">No</option></select></label>
              </>}
              <label className="span-two">Destination (if known)<input value={destination} onChange={event => setDestination(event.target.value)} placeholder="Destination address" /></label>
              <label className="span-two">Pickup instructions<textarea value={pickupNotes} onChange={event => setPickupNotes(event.target.value)} rows={2} /></label>
            </div>
            <p className="fine-print">Only services with an active company rate sheet are offered here. Fuel delivery, winch-out, transport and accident recovery remain unavailable until priced. A quote is required before dispatch.</p>
            {error && <p className="error" role="alert">{error}</p>}
            <button className="primary" disabled={busy || retryAfter > 0 || !serviceType || !pickup.trim() || (needsTowAuthority(serviceType) && !towAuthority)}>{busy ? "Creating…" : "Create call"}</button>
          </form></div></div>}
          {can("jobs.create") && <WebRequestsPanel key={`${companyId}:web-dispatch`} api={webRequestsApi} queue="dispatch" onTake={takeWebRequest} refreshKey={webRequestsRound} />}
          {selectedJob && <section className="panel job-actions">
            <div className="section-title"><div><p className="eyebrow">JOB WORKFLOW</p><h2>Job #{selectedJob.number} · {selectedJob.service_type.replaceAll("_", " ")}</h2></div><div className="header-actions">{can("jobs.edit") && !isClosed(selectedJob) && needsMapPoint(selectedJob) && <button className="quiet-button" disabled={busy} onClick={() => placeOnMap(selectedJob, false)}>Put on map</button>}{can("jobs.edit") && !isClosed(selectedJob) && !editOpen && <button className="secondary" onClick={() => { setEditOpen(true); setJobActionMessage(""); }}>Edit call</button>}<button className="quiet-button" onClick={() => setSelectedJobId("")}>Close</button></div></div>
            <p className="muted">{selectedJob.pickup_address}{selectedJob.destination_address ? ` → ${selectedJob.destination_address}` : ""}</p>
            {selectedJob.customer_id && <p className="muted">Customer: {selectedJobCustomer ? selectedJobCustomer.display_name : "Linked customer record"}</p>}
            <AssignedDriver assignment={selectedAssignment} drivers={drivers} trucks={trucks} />
            {editOpen && <EditCall key={selectedJob.id} job={selectedJob} customers={customers} api={editCallApi} onSaved={callEdited} onRequoteNeeded={() => setRequoteOpen(true)} onClose={() => setEditOpen(false)} />}
            {jobActionMessage && <p className="success-note" role="status">{jobActionMessage}</p>}
            {error && <p className="error" role="alert">{error}{retryAfter > 0 ? ` Try again in ${retryAfter} seconds.` : ""}</p>}
            {selectedJob.status === "new" && !["tow", "jump_start", "lockout", "tire_change"].includes(selectedJob.service_type) && <p className="fine-print">No active company rate schedule is configured for this service type. It cannot be quoted or dispatched yet.</p>}
            {can("pricing.quote.create") && (selectedJob.status === "new" || (requoteOpen && selectedJob.status !== "cancelled")) && ["tow", "jump_start", "lockout", "tire_change"].includes(selectedJob.service_type) && <div className="workflow-step">
              <h3>{selectedJob.status === "new" ? "1. Prepare the customer estimate" : selectedJob.status === "quoted" ? "Update the customer estimate" : "Re-price this call"}</h3>
              {selectedJob.service_type === "tow" ? <div className="form-grid">
                <label>Estimated loaded miles<input type="number" min="0" step="any" required value={loadedMiles} onChange={event => { setLoadedMiles(event.target.value); setLoadedMilesRoute(""); }} /></label>
                <div className="span-two">
                  <RoutePicker key={`${companyId}:${selectedJob.id}:estimate-route`} jobId={selectedJob.id} mode="estimate" api={routesApi} onPick={(option, label) => { setLoadedMiles(option.miles); setLoadedMilesRoute(`${label}: ${option.summary}`); }} />
                  {loadedMilesRoute && <p className="fine-print">Loaded miles from the route ({loadedMilesRoute}). Typing a number replaces it.</p>}
                </div>
                <label>Estimated deadhead return miles<input type="number" min="0" step="any" required value={deadheadMiles} onChange={event => setDeadheadMiles(event.target.value)} /></label>
                <label>Winch feet (leave blank if none)<input type="number" min="0" step="any" value={winchFeet} onChange={event => setWinchFeet(event.target.value)} /></label>
                <label>Skates / dollies used<select value={skatesDollies} onChange={event => setSkatesDollies(event.target.value)} required><option value="">Select</option><option value="0">No</option><option value="1">Yes</option></select></label>
              </div> : <div className="form-grid">
                <label>Distance from shop (miles)<input type="number" min="0" step="any" required value={serviceDistanceMiles} onChange={event => setServiceDistanceMiles(event.target.value)} /></label>
              </div>}
              <p className="fine-print">These are dispatcher-entered estimate measurements, not final billing readings. The accepted quote is snapshotted by the pricing API.</p>
              <button className="primary" disabled={busy || retryAfter > 0 || (selectedJob.service_type === "tow" ? !loadedMiles.trim() || !deadheadMiles.trim() || !skatesDollies : !serviceDistanceMiles.trim())} onClick={() => createEstimate(selectedJob)}>{busy ? "Calculating…" : "Calculate estimate"}</button>
              {pendingEstimate && pendingEstimate.job_id === selectedJob.id && <><p className="estimate-total">Estimate total: <strong>{formatMoney(pendingEstimate.total_minor, pendingEstimate.currency)}</strong></p><label className="check-row"><input type="checkbox" checked={customerAccepted} onChange={event => setCustomerAccepted(event.target.checked)} /> The customer has explicitly accepted this estimate.</label><button className="primary" disabled={busy || retryAfter > 0 || !customerAccepted} onClick={() => acceptEstimate(selectedJob)}>{busy ? "Recording…" : "Record customer acceptance"}</button></>}
            </div>}
            {can("jobs.dispatch") && selectedJob.status === "quoted" && <div className="workflow-step">
              <h3>2. Assign a qualified driver and truck</h3>
              {!drivers.some(driver => driver.duty_status === "on_duty") && <div className="notice-box" role="status">
                <p>No driver is on duty, so nobody can be picked yet.</p>
                {drivers.map(driver => <button key={driver.id} type="button" className="secondary" disabled={busy || retryAfter > 0} onClick={() => putOnDuty(driver.id)}>Put {driver.display_name} on duty</button>)}
                {!drivers.length && <p className="fine-print">Add a driver in Drivers &amp; fleet first.</p>}
              </div>}
              {!trucks.some(truck => truck.status === "in_service") && <p className="notice-box" role="status">No truck is in service. Mark one in service in Drivers &amp; fleet.</p>}
              <div className="form-grid">
                <label>On-duty driver<select value={selectedDriverId} onChange={event => setSelectedDriverId(event.target.value)}><option value="">Select driver</option>{drivers.filter(driver => driver.duty_status === "on_duty").map(driver => <option key={driver.id} value={driver.id}>{driver.display_name}</option>)}</select></label>
                <label>Truck in service<select value={selectedTruckId} onChange={event => setSelectedTruckId(event.target.value)}><option value="">Select truck</option>{trucks.filter(truck => truck.status === "in_service").map(truck => <option key={truck.id} value={truck.id}>Unit {truck.unit_number} · {truck.truck_class}</option>)}</select></label>
                <label className="span-two">Suitability override reason (only if required)<input value={overrideReason} onChange={event => setOverrideReason(event.target.value)} placeholder="Leave blank unless dispatch policy requires an override" /></label>
              </div>
              {truckCheck && truckCheck.verdict !== "suitable" && <p className="notice-box" role="status">{truckCheck.verdict === "unknown"
                ? `The system can't confirm this truck fits the vehicle${truckCheck.missing.length ? ` (missing: ${truckCheck.missing.join(", ").replaceAll("_", " ")})` : ""}. Add the vehicle details, or type an override reason above.`
                : `This truck may not fit the vehicle: ${truckCheck.reasons.join("; ")}. Pick another truck, or type an override reason above.`}</p>}
              <p className="fine-print">The server checks driver qualification, duty status, truck condition and suitability. A queued assignment is not dispatched automatically.</p>
              <div className="assignment-actions"><button className="primary" disabled={busy || retryAfter > 0 || !selectedDriverId || !selectedTruckId} onClick={() => assignAndDispatch(selectedJob)}>{busy ? "Assigning…" : "Assign and dispatch"}</button><button className="secondary" disabled={busy || retryAfter > 0 || !selectedDriverId} onClick={() => checkQueueAndDispatch(selectedJob)}>Check queue and dispatch if active</button>{!requoteOpen && can("pricing.quote.create") && <button type="button" className="quiet-button" disabled={busy} onClick={() => setRequoteOpen(true)}>Re-quote</button>}</div>
            </div>}
            {can("jobs.dispatch") && selectedJob.service_type === "tow" && selectedJob.status !== "new" && !(selectedJob.status === "quoted" && requoteOpen) && !isClosed(selectedJob) && <div className="workflow-step"><h3>Route miles</h3><RoutePicker key={`${companyId}:${selectedJob.id}:${selectedJob.version}:route`} jobId={selectedJob.id} mode="record" api={routesApi} /></div>}
            {(can("jobs.update_status") || can("jobs.dispatch")) && <JobStatusControls key={`${selectedJob.id}:${selectedJob.version}`} job={selectedJob} busy={busy || retryAfter > 0} change={officeStatusChange} />}
            {can("jobs.dispatch") && <DispatchMeasurements key={`${companyId}:${selectedJob.id}:${selectedJob.status}:measurements`} job={selectedJob} measurementsApi={dispatchMeasurementsApi} />}
            <JobImpound key={`${companyId}:${selectedJob.id}:${selectedJob.status}:impound`} job={selectedJob} api={impoundApi} />
            <JobNoticesPanel key={`${companyId}:${selectedJob.id}:notices`} job={selectedJob} api={noticesApi} />
            <InvoicePanel key={`${companyId}:${selectedJob.id}`} job={selectedJob} load={loadPricing} issue={issueInvoice} onJobStale={refreshJobs} loadApprovers={loadApprovers} branding={branding && branding.company_id === companyId ? branding : null} customerName={selectedJobCustomer?.display_name ?? null} />
            <JobPaymentsPanel key={`${companyId}:${selectedJob.id}:${selectedJob.version}:payments`} job={selectedJob} api={paymentsApi} />
            <div className="workflow-step"><Evidence key={`${companyId}:${selectedJob.id}:evidence`} companyId={companyId} csrf={csrf} jobId={selectedJob.id} canAdd={can("jobs.dispatch") || can("jobs.update_status")} /></div>
            <div className="workflow-step">
              <h3>Job history</h3>
              <JobHistoryList events={jobHistory} loading={historyLoading} failed={historyFailed} />
              {can("jobs.edit") && <form onSubmit={addJobNote} className="note-form">
                <label>Dispatch note<textarea value={noteText} onChange={event => setNoteText(event.target.value)} rows={2} maxLength={2000} /></label>
                <button className="secondary" disabled={busy || retryAfter > 0 || !noteText.trim()}>{busy ? "Saving…" : "Add note"}</button>
              </form>}
            </div>
          </section>}
          <div className="kpi-grid">
            <div className="kpi panel"><span>Active jobs</span><strong>{jobs.filter(job => !["completed","cancelled","unable_to_service"].includes(job.status)).length}</strong></div>
            <div className="kpi panel"><span>Awaiting dispatch</span><strong>{jobs.filter(job => ["new","quoted"].includes(job.status)).length}</strong></div>
            <div className="kpi panel"><span>Drivers on duty</span><strong>{drivers.filter(driver => driver.duty_status === "on_duty").length}</strong></div>
            <div className="kpi panel"><span>Trucks in service</span><strong>{trucks.filter(truck => truck.status === "in_service").length}</strong></div>
          </div>
          <div className="dispatch-grid">
            <section className="panel jobs-panel">
              <div className="section-title"><h2>Calls</h2>
                <div className="tab-row" role="tablist" aria-label="Which calls">
                  {(["active", "completed", "all"] as const).map(tab => <button key={tab} type="button" role="tab" aria-selected={callTab === tab} className={callTab === tab ? "tab active" : "tab"} onClick={() => setCallTab(tab)}>{CALL_TABS[tab]} <span className="tab-count">{jobs.filter(job => inCallTab(job, tab)).length}</span></button>)}
                </div>
              </div>
              {!jobs.length ? <div className="empty-state"><p>No calls yet. Press New call to take the first one.</p></div>
                : !visibleJobs.length ? <div className="empty-state"><p>No {CALL_TABS[callTab].toLowerCase()} calls.</p></div>
                : <table className="data-table call-table">
                  <thead><tr><th scope="col">Call</th><th scope="col">Status</th><th scope="col">Service</th><th scope="col">Pickup</th><th scope="col">Destination</th><th scope="col">Received</th></tr></thead>
                  <tbody>{visibleJobs.map(job => <tr key={job.id} className={job.id === selectedJob?.id ? "selected" : undefined}>
                    <td><button type="button" className="call-open" aria-label={`Open call ${job.number}`} onClick={() => openCall(job.id)}>#{job.number}</button>{paperBadge(job) && <span className="paper-badge" title={`Entered from the paper run sheet at ${new Date(job.created_at).toLocaleString()}`}>{paperBadge(job)}</span>}</td>
                    <td><span className={`status-chip status-${job.status}`}>{job.status.replaceAll("_", " ")}</span></td>
                    <td>{job.service_type.replaceAll("_", " ")}</td>
                    <td className="no-caps">{job.pickup_address}</td>
                    <td className="no-caps">{job.destination_address ?? <span className="muted">None</span>}</td>
                    <td className="no-caps"><time dateTime={job.received_at ?? job.created_at} title="When the call was received">{new Date(job.received_at ?? job.created_at).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })}</time></td>
                  </tr>)}</tbody>
                </table>}
            </section>
            <LiveMap key={`${companyId}:map`} load={loadLiveLocations} jobs={jobs} />
          </div>
          {can("jobs.create") && <WebRequestsPanel key={`${companyId}:web-quote`} api={webRequestsApi} queue="quote" onTake={takeWebRequest} refreshKey={webRequestsRound} />}
          <section className="panel fleet-summary" id="drivers"><div className="section-title"><div><p className="eyebrow">RESOURCES</p><h2>Drivers & trucks</h2></div></div>
            <div className="resource-columns"><div><h3>Drivers</h3>{drivers.length ? drivers.map(driver => <p key={driver.id}>Driver · <span className="muted">{driver.duty_status.replaceAll("_", " ")}</span></p>) : <p className="muted">No driver records available to this role.</p>}</div>
              <div><h3>Trucks</h3>{trucks.length ? trucks.map(truck => <p key={truck.id}>Unit {truck.unit_number} · <span className="muted">{truck.truck_class} / {truck.status.replaceAll("_", " ")}</span></p>) : <p className="muted">No truck records available to this role.</p>}</div>
            </div>
          </section>
        </>}
      </div>}
      </>}
      <footer className="workspace-footer">Smarter Tow Management <span>Server-authorized · Tenant-scoped · Audit-aware</span></footer>
      </main>
    </div>
  </div>;
}
