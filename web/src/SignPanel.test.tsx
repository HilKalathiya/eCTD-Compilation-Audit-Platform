// Tests for the sign-off box: the Sign button follows the server's list only (the page works out nothing), the reasons are shown, and a sign sends no claim about checks.
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import docFixture from "./fixtures/section_doc.json";
import { SectionWorkspace } from "./SectionWorkspace";
import { SignPanel } from "./SignPanel";
import type { SectionDoc } from "./types";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
const REASONS = [
  { code: "CHIP_MISMATCH", message: "1 number(s) are MISMATCH: only VERIFIED numbers can be signed" },
  { code: "REVIEW_OPEN", message: "2 item(s) need a human review and no finished review of this run has the result PASS" },
];
const blocked = { run_id: "run-aaaa", can_sign: false, blockers: REASONS, record_sha256: "a".repeat(64), meanings: ["author", "review", "approve"], note: "n" };
const clear = { ...blocked, can_sign: true, blockers: [] };

function serve(check: unknown, onSign?: (body: Record<string, unknown>) => Response) {
  const fetcher = vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === "POST" && String(url).endsWith("/sign")) return onSign ? onSign(JSON.parse(String(init.body))) : json({}, 500);
    if (String(url).includes("/sign-blockers/")) return json(check);
    if (String(url).endsWith("/doc")) return json(docFixture);
    return json({});
  });
  vi.stubGlobal("fetch", fetcher);
  return fetcher;
}

const signButton = () => screen.getByRole("button", { name: "Sign" }) as HTMLButtonElement;

describe("sign-off box", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("the Sign button is disabled and every reason the server gave is listed", async () => {
    serve(blocked);
    render(<SignPanel runId="run-aaaa" />);
    const list = await screen.findByRole("list", { name: "Reasons the section cannot be signed" });
    expect(within(list).getAllByRole("listitem").map((li) => li.getAttribute("data-reason"))).toEqual(["CHIP_MISMATCH", "REVIEW_OPEN"]);
    expect(list).toHaveTextContent("only VERIFIED numbers can be signed");
    expect(signButton().disabled).toBe(true);
  });

  it("with no reason from the server the button works and a sign sends the server's record hash and no claim about checks", async () => {
    const seen: Record<string, unknown>[] = [];
    const fetcher = serve(clear, (body) => {
      seen.push(body);
      return json({ signed: true, ledger_seq: "42", export: { created: true, folder: "export/run-aaaa" } });
    });
    render(<SignPanel runId="run-aaaa" />);
    await screen.findByTestId("sign-clear");
    expect(signButton().disabled).toBe(false);
    fireEvent.click(signButton());
    fireEvent.change(screen.getByLabelText(/User id/), { target: { value: "alice" } });
    fireEvent.change(screen.getByLabelText(/Password/), { target: { value: "a-secret-pw" } });
    fireEvent.click(screen.getByRole("button", { name: "Confirm signature" }));
    expect(await screen.findByTestId("sign-outcome")).toHaveTextContent("Signed (ledger row 42). Export written: export/run-aaaa.");
    expect(Object.keys(seen[0]).sort()).toEqual(["meaning", "password", "record_sha256", "run_id", "user_id"]);
    expect(seen[0].record_sha256).toBe("a".repeat(64));
    expect(fetcher.mock.calls.filter((c) => String(c[0]).includes("/sign-blockers/")).length).toBeGreaterThanOrEqual(2); // asks the server again after the try
    expect((screen.queryByLabelText(/Password/) as HTMLInputElement | null)?.value ?? "").toBe("");
  });

  it("a refused sign shows the server's words and the button state comes from the server's new answer", async () => {
    serve(clear, () => json({ detail: { code: "SIGN_BLOCKED", message: "not signed: 1 reason(s): REVIEW_OPEN", reasons: [REASONS[1]] } }, 409));
    render(<SignPanel runId="run-aaaa" />);
    await screen.findByTestId("sign-clear");
    fireEvent.click(signButton());
    fireEvent.change(screen.getByLabelText(/User id/), { target: { value: "alice" } });
    fireEvent.change(screen.getByLabelText(/Password/), { target: { value: "a-secret-pw" } });
    fireEvent.click(screen.getByRole("button", { name: "Confirm signature" }));
    expect(await screen.findByTestId("sign-outcome")).toHaveTextContent("not signed: 1 reason(s): REVIEW_OPEN");
    await waitFor(() => expect((screen.queryByLabelText(/Password/) as HTMLInputElement | null)?.value ?? "").toBe(""));
  });

  it("an answer that is not a sign-off check keeps the button off", async () => {
    serve({ dossier: [] });
    render(<SignPanel runId="run-aaaa" />);
    expect(await screen.findByTestId("sign-load-error")).toHaveTextContent("Sign stays off");
    expect(signButton().disabled).toBe(true);
  });

  it("a server that says can_sign but also lists a reason is still disabled", async () => {
    serve({ ...blocked, can_sign: true });
    render(<SignPanel runId="run-aaaa" />);
    await screen.findByTestId("sign-blockers");
    expect(signButton().disabled).toBe(true);
  });

  it("the page computes nothing: a red chip in the text does not turn the button off, the server's list does", async () => {
    const doc = docFixture as unknown as SectionDoc;
    expect(doc.blocks.some((b) => b.content.some((c) => c.type === "chip" && c.state === "MISMATCH"))).toBe(true);
    serve(clear);
    render(<SectionWorkspace runId="run-aaaa" title="2.3" onBack={() => undefined} debounceMs={0} />);
    await screen.findByTestId("sign-clear");
    expect(signButton().disabled).toBe(false);
  });
});
