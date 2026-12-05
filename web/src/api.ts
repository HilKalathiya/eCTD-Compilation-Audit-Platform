// Asks the local API for the dossier, a section document and the check of an edited draft. The API only listens on this computer (127.0.0.1) and allows only the dev page.
import type { DossierResponse, DraftBlock, DraftVerdict, Evidence, SectionDoc } from "./types";

export const API_BASE: string = import.meta.env.VITE_API_BASE ?? "http://127.0.0.1:8087";

export async function fetchDossier(): Promise<DossierResponse> {
  const response = await fetch(`${API_BASE}/dossier`);
  if (!response.ok) {
    throw new Error(`The API answered ${response.status}`);
  }
  return (await response.json()) as DossierResponse;
}

export async function fetchSectionDoc(runId: string): Promise<SectionDoc> {
  const response = await fetch(`${API_BASE}/sections/${encodeURIComponent(runId)}/doc`);
  if (!response.ok) {
    throw new Error(`The API answered ${response.status}`);
  }
  return (await response.json()) as SectionDoc;
}

/** The answer of GET /evidence was a refusal; `code` is the API's reason word (e.g. SOURCE_CHANGED). */
export class EvidenceError extends Error {
  code: string;
  constructor(code: string, message: string) {
    super(message);
    this.code = code;
  }
}

export async function fetchEvidence(factId: string, runId: string): Promise<Evidence> {
  const response = await fetch(`${API_BASE}/evidence/${encodeURIComponent(factId)}?run_id=${encodeURIComponent(runId)}`);
  const body = (await response.json().catch(() => ({}))) as Record<string, unknown>;
  if (!response.ok) {
    const detail = body.detail;
    if (detail && typeof detail === "object") {
      const d = detail as { code?: string; message?: string };
      throw new EvidenceError(d.code ?? "ERROR", d.message ?? `The API answered ${response.status}`);
    }
    throw new EvidenceError("ERROR", typeof detail === "string" ? detail : `The API answered ${response.status}`);
  }
  if (body.kind !== "csv_row" && body.kind !== "pdf" && body.kind !== "none") {
    throw new EvidenceError("ERROR", "The API answer was not a source");
  }
  return body as unknown as Evidence;
}

/** Where the PDF viewer loads an allowlisted source PDF from (an id, never a path). */
export const evidenceFileUrl = (fileId: string): string => `${API_BASE}/evidence-file/${encodeURIComponent(fileId)}`;

/** dryRun=true only checks the text (while typing); dryRun=false also saves it as a NEW draft file. */
export async function postDraftText(runId: string, blocks: DraftBlock[], dryRun: boolean): Promise<DraftVerdict> {
  const response = await fetch(`${API_BASE}/sections/${encodeURIComponent(runId)}/draft-text`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ blocks, dry_run: dryRun }),
  });
  if (!response.ok) {
    throw new Error(`The API answered ${response.status}`);
  }
  return (await response.json()) as DraftVerdict;
}
