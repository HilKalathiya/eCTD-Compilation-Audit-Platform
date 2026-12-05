// Asks the local API for the dossier. The API only listens on this computer (127.0.0.1) and allows only the dev page to read it.
import type { DossierResponse } from "./types";

export const API_BASE: string = import.meta.env.VITE_API_BASE ?? "http://127.0.0.1:8087";

export async function fetchDossier(): Promise<DossierResponse> {
  const response = await fetch(`${API_BASE}/dossier`);
  if (!response.ok) {
    throw new Error(`The API answered ${response.status}`);
  }
  return (await response.json()) as DossierResponse;
}
