"""Tests for T-086: spans for every model call, a canonical trace.jsonl hashed into the ledger, five planted trace errors, Langfuse down and up."""
import json
import unittest
from pathlib import Path
from unittest import mock

from ectd_engine.ledger import core
from ectd_engine.ledger import run as R
from ectd_engine.tracing import langfuse, tracer
from tests.test_ledger_run import RunBase


class TracedRunBase(RunBase):
    """Same throw-away ledger as the T-081 tests, but every run is traced into <tmp>/out/trace.jsonl (Langfuse off unless a test turns it on)."""
    lf = False

    def ledger(self, run_id=None):
        return R.RunLedger(self.conn, self.key, run_id, self.table, self.anchors, base=self.tmp, trace_dir=self.tmp / "out", lf=self.lf)

    @property
    def trace_file(self):
        return self.tmp / "out" / "trace.jsonl"

    def spans(self):
        return [json.loads(x) for x in self.trace_file.read_bytes().decode("ascii").splitlines()]

    def write_spans(self, spans):
        self.trace_file.write_bytes("".join(core.canonical_json(s) + "\n" for s in spans).encode("ascii"))


class CleanTracedRun(TracedRunBase):
    def test_a_traced_run_passes_verify(self):
        res = self.check(self.make_run())
        self.assertTrue(res.ok, res.message)

    def test_one_root_span_and_one_span_per_model_call_with_genai_names(self):
        led = self.make_run()
        spans = self.spans()
        self.assertEqual([s["name"] for s in spans], ["ectd.run", "writer_call"])
        root, call = spans
        self.assertIsNone(root["parent_id"])
        self.assertEqual(call["parent_id"], root["span_id"])
        a = call["attributes"]
        for k in ("gen_ai.system", "gen_ai.request.model", "gen_ai.operation.name", "ectd.prompt_sha256", "ectd.draft_sha256", "ectd.attempt", "ectd.unit_id"):
            self.assertIn(k, a)
        self.assertEqual((a["gen_ai.system"], a["gen_ai.operation.name"], a["ectd.unit_id"], a["ectd.attempt"]), ("mock", "chat", "u1", 1))
        self.assertEqual(a["ectd.draft_sha256"], R.sha_text("draft one [[a]]"))
        self.assertEqual(root["attributes"]["ectd.run_id"], led.run_id)
        self.assertEqual(root["trace_id"], tracer.trace_id_of(led.run_id))

    def test_no_prompt_or_draft_text_in_the_trace_or_the_ledger_trace_row(self):
        self.make_run()
        raw = self.trace_file.read_bytes().decode("ascii")
        self.assertNotIn("draft one", raw)
        self.assertNotIn("[[a]]", raw)
        for banned in ("gen_ai.prompt", "gen_ai.completion", "input.value", "output.value"):
            self.assertNotIn(banned, raw)

    def test_file_is_canonical_sorted_keys_lf_only_and_floatfree(self):
        self.make_run()
        raw = self.trace_file.read_bytes()
        self.assertNotIn(b"\r", raw)
        self.assertTrue(raw.endswith(b"\n"))
        for line in raw.decode("ascii").splitlines():
            self.assertEqual(core.canonical_json(json.loads(line)), line)

    def test_ledger_trace_row_sits_before_run_end_and_holds_hash_count_and_a_relative_path(self):
        led = self.make_run()
        rows = [(r[0], r[3], json.loads(r[4])) for r in core.fetch_rows(self.conn, self.table) if json.loads(r[4]).get("run_id") == led.run_id]
        kinds = [k for _, k, _ in rows]
        self.assertEqual(kinds[-2:], ["TRACE", "RUN_END"])
        body = rows[-2][2]
        self.assertEqual(body["trace_path"], "out/trace.jsonl")
        self.assertEqual(body["span_count"], 2)
        self.assertEqual(body["trace_sha256"], R.sha_file(self.trace_file))
        self.assertEqual(body["trace_id"], tracer.trace_id_of(led.run_id))
        self.assertTrue((self.anchors / f"{rows[-1][0]}.json").is_file())          # RUN_END's anchor pins the TRACE row before it

    def test_tokens_only_when_the_model_gave_them(self):
        t = tracer.RunTracer("run-x", self.tmp / "tok", lf=False)
        body = {"model": "m", "unit_id": "u", "attempt": 1, "passed": True, "prompt_sha256": "p", "messages_sha256": "m", "draft_sha256": "d"}
        t.writer_call(body, {"output_tokens": 17, "seconds": 1.5})
        t.writer_call(body, {})
        t.finish("COMPLETED")
        calls = [s for s in (json.loads(x) for x in (self.tmp / "tok" / "trace.jsonl").read_text().splitlines()) if s["name"] == "writer_call"]
        self.assertEqual(sorted("gen_ai.usage.output_tokens" in s["attributes"] for s in calls), [False, True])
        long = max(calls, key=lambda s: s["end_ns"] - s["start_ns"])
        self.assertEqual(long["end_ns"] - long["start_ns"], 1_500_000_000)

    def test_a_failed_run_is_traced_too(self):
        with self.assertRaises(RuntimeError):
            self.make_run(fail_after="RENDER", run_id="run-failed-traced")
        self.assertTrue(self.trace_file.is_file())
        res = self.check(self.ledger("run-failed-traced"))
        self.assertEqual(res.reason, R.RUN_INCOMPLETE)
        self.assertEqual(self.spans()[0]["attributes"]["ectd.status"], "FAILED")


