// Asks the local API for the dossier, a section document and the check of an edited draft. The API only listens on this computer (127.0.0.1) and allows only the dev page.
import type { DossierResponse, DraftBlock, DraftVerdict, Evidence, ReviewSession, ReviewSummary, SectionDoc, SignBlockers, SignResult } from "./types";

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

// ---- the review queue (T-095) ----
async function postJson<T>(path: string, body: unknown): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const answer = (await response.json().catch(() => ({}))) as Record<string, unknown>;
  if (!response.ok) {
    const detail = answer.detail;
    const message = detail && typeof detail === "object" ? (detail as { message?: string }).message : typeof detail === "string" ? detail : undefined;
    throw new Error(message ?? `The API answered ${response.status}`);
  }
  return answer as T;
}

const reviewPath = (runId: string, what: string) => `/review/${encodeURIComponent(runId)}/${what}`;

export const startReview = (runId: string, userId: string, password: string) => postJson<ReviewSession>(reviewPath(runId, "session"), { user_id: userId, password });
export const blindEntry = (runId: string, sessionId: string, itemId: string, typed: string) =>
  postJson<{ match: boolean; tries_left: string }>(reviewPath(runId, "blind"), { session_id: sessionId, item_id: itemId, typed });
export const decideItem = (runId: string, sessionId: string, itemId: string, action: "accept" | "reject") =>
  postJson<{ decided: string }>(reviewPath(runId, action), { session_id: sessionId, item_id: itemId });
export const finishReview = (runId: string, sessionId: string) => postJson<ReviewSummary>(reviewPath(runId, "finish"), { session_id: sessionId });

/** Why a run can not be signed now. The list is worked out by the server; an answer that is not that list is an error (the Sign button then stays disabled). */
export async function fetchSignBlockers(runId: string): Promise<SignBlockers> {
  const response = await fetch(`${API_BASE}/sign-blockers/${encodeURIComponent(runId)}`);
  if (!response.ok) {
    throw new Error(`The API answered ${response.status}`);
  }
  const body = (await response.json()) as Partial<SignBlockers>;
  if (typeof body.can_sign !== "boolean" || !Array.isArray(body.blockers)) {
    throw new Error("The API answer was not a sign-off check");
  }
  return body as SignBlockers;
}

/** POST /sign. The body holds the person, the password (sent once, never kept) and the record hash the server gave; nothing about checks. */
export const postSign = (runId: string, recordSha256: string, meaning: string, userId: string, password: string) =>
  postJson<SignResult>("/sign", { run_id: runId, record_sha256: recordSha256, meaning, user_id: userId, password });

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
