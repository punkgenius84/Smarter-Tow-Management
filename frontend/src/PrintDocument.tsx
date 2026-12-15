import { useEffect, type ReactNode } from "react";
import { logoUrl, type Branding } from "./api";

/** Phone numbers are stored as +1XXXXXXXXXX; print them the way people read them. */
export function displayPhone(phone: string | null): string {
  if (!phone) return "";
  const us = /^\+1(\d{3})(\d{3})(\d{4})$/.exec(phone);
  return us ? `(${us[1]}) ${us[2]}-${us[3]}` : phone;
}

/** The company's own header, the same on every printed document (issue #69). */
export function DocumentHeader({ branding, title }: { branding: Branding; title: string }) {
  const logo = logoUrl(branding);
  const contact = [displayPhone(branding.phone), branding.email, branding.website].filter(Boolean);
  return <header className="print-header">
    <div className="print-identity">
      {logo && <img className="print-logo" src={logo} alt={`${branding.name} logo`} />}
      <div>
        <p className="print-company">{branding.name}</p>
        {branding.address && <p className="print-address">{branding.address.split("\n").map((line, index) => <span key={index}>{line}<br /></span>)}</p>}
        {contact.length > 0 && <p className="print-contact">{contact.join(" · ")}</p>}
      </div>
    </div>
    <p className="print-title">{title}</p>
  </header>;
}

/**
 * A printable page laid over the app. While it's open, only this sheet prints (letter size,
 * black on white), and the browser's own print dialog saves a PDF too; no paid service.
 */
export function PrintSheet({ branding, title, onClose, children }: { branding: Branding; title: string; onClose: () => void; children: ReactNode }) {
  useEffect(() => {
    document.body.classList.add("printing-sheet");
    return () => document.body.classList.remove("printing-sheet");
  }, []);
  return <div className="print-backdrop" role="dialog" aria-modal="true" aria-label={title}>
    <div className="print-toolbar no-print">
      <button type="button" className="primary" onClick={() => window.print()}>Print or save as PDF</button>
      <button type="button" className="quiet-button" onClick={onClose}>Close</button>
    </div>
    <article className="print-sheet">
      <DocumentHeader branding={branding} title={title} />
      {children}
    </article>
  </div>;
}
