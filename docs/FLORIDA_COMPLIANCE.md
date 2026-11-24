# Florida Towing Compliance — Research and Release Checklist

**Status:** Research checklist only. This document is not legal advice and does not establish that the product is compliant.

## 1. Purpose

Florida is the initial market. The platform must support lawful company operations without hard-coding unverified legal assumptions. Requirements can vary by tow type, local jurisdiction, contract, vehicle status, and current law.

Before enabling production workflows, confirm current statutes, regulations, local ordinances, agency rules, and contract requirements with authoritative sources and qualified Florida counsel or a towing-industry compliance specialist.

## 2. Topics requiring authoritative review

- Consensual towing and customer authorization.
- Non-consensual/private-property towing, signage, authorization, and documentation.
- Law-enforcement-directed towing and agency-specific procedures.
- Rate schedules, fee limits where applicable, disclosures, and required signage.
- Hookup, mileage, storage, administrative, after-hours, labor, and ancillary charges.
- Storage commencement, daily calculation, grace periods, holidays, and release procedures.
- Notice obligations, recipients, delivery methods, certified mail, returned notices, and timing.
- Lien rights, required records, lienholder/owner identification, and statutory deadlines.
- Public auction requirements, advertising, sale process, proceeds, and unclaimed property.
- Vehicle release, proof of ownership/authority, payment, holds, and law-enforcement instructions.
- Recordkeeping, retention, inspection, and agency reporting.
- Sales tax and other applicable tax treatment.
- Consumer protection, privacy, payment, and electronic-signature requirements.

## 3. Product requirements

- Store the legal rule's source, jurisdiction, effective date, review date, and approver.
- Make rules versioned and configurable; do not silently change historical calculations.
- Store the triggering event, calculated deadline, timezone, and the rule version used.
- Distinguish a system reminder from a legal determination.
- Require human review for uncertain ownership, lienholder, notice, hold, or release cases.
- Preserve notice content, recipient data source, mailing proof, delivery/return status, and timestamps.
- Provide a complete, exportable case timeline.
- Prevent auction/release actions when required review or documented holds remain unresolved.
- Allow emergency/manual exception with authorized role, reason, and audit record.

## 4. No unsupported automation

Do not:
- Label a tow, fee, notice, lien, or auction as legally compliant merely because required fields are populated.
- Generate statutory dates from unverified assumptions.
- Automatically retain, release, or auction a vehicle based on an uncertain data match.
- Claim direct access to restricted law-enforcement databases without formal authorization.
- Treat a third-party status result as authoritative without validation.

## 5. Research record template

For each requirement, record:
- Topic and tow scenario.
- Exact authoritative citation and URL.
- Jurisdiction and effective date.
- Plain-language rule summary reviewed by counsel.
- Required data fields and evidence.
- Deadline calculation and timezone.
- Exceptions and escalation conditions.
- Product behavior and test cases.
- Reviewer, review date, and next review date.

## 6. Release gate

Florida lien, notice, storage, rate, and auction automation must remain disabled or clearly marked as unverified until each applicable rule is sourced, reviewed, implemented with versioning, and covered by tests. Obtain legal approval before representing the product as compliant.