class PlantedTraceErrors(TracedRunBase):
    """Each edit of trace.jsonl (a throw-away file in a temp folder) must fail verify --run with its own plain reason."""

    def test_a_one_attribute_edited_gives_trace_mismatch(self):
        led = self.make_run()
        spans = self.spans()
        spans[1]["attributes"]["ectd.passed"] = False
        self.write_spans(spans)
        res = self.check(led)
        self.assertReason(res, R.TRACE_MISMATCH, "no longer matches the hash")

    def test_b_a_span_deleted_gives_trace_mismatch(self):
        led = self.make_run()
        self.write_spans(self.spans()[:1])
        res = self.check(led)
        self.assertReason(res, R.TRACE_MISMATCH, "file has 1 spans, the ledger says 2")

    def test_c_a_span_added_gives_trace_mismatch(self):
        led = self.make_run()
        spans = self.spans()
        self.write_spans(spans + [dict(spans[1], span_id="f" * 16)])
        res = self.check(led)
        self.assertReason(res, R.TRACE_MISMATCH, "file has 3 spans, the ledger says 2")

    def test_d_trace_file_missing(self):
        led = self.make_run()
        self.trace_file.unlink()
        self.assertReason(self.check(led), R.TRACE_MISSING, "trace file is missing")

    def test_e_span_count_in_the_ledger_is_wrong(self):
        """The file is intact (hash fits) but the signed TRACE row claims one span too many."""
        real = tracer.RunTracer.finish

        def lying(self_, status):
            info = dict(real(self_, status))
            info["span_count"] += 1
            return info
        with mock.patch.object(tracer.RunTracer, "finish", lying):
            led = self.make_run()
        self.assertReason(self.check(led), R.TRACE_COUNT_MISMATCH, "file has 2 spans but the ledger says 3")

    def test_f_a_model_call_without_a_span_gives_count_mismatch(self):
        with mock.patch.object(tracer.RunTracer, "writer_call", lambda *a, **k: None):
            led = self.make_run()
        self.assertReason(self.check(led), R.TRACE_COUNT_MISMATCH, "0 writer_call spans but the ledger has 1")

    def test_g_run_started_with_tracing_but_no_trace_row(self):
        with mock.patch.object(tracer.RunTracer, "finish", side_effect=OSError("disk full")):
            led = self.make_run()
        self.assertIn("NOT recorded", led.trace_note)
        self.assertReason(self.check(led), R.TRACE_MISSING, "no TRACE row")

    def test_h_trace_row_after_run_end_position_is_refused(self):
        led = self.make_run()
        led.event("TRACE", {"trace_path": "out/trace.jsonl", "trace_sha256": "0" * 64, "span_count": 2, "trace_id": "x"})
        led.anchor()
        self.assertReason(self.check(led), R.RUN_ORDER, "TRACE must appear once")

    def test_untraced_old_runs_still_verify(self):
        led = R.RunLedger(self.conn, self.key, None, self.table, self.anchors, base=self.tmp)       # no trace_dir: like T-081/T-082 runs
        led.run_start(self.csv, "mock", "mock")
        led.facts_loaded({"f1": {"value_text": "5"}})
        led.graph_written(self.snap, 1, 1)
        led.writer_calls([{"unit_id": "u1", "draft": 1, "text": "t", "passed": True, "gates": []}], "mock")
        led.validator([{"unit_id": "u1", "draft": 1, "text": "t", "passed": True, "gates": []}], True)
        led.render(self.html, self.docx)
        led.crosscheck(True, {"traced": 1})
        led.end("COMPLETED")
        self.assertTrue(self.check(led).ok)
        self.assertFalse((self.tmp / "out").exists())


