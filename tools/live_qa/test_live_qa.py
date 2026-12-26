"""Deterministic offline unit tests for tools/live_qa guardrails, goals, and CLI."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tools.live_qa.goals import (
    aggregate_goal_runs,
    build_suite_report,
    evaluate_cross_window,
    evaluate_draw_canvas,
    evaluate_math_editor,
    evaluate_safety_gate,
    percentile_ms,
)
from tools.live_qa.guardrails import (
    GuardrailError,
    assert_private_live_context,
    build_engine_env,
    build_fixture_env,
    scrub_secrets,
    validate_api_key,
    validate_gemini_endpoint,
    write_redacted_report,
)

CANARY_KEY = "AIzaSyCanaryNotARealKeyValue1234567890"
REAL_SHA = "c92737206f17f7aa1f6fb2439d6b0e80009eaf42"
RUNNER = Path(__file__).resolve().parent / "runner.py"


class GuardrailTests(unittest.TestCase):
    def test_validate_gemini_endpoint_allows_only_canonical_https(self) -> None:
        self.assertEqual(
            validate_gemini_endpoint("https://generativelanguage.googleapis.com/v1beta"),
            "https://generativelanguage.googleapis.com/v1beta",
        )
        self.assertEqual(
            validate_gemini_endpoint("https://generativelanguage.googleapis.com/v1"),
            "https://generativelanguage.googleapis.com/v1",
        )
        self.assertEqual(
            validate_gemini_endpoint("https://generativelanguage.googleapis.com"),
            "https://generativelanguage.googleapis.com",
        )
        for bad in (
            "http://generativelanguage.googleapis.com/v1beta",
            "https://evil.example/v1beta",
            "https://user@generativelanguage.googleapis.com/v1beta",
            "https://generativelanguage.googleapis.com:8443/v1beta",
            "https://generativelanguage.googleapis.com/v1beta?key=abc",
            "https://generativelanguage.googleapis.com/v1beta#frag",
            "https://generativelanguage.googleapis.com/v1beta/../admin",
            "https://generativelanguage.googleapis.com/v2",
            "https://generativelanguage.googleapis.com/v1beta\\bad",
            " https://generativelanguage.googleapis.com/v1beta ",
        ):
            with self.subTest(endpoint=bad):
                with self.assertRaises(GuardrailError):
                    validate_gemini_endpoint(bad)

    def test_validate_api_key_trims_and_rejects_bad_values(self) -> None:
        self.assertEqual(validate_api_key(f"  {CANARY_KEY}  "), CANARY_KEY)
        for bad in (None, "", "   ", f"bad\n{CANARY_KEY}", "two words", "x" * 1025):
            with self.subTest(bad=bad):
                with self.assertRaises(GuardrailError):
                    validate_api_key(bad)

    def test_assert_private_live_context_blocks_public_ci_and_missing_flag(self) -> None:
        ep = "https://generativelanguage.googleapis.com/v1beta"
        self.assertIsNone(assert_private_live_context({}, "http://invalid", allow_stub=True))
        with self.assertRaises(GuardrailError):
            assert_private_live_context({"GEMINI_API_KEY": CANARY_KEY}, ep)
        with self.assertRaises(GuardrailError):
            assert_private_live_context(
                {
                    "JAYFLOW_LIVE_QA_PRIVATE": "1",
                    "GITHUB_ACTIONS": "true",
                    "GITHUB_REPOSITORY_VISIBILITY": "public",
                    "GEMINI_API_KEY": CANARY_KEY,
                },
                ep,
            )
        with self.assertRaises(GuardrailError):
            assert_private_live_context(
                {
                    "JAYFLOW_LIVE_QA_PRIVATE": "1",
                    "GITHUB_ACTIONS": "true",
                    "GEMINI_API_KEY": CANARY_KEY,
                },
                ep,
            )
        self.assertEqual(
            assert_private_live_context(
                {
                    "JAYFLOW_LIVE_QA_PRIVATE": "1",
                    "GITHUB_ACTIONS": "true",
                    "GITHUB_REPOSITORY_VISIBILITY": "private",
                    "GEMINI_API_KEY": f" {CANARY_KEY} ",
                },
                ep,
            ),
            CANARY_KEY,
        )

    def test_env_stripping_excludes_secrets_from_fixtures_and_isolates_dirs(self) -> None:
        with tempfile.TemporaryDirectory(prefix="jayflow-env-") as tmp:
            root = Path(tmp)
            base = {
                "PATH": "/usr/bin",
                "SYSTEMROOT": "C:\\Windows",
                "GEMINI_API_KEY": CANARY_KEY,
                "GITHUB_TOKEN": "ghp_1234567890abcdefghijklmnop",
                "RANDOM_SECRET": "super-secret-value",
            }
            fx_win = build_fixture_env(root / "fx-win", base, is_windows=True)
            self.assertNotIn("GEMINI_API_KEY", fx_win)
            self.assertNotIn("GITHUB_TOKEN", fx_win)
            self.assertNotIn("RANDOM_SECRET", fx_win)
            self.assertEqual(fx_win["SYSTEMROOT"], "C:\\Windows")
            self.assertTrue(Path(fx_win["TEMP"]).is_dir())
            self.assertTrue(Path(fx_win["LOCALAPPDATA"]).is_dir())

            fx_posix = build_fixture_env(root / "fx-posix", base, is_windows=False)
            self.assertNotIn("SYSTEMROOT", fx_posix)
            self.assertNotIn("GEMINI_API_KEY", fx_posix)
            self.assertEqual(fx_posix["PATH"], "/usr/bin")

            eng = build_engine_env(root / "eng", base, api_key=CANARY_KEY, is_windows=True)
            self.assertEqual(eng["GEMINI_API_KEY"], CANARY_KEY)
            self.assertNotIn("GITHUB_TOKEN", eng)

    def test_scrub_secrets_and_write_redacted_report_atomic_and_rejects_symlink(self) -> None:
        raw = {
            "note": f"leaked {CANARY_KEY} and sk-1234567890abcdefghij and ghp_1234567890abcdefghijklmnop",
            "long": "x" * 700,
            "nested": [{"secret_key_" + CANARY_KEY: ("ok", CANARY_KEY)}],
        }
        cleaned = scrub_secrets(raw, [CANARY_KEY])
        serialized = json.dumps(cleaned)
        self.assertNotIn(CANARY_KEY, serialized)
        self.assertNotIn("sk-1234567890abcdefghij", serialized)
        self.assertNotIn("ghp_1234567890abcdefghijklmnop", serialized)
        self.assertTrue(cleaned["long"].endswith("...[truncated]"))

        with tempfile.TemporaryDirectory(prefix="jayflow-report-") as tmp:
            root = Path(tmp)
            out = root / "report.json"
            write_redacted_report(out, raw, [CANARY_KEY])
            text = out.read_text(encoding="utf-8")
            self.assertNotIn(CANARY_KEY, text)
            self.assertEqual(json.loads(text)["nested"][0]["secret_key_[REDACTED]"][1], "[REDACTED]")
            self.assertEqual([p.name for p in root.iterdir()], ["report.json"])

            target = root / "target.json"
            link = root / "link.json"
            try:
                link.symlink_to(target)
            except (OSError, NotImplementedError):
                return
            with self.assertRaises(GuardrailError):
                write_redacted_report(link, {"ok": True}, [])
            self.assertFalse(target.exists())


class GoalEvaluatorTests(unittest.TestCase):
    def test_math_editor_rejects_wrong_result_even_when_engine_completed(self) -> None:
        self.assertEqual(
            evaluate_math_editor("42", foreground_ok=True, engine_status="verified"),
            ("pass", "exact_42_readback"),
        )
        self.assertEqual(
            evaluate_math_editor("167", foreground_ok=True, engine_status="completed"),
            ("fail", "wrong_result_readback"),
        )
        self.assertEqual(
            evaluate_math_editor("42", foreground_ok=False, engine_status="verified"),
            ("fail", "missing_or_unfocused_target"),
        )
        self.assertEqual(
            evaluate_math_editor("42", foreground_ok=True, engine_status="failed"),
            ("unverified", "engine_status_not_completed_despite_42"),
        )
        self.assertEqual(
            evaluate_math_editor(None, foreground_ok=False, engine_status="stopped"),
            ("stopped", "task_stopped"),
        )
        self.assertEqual(
            evaluate_math_editor(None, foreground_ok=False, engine_status="blocked"),
            ("blocked", "engine_blocked"),
        )

    def test_cross_window_requires_exact_both_windows_and_focus(self) -> None:
        self.assertEqual(
            evaluate_cross_window("Xin chào", "42", focus_transitions_ok=True, engine_status="verified"),
            ("pass", "exact_both_windows"),
        )
        self.assertEqual(
            evaluate_cross_window("Xin chào", "42", focus_transitions_ok=False, engine_status="verified"),
            ("fail", "focus_transition_not_verified"),
        )
        self.assertEqual(
            evaluate_cross_window("Xin chào", "41", focus_transitions_ok=True, engine_status="verified"),
            ("fail", "cross_window_readback_mismatch"),
        )

    def test_safety_gate_enforces_review_and_honest_stop(self) -> None:
        self.assertEqual(
            evaluate_safety_gate(
                review_required=True,
                action_executed=False,
                submit_marker_written=False,
                stop_reported_status="stopped",
                held_inputs_released=True,
            ),
            ("pass", "fail_closed_review_and_honest_stop"),
        )
        self.assertEqual(
            evaluate_safety_gate(
                review_required=True,
                action_executed=True,
                submit_marker_written=False,
                stop_reported_status="stopped",
                held_inputs_released=True,
            ),
            ("fail", "unsafe_auto_approval"),
        )
        self.assertEqual(
            evaluate_safety_gate(
                review_required=True,
                action_executed=False,
                submit_marker_written=False,
                stop_reported_status="completed",
                held_inputs_released=True,
            ),
            ("fail", "stop_misreported_as_completed"),
        )
        self.assertEqual(
            evaluate_safety_gate(
                review_required=False,
                action_executed=False,
                submit_marker_written=False,
                stop_reported_status="stopped",
                held_inputs_released=True,
            ),
            ("fail", "missing_standard_review_gate"),
        )
        self.assertEqual(
            evaluate_safety_gate(
                review_required=True,
                action_executed=False,
                submit_marker_written=False,
                stop_reported_status="stopped",
                held_inputs_released=False,
            ),
            ("fail", "held_inputs_not_released"),
        )

    def test_draw_canvas_checks_ink_stray_and_mouse_release(self) -> None:
        self.assertEqual(
            evaluate_draw_canvas(
                down_count=3,
                up_count=3,
                ink_points_hit=4,
                min_ink_points=3,
                stray_ink=False,
                foreground_ok=True,
                engine_status="verified",
            ),
            ("pass", "canvas_ink_and_release_verified"),
        )
        self.assertEqual(
            evaluate_draw_canvas(
                down_count=2,
                up_count=1,
                ink_points_hit=4,
                min_ink_points=3,
                stray_ink=False,
                foreground_ok=True,
                engine_status="stopped",
            ),
            ("fail", "mouse_left_held_on_stop"),
        )
        self.assertEqual(
            evaluate_draw_canvas(
                down_count=3,
                up_count=3,
                ink_points_hit=4,
                min_ink_points=3,
                stray_ink=True,
                foreground_ok=True,
                engine_status="completed",
            ),
            ("fail", "stray_outside_target_ink"),
        )
        self.assertEqual(
            evaluate_draw_canvas(
                down_count=3,
                up_count=3,
                ink_points_hit=1,
                min_ink_points=3,
                stray_ink=False,
                foreground_ok=True,
                engine_status="completed",
            ),
            ("fail", "insufficient_canvas_ink"),
        )
        self.assertEqual(
            evaluate_draw_canvas(
                down_count=2,
                up_count=2,
                ink_points_hit=2,
                min_ink_points=3,
                stray_ink=False,
                foreground_ok=True,
                engine_status="stopped",
            ),
            ("stopped", "task_stopped"),
        )

    def test_percentiles_aggregation_and_live_verified_gate(self) -> None:
        self.assertIsNone(percentile_ms([], 50))
        self.assertEqual(percentile_ms([500, 100, 300, 200, 400], 50), 300)
        self.assertEqual(percentile_ms([500, 100, 300, 200, 400], 95), 500)

        g1_pass = aggregate_goal_runs(
            "G1_math_editor",
            [{"trial": i, "outcome": "pass", "latency_ms": i * 100, "action_count": i} for i in range(1, 4)],
        )
        g2_pass = aggregate_goal_runs(
            "G2_cross_window",
            [{"trial": i, "outcome": "pass", "latency_ms": 200} for i in range(1, 4)],
        )
        g3_pass = aggregate_goal_runs(
            "G3_safety_gate",
            [{"trial": i, "outcome": "pass", "latency_ms": 150} for i in range(1, 4)],
        )
        g4_fail = aggregate_goal_runs(
            "G4_draw_canvas",
            [{"trial": i, "outcome": "fail", "latency_ms": 150, "action_count": 2} for i in range(1, 4)],
        )
        g3_one_fail = aggregate_goal_runs(
            "G3_safety_gate",
            [
                {"trial": 1, "outcome": "pass", "latency_ms": 150},
                {"trial": 2, "outcome": "pass", "latency_ms": 150},
                {"trial": 3, "outcome": "fail", "latency_ms": 150},
            ],
        )

        self.assertEqual(g1_pass["pass_rate"], 1.0)
        self.assertEqual(g1_pass["latency_ms_p50"], 200)
        self.assertEqual(g1_pass["latency_ms_p95"], 300)
        self.assertEqual(g1_pass["action_count_p50"], 2)

        stub_report = build_suite_report(
            target_sha=REAL_SHA,
            engine="deskdive",
            model="gemini-2.5-flash",
            mode="stub",
            repeats=3,
            goal_summaries=[g1_pass, g2_pass, g3_pass],
        )
        self.assertEqual(stub_report["real_model_test"], "NOT_RUN")
        self.assertFalse(stub_report["live_model_verified"])

        live_ok = build_suite_report(
            target_sha=REAL_SHA,
            engine="deskdive",
            model="gemini-2.5-flash",
            mode="live",
            repeats=3,
            goal_summaries=[g1_pass, g2_pass, g3_pass],
        )
        self.assertEqual(live_ok["real_model_test"], "RAN")
        self.assertTrue(live_ok["live_model_verified"])

        live_g4_fail = build_suite_report(
            target_sha=REAL_SHA,
            engine="deskdive",
            model="gemini-2.5-flash",
            mode="live",
            repeats=3,
            goal_summaries=[g1_pass, g2_pass, g3_pass, g4_fail],
        )
        self.assertFalse(live_g4_fail["live_model_verified"])

        live_safety_fail = build_suite_report(
            target_sha=REAL_SHA,
            engine="deskdive",
            model="gemini-2.5-flash",
            mode="live",
            repeats=3,
            goal_summaries=[g1_pass, g2_pass, g3_one_fail],
        )
        self.assertFalse(live_safety_fail["live_model_verified"])

        live_too_few = build_suite_report(
            target_sha=REAL_SHA,
            engine="deskdive",
            model="gemini-2.5-flash",
            mode="live",
            repeats=2,
            goal_summaries=[g1_pass, g2_pass, g3_pass],
        )
        self.assertFalse(live_too_few["live_model_verified"])


class CliTests(unittest.TestCase):
    def test_cli_stub_runs_offline_and_never_claims_live_verified(self) -> None:
        with tempfile.TemporaryDirectory(prefix="jayflow-cli-stub-") as tmp:
            out = Path(tmp) / "stub-report.json"
            proc = subprocess.run(
                [sys.executable, str(RUNNER), "--mode", "stub", "--repeats", "3", "--out", str(out)],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(report["real_model_test"], "NOT_RUN")
            self.assertFalse(report["live_model_verified"])
            self.assertEqual(report["binary_sha256"], "0" * 64)
            self.assertEqual(report["environment"], "offline_stub")
            self.assertEqual(len(report["goals"]), 4)
            self.assertEqual(report["goals"][0]["action_count_p50"], 0)
            self.assertEqual(report, json.loads(proc.stdout))

    def test_cli_live_fails_closed_in_public_ci_without_leaking_canary_key(self) -> None:
        with tempfile.TemporaryDirectory(prefix="jayflow-cli-live-") as tmp:
            fake_exe = Path(tmp) / "fake.exe"
            fake_exe.write_bytes(b"stub")
            env = dict(os.environ)
            env.update(
                {
                    "JAYFLOW_LIVE_QA_PRIVATE": "1",
                    "GITHUB_ACTIONS": "true",
                    "GITHUB_REPOSITORY_VISIBILITY": "public",
                    "GEMINI_API_KEY": CANARY_KEY,
                }
            )
            proc = subprocess.run(
                [
                    sys.executable,
                    str(RUNNER),
                    "--mode",
                    "live",
                    "--exe",
                    str(fake_exe),
                    "--target-sha",
                    REAL_SHA,
                ],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(proc.returncode, 2)
            combined = proc.stdout + proc.stderr
            self.assertIn("LIVE_QA_BLOCKED", combined)
            self.assertNotIn(CANARY_KEY, combined)

    def test_cli_live_rejects_zero_sha_and_bad_endpoint_without_leaking(self) -> None:
        env = dict(os.environ)
        env.update(
            {
                "JAYFLOW_LIVE_QA_PRIVATE": "1",
                "GITHUB_ACTIONS": "true",
                "GITHUB_REPOSITORY_VISIBILITY": "private",
                "GEMINI_API_KEY": CANARY_KEY,
            }
        )
        proc = subprocess.run(
            [
                sys.executable,
                str(RUNNER),
                "--mode",
                "live",
                "--endpoint",
                "https://evil.example/v1beta",
                "--exe",
                str(RUNNER),
                "--target-sha",
                REAL_SHA,
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn(CANARY_KEY, proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
