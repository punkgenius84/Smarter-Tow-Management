import { useState } from "react";
import { ApiError, type DownloadedFile } from "./api";

export type QuickBooksDownload = (start: string, end: string) => Promise<DownloadedFile>;

/** Hand a downloaded file to the browser as a normal download. */
export function saveFile(file: DownloadedFile): void {
  const url = URL.createObjectURL(file.blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = file.filename;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/**
 * "Download for QuickBooks" on the Reports page: a zip with QuickBooks Online invoice
 * import files and a payments list for the dates picked above.
 */
export function QuickBooksExport({ download, start, end, save = saveFile }: {
  download: QuickBooksDownload; start: string; end: string; save?: (file: DownloadedFile) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState("");
  const [error, setError] = useState("");

  async function run() {
    setBusy(true); setDone(""); setError("");
    try {
      const file = await download(start, end);
      save(file);
      setDone(`Downloaded ${file.filename}. Open READ-ME-FIRST.txt inside it for the QuickBooks steps.`);
    } catch (err) {
      setError(err instanceof ApiError && err.status === 403
        ? "The QuickBooks export shows money, so it's for the owner and billing roles."
        : err instanceof ApiError ? err.message : "The QuickBooks file could not be made.");
    } finally {
      setBusy(false);
    }
  }

  return <div className="quickbooks-export">
    <button type="button" className="secondary" disabled={busy || !start || !end} onClick={run}>
      {busy ? "Making the file…" : "Download for QuickBooks"}
    </button>
    {done && <p className="muted" role="status">{done}</p>}
    {error && <p className="error" role="alert">{error}</p>}
    <p className="fine-print">A zip for QuickBooks Online with the invoices issued in these dates and a list of the payments received. QuickBooks can import the invoices; it has no import for payments, so those are a list to enter or match there.</p>
  </div>;
}