class LangfuseDownOrOff(TracedRunBase):
    def test_langfuse_not_reachable_is_said_and_the_run_still_works(self):
        self.lf = langfuse.LangfuseConfig("http://127.0.0.1:9", "pk", "sk")           # nothing listens on port 9
        led = self.make_run()
        self.assertIn("langfuse: not reachable", led.trace_note)
        self.assertTrue(self.trace_file.is_file())
        self.assertTrue(self.check(led).ok)

    def test_no_keys_is_said_too(self):
        self.lf = langfuse.LangfuseConfig("http://127.0.0.1:9", "", "")
        led = self.make_run()
        self.assertIn("langfuse: not configured", led.trace_note)
        self.assertTrue(self.check(led).ok)

    def test_a_refusing_server_is_not_reported_as_sent(self):
        from opentelemetry.sdk.trace.export import SpanExportResult
        cfg = langfuse.LangfuseConfig("http://127.0.0.1:9", "pk", "sk")
        with mock.patch.object(langfuse, "healthy", return_value=True), \
                mock.patch("opentelemetry.exporter.otlp.proto.http.trace_exporter.OTLPSpanExporter.export", return_value=SpanExportResult.FAILURE):
            ok, note = langfuse.send(cfg, [])
        self.assertFalse(ok)
        self.assertIn("langfuse: not reachable", note)

    def test_keys_come_from_the_init_variables(self):
        cfg = langfuse.from_env({"LANGFUSE_INIT_PROJECT_PUBLIC_KEY": "pk-1", "LANGFUSE_INIT_PROJECT_SECRET_KEY": "sk-1", "LANGFUSE_HOST": "http://h:3000/"})
        self.assertTrue(cfg.ok)
        self.assertEqual(cfg.host, "http://h:3000")
        self.assertTrue(cfg.auth.startswith("Basic "))
        self.assertFalse(langfuse.from_env({}).ok)


class LangfuseRoundTrip(TracedRunBase):
    """Needs the compose profile 'trace' up and keys in .env; otherwise skipped, with the reason printed."""

    def test_the_trace_can_be_fetched_back_and_its_span_ids_match_the_local_file(self):
        cfg = langfuse.from_env()
        if not cfg.ok:
            print("SKIP test_the_trace_can_be_fetched_back: no LANGFUSE_INIT_PROJECT_* keys in .env")
            self.skipTest("no Langfuse keys in .env")
        if not langfuse.healthy(cfg):
            print(f"SKIP test_the_trace_can_be_fetched_back: Langfuse is not reachable at {cfg.host} (start it: docker compose --profile trace up -d)")
            self.skipTest("Langfuse is down (trace profile not started)")
        self.lf = cfg
        led = self.make_run()
        self.assertIn("langfuse: sent 2 spans", led.trace_note)
        got = langfuse.fetch_trace(cfg, tracer.trace_id_of(led.run_id), wait=90)
        self.assertIsNotNone(got, "Langfuse did not return the trace within 90 s")
        remote = {o["id"] for o in got["observations"]}
        local = {s["span_id"] for s in self.spans()}
        self.assertEqual(remote, local)
        text = json.dumps(got)
        self.assertNotIn("draft one", text)                    # no draft or prompt text went out
        self.assertIn(R.sha_text("draft one [[a]]"), text)     # only its hash


if __name__ == "__main__":
    unittest.main()
