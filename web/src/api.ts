// Asks the local API for the dossier, a section document and the check of an edited draft. The API only listens on this computer (127.0.0.1) and allows only the dev page.
import type { DossierResponse, DraftBlock, DraftVerdict, SectionDoc } from "./types";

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
