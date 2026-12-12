"""Tests for incident-lab."""

import io
import json
import os
import re
import statistics
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace

from incident_lab.bundle import (
    create_bundle,
    default_bundle_path,
    validate_bundle,
)
from incident_lab.cli import main, parse_jitter_range, parse_seed_spec
from incident_lab.compare import compare_results, compare_shifts
from incident_lab.debrief import (
    generate_debrief, generate_shift_debrief, grade,
)
from incident_lab.difficulty import (
    EASY, HARD, NORMAL, apply_difficulty, list_difficulties,
    parse_difficulty,
)
from incident_lab.drill import run_drill
from incident_lab.export_html import (
    render_postmortem_html,
    render_shift_postmortem_html,
)
from incident_lab.export_pdf import (
    render_postmortem_pdf,
    render_shift_postmortem_pdf,
)
from incident_lab.history import (
    entry_from_result, load_history, record_run, render_all_operators,
    summarize_all, summarize_operator,
)
from incident_lab.policy import (
    DEFAULT_POLICY, EscalationPolicy, Level, Responder, apply_rota,
    current_rota_week, get_policy, list_policies, load_policy_file,
    load_rota_file, parse_ack_timeout_overrides, policy_template,
    policy_to_dict,
)
from incident_lab.replay import (
    load_result, load_saved, load_shift, load_shift_or_result,
)
from incident_lab.scenarios import (
    SCENARIOS, Scenario, get, list_scenarios, load_scenario_file,
    scenario_to_dict,
)
from incident_lab.shift import simulate_shift
from incident_lab.simulator import (
    error_budget_burn_pct, error_budget_minutes, simulate, simulate_batch,
)
from incident_lab.stats import aggregate_stats
from incident_lab.timeline import Timeline
from incident_lab.whatif import WhatIfResult, what_if


class TestAckAndEscalation(unittest.TestCase):
    def test_ack_within_timeout_does_not_escalate(self):
        result = simulate(get("cert-expiry"), DEFAULT_POLICY)
        self.assertEqual(result.score.escalations, 0)
        self.assertNotIn("escalated", result.timeline.kinds())
        self.assertIn("acked", result.timeline.kinds())
        self.assertTrue(result.score.resolved)
        self.assertEqual(result.score.time_to_ack_min, 2)

    def test_missed_ack_escalates_to_secondary(self):
        result = simulate(get("latency-spike"), DEFAULT_POLICY)
        self.assertEqual(result.score.escalations, 1)
        self.assertEqual(result.timeline.kinds().count("escalated"), 1)
        # Primary times out at 5m, secondary acks 4m later.
        self.assertEqual(result.score.time_to_ack_min, 9)

    def test_missed_acks_escalate_to_secondary_then_manager(self):
        result = simulate(get("deploy-regression"), DEFAULT_POLICY)
        self.assertEqual(result.score.escalations, 2)
        self.assertEqual(result.timeline.kinds().count("escalated"), 2)
        # 5m primary timeout + 5m secondary timeout + 6m manager ack.
        self.assertEqual(result.score.time_to_ack_min, 16)
        self.assertTrue(result.score.resolved)

    def test_ack_exactly_at_timeout_counts_as_ack(self):
        scenario = Scenario(
            name="edge", service="svc", title="edge", severity="low",
            description="", ack_delay_min=(5, None, None),
            mitigate_delay_min=1, resolve_delay_min=1,
        )
        result = simulate(scenario, DEFAULT_POLICY)
        self.assertEqual(result.score.escalations, 0)
        self.assertEqual(result.score.time_to_ack_min, 5)

    def test_nobody_acks_is_unresolved_and_scores_zero(self):
        scenario = Scenario(
            name="ghost", service="svc", title="ghost", severity="high",
            description="", ack_delay_min=(None, None, None),
            mitigate_delay_min=10, resolve_delay_min=10,
        )
        result = simulate(scenario, DEFAULT_POLICY)
        self.assertFalse(result.score.resolved)
        self.assertEqual(result.score.points, 0)
        self.assertIsNone(result.score.time_to_ack_min)
        self.assertIn("unacked", result.timeline.kinds())
        self.assertEqual(result.score.escalations, 2)


class TestPolicies(unittest.TestCase):
    def test_registry_lists_all_policies(self):
        self.assertEqual(list_policies(), ["standard", "fast", "sev1"])
        self.assertIs(get_policy("standard"), DEFAULT_POLICY)

    def test_unknown_policy_raises_key_error(self):
        with self.assertRaises(KeyError):
            get_policy("no-such-policy")

    def test_fast_policy_has_tighter_timeouts(self):
        fast = get_policy("fast")
        self.assertEqual(
            [level.ack_timeout_min for level in fast.levels], [2, 2, 5])

    def test_fast_policy_acks_in_time_on_quick_scenario(self):
        # cert-expiry: primary acks in 2m, inside the fast 2m timeout.
        result = simulate(get("cert-expiry"), get_policy("fast"))
        self.assertEqual(result.score.escalations, 0)
        self.assertEqual(result.score.time_to_ack_min, 2)
        self.assertEqual(result.score.points, 100)

    def test_fast_policy_late_ack_earns_partial_credit(self):
        # disk-full: primary takes 3m, past the fast 2m timeout, so the
        # ack is 1m late: credit 1 - 1/2 = 0.5. Base score is
        # 100 - (23-15)//2 = 96, so the effective score is 96 * 0.5 = 48.
        result = simulate(get("disk-full"), get_policy("fast"))
        self.assertEqual(result.score.escalations, 0)
        self.assertTrue(result.score.resolved)
        self.assertEqual(result.score.time_to_ack_min, 3)
        self.assertEqual(result.score.ack_late_min, 1)
        self.assertEqual(result.score.ack_credit, 0.5)
        self.assertEqual(result.score.points, 48)


class TestPolicyFile(unittest.TestCase):
    def _write_policy_file(self, data):
        handle = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with handle:
            if isinstance(data, str):
                handle.write(data)
            else:
                json.dump(data, handle)
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def _two_policy_data(self):
        return {"policies": {
            "relaxed": {"levels": [
                {"name": "ana", "role": "primary", "ack_timeout_min": 10},
                {"name": "ben", "role": "secondary", "ack_timeout_min": 10},
                {"name": "carla", "role": "manager", "ack_timeout_min": 20},
            ]},
            "brisk": {"levels": [
                {"name": "ana", "role": "primary", "ack_timeout_min": 1},
                {"name": "ben", "role": "secondary", "ack_timeout_min": 1},
            ]},
        }}

    def test_loads_named_policies_with_timeouts(self):
        path = self._write_policy_file(self._two_policy_data())
        policies = load_policy_file(path)
        self.assertEqual(sorted(policies), ["brisk", "relaxed"])
        relaxed = policies["relaxed"]
        self.assertEqual(relaxed.name, "relaxed")
        self.assertEqual(
            [level.ack_timeout_min for level in relaxed.levels],
            [10, 10, 20])
        self.assertEqual(
            [level.responder.name for level in relaxed.levels],
            ["ana", "ben", "carla"])
        self.assertEqual(
            [level.responder.role for level in relaxed.levels],
            ["primary", "secondary", "manager"])

    def test_loaded_policy_changes_simulation(self):
        # latency-spike: primary misses, secondary acks 4m after the
        # primary timeout. With relaxed 10m timeouts that is 10 + 4 = 14m.
        path = self._write_policy_file(self._two_policy_data())
        result = simulate(get("latency-spike"),
                          load_policy_file(path)["relaxed"])
        self.assertEqual(result.score.escalations, 1)
        self.assertEqual(result.score.time_to_ack_min, 14)

    def test_missing_file_raises(self):
        with self.assertRaises(FileNotFoundError):
            load_policy_file("/no/such/policy-file.json")

    def test_malformed_json_raises(self):
        path = self._write_policy_file("{not json")
        with self.assertRaises(json.JSONDecodeError):
            load_policy_file(path)

    def test_missing_policies_key_raises(self):
        path = self._write_policy_file({"levels": []})
        with self.assertRaises(ValueError):
            load_policy_file(path)

    def test_empty_policies_raises(self):
        path = self._write_policy_file({"policies": {}})
        with self.assertRaises(ValueError):
            load_policy_file(path)

    def test_empty_levels_raises(self):
        path = self._write_policy_file(
            {"policies": {"empty": {"levels": []}}})
        with self.assertRaises(ValueError):
            load_policy_file(path)

    def test_zero_timeout_raises(self):
        path = self._write_policy_file({"policies": {"bad": {"levels": [
            {"name": "ana", "role": "primary", "ack_timeout_min": 0},
        ]}}})
        with self.assertRaises(ValueError):
            load_policy_file(path)

    def test_missing_role_raises(self):
        path = self._write_policy_file({"policies": {"bad": {"levels": [
            {"name": "ana", "ack_timeout_min": 5},
        ]}}})
        with self.assertRaises(ValueError):
            load_policy_file(path)

    def test_cli_uses_file_policy_by_name(self):
        path = self._write_policy_file(self._two_policy_data())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "cert-expiry", "--policy-file", path,
                      "--policy", "relaxed"]), 0)
        out = buf.getvalue()
        self.assertIn("policy:   relaxed", out)
        self.assertIn("100/100", out)

    def test_cli_single_policy_file_needs_no_policy_flag(self):
        path = self._write_policy_file({"policies": {
            "relaxed": self._two_policy_data()["policies"]["relaxed"]}})
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "cert-expiry", "--policy-file", path]), 0)
        self.assertIn("policy:   relaxed", buf.getvalue())

    def test_cli_multi_policy_file_without_policy_flag_fails(self):
        path = self._write_policy_file(self._two_policy_data())
        self.assertEqual(
            main(["run", "cert-expiry", "--policy-file", path]), 2)

    def test_cli_missing_policy_file_fails(self):
        self.assertEqual(
            main(["run", "cert-expiry", "--policy-file",
                  "/no/such/policy-file.json"]), 2)

    def test_cli_invalid_policy_file_fails(self):
        path = self._write_policy_file("{not json")
        self.assertEqual(
            main(["run", "cert-expiry", "--policy-file", path]), 2)

    def test_cli_file_policy_overrides_builtin_name(self):
        # A file policy called "fast" wins over the built-in fast (2/2/5).
        path = self._write_policy_file({"policies": {"fast": {"levels": [
            {"name": "ana", "role": "primary", "ack_timeout_min": 7},
            {"name": "ben", "role": "secondary", "ack_timeout_min": 7},
            {"name": "carla", "role": "manager", "ack_timeout_min": 7},
        ]}}})
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "cert-expiry", "--policy-file", path,
                      "--policy", "fast", "--json"]), 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(
            [level["ack_timeout_min"] for level in data["policy"]["levels"]],
            [7, 7, 7])


class TestRota(unittest.TestCase):
    def _write_rota_file(self, data):
        handle = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with handle:
            if isinstance(data, str):
                handle.write(data)
            else:
                json.dump(data, handle)
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def _rota_data(self):
        return {"rota": {
            "primary": ["ana", "dave", "erin"],
            "secondary": ["ben", "fay"],
            "manager": ["carla"],
        }}

    def _run_json(self, argv):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(argv), 0)
        return json.loads(buf.getvalue())

    def test_loads_rota_by_role(self):
        path = self._write_rota_file(self._rota_data())
        rota = load_rota_file(path)
        self.assertEqual(rota, {
            "primary": ("ana", "dave", "erin"),
            "secondary": ("ben", "fay"),
            "manager": ("carla",),
        })

    def test_missing_file_raises(self):
        with self.assertRaises(FileNotFoundError):
            load_rota_file("/no/such/rota-file.json")

    def test_malformed_json_raises(self):
        path = self._write_rota_file("{not json")
        with self.assertRaises(json.JSONDecodeError):
            load_rota_file(path)

    def test_missing_rota_key_raises(self):
        path = self._write_rota_file({"rotation": {}})
        with self.assertRaises(ValueError):
            load_rota_file(path)

    def test_empty_rotation_list_raises(self):
        path = self._write_rota_file({"rota": {"primary": []}})
        with self.assertRaises(ValueError):
            load_rota_file(path)

    def test_empty_name_raises(self):
        path = self._write_rota_file({"rota": {"primary": ["ana", ""]}})
        with self.assertRaises(ValueError):
            load_rota_file(path)

    def test_apply_rota_picks_by_week_and_wraps(self):
        rota = load_rota_file(self._write_rota_file(self._rota_data()))
        names = [
            [level.responder.name for level in
             apply_rota(DEFAULT_POLICY, rota, week).levels]
            for week in (0, 1, 2, 3, 4)
        ]
        self.assertEqual(names, [
            ["ana", "ben", "carla"],
            ["dave", "fay", "carla"],
            ["erin", "ben", "carla"],
            ["ana", "fay", "carla"],
            ["dave", "ben", "carla"],
        ])

    def test_apply_rota_leaves_unlisted_roles_alone(self):
        rota = {"primary": ("dave",)}
        resolved = apply_rota(DEFAULT_POLICY, rota, 0)
        self.assertEqual(
            [level.responder.name for level in resolved.levels],
            ["dave", "ben", "carla"])
        self.assertEqual(
            [level.responder.role for level in resolved.levels],
            ["primary", "secondary", "manager"])

    def test_apply_rota_keeps_timeouts_and_ignores_unknown_roles(self):
        rota = {"primary": ("dave",), "pager-duty": ("zoe",)}
        resolved = apply_rota(DEFAULT_POLICY, rota, 0)
        self.assertEqual(
            [level.ack_timeout_min for level in resolved.levels],
            [5, 5, 10])

    def test_apply_rota_rejects_negative_week(self):
        rota = load_rota_file(self._write_rota_file(self._rota_data()))
        with self.assertRaises(ValueError):
            apply_rota(DEFAULT_POLICY, rota, -1)

    def test_current_rota_week_is_iso_week(self):
        import datetime
        self.assertEqual(
            current_rota_week(),
            datetime.date.today().isocalendar()[1])

    def test_cli_run_pages_rota_responder_and_records_week(self):
        path = self._write_rota_file(self._rota_data())
        data = self._run_json(["run", "cert-expiry", "--rota-file", path,
                               "--rota-week", "1", "--json"])
        self.assertEqual(data["rota_week"], 1)
        self.assertEqual(
            [level["responder"]["name"]
             for level in data["policy"]["levels"]],
            ["dave", "fay", "carla"])
        self.assertEqual(
            [level["ack_timeout_min"]
             for level in data["policy"]["levels"]],
            [5, 5, 10])

    def test_cli_run_prints_rota_week(self):
        path = self._write_rota_file(self._rota_data())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "cert-expiry", "--rota-file", path,
                      "--rota-week", "2"]), 0)
        out = buf.getvalue()
        self.assertIn("rota week: 2", out)
        self.assertIn("erin (primary)", out)

    def test_cli_run_without_week_uses_current_week(self):
        path = self._write_rota_file(self._rota_data())
        data = self._run_json(["run", "cert-expiry", "--rota-file", path,
                               "--json"])
        self.assertEqual(data["rota_week"], current_rota_week())

    def test_cli_run_without_rota_file_has_null_rota_week(self):
        data = self._run_json(["run", "cert-expiry", "--json"])
        self.assertIsNone(data["rota_week"])

    def test_cli_rota_week_without_rota_file_fails(self):
        self.assertEqual(
            main(["run", "cert-expiry", "--rota-week", "1"]), 2)

    def test_cli_negative_rota_week_fails(self):
        path = self._write_rota_file(self._rota_data())
        self.assertEqual(
            main(["run", "cert-expiry", "--rota-file", path,
                  "--rota-week", "-1"]), 2)

    def test_cli_missing_rota_file_fails(self):
        self.assertEqual(
            main(["run", "cert-expiry", "--rota-file",
                  "/no/such/rota-file.json"]), 2)

    def test_cli_invalid_rota_file_fails(self):
        path = self._write_rota_file("{not json")
        self.assertEqual(
            main(["run", "cert-expiry", "--rota-file", path]), 2)

    def test_cli_batch_records_rota_week(self):
        path = self._write_rota_file(self._rota_data())
        data = self._run_json(["run", "disk-full", "--seeds", "1,2",
                               "--rota-file", path, "--rota-week", "1",
                               "--json"])
        self.assertEqual(data["rota_week"], 1)
        for run in data["runs"]:
            self.assertEqual(run["rota_week"], 1)
            self.assertEqual(
                run["policy"]["levels"][0]["responder"]["name"], "dave")

    def test_cli_drill_pages_rota_responder(self):
        import sys
        path = self._write_rota_file(self._rota_data())
        old_stdin = sys.stdin
        sys.stdin = io.StringIO("ack 3\nmitigate 20\nresolve 12\n")
        try:
            data = self._run_json(
                ["drill", "disk-full", "--rota-file", path,
                 "--rota-week", "2", "--json"])
        finally:
            sys.stdin = old_stdin
        self.assertEqual(data["rota_week"], 2)
        self.assertEqual(
            data["policy"]["levels"][0]["responder"]["name"], "erin")

    def test_replay_round_trips_rota_week(self):
        path = self._write_rota_file(self._rota_data())
        data = self._run_json(["run", "cert-expiry", "--rota-file", path,
                               "--rota-week", "1", "--json"])
        saved = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with saved:
            json.dump(data, saved)
        self.addCleanup(os.unlink, saved.name)
        loaded = load_saved(saved.name)
        self.assertEqual(loaded.result.rota_week, 1)
        self.assertEqual(
            loaded.result.policy.levels[0].responder.name, "dave")
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["replay", saved.name]), 0)
        self.assertIn("rota week: 1", buf.getvalue())

    def test_replay_rejects_bad_rota_week(self):
        data = self._run_json(["run", "cert-expiry", "--json"])
        data["rota_week"] = -1
        saved = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with saved:
            json.dump(data, saved)
        self.addCleanup(os.unlink, saved.name)
        with self.assertRaises(ValueError):
            load_saved(saved.name)

    def test_whatif_keeps_rota_week_without_policy_swap(self):
        path = self._write_rota_file(self._rota_data())
        data = self._run_json(["run", "disk-full", "--rota-file", path,
                               "--rota-week", "1", "--json"])
        saved = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with saved:
            json.dump(data, saved)
        self.addCleanup(os.unlink, saved.name)
        out = self._run_json(["what-if", saved.name, "--difficulty",
                              "hard", "--json"])
        self.assertEqual(out["what_if"]["rota_week"], 1)
        self.assertEqual(
            out["what_if"]["policy"]["levels"][0]["responder"]["name"],
            "dave")

    def test_whatif_drops_rota_week_when_policy_swapped(self):
        path = self._write_rota_file(self._rota_data())
        data = self._run_json(["run", "disk-full", "--rota-file", path,
                               "--rota-week", "1", "--json"])
        saved = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with saved:
            json.dump(data, saved)
        self.addCleanup(os.unlink, saved.name)
        out = self._run_json(["what-if", saved.name, "--policy", "fast",
                              "--json"])
        self.assertIsNone(out["what_if"]["rota_week"])
        self.assertEqual(
            out["what_if"]["policy"]["levels"][0]["responder"]["name"],
            "ana")


class TestPolicyTemplates(unittest.TestCase):
    def _write_policy_file(self, data):
        handle = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with handle:
            if isinstance(data, str):
                handle.write(data)
            else:
                json.dump(data, handle)
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def test_policy_to_dict_matches_standard_policy(self):
        self.assertEqual(policy_to_dict(DEFAULT_POLICY), {"levels": [
            {"name": "ana", "role": "primary", "ack_timeout_min": 5},
            {"name": "ben", "role": "secondary", "ack_timeout_min": 5},
            {"name": "carla", "role": "manager", "ack_timeout_min": 10},
        ]})

    def test_policy_template_defaults_to_standard(self):
        self.assertEqual(policy_template("standard"), {"policies": {
            "standard": policy_to_dict(DEFAULT_POLICY)}})

    def test_policy_template_uses_fast_timeouts(self):
        data = policy_template("fast")
        self.assertEqual(
            [level["ack_timeout_min"]
             for level in data["policies"]["fast"]["levels"]],
            [2, 2, 5])

    def test_policy_template_unknown_policy_raises(self):
        with self.assertRaises(KeyError):
            policy_template("no-such-policy")

    def test_cli_policy_template_prints_shareable_json(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["policy-template"]), 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data, {"policies": {
            "standard": policy_to_dict(DEFAULT_POLICY)}})

    def test_cli_policy_template_round_trips_through_policy_file(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["policy-template", "fast"]), 0)
        path = self._write_policy_file(buf.getvalue())
        policies = load_policy_file(path)
        self.assertEqual(policies["fast"], get_policy("fast"))

    def test_cli_policy_template_unknown_policy_fails(self):
        self.assertEqual(main(["policy-template", "no-such-policy"]), 2)

    def test_cli_policy_template_out_writes_file(self):
        path = os.path.join(tempfile.gettempdir(),
                            "incident-lab-policy-template.json")
        self.addCleanup(lambda: os.path.exists(path) and os.unlink(path))
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["policy-template", "standard", "--out", path]), 0)
        self.assertIn("wrote policy template", buf.getvalue())
        self.assertIn(path, buf.getvalue())
        policies = load_policy_file(path)
        self.assertEqual(policies["standard"], DEFAULT_POLICY)

    def test_cli_policy_template_out_bad_path_fails(self):
        self.assertEqual(
            main(["policy-template", "--out", "/no/such/dir/policy.json"]),
            2)

    def test_template_can_be_edited_and_used_for_a_run(self):
        # The whole point of the template: save it, edit a timeout,
        # pass it back with --policy-file and the run uses the edit.
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["policy-template"]), 0)
        data = json.loads(buf.getvalue())
        data["policies"]["standard"]["levels"][0]["ack_timeout_min"] = 1
        path = self._write_policy_file(data)
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "disk-full", "--policy-file", path,
                      "--json"]), 0)
        run_data = json.loads(buf.getvalue())
        self.assertEqual(
            [level["ack_timeout_min"]
             for level in run_data["policy"]["levels"]],
            [1, 5, 10])
        # disk-full's primary acks in 3m, past the edited 1m timeout:
        # a late ack still counts (no escalation), but it is 2m late
        # against a 1m timeout, so the credit decays to zero.
        self.assertEqual(run_data["score"]["escalations"], 0)
        self.assertEqual(run_data["score"]["ack_late_min"], 2)
        self.assertEqual(run_data["score"]["ack_credit"], 0.0)
        self.assertEqual(run_data["score"]["points"], 0)


class TestTimeline(unittest.TestCase):
    def test_events_are_in_time_order_for_every_scenario(self):
        for name in list_scenarios():
            result = simulate(get(name), DEFAULT_POLICY)
            times = [event.t_min for event in result.timeline]
            self.assertEqual(times, sorted(times), f"scenario {name}")

    def test_out_of_order_record_is_rejected(self):
        timeline = Timeline()
        timeline.record(10, "paged", "ana")
        with self.assertRaises(ValueError):
            timeline.record(9, "acked", "ana")

    def test_render_contains_each_event(self):
        result = simulate(get("cert-expiry"), DEFAULT_POLICY)
        rendered = result.timeline.render()
        for kind in ("declared", "paged", "acked", "mitigated", "resolved"):
            self.assertIn(kind, rendered)


class TestScoring(unittest.TestCase):
    def test_scoring_math_on_known_timelines(self):
        # cert-expiry: ack 2m, mitigate 10m, no escalations -> 100.
        self.assertEqual(
            simulate(get("cert-expiry"), DEFAULT_POLICY).score.points, 100)
        # disk-full: ack 3m, mitigate 23m, no escalations ->
        # 100 - 0 - (23-15)//2 = 96.
        self.assertEqual(
            simulate(get("disk-full"), DEFAULT_POLICY).score.points, 96)
        # latency-spike: ack 9m, mitigate 44m, 1 escalation ->
        # 100 - 15 - (9-5) - (44-15)//2 = 67.
        self.assertEqual(
            simulate(get("latency-spike"), DEFAULT_POLICY).score.points, 67)
        # deploy-regression: ack 16m, mitigate 61m, 2 escalations ->
        # 100 - 30 - (16-5) - (61-15)//2 = 36.
        self.assertEqual(
            simulate(get("deploy-regression"), DEFAULT_POLICY).score.points,
            36)
        # queue-backlog: ack 4m, mitigate 29m, no escalations ->
        # 100 - 0 - (29-15)//2 = 93.
        self.assertEqual(
            simulate(get("queue-backlog"), DEFAULT_POLICY).score.points, 93)
        # dns-outage: ack 8m, mitigate 48m, 1 escalation ->
        # 100 - 15 - (8-5) - (48-15)//2 = 66.
        self.assertEqual(
            simulate(get("dns-outage"), DEFAULT_POLICY).score.points, 66)

    def test_new_scenarios_fields_match_timeline(self):
        queue = simulate(get("queue-backlog"), DEFAULT_POLICY).score
        self.assertEqual(queue.time_to_ack_min, 4)
        self.assertEqual(queue.time_to_mitigate_min, 29)
        self.assertEqual(queue.time_to_resolve_min, 44)
        self.assertEqual(queue.escalations, 0)
        dns = simulate(get("dns-outage"), DEFAULT_POLICY).score
        self.assertEqual(dns.time_to_ack_min, 8)
        self.assertEqual(dns.time_to_mitigate_min, 48)
        self.assertEqual(dns.time_to_resolve_min, 73)
        self.assertEqual(dns.escalations, 1)

    def test_score_fields_match_timeline(self):
        result = simulate(get("disk-full"), DEFAULT_POLICY)
        score = result.score
        self.assertEqual(score.time_to_ack_min, 3)
        self.assertEqual(score.time_to_mitigate_min, 23)
        self.assertEqual(score.time_to_resolve_min, 35)


class TestLateAckPartialCredit(unittest.TestCase):
    def _scenario(self, delay, timeout=5, mitigate=8, resolve=5):
        return Scenario(
            name="late", service="svc", title="late", severity="high",
            description="", ack_delay_min=(delay, None, None),
            mitigate_delay_min=mitigate, resolve_delay_min=resolve,
        )

    def test_on_time_ack_keeps_full_credit(self):
        result = simulate(get("cert-expiry"), DEFAULT_POLICY)
        self.assertEqual(result.score.ack_late_min, 0)
        self.assertEqual(result.score.ack_credit, 1.0)
        self.assertEqual(result.score.points, 100)

    def test_ack_exactly_at_timeout_keeps_full_credit(self):
        result = simulate(self._scenario(5), DEFAULT_POLICY)
        self.assertEqual(result.score.ack_late_min, 0)
        self.assertEqual(result.score.ack_credit, 1.0)

    def test_late_ack_keeps_partial_credit(self):
        # 3m ack against a 2m timeout: 1m late, credit 1 - 1/2 = 0.5.
        # Base score 100 - (23-15)//2 = 96, effective score 96 * 0.5 = 48.
        result = simulate(get("disk-full"), get_policy("fast"))
        self.assertEqual(result.score.time_to_ack_min, 3)
        self.assertEqual(result.score.ack_late_min, 1)
        self.assertEqual(result.score.ack_credit, 0.5)
        self.assertEqual(result.score.points, 48)
        self.assertTrue(result.score.resolved)
        self.assertEqual(result.score.escalations, 0)

    def test_late_ack_credit_decays_linearly(self):
        # 7m ack against a 5m timeout: 2m late, credit 1 - 2/5 = 0.6.
        # Base score 100 - (7-5) - (15-15)//2 = 98, effective 98 * 0.6
        # = 58.8, rounded to 59.
        result = simulate(self._scenario(7), DEFAULT_POLICY)
        self.assertEqual(result.score.ack_late_min, 2)
        self.assertAlmostEqual(result.score.ack_credit, 0.6)
        self.assertEqual(result.score.points, 59)

    def test_ack_at_twice_the_timeout_keeps_no_credit(self):
        # 10m ack against a 5m timeout: 5m late, credit 0. The incident
        # still resolves, but at 0 points.
        result = simulate(self._scenario(10), DEFAULT_POLICY)
        self.assertEqual(result.score.ack_late_min, 5)
        self.assertEqual(result.score.ack_credit, 0.0)
        self.assertEqual(result.score.points, 0)
        self.assertTrue(result.score.resolved)
        self.assertEqual(result.score.time_to_ack_min, 10)

    def test_very_late_ack_keeps_no_credit(self):
        # 15m ack against a 5m timeout: 10m late, past twice the timeout.
        result = simulate(self._scenario(15), DEFAULT_POLICY)
        self.assertEqual(result.score.ack_late_min, 10)
        self.assertEqual(result.score.ack_credit, 0.0)
        self.assertEqual(result.score.points, 0)
        self.assertTrue(result.score.resolved)

    def test_unacked_run_has_no_lateness_or_credit(self):
        scenario = Scenario(
            name="ghost", service="svc", title="ghost", severity="high",
            description="", ack_delay_min=(None, None, None),
            mitigate_delay_min=10, resolve_delay_min=10,
        )
        result = simulate(scenario, DEFAULT_POLICY)
        self.assertIsNone(result.score.ack_late_min)
        self.assertIsNone(result.score.ack_credit)
        self.assertEqual(result.score.points, 0)

    def test_late_ack_timeline_marks_the_lateness(self):
        result = simulate(get("disk-full"), get_policy("fast"))
        acked = [event for event in result.timeline
                 if event.kind == "acked"]
        self.assertEqual(len(acked), 1)
        self.assertEqual(acked[0].t_min, 3)
        self.assertIn("late by 1m", acked[0].detail)
        self.assertIn("50%", acked[0].detail)

    def test_json_reports_lateness_credit_and_effective_score(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "disk-full", "--policy", "fast", "--json"]), 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["score"]["ack_late_min"], 1)
        self.assertEqual(data["score"]["ack_credit"], 0.5)
        self.assertEqual(data["score"]["points"], 48)
        self.assertEqual(data["score"]["time_to_ack_min"], 3)

    def test_console_reports_lateness_credit_and_effective_score(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "disk-full", "--policy", "fast"]), 0)
        out = buf.getvalue()
        self.assertIn("late by:", out)
        self.assertIn("1m", out)
        self.assertIn("ack credit:", out)
        self.assertIn("50%", out)
        self.assertIn("48/100", out)

    def test_late_ack_replay_round_trip(self):
        original = simulate(get("disk-full"), get_policy("fast"))
        path = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with path:
            json.dump(original.to_dict(), path)
        self.addCleanup(os.unlink, path.name)
        loaded = load_result(path.name)
        self.assertEqual(loaded.score.to_dict(), original.score.to_dict())
        json_buf = io.StringIO()
        with redirect_stdout(json_buf):
            self.assertEqual(main(["replay", path.name]), 0)
        run_buf = io.StringIO()
        with redirect_stdout(run_buf):
            self.assertEqual(
                main(["run", "disk-full", "--policy", "fast"]), 0)
        self.assertEqual(json_buf.getvalue(), run_buf.getvalue())


class TestCli(unittest.TestCase):
    def test_list_names_all_scenarios(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["list"]), 0)
        for name in list_scenarios():
            self.assertIn(name, buf.getvalue())

    def test_run_prints_timeline_and_score(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["run", "cert-expiry"]), 0)
        out = buf.getvalue()
        self.assertIn("acked", out)
        self.assertIn("points:", out)
        self.assertIn("100/100", out)

    def test_run_unknown_scenario_fails(self):
        self.assertEqual(main(["run", "no-such-scenario"]), 2)

    def test_run_fast_policy_changes_outcome(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["run", "cert-expiry", "--policy", "fast"]),
                             0)
        out = buf.getvalue()
        self.assertIn("policy:   fast", out)
        self.assertIn("100/100", out)

    def test_run_fast_policy_json_names_policy(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "cert-expiry", "--policy", "fast", "--json"]), 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["policy"]["name"], "fast")
        self.assertEqual(
            [level["ack_timeout_min"] for level in data["policy"]["levels"]],
            [2, 2, 5])

    def test_run_unknown_policy_fails(self):
        self.assertEqual(main(["run", "cert-expiry", "--policy", "bogus"]), 2)


class TestJsonOutput(unittest.TestCase):
    def test_event_and_timeline_to_dict(self):
        timeline = Timeline()
        timeline.record(0, "declared", "monitor", "disk 97% full")
        timeline.record(3, "acked", "ana")
        data = timeline.to_dict()
        self.assertEqual(data, {"events": [
            {"t_min": 0, "kind": "declared", "actor": "monitor",
             "detail": "disk 97% full"},
            {"t_min": 3, "kind": "acked", "actor": "ana", "detail": ""},
        ]})

    def test_score_to_dict_known_values(self):
        # disk-full: ack 3m, mitigate 23m, resolve 35m, no escalations, 96.
        # The mitigate delay is 20m (23-3) and the resolve delay 12m.
        score = simulate(get("disk-full"), DEFAULT_POLICY).score.to_dict()
        self.assertEqual(score, {
            "time_to_ack_min": 3,
            "time_to_mitigate_min": 23,
            "time_to_resolve_min": 35,
            "escalations": 0,
            "resolved": True,
            "points": 96,
            "ack_late_min": 0,
            "ack_credit": 1.0,
            "mitigate_delay_min": 20,
            "resolve_delay_min": 12,
            "hints_used": 0,
            "hint_cost_points": 0,
            # disk-full has a 99.9% SLO: 43.2m monthly budget, 23m of
            # downtime burns 53.2% of it.
            "slo_percent": 99.9,
            "downtime_min": 23,
            "error_budget_burn_pct": 53.2,
            # No regions to verify, so no verification time.
            "verify_delay_min": 0,
        })

    def test_result_to_dict_unacked_serializes_nulls(self):
        scenario = Scenario(
            name="ghost", service="svc", title="ghost", severity="high",
            description="", ack_delay_min=(None, None, None),
            mitigate_delay_min=10, resolve_delay_min=10,
        )
        data = simulate(scenario, DEFAULT_POLICY).to_dict()
        self.assertIsNone(data["score"]["time_to_ack_min"])
        self.assertIsNone(data["score"]["time_to_mitigate_min"])
        self.assertIsNone(data["score"]["time_to_resolve_min"])
        self.assertEqual(data["score"]["points"], 0)
        self.assertFalse(data["score"]["resolved"])
        self.assertEqual(data["incident"]["id"], "ghost")
        self.assertEqual(data["policy"]["name"], "standard")
        self.assertEqual(len(data["policy"]["levels"]), 3)
        self.assertEqual(data["policy"]["levels"][0]["responder"]["name"],
                         "ana")
        self.assertEqual(data["policy"]["levels"][0]["ack_timeout_min"], 5)
        # JSON round-trip: nulls survive.
        self.assertEqual(json.loads(json.dumps(data)), data)

    def test_run_json_output_parses_and_matches_human_values(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["run", "cert-expiry", "--json"]), 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["incident"]["id"], "cert-expiry")
        self.assertEqual(data["incident"]["service"], "edge-tls")
        self.assertEqual(data["incident"]["severity"], "high")
        self.assertEqual(data["score"]["points"], 100)
        self.assertEqual(data["score"]["time_to_ack_min"], 2)
        self.assertEqual(
            [event["kind"] for event in data["timeline"]["events"]],
            ["declared", "paged", "acked", "mitigated", "resolved"])

    def test_run_json_latency_spike_values(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["run", "latency-spike", "--json"]), 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["score"]["points"], 67)
        self.assertEqual(data["score"]["time_to_ack_min"], 9)
        self.assertEqual(data["score"]["escalations"], 1)


class TestReplay(unittest.TestCase):
    def _write_result_file(self, data):
        handle = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with handle:
            if isinstance(data, str):
                handle.write(data)
            else:
                json.dump(data, handle)
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def _saved_run(self, scenario_name, policy=DEFAULT_POLICY):
        return simulate(get(scenario_name), policy).to_dict()

    def test_round_trip_rebuilds_the_same_result(self):
        original = simulate(get("dns-outage"), DEFAULT_POLICY)
        path = self._write_result_file(original.to_dict())
        loaded = load_result(path)
        self.assertEqual(loaded.incident.id, original.incident.id)
        self.assertEqual(loaded.incident.service, "edge-dns")
        self.assertEqual(loaded.incident.severity, "critical")
        self.assertEqual(loaded.policy.name, "standard")
        self.assertEqual(
            [level.ack_timeout_min for level in loaded.policy.levels],
            [5, 5, 10])
        self.assertEqual(loaded.score.to_dict(), original.score.to_dict())
        self.assertEqual(
            [event.to_dict() for event in loaded.timeline],
            [event.to_dict() for event in original.timeline])

    def test_unacked_run_round_trips_with_nulls(self):
        scenario = Scenario(
            name="ghost", service="svc", title="ghost", severity="high",
            description="", ack_delay_min=(None, None, None),
            mitigate_delay_min=10, resolve_delay_min=10,
        )
        original = simulate(scenario, DEFAULT_POLICY)
        path = self._write_result_file(original.to_dict())
        loaded = load_result(path)
        self.assertFalse(loaded.score.resolved)
        self.assertEqual(loaded.score.points, 0)
        self.assertIsNone(loaded.score.time_to_ack_min)
        self.assertIn("unacked", loaded.timeline.kinds())

    def test_replay_output_matches_run_output(self):
        # Save a --json run, then replay it: the human-readable output
        # must be identical to what `run` printed for the same scenario.
        json_buf = io.StringIO()
        with redirect_stdout(json_buf):
            self.assertEqual(
                main(["run", "dns-outage", "--json"]), 0)
        path = self._write_result_file(json_buf.getvalue())
        replay_buf = io.StringIO()
        with redirect_stdout(replay_buf):
            self.assertEqual(main(["replay", path]), 0)
        run_buf = io.StringIO()
        with redirect_stdout(run_buf):
            self.assertEqual(main(["run", "dns-outage"]), 0)
        self.assertEqual(replay_buf.getvalue(), run_buf.getvalue())

    def test_missing_file_raises(self):
        with self.assertRaises(FileNotFoundError):
            load_result("/no/such/replay.json")

    def test_malformed_json_raises(self):
        path = self._write_result_file("{not json")
        with self.assertRaises(json.JSONDecodeError):
            load_result(path)

    def test_top_level_array_raises(self):
        path = self._write_result_file([1, 2, 3])
        with self.assertRaises(ValueError):
            load_result(path)

    def test_missing_score_raises(self):
        data = self._saved_run("cert-expiry")
        del data["score"]
        path = self._write_result_file(data)
        with self.assertRaises(ValueError):
            load_result(path)

    def test_out_of_order_events_raise(self):
        data = self._saved_run("cert-expiry")
        events = data["timeline"]["events"]
        # declared at 0m, acked at 2m: swapping them breaks time order.
        events[0], events[2] = events[2], events[0]
        path = self._write_result_file(data)
        with self.assertRaises(ValueError):
            load_result(path)

    def test_bad_severity_raises(self):
        data = self._saved_run("cert-expiry")
        data["incident"]["severity"] = "apocalyptic"
        path = self._write_result_file(data)
        with self.assertRaises(ValueError):
            load_result(path)

    def test_zero_timeout_raises(self):
        data = self._saved_run("cert-expiry")
        data["policy"]["levels"][0]["ack_timeout_min"] = 0
        path = self._write_result_file(data)
        with self.assertRaises(ValueError):
            load_result(path)

    def test_cli_missing_file_fails(self):
        self.assertEqual(main(["replay", "/no/such/replay.json"]), 2)

    def test_cli_malformed_json_fails(self):
        path = self._write_result_file("{not json")
        self.assertEqual(main(["replay", path]), 2)

    def test_cli_wrong_shape_fails(self):
        path = self._write_result_file({"incident": {"id": "x"}})
        self.assertEqual(main(["replay", path]), 2)


class TestAckTimeoutOverrides(unittest.TestCase):
    def test_positional_list_overrides_every_level(self):
        policy = parse_ack_timeout_overrides(["120,300,600"], DEFAULT_POLICY)
        self.assertEqual(
            [level.ack_timeout_min for level in policy.levels],
            [120, 300, 600])
        self.assertEqual(policy.name, "standard")

    def test_positional_tokens_may_be_space_separated(self):
        policy = parse_ack_timeout_overrides(
            ["120", "300", "600"], DEFAULT_POLICY)
        self.assertEqual(
            [level.ack_timeout_min for level in policy.levels],
            [120, 300, 600])

    def test_named_by_role_overrides_only_that_level(self):
        policy = parse_ack_timeout_overrides(["primary=7"], DEFAULT_POLICY)
        self.assertEqual(
            [level.ack_timeout_min for level in policy.levels], [7, 5, 10])

    def test_named_by_level_number_overrides_only_that_level(self):
        policy = parse_ack_timeout_overrides(["L3=20"], DEFAULT_POLICY)
        self.assertEqual(
            [level.ack_timeout_min for level in policy.levels], [5, 5, 20])

    def test_positional_override_changes_escalation_timing(self):
        # latency-spike: primary never acks, secondary acks 4m after the
        # primary timeout. With a 120m primary timeout that is 120 + 4.
        policy = parse_ack_timeout_overrides(["120,300,600"], DEFAULT_POLICY)
        result = simulate(get("latency-spike"), policy)
        self.assertEqual(result.score.escalations, 1)
        self.assertEqual(result.score.time_to_ack_min, 124)

    def test_named_override_very_late_ack_scores_zero(self):
        # disk-full: primary acks in 3m, but the override gives the
        # primary only 1m, so the ack is 2m late — past twice the timeout
        # — and keeps no credit. The incident still resolves, at 0 points.
        policy = parse_ack_timeout_overrides(["primary=1"], DEFAULT_POLICY)
        result = simulate(get("disk-full"), policy)
        self.assertEqual(result.score.escalations, 0)
        self.assertTrue(result.score.resolved)
        self.assertEqual(result.score.time_to_ack_min, 3)
        self.assertEqual(result.score.ack_late_min, 2)
        self.assertEqual(result.score.ack_credit, 0.0)
        self.assertEqual(result.score.points, 0)

    def test_level_number_override_very_late_ack_scores_zero(self):
        # latency-spike: primary times out at 5m, secondary acks 4m later
        # but the override gives the secondary only 1m, so the ack is 3m
        # late — past twice the timeout — and keeps no credit.
        policy = parse_ack_timeout_overrides(["L2=1"], DEFAULT_POLICY)
        result = simulate(get("latency-spike"), policy)
        self.assertEqual(result.score.escalations, 1)
        self.assertTrue(result.score.resolved)
        self.assertEqual(result.score.time_to_ack_min, 9)
        self.assertEqual(result.score.ack_late_min, 3)
        self.assertEqual(result.score.ack_credit, 0.0)
        self.assertEqual(result.score.points, 0)

    def test_zero_timeout_is_rejected(self):
        with self.assertRaises(ValueError):
            parse_ack_timeout_overrides(["0,5,10"], DEFAULT_POLICY)

    def test_negative_timeout_is_rejected(self):
        with self.assertRaises(ValueError):
            parse_ack_timeout_overrides(["primary=-3"], DEFAULT_POLICY)

    def test_non_integer_timeout_is_rejected(self):
        for bad in ("abc", "2.5", "5m"):
            with self.assertRaises(ValueError, msg=bad):
                parse_ack_timeout_overrides([f"primary={bad}"], DEFAULT_POLICY)

    def test_wrong_number_of_positional_timeouts_is_rejected(self):
        with self.assertRaises(ValueError):
            parse_ack_timeout_overrides(["120,300"], DEFAULT_POLICY)
        with self.assertRaises(ValueError):
            parse_ack_timeout_overrides(["120,300,600,900"], DEFAULT_POLICY)

    def test_unknown_role_is_rejected(self):
        with self.assertRaises(ValueError):
            parse_ack_timeout_overrides(["oncall=5"], DEFAULT_POLICY)

    def test_unknown_level_number_is_rejected(self):
        with self.assertRaises(ValueError):
            parse_ack_timeout_overrides(["L9=5"], DEFAULT_POLICY)

    def test_mixing_positional_and_named_is_rejected(self):
        with self.assertRaises(ValueError):
            parse_ack_timeout_overrides(
                ["120,300,600", "primary=5"], DEFAULT_POLICY)
        with self.assertRaises(ValueError):
            parse_ack_timeout_overrides(
                ["primary=5", "120,300,600"], DEFAULT_POLICY)

    def test_duplicate_level_is_rejected(self):
        with self.assertRaises(ValueError):
            parse_ack_timeout_overrides(
                ["primary=1", "L1=2"], DEFAULT_POLICY)

    def test_cli_positional_overrides_appear_in_json(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["run", "latency-spike", "--ack-timeouts",
                                   "120,300,600", "--json"]), 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(
            [level["ack_timeout_min"] for level in data["policy"]["levels"]],
            [120, 300, 600])
        self.assertEqual(data["score"]["time_to_ack_min"], 124)
        self.assertEqual(data["score"]["escalations"], 1)

    def test_cli_named_overrides_appear_in_json(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["run", "cert-expiry", "--ack-timeouts",
                                   "primary=120", "manager=30", "--json"]), 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(
            [level["ack_timeout_min"] for level in data["policy"]["levels"]],
            [120, 5, 30])

    def test_cli_human_output_shows_effective_timeouts(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["run", "cert-expiry", "--ack-timeouts",
                                   "120,300,600"]), 0)
        self.assertIn(
            "timeouts: ana (primary) 120m, ben (secondary) 300m, "
            "carla (manager) 600m", buf.getvalue())

    def test_cli_bad_timeout_fails(self):
        self.assertEqual(
            main(["run", "cert-expiry", "--ack-timeouts", "primary=0"]), 2)
        self.assertEqual(
            main(["run", "cert-expiry", "--ack-timeouts", "abc"]), 2)
        self.assertEqual(
            main(["run", "cert-expiry", "--ack-timeouts", "120,300"]), 2)

    def test_cli_both_timeout_flags_fail(self):
        self.assertEqual(
            main(["run", "cert-expiry", "--ack-timeout", "5",
                  "--ack-timeouts", "120,300,600"]), 2)

    def test_cli_overrides_apply_on_top_of_named_policy(self):
        # fast is 2/2/5; overriding only the primary gives 10/2/5.
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["run", "cert-expiry", "--policy", "fast",
                                   "--ack-timeouts", "primary=10", "--json"]),
                             0)
        data = json.loads(buf.getvalue())
        self.assertEqual(
            [level["ack_timeout_min"] for level in data["policy"]["levels"]],
            [10, 2, 5])


class TestSeededAckDelays(unittest.TestCase):
    def test_same_seed_reproduces_identical_result(self):
        first = simulate(get("disk-full"), DEFAULT_POLICY, seed=7)
        second = simulate(get("disk-full"), DEFAULT_POLICY, seed=7)
        self.assertEqual(first.to_dict(), second.to_dict())

    def test_same_seed_reproduces_identical_json_bytes(self):
        def run_json():
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(
                    main(["run", "disk-full", "--seed", "7", "--json"]), 0)
            return buf.getvalue()
        self.assertEqual(run_json(), run_json())

    def test_different_seeds_vary_the_ack_delay(self):
        # disk-full's fixed ack is 3m; the seed jitters it by up to 1m,
        # so across many seeds at least two distinct ack times appear.
        ack_times = {
            simulate(get("disk-full"), DEFAULT_POLICY, seed=seed)
            .score.time_to_ack_min
            for seed in range(20)
        }
        self.assertGreater(len(ack_times), 1)

    def test_seeded_delay_stays_within_one_minute_of_fixed_delay(self):
        for seed in range(20):
            result = simulate(get("disk-full"), DEFAULT_POLICY, seed=seed)
            self.assertIn(result.score.time_to_ack_min, (2, 3, 4))

    def test_seed_is_recorded_in_json_output(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "disk-full", "--seed", "7", "--json"]), 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["seed"], 7)

    def test_unseeded_run_records_null_seed(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["run", "disk-full", "--json"]), 0)
        data = json.loads(buf.getvalue())
        self.assertIsNone(data["seed"])

    def test_unseeded_run_uses_fixed_delays(self):
        result = simulate(get("disk-full"), DEFAULT_POLICY)
        self.assertIsNone(result.seed)
        self.assertEqual(result.score.time_to_ack_min, 3)

    def test_seed_shown_in_human_output(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["run", "disk-full", "--seed", "7"]), 0)
        self.assertIn("seed:     7", buf.getvalue())

    def test_seed_does_not_change_who_acks(self):
        # latency-spike: primary misses, secondary acks. The seed only
        # jitters the acking responder's delay, so the escalation count
        # and the acking level stay the same for every seed.
        for seed in range(20):
            result = simulate(get("latency-spike"), DEFAULT_POLICY,
                              seed=seed)
            self.assertEqual(result.score.escalations, 1)
            self.assertIn(result.score.time_to_ack_min, (8, 9, 10))

    def test_seeded_unacked_run_records_the_seed(self):
        scenario = Scenario(
            name="ghost", service="svc", title="ghost", severity="high",
            description="", ack_delay_min=(None, None, None),
            mitigate_delay_min=10, resolve_delay_min=10,
        )
        result = simulate(scenario, DEFAULT_POLICY, seed=3)
        self.assertEqual(result.seed, 3)
        self.assertFalse(result.score.resolved)

    def test_seeded_replay_round_trip(self):
        original = simulate(get("disk-full"), DEFAULT_POLICY, seed=7)
        path = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with path:
            json.dump(original.to_dict(), path)
        self.addCleanup(os.unlink, path.name)
        loaded = load_result(path.name)
        self.assertEqual(loaded.seed, 7)
        self.assertEqual(loaded.to_dict(), original.to_dict())
        replay_buf = io.StringIO()
        with redirect_stdout(replay_buf):
            self.assertEqual(main(["replay", path.name]), 0)
        run_buf = io.StringIO()
        with redirect_stdout(run_buf):
            self.assertEqual(main(["run", "disk-full", "--seed", "7"]), 0)
        self.assertEqual(replay_buf.getvalue(), run_buf.getvalue())

    def test_bad_seed_in_replay_file_raises(self):
        data = simulate(get("cert-expiry"), DEFAULT_POLICY).to_dict()
        data["seed"] = "seven"
        path = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with path:
            json.dump(data, path)
        self.addCleanup(os.unlink, path.name)
        with self.assertRaises(ValueError):
            load_result(path.name)


class TestJitterRange(unittest.TestCase):
    def _scenario(self, delay):
        return Scenario(
            name="jitter", service="svc", title="jitter", severity="high",
            description="", ack_delay_min=(delay, None, None),
            mitigate_delay_min=8, resolve_delay_min=5,
        )

    def test_jitter_range_parses(self):
        self.assertEqual(parse_jitter_range("0-3"), (0, 3))
        self.assertEqual(parse_jitter_range("2-2"), (2, 2))
        self.assertEqual(parse_jitter_range("0-0"), (0, 0))

    def test_jitter_range_rejects_bad_specs(self):
        for bad in ("3-1", "abc", "1", "1-2-3", "-1-2", "0--1", "1.5-3",
                    "1-x"):
            with self.assertRaises(ValueError, msg=bad):
                parse_jitter_range(bad)

    def test_same_seed_and_jitter_reproduce_identical_result(self):
        first = simulate(get("disk-full"), DEFAULT_POLICY, seed=7,
                         jitter=(0, 3))
        second = simulate(get("disk-full"), DEFAULT_POLICY, seed=7,
                          jitter=(0, 3))
        self.assertEqual(first.to_dict(), second.to_dict())

    def test_jitter_zero_zero_means_no_jitter(self):
        # Magnitude is always 0, so every seed gives the fixed delay.
        for seed in range(10):
            result = simulate(get("disk-full"), DEFAULT_POLICY, seed=seed,
                              jitter=(0, 0))
            self.assertEqual(result.score.time_to_ack_min, 3)

    def test_jitter_bounds_respected(self):
        # Fixed delay 10, jitter 2-3: the ack lands at 7, 8, 12 or 13,
        # never closer to 10 and never further away.
        ack_times = {
            simulate(self._scenario(10), DEFAULT_POLICY, seed=seed,
                     jitter=(2, 3)).score.time_to_ack_min
            for seed in range(30)
        }
        self.assertTrue(ack_times <= {7, 8, 12, 13},
                        f"unexpected ack times: {ack_times}")
        self.assertGreater(len(ack_times), 1)

    def test_wider_jitter_varies_more_than_default(self):
        # Across 30 seeds, the 0-3 range reaches ack times the default
        # 0-1 range cannot.
        wide = {
            simulate(get("disk-full"), DEFAULT_POLICY, seed=seed,
                     jitter=(0, 3)).score.time_to_ack_min
            for seed in range(30)
        }
        self.assertTrue(wide - {2, 3, 4}, f"wide range stayed narrow: {wide}")

    def test_simulate_rejects_bad_jitter(self):
        for bad in ((3, 1), (-1, 2), (0, -1), (1,), (1, 2, 3), (1.5, 3)):
            with self.assertRaises(ValueError, msg=str(bad)):
                simulate(get("disk-full"), DEFAULT_POLICY, seed=1,
                         jitter=bad)

    def test_jitter_without_seed_is_ignored_by_simulate(self):
        # No RNG without a seed, so a jitter argument changes nothing.
        result = simulate(get("disk-full"), DEFAULT_POLICY, jitter=(0, 3))
        self.assertIsNone(result.seed)
        self.assertIsNone(result.jitter)
        self.assertEqual(result.score.time_to_ack_min, 3)

    def test_jitter_recorded_in_json_output(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["run", "disk-full", "--seed", "7",
                                   "--jitter", "0-3", "--json"]), 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["seed"], 7)
        self.assertEqual(data["jitter"], [0, 3])

    def test_jitter_defaults_to_zero_to_one_with_seed(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "disk-full", "--seed", "7", "--json"]), 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["jitter"], [0, 1])

    def test_unseeded_run_records_null_jitter(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["run", "disk-full", "--json"]), 0)
        data = json.loads(buf.getvalue())
        self.assertIsNone(data["jitter"])

    def test_jitter_shown_in_human_output(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["run", "disk-full", "--seed", "7",
                                   "--jitter", "0-3"]), 0)
        self.assertIn("jitter:   0-3m", buf.getvalue())

    def test_jitter_without_seed_fails(self):
        self.assertEqual(
            main(["run", "disk-full", "--jitter", "0-3"]), 2)

    def test_cli_bad_jitter_fails(self):
        for bad in ("3-1", "abc", "1", "1-2-3", "-1-2"):
            with self.subTest(bad=bad):
                # --jitter=<spec> so a leading "-" reaches the validator
                # instead of being read as an option flag by argparse.
                self.assertEqual(
                    main(["run", "disk-full", "--seed", "7",
                          f"--jitter={bad}"]), 2)

    def test_jitter_does_not_change_who_acks(self):
        # latency-spike: primary misses, secondary acks 4m after the
        # timeout. Even with a wide jitter the escalation count stays 1
        # and the ack stays within 5 + 4 +/- 3.
        for seed in range(20):
            result = simulate(get("latency-spike"), DEFAULT_POLICY,
                              seed=seed, jitter=(0, 3))
            self.assertEqual(result.score.escalations, 1)
            self.assertIn(result.score.time_to_ack_min, range(6, 13))

    def test_jitter_replay_round_trip(self):
        original = simulate(get("disk-full"), DEFAULT_POLICY, seed=7,
                            jitter=(0, 3))
        path = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with path:
            json.dump(original.to_dict(), path)
        self.addCleanup(os.unlink, path.name)
        loaded = load_result(path.name)
        self.assertEqual(loaded.jitter, (0, 3))
        self.assertEqual(loaded.to_dict(), original.to_dict())
        replay_buf = io.StringIO()
        with redirect_stdout(replay_buf):
            self.assertEqual(main(["replay", path.name]), 0)
        run_buf = io.StringIO()
        with redirect_stdout(run_buf):
            self.assertEqual(main(["run", "disk-full", "--seed", "7",
                                   "--jitter", "0-3"]), 0)
        self.assertEqual(replay_buf.getvalue(), run_buf.getvalue())

    def test_bad_jitter_in_replay_file_raises(self):
        data = simulate(get("cert-expiry"), DEFAULT_POLICY).to_dict()
        data["jitter"] = "wide"
        path = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with path:
            json.dump(data, path)
        self.addCleanup(os.unlink, path.name)
        with self.assertRaises(ValueError):
            load_result(path.name)

    def test_jitter_range_reversed_in_replay_file_raises(self):
        data = simulate(get("cert-expiry"), DEFAULT_POLICY).to_dict()
        data["jitter"] = [3, 0]
        path = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with path:
            json.dump(data, path)
        self.addCleanup(os.unlink, path.name)
        with self.assertRaises(ValueError):
            load_result(path.name)


class TestSeededMitigateResolveDelays(unittest.TestCase):
    def _scenario(self, mitigate, resolve):
        return Scenario(
            name="delays", service="svc", title="delays", severity="high",
            description="", ack_delay_min=(3, None, None),
            mitigate_delay_min=mitigate, resolve_delay_min=resolve,
        )

    def test_same_seed_reproduces_identical_delays(self):
        first = simulate(get("disk-full"), DEFAULT_POLICY, seed=7,
                         jitter=(0, 3))
        second = simulate(get("disk-full"), DEFAULT_POLICY, seed=7,
                          jitter=(0, 3))
        self.assertEqual(first.to_dict(), second.to_dict())
        self.assertEqual(first.score.mitigate_delay_min,
                         second.score.mitigate_delay_min)
        self.assertEqual(first.score.resolve_delay_min,
                         second.score.resolve_delay_min)

    def test_different_seeds_vary_mitigate_and_resolve_delays(self):
        # disk-full fixes mitigate at 20m and resolve at 12m; across
        # many seeds the seeded jitter must move both.
        mitigates = {
            simulate(get("disk-full"), DEFAULT_POLICY, seed=seed)
            .score.mitigate_delay_min
            for seed in range(30)
        }
        resolves = {
            simulate(get("disk-full"), DEFAULT_POLICY, seed=seed)
            .score.resolve_delay_min
            for seed in range(30)
        }
        self.assertGreater(len(mitigates), 1)
        self.assertGreater(len(resolves), 1)

    def test_seeded_delays_stay_within_jitter_of_fixed_delays(self):
        # Default jitter 0-1: mitigate 20 -> 19..21, resolve 12 -> 11..13.
        for seed in range(30):
            result = simulate(get("disk-full"), DEFAULT_POLICY, seed=seed)
            self.assertIn(result.score.mitigate_delay_min, (19, 20, 21))
            self.assertIn(result.score.resolve_delay_min, (11, 12, 13))

    def test_wider_jitter_moves_delays_further(self):
        # Fixed mitigate 20, resolve 12, jitter 2-3: mitigate lands at
        # 17, 18, 22 or 23 and resolve at 9, 10, 14 or 15.
        mitigates = {
            simulate(get("disk-full"), DEFAULT_POLICY, seed=seed,
                     jitter=(2, 3)).score.mitigate_delay_min
            for seed in range(30)
        }
        resolves = {
            simulate(get("disk-full"), DEFAULT_POLICY, seed=seed,
                     jitter=(2, 3)).score.resolve_delay_min
            for seed in range(30)
        }
        self.assertTrue(mitigates <= {17, 18, 22, 23},
                        f"unexpected mitigate delays: {mitigates}")
        self.assertTrue(resolves <= {9, 10, 14, 15},
                        f"unexpected resolve delays: {resolves}")
        self.assertGreater(len(mitigates), 1)
        self.assertGreater(len(resolves), 1)

    def test_jitter_zero_zero_keeps_fixed_delays(self):
        for seed in range(10):
            result = simulate(get("disk-full"), DEFAULT_POLICY, seed=seed,
                              jitter=(0, 0))
            self.assertEqual(result.score.mitigate_delay_min, 20)
            self.assertEqual(result.score.resolve_delay_min, 12)

    def test_unseeded_run_uses_fixed_delays(self):
        result = simulate(get("disk-full"), DEFAULT_POLICY)
        self.assertEqual(result.score.mitigate_delay_min, 20)
        self.assertEqual(result.score.resolve_delay_min, 12)
        self.assertIsNone(result.seed)

    def test_seeded_delays_never_below_one_minute(self):
        # Mitigate 2m and resolve 1m with a wide jitter: the clamp keeps
        # both steps at least 1 minute long.
        for seed in range(30):
            result = simulate(self._scenario(2, 1), DEFAULT_POLICY,
                              seed=seed, jitter=(0, 5))
            self.assertGreaterEqual(result.score.mitigate_delay_min, 1)
            self.assertGreaterEqual(result.score.resolve_delay_min, 1)

    def test_delays_recorded_in_json_output(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "disk-full", "--seed", "7", "--json"]), 0)
        data = json.loads(buf.getvalue())
        score = data["score"]
        self.assertIsInstance(score["mitigate_delay_min"], int)
        self.assertIsInstance(score["resolve_delay_min"], int)
        # The recorded delays agree with the timeline: mitigate lands
        # ack + mitigate delay after t=0, resolve after that.
        self.assertEqual(
            score["mitigate_delay_min"],
            score["time_to_mitigate_min"] - score["time_to_ack_min"])
        self.assertEqual(
            score["resolve_delay_min"],
            score["time_to_resolve_min"] - score["time_to_mitigate_min"])

    def test_unseeded_json_records_fixed_delays(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["run", "disk-full", "--json"]), 0)
        score = json.loads(buf.getvalue())["score"]
        self.assertEqual(score["mitigate_delay_min"], 20)
        self.assertEqual(score["resolve_delay_min"], 12)

    def test_seeded_unacked_run_records_null_delays(self):
        scenario = Scenario(
            name="ghost", service="svc", title="ghost", severity="high",
            description="", ack_delay_min=(None, None, None),
            mitigate_delay_min=10, resolve_delay_min=10,
        )
        result = simulate(scenario, DEFAULT_POLICY, seed=3)
        self.assertIsNone(result.score.mitigate_delay_min)
        self.assertIsNone(result.score.resolve_delay_min)

    def test_seeded_delays_replay_round_trip(self):
        original = simulate(get("disk-full"), DEFAULT_POLICY, seed=7,
                            jitter=(0, 3))
        path = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with path:
            json.dump(original.to_dict(), path)
        self.addCleanup(os.unlink, path.name)
        loaded = load_result(path.name)
        self.assertEqual(loaded.score.mitigate_delay_min,
                         original.score.mitigate_delay_min)
        self.assertEqual(loaded.score.resolve_delay_min,
                         original.score.resolve_delay_min)
        self.assertEqual(loaded.to_dict(), original.to_dict())
        replay_buf = io.StringIO()
        with redirect_stdout(replay_buf):
            self.assertEqual(main(["replay", path.name]), 0)
        run_buf = io.StringIO()
        with redirect_stdout(run_buf):
            self.assertEqual(main(["run", "disk-full", "--seed", "7",
                                   "--jitter", "0-3"]), 0)
        self.assertEqual(replay_buf.getvalue(), run_buf.getvalue())

    def test_replay_file_without_delay_fields_loads_as_null(self):
        # Saved runs from before 0.11.0 have no delay fields.
        data = simulate(get("disk-full"), DEFAULT_POLICY).to_dict()
        del data["score"]["mitigate_delay_min"]
        del data["score"]["resolve_delay_min"]
        path = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with path:
            json.dump(data, path)
        self.addCleanup(os.unlink, path.name)
        loaded = load_result(path.name)
        self.assertIsNone(loaded.score.mitigate_delay_min)
        self.assertIsNone(loaded.score.resolve_delay_min)


class TestSeedBatch(unittest.TestCase):
    def test_seed_spec_parses_comma_list(self):
        self.assertEqual(parse_seed_spec("1,2,3"), [1, 2, 3])
        self.assertEqual(parse_seed_spec("1, 2, 3"), [1, 2, 3])

    def test_seed_spec_parses_range(self):
        self.assertEqual(parse_seed_spec("1-5"), [1, 2, 3, 4, 5])
        self.assertEqual(parse_seed_spec("3-3"), [3])

    def test_seed_spec_parses_single_seed(self):
        self.assertEqual(parse_seed_spec("7"), [7])

    def test_seed_spec_dedupes_keeping_order(self):
        self.assertEqual(parse_seed_spec("2,1,2"), [2, 1])

    def test_seed_spec_rejects_bad_specs(self):
        for bad in ("", "3-1", "abc", "1,,2", "1-2-3", "-1", "1,-2",
                    "1.5", "1-", "1,"):
            with self.assertRaises(ValueError, msg=bad):
                parse_seed_spec(bad)

    def test_batch_runs_once_per_seed(self):
        batch = simulate_batch(get("disk-full"), DEFAULT_POLICY, [1, 2, 3])
        self.assertEqual(batch.seeds, [1, 2, 3])
        self.assertEqual(len(batch.runs), 3)
        for run, seed in zip(batch.runs, [1, 2, 3]):
            self.assertEqual(run.seed, seed)
            self.assertEqual(run.score.points,
                             simulate(get("disk-full"), DEFAULT_POLICY,
                                      seed=seed).score.points)

    def test_batch_is_deterministic(self):
        first = simulate_batch(get("disk-full"), DEFAULT_POLICY, [1, 2, 3])
        second = simulate_batch(get("disk-full"), DEFAULT_POLICY, [1, 2, 3])
        self.assertEqual(first.to_dict(), second.to_dict())

    def test_batch_distribution_matches_individual_runs(self):
        seeds = [1, 2, 3, 4]
        batch = simulate_batch(get("disk-full"), DEFAULT_POLICY, seeds)
        points = [simulate(get("disk-full"), DEFAULT_POLICY, seed=seed)
                  .score.points for seed in seeds]
        dist = batch.score_distribution()
        self.assertEqual(dist["min"], min(points))
        self.assertEqual(dist["max"], max(points))
        self.assertAlmostEqual(dist["mean"], sum(points) / len(points))
        self.assertEqual(dist["median"], statistics.median(points))
        self.assertEqual([entry["seed"] for entry in dist["per_seed"]],
                         seeds)
        self.assertEqual([entry["points"] for entry in dist["per_seed"]],
                         points)

    def test_batch_rejects_empty_seeds(self):
        with self.assertRaises(ValueError):
            simulate_batch(get("disk-full"), DEFAULT_POLICY, [])

    def test_batch_records_default_jitter(self):
        batch = simulate_batch(get("disk-full"), DEFAULT_POLICY, [1, 2])
        self.assertEqual(batch.jitter, (0, 1))

    def test_batch_json_output(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "disk-full", "--seeds", "1,2,3", "--json"]), 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["seeds"], [1, 2, 3])
        self.assertEqual(data["jitter"], [0, 1])
        self.assertEqual(len(data["runs"]), 3)
        self.assertEqual([run["seed"] for run in data["runs"]], [1, 2, 3])
        dist = data["score_distribution"]
        self.assertEqual(len(dist["per_seed"]), 3)
        self.assertEqual([entry["seed"] for entry in dist["per_seed"]],
                         [1, 2, 3])
        self.assertEqual(dist["min"], min(dist["per_seed"],
                                          key=lambda e: e["points"])["points"])
        self.assertEqual(dist["max"], max(dist["per_seed"],
                                          key=lambda e: e["points"])["points"])

    def test_batch_range_spec_via_cli(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "disk-full", "--seeds", "1-3", "--json"]), 0)
        self.assertEqual(json.loads(buf.getvalue())["seeds"], [1, 2, 3])

    def test_batch_human_output_shows_distribution(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "disk-full", "--seeds", "1,2,3"]), 0)
        out = buf.getvalue()
        self.assertIn("seeds:    1, 2, 3", out)
        self.assertIn("score distribution (3 runs):", out)
        self.assertIn("mean:", out)
        self.assertIn("median:", out)
        self.assertIn("min:", out)
        self.assertIn("max:", out)
        for seed in (1, 2, 3):
            self.assertIn(f"seed {seed}:", out)

    def test_batch_with_jitter(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "disk-full", "--seeds", "1,2",
                      "--jitter", "0-3", "--json"]), 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["jitter"], [0, 3])
        self.assertEqual([run["jitter"] for run in data["runs"]],
                         [[0, 3], [0, 3]])

    def test_seed_and_seeds_cannot_combine(self):
        self.assertEqual(
            main(["run", "disk-full", "--seed", "7", "--seeds", "1,2"]), 2)

    def test_cli_bad_seeds_fails(self):
        for bad in ("3-1", "abc", "1,,2", "-1"):
            with self.subTest(bad=bad):
                # --seeds=<spec> so a leading "-" reaches the validator
                # instead of being read as an option flag by argparse.
                self.assertEqual(
                    main(["run", "disk-full", f"--seeds={bad}"]), 2)

    def test_jitter_without_seed_or_seeds_fails(self):
        self.assertEqual(
            main(["run", "disk-full", "--jitter", "0-3"]), 2)


class TestDebrief(unittest.TestCase):
    def _save_run(self, result):
        path = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with path:
            json.dump(result.to_dict(), path)
        self.addCleanup(os.unlink, path.name)
        return path.name

    def test_clean_run_has_no_bad_findings_or_actions(self):
        # A clean run — primary acks in 2m, mitigates in 10m, resolves
        # in 15m, no escalations, 100 points — has nothing to flag.
        # cert-expiry used to be that run; it now carries regions, so
        # an unverified run of it is flagged for never verifying per
        # region, and this test uses a region-less scenario with the
        # same timings instead.
        clean = Scenario(
            name="clean", service="svc", title="Clean run",
            severity="low", description="",
            ack_delay_min=(2, None, None),
            mitigate_delay_min=8, resolve_delay_min=5,
            slo_percent=99.9)
        result = simulate(clean, DEFAULT_POLICY)
        debrief = generate_debrief(result)
        self.assertEqual(debrief.points, 100)
        self.assertEqual(debrief.grade, "A")
        self.assertEqual(debrief.escalations, 0)
        self.assertEqual(debrief.went_badly, [])
        self.assertEqual(debrief.action_items, [])
        self.assertIn("Ack arrived on time (ana acked 2m after being "
                      "paged, within the 5m timeout)",
                      debrief.went_well)
        self.assertIn("Mitigated within the 15m target (10m)",
                      debrief.went_well)
        self.assertIn("Incident resolved in 15m", debrief.went_well)

    def test_missed_ack_becomes_bad_finding_and_action(self):
        # latency-spike: primary misses, secondary acks; mitigation
        # takes 44m, past the 15m target.
        result = simulate(get("latency-spike"), DEFAULT_POLICY)
        debrief = generate_debrief(result)
        self.assertIn("ana (primary) missed the page — no ack within 5m",
                      debrief.went_badly)
        self.assertIn("Mitigation took 44m, 29m past the 15m target",
                      debrief.went_badly)
        owners = {item["owner"] for item in debrief.action_items}
        self.assertEqual(owners, {"ana", "on-call lead"})
        ana_item = next(item for item in debrief.action_items
                        if item["owner"] == "ana")
        self.assertIn("paging delivery", ana_item["action"])

    def test_late_ack_keeps_partial_credit_finding(self):
        # disk-full on the fast policy: primary acks 1m late, 50%
        # credit, 48 points.
        from incident_lab.policy import get_policy
        result = simulate(get("disk-full"), get_policy("fast"))
        debrief = generate_debrief(result)
        self.assertEqual(debrief.points, 48)
        self.assertEqual(debrief.grade, "D")
        self.assertIn("Ack was 1m late, keeping only 50% of the score",
                      debrief.went_badly)
        # The late-ack action names the responder; the unverified
        # run also carries a per-region verification action, so
        # find ana's item instead of assuming it is first.
        ana_item = next(item for item in debrief.action_items
                        if item["owner"] == "ana")
        self.assertIn("acked 1m late", ana_item["action"])

    def test_nobody_acks_blames_every_level_and_adds_fallback(self):
        scenario = Scenario(
            name="ghost", service="svc", title="ghost", severity="high",
            description="", ack_delay_min=(None, None, None),
            mitigate_delay_min=1, resolve_delay_min=1,
        )
        result = simulate(scenario, DEFAULT_POLICY)
        debrief = generate_debrief(result)
        self.assertEqual(debrief.points, 0)
        self.assertEqual(debrief.grade, "D")
        self.assertFalse(debrief.resolved)
        self.assertEqual(debrief.went_well, [])
        self.assertIn("Nobody acked the page; the incident was never "
                      "mitigated or resolved", debrief.went_badly)
        self.assertEqual(len(debrief.went_badly), 4)  # 3 misses + nobody
        fallback = next(item for item in debrief.action_items
                        if item["owner"] == "on-call lead")
        self.assertIn("fallback page", fallback["action"])

    def test_grade_boundaries(self):
        self.assertEqual(grade(100), "A")
        self.assertEqual(grade(90), "A")
        self.assertEqual(grade(89), "B")
        self.assertEqual(grade(75), "B")
        self.assertEqual(grade(74), "C")
        self.assertEqual(grade(50), "C")
        self.assertEqual(grade(49), "D")
        self.assertEqual(grade(0), "D")

    def test_debrief_dict_has_summary_findings_and_timeline(self):
        # The clean run (see test_clean_run_has_no_bad_findings_or_actions).
        clean = Scenario(
            name="clean", service="svc", title="Clean run",
            severity="low", description="",
            ack_delay_min=(2, None, None),
            mitigate_delay_min=8, resolve_delay_min=5,
            slo_percent=99.9)
        result = simulate(clean, DEFAULT_POLICY)
        data = generate_debrief(result).to_dict()
        self.assertEqual(data["incident"]["id"], "clean")
        self.assertEqual(data["summary"]["points"], 100)
        self.assertEqual(data["summary"]["grade"], "A")
        self.assertEqual(data["went_badly"], [])
        self.assertEqual(data["action_items"], [])
        self.assertIn("acked", data["timeline"])

    def test_render_is_markdown_with_sections(self):
        result = simulate(get("latency-spike"), DEFAULT_POLICY)
        text = generate_debrief(result).render()
        self.assertIn("# Postmortem: p99 latency over 2s on checkout-api",
                      text)
        self.assertIn("## Timeline", text)
        self.assertIn("## What went well", text)
        self.assertIn("## What went badly", text)
        self.assertIn("## Action items", text)
        self.assertIn("- [ ] Check ana's paging delivery", text)
        self.assertIn("(owner: ana)", text)

    def test_render_with_no_findings_says_none(self):
        # The clean run (see test_clean_run_has_no_bad_findings_or_actions).
        clean = Scenario(
            name="clean", service="svc", title="Clean run",
            severity="low", description="",
            ack_delay_min=(2, None, None),
            mitigate_delay_min=8, resolve_delay_min=5,
            slo_percent=99.9)
        result = simulate(clean, DEFAULT_POLICY)
        text = generate_debrief(result).render()
        self.assertIn("## What went badly\n\n- none", text)
        self.assertIn("## Action items\n\n- none", text)

    def test_cli_debrief_from_saved_run(self):
        result = simulate(get("cert-expiry"), DEFAULT_POLICY)
        path = self._save_run(result)
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["debrief", path]), 0)
        self.assertIn("# Postmortem: TLS certificate expires in 6 hours",
                      buf.getvalue())
        self.assertIn("Score: 100/100 (grade A)", buf.getvalue())

    def test_cli_debrief_json(self):
        result = simulate(get("latency-spike"), DEFAULT_POLICY)
        path = self._save_run(result)
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["debrief", path, "--json"]), 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["summary"]["escalations"], 1)
        # latency-spike: 44m of downtime against a 99.95% SLO (21.6m
        # monthly budget) burns 203.7% of the budget, so the debrief
        # adds an action item about the SLO and the response — and
        # the unverified run of a scenario with regions adds one
        # more, to verify the fix per region next time, for four
        # in total.
        self.assertEqual(len(data["action_items"]), 4)
        self.assertEqual(data["action_items"][0]["owner"], "ana")
        self.assertEqual(data["summary"]["slo_percent"], 99.95)
        self.assertEqual(data["summary"]["downtime_min"], 44)
        self.assertEqual(data["summary"]["error_budget_burn_pct"], 203.7)
        self.assertTrue(any(
            "error budget" in item["action"]
            for item in data["action_items"]))

    def test_cli_debrief_missing_file_fails(self):
        self.assertEqual(main(["debrief", "/tmp/no-such-run.json"]), 2)


class TestScenarioTemplates(unittest.TestCase):
    def _write_scenario_file(self, data):
        handle = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with handle:
            if isinstance(data, str):
                handle.write(data)
            else:
                json.dump(data, handle)
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def _cache_down_data(self):
        return {"scenarios": {"cache-down": {
            "service": "sessions-cache",
            "title": "Cache cluster unreachable",
            "severity": "high",
            "description": "The sessions cache stopped accepting writes.",
            "ack_delay_min": [2, None, None],
            "mitigate_delay_min": 15,
            "resolve_delay_min": 10,
        }}}

    def test_template_prints_shareable_json(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["template", "disk-full"]), 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data, {"scenarios": {
            "disk-full": scenario_to_dict(get("disk-full"))}})

    def test_template_round_trips_through_scenario_file(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["template", "dns-outage"]), 0)
        path = self._write_scenario_file(buf.getvalue())
        scenarios = load_scenario_file(path)
        self.assertEqual(scenarios["dns-outage"], get("dns-outage"))

    def test_template_unknown_scenario_fails(self):
        self.assertEqual(main(["template", "no-such-scenario"]), 2)

    def test_loads_named_scenarios(self):
        scenarios = load_scenario_file(
            self._write_scenario_file(self._cache_down_data()))
        self.assertEqual(list(scenarios), ["cache-down"])
        scenario = scenarios["cache-down"]
        self.assertEqual(scenario.service, "sessions-cache")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.ack_delay_min, (2, None, None))
        self.assertEqual(scenario.mitigate_delay_min, 15)
        self.assertEqual(scenario.resolve_delay_min, 10)

    def test_missing_file_raises(self):
        with self.assertRaises(FileNotFoundError):
            load_scenario_file("/no/such/scenario-file.json")

    def test_malformed_json_raises(self):
        path = self._write_scenario_file("{not json")
        with self.assertRaises(json.JSONDecodeError):
            load_scenario_file(path)

    def test_missing_scenarios_key_raises(self):
        path = self._write_scenario_file({"policies": {}})
        with self.assertRaises(ValueError):
            load_scenario_file(path)

    def test_empty_scenarios_raises(self):
        path = self._write_scenario_file({"scenarios": {}})
        with self.assertRaises(ValueError):
            load_scenario_file(path)

    def test_bad_severity_raises(self):
        data = self._cache_down_data()
        data["scenarios"]["cache-down"]["severity"] = "catastrophic"
        path = self._write_scenario_file(data)
        with self.assertRaises(ValueError):
            load_scenario_file(path)

    def test_empty_ack_delays_raises(self):
        data = self._cache_down_data()
        data["scenarios"]["cache-down"]["ack_delay_min"] = []
        path = self._write_scenario_file(data)
        with self.assertRaises(ValueError):
            load_scenario_file(path)

    def test_zero_mitigate_delay_raises(self):
        data = self._cache_down_data()
        data["scenarios"]["cache-down"]["mitigate_delay_min"] = 0
        path = self._write_scenario_file(data)
        with self.assertRaises(ValueError):
            load_scenario_file(path)

    def test_cli_runs_file_scenario(self):
        path = self._write_scenario_file(self._cache_down_data())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "cache-down", "--scenario-file", path]), 0)
        out = buf.getvalue()
        self.assertIn("incident: Cache cluster unreachable [high]", out)
        self.assertIn("service:  sessions-cache", out)
        self.assertIn("points:           99/100", out)

    def test_cli_file_scenario_overrides_builtin_name(self):
        # A file scenario called "disk-full" wins over the built-in one.
        data = self._cache_down_data()
        data["scenarios"]["disk-full"] = data["scenarios"].pop("cache-down")
        path = self._write_scenario_file(data)
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "disk-full", "--scenario-file", path,
                      "--json"]), 0)
        result = json.loads(buf.getvalue())
        self.assertEqual(result["incident"]["service"], "sessions-cache")

    def test_cli_missing_scenario_file_fails(self):
        self.assertEqual(
            main(["run", "cache-down", "--scenario-file",
                  "/no/such/scenario-file.json"]), 2)

    def test_cli_invalid_scenario_file_fails(self):
        path = self._write_scenario_file("{not json")
        self.assertEqual(
            main(["run", "cache-down", "--scenario-file", path]), 2)

    def test_cli_unknown_file_scenario_fails(self):
        path = self._write_scenario_file(self._cache_down_data())
        self.assertEqual(
            main(["run", "no-such-scenario", "--scenario-file", path]), 2)


class TestDifficulty(unittest.TestCase):
    def _run(self, scenario, difficulty):
        policy = apply_difficulty(DEFAULT_POLICY, difficulty)
        return simulate(get(scenario), policy, difficulty=difficulty)

    def test_parse_names_and_aliases(self):
        self.assertIs(parse_difficulty("easy"), EASY)
        self.assertIs(parse_difficulty("normal"), NORMAL)
        self.assertIs(parse_difficulty("hard"), HARD)
        self.assertIs(parse_difficulty("1"), EASY)
        self.assertIs(parse_difficulty("2"), NORMAL)
        self.assertIs(parse_difficulty("3"), HARD)
        self.assertIs(parse_difficulty(" HARD "), HARD)

    def test_parse_unknown_difficulty_raises(self):
        for bad in ("brutal", "0", "4", "", "medium"):
            with self.assertRaises(ValueError):
                parse_difficulty(bad)

    def test_list_difficulties_is_easiest_first(self):
        self.assertEqual(list_difficulties(), ["easy", "normal", "hard"])

    def test_easy_widens_timeouts_and_hard_tightens_them(self):
        easy = apply_difficulty(DEFAULT_POLICY, EASY)
        self.assertEqual(
            [level.ack_timeout_min for level in easy.levels], [8, 8, 15])
        hard = apply_difficulty(DEFAULT_POLICY, HARD)
        self.assertEqual(
            [level.ack_timeout_min for level in hard.levels], [3, 3, 6])
        normal = apply_difficulty(DEFAULT_POLICY, NORMAL)
        self.assertEqual(
            [level.ack_timeout_min for level in normal.levels], [5, 5, 10])

    def test_same_scenario_scores_differently_per_difficulty(self):
        # disk-full: ack 3m, mitigate 23m. Only the grace minutes move:
        # easy 100 - (23-20)//2 = 99, normal 100 - (23-15)//2 = 96,
        # hard 100 - (23-10)//2 = 94.
        self.assertEqual(self._run("disk-full", EASY).score.points, 99)
        self.assertEqual(self._run("disk-full", NORMAL).score.points, 96)
        self.assertEqual(self._run("disk-full", HARD).score.points, 94)

    def test_hard_escalates_faster_and_scores_lower(self):
        # latency-spike on hard: primary's timeout is 3m not 5m, so the
        # secondary is paged at 3m and acks at 7m; the ack is 1m late
        # (delay 4m vs a 3m timeout), so the base 65 keeps 2/3 credit.
        hard = self._run("latency-spike", HARD)
        self.assertEqual(hard.score.time_to_ack_min, 7)
        self.assertEqual(hard.score.points, 43)
        normal = self._run("latency-spike", NORMAL)
        self.assertEqual(normal.score.time_to_ack_min, 9)
        self.assertEqual(normal.score.points, 67)
        self.assertLess(hard.score.points, normal.score.points)

    def test_difficulty_defaults_to_normal(self):
        result = simulate(get("disk-full"), DEFAULT_POLICY)
        self.assertIs(result.difficulty, NORMAL)
        self.assertEqual(result.score.points, 96)

    def test_seeded_default_jitter_widens_with_difficulty(self):
        self.assertEqual(
            simulate(get("disk-full"), DEFAULT_POLICY, seed=7,
                     difficulty=EASY).jitter, (0, 0))
        self.assertEqual(
            simulate(get("disk-full"), DEFAULT_POLICY, seed=7,
                     difficulty=NORMAL).jitter, (0, 1))
        self.assertEqual(
            simulate(get("disk-full"), DEFAULT_POLICY, seed=7,
                     difficulty=HARD).jitter, (0, 3))

    def test_explicit_jitter_overrides_difficulty_default(self):
        result = simulate(get("disk-full"), DEFAULT_POLICY, seed=7,
                          jitter=(0, 0), difficulty=HARD)
        self.assertEqual(result.jitter, (0, 0))

    def test_json_carries_the_difficulty(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "disk-full", "--difficulty", "hard",
                      "--json"]), 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["difficulty"], "hard")

    def test_human_output_shows_difficulty_and_scaled_timeouts(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "disk-full", "--difficulty", "hard"]), 0)
        out = buf.getvalue()
        self.assertIn("difficulty: hard", out)
        self.assertIn("ana (primary) 3m", out)
        self.assertIn("points:           94/100", out)

    def test_invalid_difficulty_fails_with_exit_code_2(self):
        self.assertEqual(
            main(["run", "disk-full", "--difficulty", "brutal"]), 2)

    def test_ack_timeout_override_still_wins_over_difficulty(self):
        # Hard scales the timeouts to 3/3/6, but an explicit override
        # sets them back to 5/5/10. The difficulty's scoring targets
        # still apply, so disk-full scores 94 (hard's 10m mitigate
        # grace) rather than the normal 96.
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "disk-full", "--difficulty", "hard",
                      "--ack-timeouts", "5,5,10"]), 0)
        out = buf.getvalue()
        self.assertIn("ana (primary) 5m", out)
        self.assertIn("points:           94/100", out)

    def test_difficulty_replay_round_trip(self):
        result = self._run("disk-full", HARD)
        path = self._write_run(result)
        loaded = load_result(path)
        self.assertIs(loaded.difficulty, HARD)
        self.assertEqual(loaded.score.points, 94)
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["replay", path]), 0)
        self.assertIn("difficulty: hard", buf.getvalue())

    def test_bad_difficulty_in_replay_file_raises(self):
        result = self._run("disk-full", HARD)
        data = result.to_dict()
        data["difficulty"] = "brutal"
        path = self._write_json(data)
        with self.assertRaises(ValueError):
            load_result(path)

    def test_old_run_without_difficulty_replays_as_none(self):
        result = simulate(get("disk-full"), DEFAULT_POLICY)
        data = result.to_dict()
        del data["difficulty"]
        path = self._write_json(data)
        loaded = load_result(path)
        self.assertIsNone(loaded.difficulty)

    def test_debrief_shows_difficulty_and_uses_its_targets(self):
        result = self._run("cert-expiry", EASY)
        debrief = generate_debrief(result)
        self.assertIs(debrief.difficulty, EASY)
        self.assertIn("Difficulty: easy", debrief.render())
        self.assertEqual(debrief.to_dict()["summary"]["difficulty"], "easy")
        # cert-expiry mitigates in 10m: inside easy's 20m target.
        self.assertIn("Mitigated within the 20m target",
                      " ".join(debrief.went_well))
        hard = generate_debrief(self._run("disk-full", HARD))
        self.assertIn("past the 10m target",
                      " ".join(hard.went_badly))

    def test_batch_json_carries_the_difficulty(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "disk-full", "--seeds", "1,2",
                      "--difficulty", "hard", "--json"]), 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["difficulty"], "hard")
        self.assertTrue(
            all(run["difficulty"] == "hard" for run in data["runs"]))

    def _write_run(self, result):
        return self._write_json(result.to_dict())

    def _write_json(self, data):
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(data, handle)
        return handle.name


class TestCompare(unittest.TestCase):
    def _run(self, scenario, policy=DEFAULT_POLICY, **kwargs):
        return simulate(get(scenario), policy, **kwargs)

    def _write_run(self, result):
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(result.to_dict(), handle)
        return handle.name

    def test_same_run_compares_identical(self):
        result = self._run("disk-full")
        comparison = compare_results(result, result)
        self.assertTrue(comparison.same_scenario)
        self.assertTrue(comparison.same_policy)
        self.assertTrue(comparison.timelines_identical)
        self.assertTrue(all(row["delta"] == 0
                            for row in comparison.score_rows))
        self.assertEqual(comparison.timeline_only_a, [])
        self.assertEqual(comparison.timeline_only_b, [])
        self.assertIn("identical", comparison.render())

    def test_different_scenarios_flagged_and_scored(self):
        a = self._run("disk-full")      # 96 points, no escalations
        b = self._run("latency-spike")  # 67 points, one escalation
        comparison = compare_results(a, b)
        self.assertFalse(comparison.same_scenario)
        self.assertIn("different scenarios", comparison.render())
        rows = {row["metric"]: row for row in comparison.score_rows}
        self.assertEqual(rows["points"]["delta"], 67 - 96)
        self.assertEqual(rows["escalations"]["delta"], 1)
        self.assertEqual(rows["time_to_ack_min"]["delta"], 9 - 3)
        # latency-spike escalates, so B has an escalation event A does
        # not; the declared events differ too (different titles), so
        # neither run's declared event matches the other's.
        self.assertTrue(any(event["kind"] == "escalated"
                            for event in comparison.timeline_only_b))
        self.assertTrue(any(event["kind"] == "declared"
                            for event in comparison.timeline_only_a))

    def test_seeded_runs_share_events_with_shifts(self):
        a = self._run("disk-full", seed=1)
        b = self._run("disk-full", seed=2)
        comparison = compare_results(a, b)
        self.assertTrue(comparison.same_scenario)
        self.assertEqual(len(comparison.timeline_matched), 5)
        self.assertEqual(comparison.timeline_only_a, [])
        self.assertEqual(comparison.timeline_only_b, [])
        for item in comparison.timeline_matched:
            self.assertEqual(item["shift"], item["t_b"] - item["t_a"])

    def test_unacked_run_has_null_deltas(self):
        nobody = Scenario(
            name="silent", service="svc", title="silent",
            severity="low", description="",
            ack_delay_min=(None, None, None),
            mitigate_delay_min=10, resolve_delay_min=5,
        )
        unacked = simulate(nobody, DEFAULT_POLICY)
        acked = self._run("disk-full")
        comparison = compare_results(unacked, acked)
        rows = {row["metric"]: row for row in comparison.score_rows}
        self.assertIsNone(rows["time_to_ack_min"]["delta"])
        self.assertIsNone(rows["time_to_mitigate_min"]["delta"])
        self.assertEqual(rows["points"]["delta"], 96)
        self.assertIn("-", comparison.render())

    def test_different_policies_flagged(self):
        from incident_lab.policy import get_policy
        a = self._run("disk-full")
        b = self._run("disk-full", policy=get_policy("fast"))
        comparison = compare_results(a, b)
        self.assertFalse(comparison.same_policy)
        self.assertIn("different policies", comparison.render())

    def test_cli_compare_human_and_json(self):
        path_a = self._write_run(self._run("disk-full", seed=1))
        path_b = self._write_run(self._run("disk-full", seed=2))
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["compare", path_a, path_b]), 0)
        output = buf.getvalue()
        self.assertIn(f"A: {path_a}", output)
        self.assertIn(f"B: {path_b}", output)
        self.assertIn("points", output)
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["compare", path_a, path_b, "--json"]),
                             0)
        data = json.loads(buf.getvalue())
        self.assertTrue(data["same_scenario"])
        self.assertTrue(data["timeline"]["identical"]
                        or data["timeline"]["matched"])
        self.assertEqual(data["run_a"]["scenario"], "disk-full")

    def test_cli_compare_bad_files_fail(self):
        path = self._write_run(self._run("disk-full"))
        self.assertEqual(main(["compare", path, "/tmp/no-such-run.json"]),
                         2)
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            handle.write("{not json")
        self.assertEqual(main(["compare", path, handle.name]), 2)


class TestHints(unittest.TestCase):
    def test_every_builtin_scenario_has_hints(self):
        for name in list_scenarios():
            hints = get(name).hints
            self.assertGreaterEqual(len(hints), 1, name)
            for hint in hints:
                self.assertIsInstance(hint, str)
                self.assertTrue(hint, name)

    def test_one_hint_costs_five_points(self):
        # disk-full scores 96 with no hints; one hint costs 5.
        result = simulate(get("disk-full"), DEFAULT_POLICY, hints=1)
        self.assertEqual(result.score.points, 91)
        self.assertEqual(result.score.hints_used, 1)
        self.assertEqual(result.score.hint_cost_points, 5)
        self.assertEqual(len(result.hints), 1)
        self.assertEqual(result.hints[0].text, get("disk-full").hints[0])
        self.assertEqual(result.hints[0].cost_points, 5)

    def test_hints_drawn_in_order(self):
        result = simulate(get("disk-full"), DEFAULT_POLICY, hints=2)
        self.assertEqual(result.score.points, 86)
        self.assertEqual(result.score.hints_used, 2)
        self.assertEqual(result.score.hint_cost_points, 10)
        self.assertEqual([hint.text for hint in result.hints],
                         list(get("disk-full").hints[:2]))

    def test_no_hints_by_default(self):
        result = simulate(get("disk-full"), DEFAULT_POLICY)
        self.assertEqual(result.score.points, 96)
        self.assertEqual(result.score.hints_used, 0)
        self.assertEqual(result.score.hint_cost_points, 0)
        self.assertEqual(result.hints, [])
        self.assertEqual(result.to_dict()["hints"], [])
        self.assertEqual(result.to_dict()["score"]["hints_used"], 0)

    def test_hint_cost_applies_after_late_ack_credit(self):
        # disk-full on the fast policy: base 96 scaled by 0.5 credit is
        # 48, then one hint costs 5 more.
        from incident_lab.policy import get_policy
        result = simulate(get("disk-full"), get_policy("fast"), hints=1)
        self.assertEqual(result.score.ack_credit, 0.5)
        self.assertEqual(result.score.points, 43)
        self.assertEqual(result.score.hint_cost_points, 5)

    def test_hint_cost_floors_at_zero(self):
        scenario = Scenario(
            name="costly", service="svc", title="costly", severity="low",
            description="", ack_delay_min=(30, None, None),
            mitigate_delay_min=100, resolve_delay_min=100,
            hints=("Check the obvious first.", "Check it again."),
        )
        result = simulate(scenario, DEFAULT_POLICY, hints=2)
        self.assertEqual(result.score.points, 0)
        self.assertEqual(result.score.hints_used, 2)
        self.assertEqual(result.score.hint_cost_points, 10)

    def test_unacked_run_records_hints_but_still_scores_zero(self):
        scenario = Scenario(
            name="ghost", service="svc", title="ghost", severity="high",
            description="", ack_delay_min=(None, None, None),
            mitigate_delay_min=10, resolve_delay_min=10,
            hints=("Page the manager directly.",),
        )
        result = simulate(scenario, DEFAULT_POLICY, hints=1)
        self.assertFalse(result.score.resolved)
        self.assertEqual(result.score.points, 0)
        self.assertEqual(result.score.hints_used, 1)
        self.assertEqual(result.score.hint_cost_points, 5)
        self.assertEqual(len(result.hints), 1)

    def test_more_hints_than_available_fails(self):
        with self.assertRaises(ValueError):
            simulate(get("cert-expiry"), DEFAULT_POLICY, hints=4)

    def test_negative_hints_fails(self):
        with self.assertRaises(ValueError):
            simulate(get("disk-full"), DEFAULT_POLICY, hints=-1)

    def test_scenario_without_hints_rejects_any_hint(self):
        scenario = Scenario(
            name="plain", service="svc", title="plain", severity="low",
            description="", ack_delay_min=(2, None, None),
            mitigate_delay_min=5, resolve_delay_min=5,
        )
        self.assertEqual(scenario.hints, ())
        with self.assertRaises(ValueError):
            simulate(scenario, DEFAULT_POLICY, hints=1)

    def test_cli_run_hints_prints_hint_and_reduced_score(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["run", "disk-full", "--hints", "1"]), 0)
        out = buf.getvalue()
        self.assertIn("hints used (1", out)
        self.assertIn(get("disk-full").hints[0], out)
        self.assertIn("hint cost:        -5 pts (1 hint(s))", out)
        self.assertIn("points:           91/100", out)

    def test_cli_run_hints_json_records_hints(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "disk-full", "--hints", "2", "--json"]), 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["score"]["points"], 86)
        self.assertEqual(data["score"]["hints_used"], 2)
        self.assertEqual(data["score"]["hint_cost_points"], 10)
        self.assertEqual(
            [hint["text"] for hint in data["hints"]],
            list(get("disk-full").hints[:2]))
        self.assertTrue(all(hint["cost_points"] == 5
                            for hint in data["hints"]))

    def test_cli_run_too_many_hints_fails(self):
        self.assertEqual(main(["run", "cert-expiry", "--hints", "4"]), 2)

    def test_cli_run_negative_hints_fails(self):
        self.assertEqual(main(["run", "disk-full", "--hints", "-1"]), 2)

    def test_cli_run_hints_with_seeds_fails(self):
        self.assertEqual(
            main(["run", "disk-full", "--hints", "1", "--seeds", "1,2"]), 2)

    def test_replay_round_trips_hints(self):
        original = simulate(get("disk-full"), DEFAULT_POLICY, hints=2)
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(original.to_dict(), handle)
        loaded = load_result(handle.name)
        self.assertEqual(loaded.to_dict(), original.to_dict())
        self.assertEqual(loaded.score.hints_used, 2)
        self.assertEqual([hint.text for hint in loaded.hints],
                         list(get("disk-full").hints[:2]))
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["replay", handle.name]), 0)
        self.assertIn(get("disk-full").hints[0], buf.getvalue())
        self.assertIn("points:           86/100", buf.getvalue())

    def test_replay_of_old_run_without_hints_defaults_to_none(self):
        data = simulate(get("disk-full"), DEFAULT_POLICY).to_dict()
        del data["hints"]
        del data["score"]["hints_used"]
        del data["score"]["hint_cost_points"]
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(data, handle)
        loaded = load_result(handle.name)
        self.assertEqual(loaded.hints, [])
        self.assertEqual(loaded.score.hints_used, 0)
        self.assertEqual(loaded.score.hint_cost_points, 0)

    def test_template_includes_hints(self):
        data = scenario_to_dict(get("disk-full"))
        self.assertEqual(data["hints"], list(get("disk-full").hints))

    def test_scenario_file_hints_load_and_validate(self):
        payload = {"scenarios": {"cache-down": {
            "service": "sessions-cache",
            "title": "Cache cluster unreachable",
            "severity": "high",
            "description": "The sessions cache stopped accepting writes.",
            "ack_delay_min": [2, None, None],
            "mitigate_delay_min": 15,
            "resolve_delay_min": 10,
            "hints": ["Check the cache cluster health endpoint first."],
        }}}
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(payload, handle)
        scenarios = load_scenario_file(handle.name)
        self.assertEqual(scenarios["cache-down"].hints,
                         ("Check the cache cluster health endpoint first.",))
        result = simulate(scenarios["cache-down"], DEFAULT_POLICY, hints=1)
        self.assertEqual(result.score.points, 94)

        bad = {"scenarios": {"broken": dict(
            payload["scenarios"]["cache-down"], hints=["ok", ""])}}
        with open(handle.name, "w", encoding="utf-8") as out:
            json.dump(bad, out)
        with self.assertRaises(ValueError):
            load_scenario_file(handle.name)
        bad = {"scenarios": {"broken": dict(
            payload["scenarios"]["cache-down"], hints="not a list")}}
        with open(handle.name, "w", encoding="utf-8") as out:
            json.dump(bad, out)
        with self.assertRaises(ValueError):
            load_scenario_file(handle.name)


class TestStats(unittest.TestCase):
    def _runs(self):
        # disk-full 96 (A), cert-expiry 100 (A), latency-spike 67 (C).
        return [
            simulate(get("disk-full"), DEFAULT_POLICY),
            simulate(get("cert-expiry"), DEFAULT_POLICY),
            simulate(get("latency-spike"), DEFAULT_POLICY),
        ]

    def _write_runs(self, results):
        paths = []
        for result in results:
            handle = tempfile.NamedTemporaryFile(
                "w", suffix=".json", delete=False, encoding="utf-8")
            with handle:
                json.dump(result.to_dict(), handle)
            paths.append(handle.name)
        return paths

    def test_points_distribution(self):
        stats = aggregate_stats(self._runs())
        self.assertEqual(stats.count, 3)
        self.assertAlmostEqual(stats.points_mean, (96 + 100 + 67) / 3)
        self.assertEqual(stats.points_min, 67)
        self.assertEqual(stats.points_max, 100)
        self.assertEqual(stats.points_median, 96)

    def test_mean_response_times(self):
        stats = aggregate_stats(self._runs())
        self.assertAlmostEqual(stats.mean_time_to_ack_min, (3 + 2 + 9) / 3)
        self.assertAlmostEqual(stats.mean_time_to_mitigate_min,
                               (23 + 10 + 44) / 3)
        self.assertAlmostEqual(stats.mean_time_to_resolve_min,
                               (35 + 15 + 64) / 3)
        self.assertEqual(stats.acked, 3)
        self.assertEqual(stats.resolved, 3)

    def test_grade_counts(self):
        stats = aggregate_stats(self._runs())
        self.assertEqual(stats.grade_counts, {"A": 2, "B": 0, "C": 1, "D": 0})

    def test_unacked_run_excluded_from_means(self):
        ghost = Scenario(
            name="ghost", service="svc", title="ghost", severity="high",
            description="", ack_delay_min=(None, None, None),
            mitigate_delay_min=10, resolve_delay_min=10,
        )
        results = self._runs() + [simulate(ghost, DEFAULT_POLICY)]
        stats = aggregate_stats(results)
        self.assertEqual(stats.count, 4)
        self.assertEqual(stats.points_min, 0)
        self.assertEqual(stats.acked, 3)
        self.assertEqual(stats.resolved, 3)
        # Means only cover the runs that reached each milestone.
        self.assertAlmostEqual(stats.mean_time_to_ack_min, (3 + 2 + 9) / 3)
        self.assertAlmostEqual(stats.mean_time_to_resolve_min,
                               (35 + 15 + 64) / 3)
        self.assertEqual(stats.grade_counts["D"], 1)

    def test_no_run_acked_means_no_mean_ack(self):
        ghost = Scenario(
            name="ghost", service="svc", title="ghost", severity="high",
            description="", ack_delay_min=(None, None, None),
            mitigate_delay_min=10, resolve_delay_min=10,
        )
        stats = aggregate_stats([simulate(ghost, DEFAULT_POLICY)])
        self.assertEqual(stats.acked, 0)
        self.assertIsNone(stats.mean_time_to_ack_min)
        self.assertIsNone(stats.mean_time_to_mitigate_min)
        self.assertIsNone(stats.mean_time_to_resolve_min)

    def test_same_scenario_flag_and_by_scenario(self):
        same = aggregate_stats([
            simulate(get("disk-full"), DEFAULT_POLICY),
            simulate(get("disk-full"), DEFAULT_POLICY, seed=3),
        ])
        self.assertTrue(same.same_scenario)
        self.assertEqual(same.by_scenario,
                         {"disk-full": {"runs": 2, "points_mean": 96.0}})
        mixed = aggregate_stats(self._runs())
        self.assertFalse(mixed.same_scenario)
        self.assertEqual(mixed.by_scenario["disk-full"]["runs"], 1)
        self.assertEqual(mixed.by_scenario["latency-spike"]["runs"], 1)

    def test_escalations_and_hints_totals(self):
        results = self._runs()
        hinted = simulate(get("disk-full"), DEFAULT_POLICY, hints=2)
        stats = aggregate_stats(results + [hinted])
        self.assertEqual(stats.escalations_total, 1)
        self.assertAlmostEqual(stats.escalations_mean, 0.25)
        self.assertEqual(stats.hints_total, 2)

    def test_empty_list_raises(self):
        with self.assertRaises(ValueError):
            aggregate_stats([])

    def test_label_count_must_match_runs(self):
        with self.assertRaises(ValueError):
            aggregate_stats(self._runs(), labels=["only-one"])

    def test_default_labels_number_runs(self):
        stats = aggregate_stats(self._runs())
        self.assertEqual([row["label"] for row in stats.runs],
                         ["run 1", "run 2", "run 3"])

    def test_cli_stats_human_and_json(self):
        paths = self._write_runs(self._runs())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["stats"] + paths), 0)
        out = buf.getvalue()
        self.assertIn("runs: 3", out)
        self.assertIn("mean:   87.7/100", out)
        self.assertIn("A: 2", out)
        self.assertIn("C: 1", out)
        self.assertIn("multiple scenarios", out)
        self.assertIn("by scenario:", out)
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["stats"] + paths + ["--json"]), 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["count"], 3)
        self.assertFalse(data["same_scenario"])
        self.assertEqual(data["points"]["min"], 67)
        self.assertEqual(data["points"]["max"], 100)
        self.assertEqual(data["grades"], {"A": 2, "B": 0, "C": 1, "D": 0})
        self.assertEqual(len(data["runs"]), 3)
        self.assertEqual(data["runs"][0]["label"], paths[0])
        self.assertEqual(data["runs"][0]["scenario"], "disk-full")

    def test_cli_stats_single_run(self):
        paths = self._write_runs([simulate(get("disk-full"),
                                           DEFAULT_POLICY)])
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["stats"] + paths), 0)
        out = buf.getvalue()
        self.assertIn("runs: 1", out)
        self.assertIn("mean:   96.0/100", out)
        self.assertNotIn("multiple scenarios", out)

    def test_cli_stats_bad_files_fail(self):
        missing = os.path.join(tempfile.gettempdir(), "no-such-run.json")
        self.assertEqual(main(["stats", missing]), 2)
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            handle.write("{not json")
        self.assertEqual(main(["stats", handle.name]), 2)
        # No run files at all is an argparse error (exit 2).
        with self.assertRaises(SystemExit) as caught:
            main(["stats"])
        self.assertEqual(caught.exception.code, 2)


class TestWhatIf(unittest.TestCase):
    def _run(self, scenario, policy=DEFAULT_POLICY, **kwargs):
        return simulate(get(scenario), policy, **kwargs)

    def _write_run(self, result):
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(result.to_dict(), handle)
        return handle.name

    def test_no_overrides_reproduces_the_original(self):
        original = self._run("disk-full")
        outcome = what_if(original)
        self.assertEqual(outcome.replayed.score.points,
                         original.score.points)
        self.assertEqual(outcome.replayed.timeline.to_dict(),
                         original.timeline.to_dict())
        self.assertEqual(outcome.points_delta, 0)
        self.assertEqual(outcome.grade_delta, "A (unchanged)")
        self.assertEqual(outcome.overrides, [])

    def test_no_overrides_reproduces_a_seeded_run(self):
        # The recorded delays already carry the seed's jitter, so the
        # what-if replays them exactly instead of drawing jitter again.
        original = self._run("disk-full", seed=7, jitter=(0, 3))
        outcome = what_if(original)
        self.assertEqual(outcome.replayed.score.points,
                         original.score.points)
        self.assertEqual(outcome.replayed.timeline.to_dict(),
                         original.timeline.to_dict())

    def test_longer_timeout_turns_a_late_ack_into_an_on_time_ack(self):
        # disk-full on the fast policy: the 3m ack is 1m late against
        # the 2m timeout, so the credit halves the score to 48 (D).
        original = self._run("disk-full", get_policy("fast"))
        self.assertEqual(original.score.points, 48)
        outcome = what_if(original, ack_timeout=5)
        self.assertEqual(outcome.replayed.score.points, 96)
        self.assertEqual(outcome.replayed.score.ack_credit, 1.0)
        self.assertEqual(outcome.points_delta, 48)
        self.assertEqual(outcome.grade_delta, "D -> A")
        self.assertEqual(outcome.overrides,
                         ["ack timeout: every level 5m"])

    def test_named_ack_timeout_override(self):
        # latency-spike: the secondary acks 4m after the primary's
        # 5m timeout. Giving the secondary a 3m timeout makes that ack
        # late, so the score drops instead of rising.
        original = self._run("latency-spike")
        self.assertEqual(original.score.points, 67)
        outcome = what_if(original, ack_timeouts=["secondary=3"])
        self.assertEqual(outcome.replayed.score.ack_late_min, 1)
        self.assertLess(outcome.replayed.score.points,
                        original.score.points)
        self.assertEqual(outcome.points_delta,
                         outcome.replayed.score.points - 67)

    def test_positional_ack_timeout_override(self):
        original = self._run("disk-full", get_policy("fast"))
        outcome = what_if(original, ack_timeouts=["5,5,10"])
        self.assertEqual(outcome.replayed.score.points, 96)

    def test_difficulty_override_matches_a_fresh_run_at_that_difficulty(self):
        original = self._run("latency-spike")
        outcome = what_if(original, difficulty=HARD)
        fresh = self._run("latency-spike", apply_difficulty(
            DEFAULT_POLICY, HARD), difficulty=HARD)
        self.assertEqual(outcome.replayed.score.points,
                         fresh.score.points)
        self.assertEqual(outcome.replayed.timeline.to_dict(),
                         fresh.timeline.to_dict())
        self.assertEqual(outcome.overrides,
                         ["difficulty: normal -> hard"])

    def test_difficulty_override_from_a_hard_run_back_to_normal(self):
        original = self._run("disk-full",
                             apply_difficulty(DEFAULT_POLICY, HARD),
                             difficulty=HARD)
        outcome = what_if(original, difficulty=NORMAL)
        self.assertEqual(outcome.replayed.score.points, 96)
        self.assertEqual(
            [level.ack_timeout_min
             for level in outcome.replayed.policy.levels],
            [5, 5, 10])

    def test_difficulty_and_ack_timeout_combine_with_timeout_winning(self):
        original = self._run("disk-full", get_policy("fast"))
        outcome = what_if(original, ack_timeout=5, difficulty=HARD)
        # Hard scoring targets still apply (ack grace 3m, mitigate
        # grace 10m), but every timeout is the explicit 5m.
        self.assertEqual(outcome.replayed.score.points, 94)
        self.assertEqual(
            [level.ack_timeout_min
             for level in outcome.replayed.policy.levels],
            [5, 5, 5])

    def _write_policy_file(self, data):
        handle = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with handle:
            if isinstance(data, str):
                handle.write(data)
            else:
                json.dump(data, handle)
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def test_policy_override_replays_under_the_named_policy(self):
        # disk-full on the fast policy scores 48 (D): the 3m ack is
        # 1m late against the 2m timeout. Under standard the same ack
        # is on time and the incident scores 96 (A).
        original = self._run("disk-full", get_policy("fast"))
        self.assertEqual(original.score.points, 48)
        outcome = what_if(original, policy=DEFAULT_POLICY)
        self.assertEqual(outcome.replayed.score.points, 96)
        self.assertEqual(outcome.replayed.policy.name, "standard")
        self.assertEqual(
            [level.ack_timeout_min
             for level in outcome.replayed.policy.levels],
            [5, 5, 10])
        self.assertEqual(outcome.points_delta, 48)
        self.assertEqual(outcome.grade_delta, "D -> A")
        self.assertEqual(outcome.overrides,
                         ["policy: fast -> standard"])

    def test_policy_override_matches_a_fresh_run_at_that_policy(self):
        original = self._run("latency-spike")
        outcome = what_if(original, policy=get_policy("fast"))
        fresh = self._run("latency-spike", get_policy("fast"))
        self.assertEqual(outcome.replayed.score.points,
                         fresh.score.points)
        self.assertEqual(outcome.replayed.timeline.to_dict(),
                         fresh.timeline.to_dict())

    def test_policy_override_keeps_the_original_difficulty(self):
        # An easy run replayed under fast stays easy: the fast
        # timeouts are scaled by the easy factor (2m -> 3m, 5m -> 8m)
        # instead of being used as-is.
        original = self._run(
            "disk-full", apply_difficulty(DEFAULT_POLICY, EASY),
            difficulty=EASY)
        self.assertEqual(original.score.points, 99)
        outcome = what_if(original, policy=get_policy("fast"))
        self.assertEqual(
            [level.ack_timeout_min
             for level in outcome.replayed.policy.levels],
            [3, 3, 8])
        self.assertEqual(outcome.replayed.difficulty.name, "easy")
        fresh = self._run("disk-full",
                          apply_difficulty(get_policy("fast"), EASY),
                          difficulty=EASY)
        self.assertEqual(outcome.replayed.score.points,
                         fresh.score.points)

    def test_policy_and_difficulty_combine(self):
        original = self._run("disk-full")
        outcome = what_if(original, policy=get_policy("fast"),
                          difficulty=HARD)
        # Fast timeouts scaled to hard (2m -> 1m, 5m -> 3m); the 3m
        # ack is 2m late against the 1m timeout, so it keeps no credit.
        self.assertEqual(
            [level.ack_timeout_min
             for level in outcome.replayed.policy.levels],
            [1, 1, 3])
        self.assertEqual(outcome.overrides,
                         ["policy: standard -> fast",
                          "difficulty: normal -> hard"])
        fresh = self._run("disk-full",
                          apply_difficulty(get_policy("fast"), HARD),
                          difficulty=HARD)
        self.assertEqual(outcome.replayed.score.points,
                         fresh.score.points)

    def test_policy_and_ack_timeout_combine_with_timeout_winning(self):
        original = self._run("disk-full", get_policy("fast"))
        outcome = what_if(original, policy=DEFAULT_POLICY, ack_timeout=5)
        self.assertEqual(
            [level.ack_timeout_min
             for level in outcome.replayed.policy.levels],
            [5, 5, 5])
        self.assertEqual(outcome.replayed.score.points, 96)
        self.assertEqual(outcome.overrides,
                         ["policy: fast -> standard",
                          "ack timeout: every level 5m"])

    def test_policy_override_with_seeded_run_replays_recorded_delays(self):
        # The seeded ack delay is replayed exactly, not drawn again:
        # the time-to-ack is unchanged under the new policy.
        original = self._run("disk-full", get_policy("fast"),
                             seed=7, jitter=(0, 3))
        outcome = what_if(original, policy=DEFAULT_POLICY)
        self.assertEqual(outcome.replayed.score.time_to_ack_min,
                         original.score.time_to_ack_min)
        self.assertEqual(outcome.replayed.policy.name, "standard")

    def test_shorter_policy_chain_can_leave_the_incident_unacked(self):
        # latency-spike is acked by the secondary. Under a one-level
        # chain there is no secondary, so nobody acks.
        solo = EscalationPolicy(
            name="solo",
            levels=(Level(Responder("ana", "primary"), 5),))
        original = self._run("latency-spike")
        self.assertEqual(original.score.points, 67)
        outcome = what_if(original, policy=solo)
        self.assertEqual(outcome.replayed.score.points, 0)
        self.assertFalse(outcome.replayed.score.resolved)
        self.assertEqual(outcome.overrides,
                         ["policy: standard -> solo"])

    def test_unacked_run_stays_unacked(self):
        ghost = Scenario(
            name="ghost", service="svc", title="ghost", severity="high",
            description="", ack_delay_min=(None, None, None),
            mitigate_delay_min=10, resolve_delay_min=10,
        )
        original = simulate(ghost, DEFAULT_POLICY)
        outcome = what_if(original, ack_timeout=30)
        self.assertEqual(outcome.replayed.score.points, 0)
        self.assertFalse(outcome.replayed.score.resolved)
        self.assertEqual(outcome.points_delta, 0)

    def test_hints_are_kept_and_still_cost_points(self):
        original = self._run("disk-full", hints=1)
        self.assertEqual(original.score.points, 91)
        outcome = what_if(original, ack_timeout=5)
        self.assertEqual(outcome.replayed.score.hints_used, 1)
        self.assertEqual(outcome.replayed.score.points, 91)

    def test_conflicting_ack_overrides_fail(self):
        original = self._run("disk-full")
        with self.assertRaises(ValueError):
            what_if(original, ack_timeout=5, ack_timeouts=["5,5,10"])

    def test_bad_ack_timeout_fails(self):
        original = self._run("disk-full")
        with self.assertRaises(ValueError):
            what_if(original, ack_timeout=0)
        with self.assertRaises(ValueError):
            what_if(original, ack_timeouts=["bogus=5"])

    def test_inconsistent_saved_run_fails(self):
        # latency-spike waits out the primary's 5m timeout before the
        # secondary acks, so a time-to-ack of 1m cannot be real.
        original = self._run("latency-spike")
        tampered = replace(
            original,
            score=replace(original.score, time_to_ack_min=1))
        with self.assertRaises(ValueError):
            what_if(tampered)

    def test_what_if_result_round_trips_to_json(self):
        original = self._run("disk-full", get_policy("fast"))
        outcome = what_if(original, ack_timeout=5)
        data = outcome.to_dict()
        self.assertEqual(data["points_delta"], 48)
        self.assertEqual(data["grade"], "D")
        self.assertEqual(data["what_if_grade"], "A")
        self.assertEqual(data["grade_delta"], "D -> A")
        self.assertEqual(data["what_if"]["score"]["points"], 96)
        self.assertEqual(data["original"]["score"]["points"], 48)
        # The JSON round-trips through load_result for both runs.
        for key in ("original", "what_if"):
            handle = tempfile.NamedTemporaryFile(
                "w", suffix=".json", delete=False, encoding="utf-8")
            with handle:
                json.dump(data[key], handle)
            self.assertEqual(load_result(handle.name).score.points,
                             data[key]["score"]["points"])

    def test_cli_what_if_human_and_json(self):
        path = self._write_run(self._run("disk-full",
                                         get_policy("fast")))
        with open(path, encoding="utf-8") as handle:
            before = handle.read()
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["what-if", path, "--ack-timeout", "5"]),
                             0)
        out = buf.getvalue()
        self.assertIn("48/100 (grade D) -> 96/100 (grade A)", out)
        self.assertIn("delta:            +48 points", out)
        self.assertIn("what-if timeline:", out)
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["what-if", path, "--ack-timeout", "5",
                                   "--json"]), 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["points_delta"], 48)
        self.assertEqual(data["what_if"]["score"]["points"], 96)
        # The original run file is not modified by the what-if.
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), before)

    def test_cli_what_if_difficulty(self):
        path = self._write_run(self._run("latency-spike"))
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["what-if", path, "--difficulty",
                                   "hard"]), 0)
        out = buf.getvalue()
        self.assertIn("override: difficulty: normal -> hard", out)
        self.assertIn("67/100 (grade C) -> 43/100 (grade D)", out)

    def test_cli_what_if_policy(self):
        path = self._write_run(self._run("disk-full",
                                         get_policy("fast")))
        with open(path, encoding="utf-8") as handle:
            before = handle.read()
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["what-if", path, "--policy",
                                   "standard"]), 0)
        out = buf.getvalue()
        self.assertIn("override: policy: fast -> standard", out)
        self.assertIn("48/100 (grade D) -> 96/100 (grade A)", out)
        self.assertIn("delta:            +48 points", out)
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["what-if", path, "--policy",
                                   "standard", "--json"]), 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["points_delta"], 48)
        self.assertEqual(data["what_if"]["score"]["points"], 96)
        self.assertEqual(data["what_if"]["policy"]["name"], "standard")
        self.assertEqual(data["overrides"],
                         ["policy: fast -> standard"])
        # The original run file is not modified by the what-if.
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), before)

    def test_cli_what_if_unknown_policy_fails(self):
        path = self._write_run(self._run("disk-full"))
        self.assertEqual(main(["what-if", path, "--policy", "bogus"]),
                         2)

    def test_cli_what_if_policy_file(self):
        policy_path = self._write_policy_file({"policies": {
            "relaxed": {"levels": [
                {"name": "ana", "role": "primary", "ack_timeout_min": 10},
                {"name": "ben", "role": "secondary",
                 "ack_timeout_min": 10},
                {"name": "carla", "role": "manager",
                 "ack_timeout_min": 20},
            ]},
            "brisk": {"levels": [
                {"name": "ana", "role": "primary", "ack_timeout_min": 1},
                {"name": "ben", "role": "secondary", "ack_timeout_min": 1},
            ]},
        }})
        path = self._write_run(self._run("disk-full",
                                         get_policy("fast")))
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["what-if", path, "--policy-file",
                                   policy_path, "--policy", "relaxed"]),
                             0)
        out = buf.getvalue()
        self.assertIn("override: policy: fast -> relaxed", out)
        self.assertIn("48/100 (grade D) -> 96/100 (grade A)", out)
        # A file with exactly one policy needs no --policy flag.
        single_path = self._write_policy_file({"policies": {
            "relaxed": {"levels": [
                {"name": "ana", "role": "primary", "ack_timeout_min": 10},
                {"name": "ben", "role": "secondary",
                 "ack_timeout_min": 10},
                {"name": "carla", "role": "manager",
                 "ack_timeout_min": 20},
            ]}}})
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["what-if", path, "--policy-file",
                                   single_path]), 0)
        self.assertIn("override: policy: fast -> relaxed",
                      buf.getvalue())
        # A file with more than one policy and no --policy flag fails.
        self.assertEqual(main(["what-if", path, "--policy-file",
                              policy_path]), 2)
        # A missing or malformed policy file fails.
        self.assertEqual(main(["what-if", path, "--policy-file",
                              "/no/such/policy-file.json",
                              "--policy", "relaxed"]), 2)
        bad_path = self._write_policy_file("{not json")
        self.assertEqual(main(["what-if", path, "--policy-file",
                              bad_path, "--policy", "relaxed"]), 2)

    def test_cli_what_if_bad_files_and_args_fail(self):
        missing = os.path.join(tempfile.gettempdir(), "no-such-run.json")
        self.assertEqual(main(["what-if", missing, "--ack-timeout", "5"]),
                         2)
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            handle.write("{not json")
        self.assertEqual(main(["what-if", handle.name, "--ack-timeout",
                              "5"]), 2)
        path = self._write_run(self._run("disk-full"))
        # No override at all is not a what-if.
        self.assertEqual(main(["what-if", path]), 2)
        # Both ack override forms conflict.
        self.assertEqual(main(["what-if", path, "--ack-timeout", "5",
                               "--ack-timeouts", "5,5,10"]), 2)
        # Unknown difficulty.
        self.assertEqual(main(["what-if", path, "--difficulty",
                              "brutal"]), 2)
        # A batch file is not a single run.
        batch = simulate_batch(get("disk-full"), DEFAULT_POLICY, [1, 2])
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(batch.to_dict(), handle)
        self.assertEqual(main(["what-if", handle.name, "--ack-timeout",
                              "5"]), 2)


class TestWhatIfInCompareAndStats(unittest.TestCase):
    def _run(self, scenario, policy=DEFAULT_POLICY, **kwargs):
        return simulate(get(scenario), policy, **kwargs)

    def _write_json(self, data):
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(data, handle)
        return handle.name

    def _whatif_path(self):
        # disk-full on the fast policy scores 48 (grade D); replayed
        # with 5m timeouts it scores 96 (grade A).
        original = self._run("disk-full", get_policy("fast"))
        outcome = what_if(original, ack_timeout=5)
        return self._write_json(outcome.to_dict()), original, outcome

    def test_load_saved_normal_run_has_no_what_if(self):
        path = self._write_json(self._run("disk-full").to_dict())
        loaded = load_saved(path)
        self.assertEqual(loaded.result.score.points, 96)
        self.assertIsNone(loaded.what_if)

    def test_load_saved_what_if_returns_replay_and_provenance(self):
        path, _, outcome = self._whatif_path()
        loaded = load_saved(path)
        self.assertEqual(loaded.result.score.points, 96)
        self.assertEqual(loaded.what_if.points_delta, 48)
        self.assertEqual(loaded.what_if.base_points, 48)
        self.assertEqual(loaded.what_if.overrides,
                         ["ack timeout: every level 5m"])
        self.assertEqual(loaded.what_if.base_result.score.points, 48)

    def test_load_saved_what_if_with_wrong_delta_fails(self):
        _, _, outcome = self._whatif_path()
        data = outcome.to_dict()
        data["points_delta"] = 1
        with self.assertRaises(ValueError):
            load_saved(self._write_json(data))

    def test_load_saved_what_if_missing_replay_fails(self):
        _, _, outcome = self._whatif_path()
        data = outcome.to_dict()
        del data["what_if"]
        with self.assertRaises(ValueError):
            load_saved(self._write_json(data))

    def test_compare_base_run_against_its_what_if(self):
        original = self._run("disk-full", get_policy("fast"))
        loaded = load_saved(self._write_json(
            what_if(original, ack_timeout=5).to_dict()))
        comparison = compare_results(original, loaded.result,
                                     whatif_b=loaded.what_if)
        rows = {row["metric"]: row for row in comparison.score_rows}
        self.assertEqual(rows["points"]["delta"], 48)
        self.assertIn("what-if replay", comparison.render())
        self.assertIn("+48 points vs base", comparison.render())
        data = comparison.to_dict()
        self.assertIsNone(data["run_a"]["what_if"])
        self.assertEqual(data["run_b"]["what_if"]["points_delta"], 48)
        self.assertEqual(data["run_b"]["what_if"]["base_points"], 48)

    def test_compare_two_what_if_replays(self):
        original = self._run("disk-full", get_policy("fast"))
        first = load_saved(self._write_json(
            what_if(original, ack_timeout=5).to_dict()))
        second = load_saved(self._write_json(
            what_if(original, policy=get_policy("standard")).to_dict()))
        comparison = compare_results(first.result, second.result,
                                     whatif_a=first.what_if,
                                     whatif_b=second.what_if)
        # Both replays score 96 on the same incident, so the score
        # deltas are all zero — but both sides are flagged as replays.
        rows = {row["metric"]: row for row in comparison.score_rows}
        self.assertEqual(rows["points"]["delta"], 0)
        self.assertIn("A is a what-if replay", comparison.render())
        self.assertIn("B is a what-if replay", comparison.render())

    def test_cli_compare_run_against_what_if(self):
        original = self._run("disk-full", get_policy("fast"))
        base_path = self._write_json(original.to_dict())
        whatif_path = self._write_json(
            what_if(original, ack_timeout=5).to_dict())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["compare", base_path, whatif_path]), 0)
        output = buf.getvalue()
        self.assertIn("what-if replay", output)
        self.assertIn("+48 points vs base", output)
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["compare", base_path, whatif_path, "--json"]), 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["run_b"]["what_if"]["points_delta"], 48)

    def test_stats_flags_what_if_rows(self):
        base = self._run("disk-full")
        original = self._run("disk-full", get_policy("fast"))
        loaded = load_saved(self._write_json(
            what_if(original, ack_timeout=5).to_dict()))
        stats = aggregate_stats([base, loaded.result],
                                whatifs=[None, loaded.what_if])
        self.assertEqual(stats.count, 2)
        self.assertEqual(stats.whatif_count, 1)
        self.assertIsNone(stats.runs[0]["what_if"])
        self.assertEqual(stats.runs[1]["what_if"]["points_delta"], 48)
        self.assertEqual(stats.to_dict()["what_if_runs"], 1)
        self.assertIn("what-if runs: 1", stats.render())

    def test_stats_whatif_list_length_must_match(self):
        with self.assertRaises(ValueError):
            aggregate_stats([self._run("disk-full")], whatifs=[])

    def test_cli_stats_mixes_runs_and_what_if(self):
        run_path = self._write_json(self._run("disk-full").to_dict())
        original = self._run("disk-full", get_policy("fast"))
        whatif_path = self._write_json(
            what_if(original, ack_timeout=5).to_dict())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["stats", run_path, whatif_path]), 0)
        self.assertIn("what-if runs: 1", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["stats", run_path, whatif_path, "--json"]), 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["what_if_runs"], 1)
        self.assertEqual(data["runs"][1]["what_if"]["points_delta"], 48)
        self.assertIsNone(data["runs"][0]["what_if"])
class TestPurgeVerification(unittest.TestCase):
    """Per-region purge verification: confirm the fix in every region
    before the incident is declared mitigated.

    A scenario may carry ``regions``; with ``--verify-purge
    per-region`` the responder checks the fix from a cold edge node
    in each one, at that region's own cost, before mitigation
    completes. The verification time is part of the mitigate delay (so the score,
    the downtime and the error-budget burn all move with it) and is
    recorded on its own (``score.verify_delay_min``), so a what-if
    replay can turn verification on or off without stacking it.
    ``cdn-purge-failure`` is the scenario it was built for: four
    regions, a purge the dashboard claims worked, and a responder
    who has to check for real.
    """

    def _write_json(self, data):
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(data, handle)
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def test_regions_on_purge_scenarios(self):
        self.assertEqual(
            get("cdn-purge-failure").regions,
            ("us-east", "us-west", "eu-west", "ap-southeast"))
        self.assertEqual(
            get("fraud-rules-misfire").regions,
            ("us-east", "us-west", "eu-west"))
        self.assertEqual(
            get("key-rotation").regions,
            ("us-east", "us-west", "eu-west"))
        self.assertEqual(
            get("retry-storm").regions,
            ("us-east", "us-west", "eu-west"))
        self.assertEqual(
            get("disk-full").regions,
            ("us-east", "us-west", "eu-west"))
        self.assertEqual(
            get("db-failover").regions,
            ("us-east", "us-west", "eu-west"))
        self.assertEqual(
            get("network-partition").regions,
            ("us-east", "us-west", "eu-west"))
        self.assertEqual(
            get("poison-pill").regions,
            ("us-east", "us-west", "eu-west"))
        self.assertEqual(
            get("dns-outage").regions,
            ("us-east", "us-west", "eu-west"))

    def test_verified_run_costs_vary_by_region(self):
        result = simulate(get("cdn-purge-failure"), DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(result.purge_verification, "per-region")
        self.assertEqual(result.regions,
                         ("us-east", "us-west", "eu-west", "ap-southeast"))
        self.assertEqual(
            result.verify_delay_min_by_region,
            {"us-east": 2, "us-west": 4, "eu-west": 6,
             "ap-southeast": 8})
        # Four regions at their own costs: 2m + 4m + 6m + 8m = 20m
        # of verification inside the mitigate delay (30m of work +
        # 20m of checks).
        self.assertEqual(score.verify_delay_min, 20)
        self.assertEqual(score.mitigate_delay_min, 50)
        self.assertEqual(score.time_to_ack_min, 8)
        self.assertEqual(score.time_to_mitigate_min, 58)
        self.assertEqual(score.time_to_resolve_min, 73)
        # 100 - 3 (8m to ack past the 5m grace) - 21 (58m to mitigate
        # past the 15m grace, halved) = 76, scaled by the 0.4
        # late-ack credit = 30 — four points less than the unverified
        # 34, the price of knowing every region purged.
        self.assertEqual(score.points, 30)
        # Downtime 58m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 58)
        self.assertEqual(score.error_budget_burn_pct, 134.3)

    def test_verified_timeline_records_one_event_per_region(self):
        result = simulate(get("cdn-purge-failure"), DEFAULT_POLICY,
                          purge_verification="per-region")
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(10, "us-east"), (14, "us-west"),
             (20, "eu-west"), (28, "ap-southeast")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (2m)",
             "fix confirmed in us-west (4m)",
             "fix confirmed in eu-west (6m)",
             "fix confirmed in ap-southeast (8m)"])
        self.assertTrue(all(event.detail.startswith("fix confirmed in ")
                            for event in verified))
        # Every verification lands before the mitigated event.
        mitigated = next(event for event in result.timeline.events
                         if event.kind == "mitigated")
        self.assertTrue(all(event.t_min < mitigated.t_min
                            for event in verified))

    def test_unverified_run_records_no_verification(self):
        result = simulate(get("cdn-purge-failure"), DEFAULT_POLICY)
        self.assertEqual(result.purge_verification, "off")
        self.assertEqual(result.score.verify_delay_min, 0)
        self.assertEqual(
            [event for event in result.timeline.events
             if event.kind == "verified"], [])
        self.assertEqual(result.score.points, 34)

    def _regionless_scenario(self):
        # sso-outage used to be the library's region-less scenario;
        # since 0.74.0 every built-in scenario has regions, so the
        # "needs regions" checks use a scenario file scenario with
        # none instead.
        return Scenario(
            name="cache-down", service="sessions-cache",
            title="Cache cluster unreachable",
            severity="high",
            description="The sessions cache stopped accepting writes.",
            ack_delay_min=(2, None, None),
            mitigate_delay_min=15, resolve_delay_min=10)

    def test_per_region_needs_regions(self):
        with self.assertRaises(ValueError):
            simulate(self._regionless_scenario(), DEFAULT_POLICY,
                     purge_verification="per-region")
        with self.assertRaises(ValueError):
            simulate(get("cdn-purge-failure"), DEFAULT_POLICY,
                     purge_verification="sometimes")

    def test_verification_is_not_jittered(self):
        # The seed varies the response, not the check: the same seed
        # replays exactly, and the verification time is 20m for
        # every seed.
        first = simulate(get("cdn-purge-failure"), DEFAULT_POLICY,
                         seed=7, purge_verification="per-region")
        second = simulate(get("cdn-purge-failure"), DEFAULT_POLICY,
                          seed=7, purge_verification="per-region")
        self.assertEqual(first.to_dict(), second.to_dict())
        for seed in range(1, 6):
            result = simulate(get("cdn-purge-failure"), DEFAULT_POLICY,
                              seed=seed, purge_verification="per-region")
            self.assertEqual(result.score.verify_delay_min, 20)

    def test_json_round_trip_keeps_verification(self):
        result = simulate(get("cdn-purge-failure"), DEFAULT_POLICY,
                          purge_verification="per-region")
        path = self._write_json(result.to_dict())
        self.assertEqual(load_result(path).to_dict(), result.to_dict())

    def test_old_run_without_verification_fields_loads(self):
        result = simulate(get("cdn-purge-failure"), DEFAULT_POLICY,
                          purge_verification="per-region")
        data = result.to_dict()
        data.pop("regions")
        data.pop("purge_verification")
        data["score"].pop("verify_delay_min")
        path = self._write_json(data)
        loaded = load_result(path)
        self.assertEqual(loaded.regions, ())
        self.assertEqual(loaded.purge_verification, "off")
        self.assertEqual(loaded.score.verify_delay_min, 0)

    def test_what_if_turns_verification_on(self):
        base = simulate(get("cdn-purge-failure"), DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(
            outcome.overrides,
            ["purge verification: off -> per-region"])
        self.assertEqual(outcome.points_delta, -4)
        self.assertEqual(outcome.replayed.score.points, 30)
        self.assertEqual(outcome.replayed.score.verify_delay_min, 20)
        self.assertEqual(outcome.replayed.score.time_to_mitigate_min, 58)
        self.assertEqual(
            [event.kind for event in outcome.replayed.timeline.events
             if event.kind == "verified"],
            ["verified"] * 4)

    def test_what_if_turns_verification_off(self):
        base = simulate(get("cdn-purge-failure"), DEFAULT_POLICY,
                        purge_verification="per-region")
        outcome = what_if(base, purge_verification="off")
        self.assertEqual(
            outcome.overrides,
            ["purge verification: per-region -> off"])
        self.assertEqual(outcome.points_delta, 4)
        self.assertEqual(outcome.replayed.score.points, 34)
        self.assertEqual(outcome.replayed.score.verify_delay_min, 0)
        self.assertEqual(outcome.replayed.score.time_to_mitigate_min, 38)

    def test_what_if_same_verification_reproduces_the_run(self):
        base = simulate(get("cdn-purge-failure"), DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="off")
        self.assertEqual(outcome.overrides, [])
        self.assertEqual(outcome.points_delta, 0)
        self.assertEqual(outcome.replayed.to_dict(), base.to_dict())

    def test_what_if_verification_needs_regions(self):
        base = simulate(self._regionless_scenario(), DEFAULT_POLICY)
        with self.assertRaises(ValueError):
            what_if(base, purge_verification="per-region")
        # A run saved before regions existed has none either.
        verified = simulate(get("cdn-purge-failure"), DEFAULT_POLICY,
                            purge_verification="per-region")
        data = verified.to_dict()
        data.pop("regions")
        data.pop("purge_verification")
        data["score"].pop("verify_delay_min")
        with self.assertRaises(ValueError):
            what_if(load_result(self._write_json(data)),
                    purge_verification="per-region")

    def test_cli_run_verifies_per_region(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "cdn-purge-failure",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn("purge verification: per-region (4 regions, +20m)",
                      out)
        self.assertIn(
            "verify delay:     20m (us-east 2m, us-west 4m, "
            "eu-west 6m, ap-southeast 8m)", out)
        self.assertIn("30/100", out)

    def test_cli_run_verification_needs_regions(self):
        path = self._write_json({"scenarios": {"cache-down":
            scenario_to_dict(self._regionless_scenario())}})
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(main([
                "run", "cache-down", "--scenario-file", path,
                "--verify-purge", "per-region"]), 2)
        self.assertIn("no regions to verify", err.getvalue())

    def test_cli_run_bad_verification_value_fails(self):
        with self.assertRaises(SystemExit):
            main(["run", "cdn-purge-failure",
                  "--verify-purge", "sometimes"])

    def test_cli_what_if_verification(self):
        base = simulate(get("cdn-purge-failure"), DEFAULT_POLICY)
        path = self._write_json(base.to_dict())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "what-if", path, "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn("purge verification: off -> per-region", out)
        self.assertIn("-4 points", out)
        self.assertIn("verify delay:     0m -> 20m", out)

    def test_cli_what_if_needs_an_override(self):
        base = simulate(get("cdn-purge-failure"), DEFAULT_POLICY)
        path = self._write_json(base.to_dict())
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(main(["what-if", path]), 2)
        self.assertIn("--verify-purge", err.getvalue())

    def test_debrief_names_verified_regions(self):
        result = simulate(get("cdn-purge-failure"), DEFAULT_POLICY,
                          purge_verification="per-region")
        debrief = generate_debrief(result)
        self.assertIn("verified in every region", " ".join(debrief.went_well))
        self.assertIn("us-east", " ".join(debrief.went_well))
        self.assertIn("Purge verification: per-region "
                      "(us-east 2m, us-west 4m, eu-west 6m, "
                      "ap-southeast 8m, +20m)",
                      debrief.render())
        self.assertEqual(debrief.to_dict()["summary"]["verify_delay_min"],
                         20)

    def test_debrief_flags_unverified_fix(self):
        result = simulate(get("cdn-purge-failure"), DEFAULT_POLICY)
        debrief = generate_debrief(result)
        self.assertIn("never verified per region",
                      " ".join(debrief.went_badly))
        actions = [item["action"] for item in debrief.action_items]
        self.assertTrue(any("every region" in action for action in actions))
        self.assertTrue(any(item["owner"] == "on-call lead"
                            for item in debrief.action_items))

    def test_compare_diffs_verification(self):
        base = simulate(get("cdn-purge-failure"), DEFAULT_POLICY)
        verified = simulate(get("cdn-purge-failure"), DEFAULT_POLICY,
                            purge_verification="per-region")
        comparison = compare_results(base, verified)
        rows = {row["metric"]: row for row in comparison.score_rows}
        self.assertEqual(rows["verify_delay_min"]["delta"], 20)
        self.assertFalse(comparison.same_purge_verification)
        self.assertIn("different purge verification",
                      comparison.render())

    def test_stats_counts_verified_runs(self):
        base = simulate(get("cdn-purge-failure"), DEFAULT_POLICY)
        verified = simulate(get("cdn-purge-failure"), DEFAULT_POLICY,
                            purge_verification="per-region")
        summary = aggregate_stats([base, verified])
        self.assertEqual(summary.verified_runs, 1)
        self.assertEqual(summary.mean_verify_delay_min, 20.0)
        self.assertIn("purge verified per region: 1 run(s)",
                      summary.render())
        row = summary.to_dict()["runs"][1]
        self.assertEqual(row["purge_verification"], "per-region")
        self.assertEqual(row["verify_delay_min"], 20)

    def test_drill_with_verification_matches_run(self):
        drill = run_drill(
            get("cdn-purge-failure"), DEFAULT_POLICY,
            input_stream=io.StringIO("ack 8\nmitigate 30\nresolve 15\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("cdn-purge-failure"), DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 30)

    def test_shift_with_verification(self):
        shift = simulate_shift(
            [get("cdn-purge-failure"), get("fraud-rules-misfire")],
            DEFAULT_POLICY, slo_percent=99.5,
            purge_verification="per-region")
        self.assertEqual(shift.purge_verification, "per-region")
        self.assertEqual(len(shift.runs), 2)
        self.assertEqual(shift.skipped, [])
        # cdn-purge-failure verified: 30 points, 58m downtime;
        # fraud-rules-misfire verified: 1 escalation, primary misses
        # at 5m, secondary acks 2m later (7m), mitigate 39m (30m of
        # work + 9m of verification), so 100 - 15 - 2 - 15 = 68.
        self.assertEqual([run.score.points for run in shift.runs],
                         [30, 68])
        self.assertEqual(shift.shift_points, 49.0)
        self.assertIn("purge verification: per-region", shift.render())
        path = self._write_json(shift.to_dict())
        self.assertEqual(load_shift(path).to_dict(), shift.to_dict())

    def test_shift_verification_needs_regions_for_every_incident(self):
        with self.assertRaises(ValueError):
            simulate_shift(
                [get("cdn-purge-failure"), self._regionless_scenario()],
                DEFAULT_POLICY, slo_percent=99.5,
                purge_verification="per-region")

    def test_batch_with_verification(self):
        batch = simulate_batch(get("cdn-purge-failure"), DEFAULT_POLICY,
                               [1, 2], purge_verification="per-region")
        self.assertEqual(batch.purge_verification, "per-region")
        self.assertTrue(all(run.score.verify_delay_min == 20
                            for run in batch.runs))
        self.assertEqual(batch.to_dict()["purge_verification"],
                         "per-region")

    def test_template_round_trips_regions(self):
        data = scenario_to_dict(get("cdn-purge-failure"))
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west", "ap-southeast"])
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump({"scenarios": {"cdn-purge-failure": data}}, handle)
        self.addCleanup(os.unlink, handle.name)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["cdn-purge-failure"],
                         get("cdn-purge-failure"))

    def test_scenario_file_rejects_bad_regions(self):
        for regions in (["us-east", "us-east"], ["us-east", 7], [""]):
            handle = tempfile.NamedTemporaryFile(
                "w", suffix=".json", delete=False, encoding="utf-8")
            with handle:
                json.dump({"scenarios": {"bad": {
                    "service": "svc", "title": "t", "severity": "low",
                    "description": "", "ack_delay_min": [2],
                    "mitigate_delay_min": 5, "resolve_delay_min": 5,
                    "regions": regions}}}, handle)
            self.addCleanup(os.unlink, handle.name)
            with self.assertRaises(ValueError):
                load_scenario_file(handle.name)

    def test_bundle_manifest_carries_verification(self):
        result = simulate(get("cdn-purge-failure"), DEFAULT_POLICY,
                          purge_verification="per-region")
        path = self._write_json(result.to_dict())
        out = path + "-bundle.zip"
        self.addCleanup(lambda: os.path.exists(out) and os.unlink(out))
        manifest = create_bundle(path, out)
        self.assertEqual(manifest["purge_verification"], "per-region")
        self.assertEqual(manifest["verify_delay_min"], 20)
        self.assertEqual(validate_bundle(out), manifest)

    def test_html_postmortem_shows_verification(self):
        result = simulate(get("cdn-purge-failure"), DEFAULT_POLICY,
                          purge_verification="per-region")
        text = render_postmortem_html(result)
        self.assertIn("Purge verification", text)
        self.assertIn("per-region (4 regions, +20m)", text)
        self.assertIn("verified in every region", text)

    def test_pdf_postmortem_shows_verification(self):
        result = simulate(get("cdn-purge-failure"), DEFAULT_POLICY,
                          purge_verification="per-region")
        data = render_postmortem_pdf(result)
        self.assertIn(b"Purge verification: per-region", data)

    def test_fraud_rules_regions_cost_differently(self):
        # eu-west takes 5m to confirm (the test card must clear
        # 3-D Secure with a European issuer); the US regions take
        # 2m each. The total is 9m, the same as the 3m default, so
        # the score is unchanged — only the checks land at
        # different times.
        scenario = get("fraud-rules-misfire")
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 2, "us-west": 2, "eu-west": 5})
        self.assertEqual(scenario.verify_delay_min_for("us-east"), 2)
        self.assertEqual(scenario.verify_delay_min_for("eu-west"), 5)
        self.assertEqual(scenario.verify_delay_min_total(), 9)
        result = simulate(scenario, DEFAULT_POLICY,
                          purge_verification="per-region")
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 2, "us-west": 2, "eu-west": 5})
        # Primary misses at 5m, secondary acks 2m later (7m), so
        # the checks land at 9m, 11m and 16m; mitigation at 46m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(9, "us-east"), (11, "us-west"), (16, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (2m)",
             "fix confirmed in us-west (2m)",
             "fix confirmed in eu-west (5m)"])
        self.assertEqual(result.score.time_to_mitigate_min, 46)
        self.assertEqual(result.score.points, 68)

    def test_default_cost_is_three_minutes_per_region(self):
        # A scenario that gives no per-region costs verifies at
        # the 3m default everywhere, exactly as before. Every
        # built-in regional scenario prices its regions now, so
        # the cost-free case is built directly.
        scenario = Scenario(
            name="slow-edge", service="edge-cdn", title="Slow edge purge",
            severity="high", description="",
            ack_delay_min=(2,), mitigate_delay_min=5, resolve_delay_min=5,
            regions=("us-east", "us-west", "eu-west", "ap-southeast"))
        self.assertEqual(scenario.verify_delay_min_by_region, {})
        self.assertEqual(scenario.verify_delay_min_for("us-east"), 3)
        self.assertEqual(scenario.verify_delay_min_total(), 12)

    def _write_scenario_file(self, scenario):
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump({"scenarios": {"slow-edge": scenario}}, handle)
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def test_scenario_file_per_region_costs(self):
        raw = {
            "service": "edge-cdn", "title": "Slow edge purge",
            "severity": "high", "description": "",
            "ack_delay_min": [2],
            "mitigate_delay_min": 15, "resolve_delay_min": 10,
            "regions": ["us-east", "eu-west"],
            "verify_delay_min_by_region": {"us-east": 2, "eu-west": 5},
        }
        loaded = load_scenario_file(self._write_scenario_file(raw))
        scenario = loaded["slow-edge"]
        self.assertEqual(scenario.verify_delay_min_for("us-east"), 2)
        self.assertEqual(scenario.verify_delay_min_for("eu-west"), 5)
        # The template round-trips the costs, so a saved scenario
        # file keeps them.
        self.assertEqual(scenario_to_dict(scenario)
                         ["verify_delay_min_by_region"],
                         {"us-east": 2, "eu-west": 5})
        self.assertEqual(load_scenario_file(
            self._write_scenario_file(scenario_to_dict(scenario))),
            loaded)
        # 2m + 5m of verification, not the 6m the default would
        # charge: mitigation 24m, so the score moves with it.
        result = simulate(scenario, DEFAULT_POLICY,
                          purge_verification="per-region")
        self.assertEqual(result.score.verify_delay_min, 7)
        self.assertEqual(result.score.mitigate_delay_min, 22)
        self.assertEqual(result.score.time_to_mitigate_min, 24)
        self.assertEqual(result.score.points, 96)

    def test_scenario_file_region_without_a_cost_uses_the_default(self):
        raw = {
            "service": "edge-cdn", "title": "Slow edge purge",
            "severity": "high", "description": "",
            "ack_delay_min": [2],
            "mitigate_delay_min": 15, "resolve_delay_min": 10,
            "regions": ["us-east", "eu-west"],
            "verify_delay_min_by_region": {"eu-west": 5},
        }
        scenario = load_scenario_file(
            self._write_scenario_file(raw))["slow-edge"]
        self.assertEqual(scenario.verify_delay_min_for("us-east"), 3)
        self.assertEqual(scenario.verify_delay_min_total(), 8)

    def test_scenario_file_rejects_bad_verify_costs(self):
        base = {
            "service": "edge-cdn", "title": "Slow edge purge",
            "severity": "high", "description": "",
            "ack_delay_min": [2],
            "mitigate_delay_min": 15, "resolve_delay_min": 10,
            "regions": ["us-east", "eu-west"],
        }
        bad_costs = [
            # A cost for a region the scenario never verifies.
            {"ap-south": 2},
            # Not a positive integer number of minutes.
            {"us-east": 0},
            {"us-east": -1},
            {"us-east": "5"},
            {"us-east": True},
            {"us-east": 2.5},
            # Not an object at all.
            ["us-east"],
            "us-east",
        ]
        for costs in bad_costs:
            raw = dict(base)
            raw["verify_delay_min_by_region"] = costs
            with self.assertRaises(ValueError):
                load_scenario_file(self._write_scenario_file(raw))

    def test_what_if_replays_per_region_costs(self):
        base = simulate(get("fraud-rules-misfire"), DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.verify_delay_min, 9)
        self.assertEqual(outcome.replayed.score.points, 68)
        self.assertEqual(
            [(event.t_min, event.actor)
             for event in outcome.replayed.timeline.events
             if event.kind == "verified"],
            [(9, "us-east"), (11, "us-west"), (16, "eu-west")])
        # The same mode replays the run exactly, costs included.
        verified = simulate(get("fraud-rules-misfire"), DEFAULT_POLICY,
                            purge_verification="per-region")
        same = what_if(verified, purge_verification="per-region")
        self.assertEqual(same.overrides, [])
        self.assertEqual(same.replayed.to_dict(), verified.to_dict())

    def test_old_run_without_per_region_costs_replays_at_default(self):
        # A run saved before 0.44.0 carries no per-region costs, so
        # it replays at the 3m default, which is what 0.43.0 charged.
        # The cost-free scenario comes from a file, since every
        # built-in regional scenario prices its regions now.
        loaded_scenarios = load_scenario_file(
            self._write_scenario_file({
                "service": "edge-cdn", "title": "Slow edge purge",
                "severity": "high", "description": "",
                "ack_delay_min": [2], "mitigate_delay_min": 5,
                "resolve_delay_min": 5,
                "regions": ["us-east", "us-west", "eu-west",
                            "ap-southeast"],
            }))
        verified = simulate(loaded_scenarios["slow-edge"],
                            DEFAULT_POLICY,
                            purge_verification="per-region")
        self.assertEqual(verified.score.verify_delay_min, 12)
        data = verified.to_dict()
        data.pop("verify_delay_min_by_region")
        loaded = load_result(self._write_json(data))
        self.assertEqual(loaded.verify_delay_min_by_region, {})
        # A run saved before 0.44.0 replays at the 3m default, which
        # is what 0.43.0 charged, so the replay still matches.
        outcome = what_if(loaded, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.verify_delay_min, 12)
        self.assertEqual(outcome.replayed.to_dict(), verified.to_dict())

    def test_json_round_trip_keeps_per_region_costs(self):
        result = simulate(get("fraud-rules-misfire"), DEFAULT_POLICY,
                          purge_verification="per-region")
        path = self._write_json(result.to_dict())
        self.assertEqual(load_result(path).to_dict(), result.to_dict())

    def test_drill_with_per_region_costs_matches_run(self):
        drill = run_drill(
            get("fraud-rules-misfire"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "wait\nack 2\nmitigate 30\nresolve 15\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("fraud-rules-misfire"), DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 68)

    def test_cli_run_shows_per_region_breakdown(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "fraud-rules-misfire",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     9m (us-east 2m, us-west 2m, eu-west 5m)",
            out)
        self.assertIn("68/100", out)

    def test_debrief_names_per_region_costs(self):
        result = simulate(get("fraud-rules-misfire"), DEFAULT_POLICY,
                          purge_verification="per-region")
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 2m, us-west 2m, eu-west 5m, +9m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 2, "us-west": 2, "eu-west": 5})


class TestDrill(unittest.TestCase):
    def _drill(self, scenario, policy=DEFAULT_POLICY, decisions="",
               **kwargs):
        return run_drill(
            scenario, policy,
            input_stream=io.StringIO(decisions),
            prompt_stream=io.StringIO(),
            **kwargs)

    def _write_decisions(self, decisions):
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".txt", delete=False, encoding="utf-8")
        with handle:
            handle.write(decisions)
        return handle.name

    def _write_json(self, data):
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(data, handle)
        return handle.name

    def test_scripted_drill_matches_run_for_same_decisions(self):
        # disk-full on run: ack 3m, mitigate 23m, resolve 35m, 96
        # points. A drill making the same decisions scores the same.
        drill = self._drill(get("disk-full"), decisions=(
            "ack 3\nmitigate 20\nresolve 12\n"))
        run = simulate(get("disk-full"), DEFAULT_POLICY)
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 96)

    def test_drill_with_escalation_matches_run(self):
        # latency-spike: primary misses, secondary acks 4m after the
        # 5m timeout, mitigates 35m later, resolves 20m after that.
        drill = self._drill(get("latency-spike"), decisions=(
            "wait\nack 4\nmitigate 35\nresolve 20\n"))
        run = simulate(get("latency-spike"), DEFAULT_POLICY)
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.escalations, 1)
        self.assertEqual(drill.score.time_to_ack_min, 9)

    def test_drill_late_ack_matches_run(self):
        scenario = Scenario(
            name="slow", service="svc", title="slow", severity="low",
            description="", ack_delay_min=(7, None, None),
            mitigate_delay_min=20, resolve_delay_min=12,
        )
        drill = self._drill(scenario, decisions=(
            "ack 7\nmitigate 20\nresolve 12\n"))
        run = simulate(scenario, DEFAULT_POLICY)
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.ack_late_min, 2)
        self.assertEqual(drill.score.ack_credit, 0.6)
        self.assertEqual(drill.score.points, 55)

    def test_drill_on_hard_matches_run(self):
        # Hard scales the timeouts (5m -> 3m) and tightens the graces
        # (ack 3m, mitigate 10m): ack 3m is on time, mitigation at 23m
        # is 13m past the grace, so 100 - 13 // 2 = 94.
        policy = apply_difficulty(DEFAULT_POLICY, HARD)
        drill = self._drill(get("disk-full"), policy, difficulty=HARD,
                            decisions="ack 3\nmitigate 20\nresolve 12\n")
        run = simulate(get("disk-full"), policy, difficulty=HARD)
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 94)

    def test_drill_hints_cost_points_like_run(self):
        # disk-full with one hint: 96 - 5 = 91, hint recorded.
        drill = self._drill(get("disk-full"), hints=1, decisions=(
            "ack 3\nmitigate 20\nresolve 12\n"))
        run = simulate(get("disk-full"), DEFAULT_POLICY, hints=1)
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 91)
        self.assertEqual(drill.score.hints_used, 1)

    def test_drill_hint_mid_drill_costs_points_like_run(self):
        # A hint asked for at the ack prompt costs the same 5 points
        # as an up-front hint, and the drill matches a run that asked
        # for the same hint: 96 - 5 = 91.
        prompts = io.StringIO()
        drill = run_drill(
            get("disk-full"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "hint\nack 3\nmitigate 20\nresolve 12\n"),
            prompt_stream=prompts)
        run = simulate(get("disk-full"), DEFAULT_POLICY, hints=1)
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 91)
        self.assertEqual(drill.score.hints_used, 1)
        self.assertEqual(drill.score.hint_cost_points, 5)
        self.assertEqual(drill.hints[0].text,
                         get("disk-full").hints[0])
        self.assertIn("Check WAL archiving", prompts.getvalue())
        self.assertIn("next milestone: ack", prompts.getvalue())

    def test_drill_hint_at_each_stage_draws_in_order(self):
        # One hint per prompt, drawn in order: 96 - 3 x 5 = 81.
        prompts = io.StringIO()
        drill = run_drill(
            get("disk-full"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "hint\nack 3\nhint\nmitigate 20\nhint\nresolve 12\n"),
            prompt_stream=prompts)
        self.assertEqual(drill.score.points, 81)
        self.assertEqual(drill.score.hints_used, 3)
        self.assertEqual(drill.score.hint_cost_points, 15)
        self.assertEqual(
            [hint.text for hint in drill.hints],
            list(get("disk-full").hints))
        self.assertIn("next milestone: ack", prompts.getvalue())
        self.assertIn("next milestone: mitigate", prompts.getvalue())
        self.assertIn("next milestone: resolve", prompts.getvalue())

    def test_drill_hint_continues_after_up_front_hints(self):
        # One hint up front, one mid-drill: the mid-drill hint is the
        # second scenario hint, not the first again.
        drill = self._drill(get("disk-full"), hints=1, decisions=(
            "hint\nack 3\nmitigate 20\nresolve 12\n"))
        self.assertEqual(drill.score.points, 86)
        self.assertEqual(drill.score.hints_used, 2)
        self.assertEqual(
            [hint.text for hint in drill.hints],
            list(get("disk-full").hints[:2]))

    def test_drill_hint_when_none_left_costs_nothing_more(self):
        # disk-full has 3 hints; the fourth `hint` says so, costs
        # nothing, and re-prompts instead of answering the decision.
        prompts = io.StringIO()
        drill = run_drill(
            get("disk-full"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "hint\nhint\nhint\nhint\n"
                "ack 3\nmitigate 20\nresolve 12\n"),
            prompt_stream=prompts)
        self.assertEqual(drill.score.points, 81)
        self.assertEqual(drill.score.hints_used, 3)
        self.assertEqual(drill.score.hint_cost_points, 15)
        self.assertIn("no hints left", prompts.getvalue())

    def test_drill_hint_in_partial_run_is_recorded(self):
        # A hint asked for before quitting is still recorded, and
        # still costs its 5 points: acked at 3m, inside the grace,
        # so the partial run keeps 100 - 5 = 95.
        drill = self._drill(get("disk-full"),
                            decisions="hint\nack 3\nquit\n")
        self.assertFalse(drill.score.resolved)
        self.assertEqual(drill.score.hints_used, 1)
        self.assertEqual(drill.score.hint_cost_points, 5)
        self.assertEqual(drill.score.points, 95)
        self.assertIn("abandoned", drill.timeline.kinds())

    def test_drill_hint_without_hints_is_unknown_answer(self):
        # A scenario with no hints offers no `hint` command: typing
        # it is an unknown answer and re-prompts, like any other.
        scenario = Scenario(
            name="plain", service="svc", title="plain", severity="low",
            description="", ack_delay_min=(3, None, None),
            mitigate_delay_min=20, resolve_delay_min=12,
        )
        prompts = io.StringIO()
        drill = run_drill(
            scenario, DEFAULT_POLICY,
            input_stream=io.StringIO(
                "hint\nack 3\nmitigate 20\nresolve 12\n"),
            prompt_stream=prompts)
        self.assertTrue(drill.score.resolved)
        self.assertEqual(drill.score.hints_used, 0)
        self.assertEqual(drill.score.points, 96)
        self.assertIn("unknown answer 'hint'", prompts.getvalue())

    def test_drill_hint_round_trips_through_replay(self):
        # A mid-drill hint is recorded in the run JSON like an
        # up-front hint, so replay/compare/stats see it.
        drill = self._drill(get("disk-full"), decisions=(
            "hint\nack 3\nmitigate 20\nresolve 12\n"))
        loaded = load_result(self._write_json(drill.to_dict()))
        self.assertEqual(loaded.to_dict(), drill.to_dict())
        self.assertEqual(loaded.score.hints_used, 1)
        self.assertEqual(loaded.score.points, 91)

    def test_drill_too_many_hints_fails(self):
        with self.assertRaises(ValueError):
            self._drill(get("disk-full"), hints=99, decisions="")

    def test_drill_wait_on_every_level_is_unacked(self):
        drill = self._drill(get("disk-full"),
                            decisions="wait\nwait\nwait\n")
        self.assertFalse(drill.score.resolved)
        self.assertEqual(drill.score.points, 0)
        self.assertEqual(drill.score.escalations, 2)
        self.assertIsNone(drill.score.time_to_ack_min)
        self.assertIn("unacked", drill.timeline.kinds())
        self.assertNotIn("abandoned", drill.timeline.kinds())

    def test_drill_quit_after_ack_records_partial_run(self):
        drill = self._drill(get("disk-full"),
                            decisions="ack 3\nquit\n")
        self.assertFalse(drill.score.resolved)
        self.assertEqual(drill.score.time_to_ack_min, 3)
        self.assertIsNone(drill.score.time_to_mitigate_min)
        self.assertIsNone(drill.score.time_to_resolve_min)
        self.assertIn("abandoned", drill.timeline.kinds())
        abandoned = [event for event in drill.timeline.events
                     if event.kind == "abandoned"][0]
        self.assertEqual(abandoned.t_min, 3)
        self.assertIn("ended by operator", abandoned.detail)
        # Scored on the milestones reached: acked at 3m, inside the
        # 5m grace, no escalations, so the partial run keeps 100.
        self.assertEqual(drill.score.points, 100)

    def test_drill_quit_after_mitigate_records_partial_run(self):
        drill = self._drill(get("disk-full"),
                            decisions="ack 3\nmitigate 20\nquit\n")
        self.assertFalse(drill.score.resolved)
        self.assertEqual(drill.score.time_to_ack_min, 3)
        self.assertEqual(drill.score.time_to_mitigate_min, 23)
        self.assertIsNone(drill.score.time_to_resolve_min)
        self.assertEqual(drill.score.mitigate_delay_min, 20)
        self.assertIsNone(drill.score.resolve_delay_min)
        self.assertIn("abandoned", drill.timeline.kinds())

    def test_drill_eof_records_partial_run(self):
        # Input ends mid-drill: same as quit, with the input ending
        # named as the reason.
        drill = self._drill(get("disk-full"), decisions="ack 3\n")
        self.assertFalse(drill.score.resolved)
        self.assertEqual(drill.score.time_to_ack_min, 3)
        self.assertIn("abandoned", drill.timeline.kinds())
        abandoned = [event for event in drill.timeline.events
                     if event.kind == "abandoned"][0]
        self.assertIn("input ended", abandoned.detail)

    def test_drill_eof_before_any_decision_is_unacked(self):
        drill = self._drill(get("disk-full"), decisions="")
        self.assertFalse(drill.score.resolved)
        self.assertEqual(drill.score.points, 0)
        self.assertIsNone(drill.score.time_to_ack_min)
        self.assertIn("abandoned", drill.timeline.kinds())
        self.assertNotIn("unacked", drill.timeline.kinds())

    def test_drill_invalid_answer_is_reprompted(self):
        prompts = io.StringIO()
        drill = run_drill(
            get("disk-full"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "bogus\nack notanumber\nack -1\n"
                "ack 3\nmitigate 20\nresolve 12\n"),
            prompt_stream=prompts)
        self.assertEqual(drill.score.points, 96)
        self.assertTrue(drill.score.resolved)
        self.assertIn("unknown answer 'bogus'", prompts.getvalue())
        self.assertIn("takes a number of minutes", prompts.getvalue())
        self.assertIn("non-negative", prompts.getvalue())

    def test_drill_bare_commands_mean_now(self):
        drill = self._drill(get("cert-expiry"),
                            decisions="ack\nmitigate\nresolve\n")
        self.assertEqual(drill.score.time_to_ack_min, 0)
        self.assertEqual(drill.score.time_to_mitigate_min, 0)
        self.assertEqual(drill.score.time_to_resolve_min, 0)
        self.assertEqual(drill.score.points, 100)

    def test_drill_result_round_trips_through_replay(self):
        drill = self._drill(get("disk-full"), decisions=(
            "ack 3\nmitigate 20\nresolve 12\n"))
        loaded = load_result(self._write_json(drill.to_dict()))
        self.assertEqual(loaded.to_dict(), drill.to_dict())

    def test_drill_run_works_with_compare_stats_and_debrief(self):
        drill = self._drill(get("disk-full"), decisions=(
            "ack 3\nmitigate 20\nresolve 12\n"))
        run = simulate(get("disk-full"), DEFAULT_POLICY)
        drill_path = self._write_json(drill.to_dict())
        run_path = self._write_json(run.to_dict())
        loaded = load_result(drill_path)
        comparison = compare_results(loaded, run)
        self.assertTrue(comparison.timelines_identical)
        self.assertEqual(
            comparison.score_rows[0]["delta"], 0)
        summary = aggregate_stats(
            [loaded, run], labels=[drill_path, run_path])
        self.assertEqual(summary.count, 2)
        self.assertEqual(summary.points_mean, 96)
        self.assertEqual(summary.resolved, 2)
        debrief = generate_debrief(loaded)
        self.assertEqual(debrief.points, 96)
        self.assertIn("Incident resolved in 35m", debrief.went_well)

    def test_debrief_of_partial_drill_run(self):
        drill = self._drill(get("disk-full"),
                            decisions="ack 3\nquit\n")
        debrief = generate_debrief(load_result(
            self._write_json(drill.to_dict())))
        self.assertEqual(debrief.time_to_ack_min, 3)
        self.assertFalse(debrief.resolved)
        self.assertIn("never mitigated",
                      " ".join(debrief.went_badly))
        self.assertNotIn("Nobody acked", debrief.render())
        self.assertIn("Re-run the drill",
                      " ".join(item["action"]
                               for item in debrief.action_items))

    def test_debrief_of_partial_drill_run_after_mitigate(self):
        drill = self._drill(get("disk-full"),
                            decisions="ack 3\nmitigate 20\nquit\n")
        debrief = generate_debrief(drill)
        self.assertEqual(debrief.time_to_mitigate_min, 23)
        self.assertFalse(debrief.resolved)
        self.assertIn("mitigated but never resolved",
                      " ".join(debrief.went_badly))

    def test_cli_drill_scripted_json(self):
        path = self._write_decisions("ack 3\nmitigate 20\nresolve 12\n")
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(
                main(["drill", "disk-full", "--input", path, "--json"]), 0)
        # Prompts go to stderr, so stdout is clean JSON.
        data = json.loads(out.getvalue())
        self.assertEqual(data["score"]["points"], 96)
        self.assertEqual(data["score"]["time_to_ack_min"], 3)
        self.assertIn("paged ana", err.getvalue())

    def test_cli_drill_scripted_human_output(self):
        path = self._write_decisions("wait\nack 4\nmitigate 35\nresolve 20\n")
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            self.assertEqual(
                main(["drill", "latency-spike", "--input", path]), 0)
        self.assertIn("acked", out.getvalue())
        self.assertIn("escalations:      1", out.getvalue())

    def test_cli_drill_reads_piped_stdin(self):
        from unittest import mock
        out = io.StringIO()
        with mock.patch.object(
                sys, "stdin",
                io.StringIO("ack 3\nmitigate 20\nresolve 12\n")), \
                redirect_stdout(out), redirect_stderr(io.StringIO()):
            self.assertEqual(main(["drill", "disk-full"]), 0)
        self.assertIn("96/100", out.getvalue())

    def test_cli_drill_out_writes_file(self):
        decisions = self._write_decisions("ack 3\nmitigate 20\nresolve 12\n")
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        handle.close()
        with redirect_stdout(io.StringIO()), \
                redirect_stderr(io.StringIO()):
            self.assertEqual(
                main(["drill", "disk-full", "--input", decisions,
                      "--out", handle.name]), 0)
        with open(handle.name, encoding="utf-8") as saved:
            data = json.load(saved)
        self.assertEqual(data["score"]["points"], 96)

    def test_cli_drill_unknown_scenario_fails(self):
        self.assertEqual(main(["drill", "no-such-scenario"]), 2)

    def test_cli_drill_missing_input_file_fails(self):
        self.assertEqual(
            main(["drill", "disk-full", "--input", "/no-such-file.txt"]), 2)

    def test_cli_drill_unwritable_out_fails(self):
        decisions = self._write_decisions("ack 3\nmitigate 20\nresolve 12\n")
        with redirect_stderr(io.StringIO()):
            self.assertEqual(
                main(["drill", "disk-full", "--input", decisions,
                      "--out", "/no-such-dir/out.json"]), 2)

    def test_cli_drill_too_many_hints_fails(self):
        self.assertEqual(
            main(["drill", "disk-full", "--hints", "99"]), 2)

    def test_cli_drill_difficulty_changes_scoring(self):
        path = self._write_decisions("ack 3\nmitigate 20\nresolve 12\n")
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            self.assertEqual(
                main(["drill", "disk-full", "--input", path,
                      "--difficulty", "hard", "--json"]), 0)
        data = json.loads(out.getvalue())
        self.assertEqual(data["difficulty"], "hard")
        self.assertEqual(data["score"]["points"], 94)

    def test_cli_drill_hint_records_hint_in_json(self):
        # A mid-drill hint is recorded in the drill --json output
        # like an up-front hint, and the prompt text (with the hint
        # itself) stays on stderr, so stdout is clean JSON.
        path = self._write_decisions(
            "hint\nack 3\nmitigate 20\nresolve 12\n")
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(
                main(["drill", "disk-full", "--input", path, "--json"]),
                0)
        data = json.loads(out.getvalue())
        self.assertEqual(data["score"]["points"], 91)
        self.assertEqual(data["score"]["hints_used"], 1)
        self.assertEqual(data["score"]["hint_cost_points"], 5)
        self.assertEqual(len(data["hints"]), 1)
        self.assertIn("Check WAL archiving", data["hints"][0]["text"])
        self.assertIn("Check WAL archiving", err.getvalue())


class TestHistory(unittest.TestCase):
    def _write_decisions(self, decisions):
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".txt", delete=False, encoding="utf-8")
        with handle:
            handle.write(decisions)
        return handle.name

    def _drill_result(self, decisions, scenario="disk-full", **kwargs):
        stream = io.StringIO(decisions)
        return run_drill(get(scenario), DEFAULT_POLICY,
                         input_stream=stream,
                         prompt_stream=io.StringIO(), **kwargs)

    def _write_history(self, data):
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        handle.write(json.dumps(data))
        handle.close()
        return handle.name

    def test_entry_from_finished_drill(self):
        result = self._drill_result("ack 3\nmitigate 20\nresolve 12\n")
        entry = entry_from_result(result, "ana",
                                  recorded_at="2026-11-23T12:00:00+00:00")
        self.assertEqual(entry.operator, "ana")
        self.assertEqual(entry.scenario, "disk-full")
        self.assertEqual(entry.difficulty, "normal")
        self.assertEqual(entry.policy, "standard")
        self.assertEqual(entry.points, 96)
        self.assertEqual(entry.grade, "A")
        self.assertEqual(entry.time_to_ack_min, 3)
        self.assertEqual(entry.time_to_mitigate_min, 23)
        self.assertEqual(entry.time_to_resolve_min, 35)
        self.assertEqual(entry.escalations, 0)
        self.assertTrue(entry.resolved)
        self.assertFalse(entry.abandoned)
        self.assertEqual(entry.hints_used, 0)

    def test_entry_from_abandoned_drill_is_flagged(self):
        result = self._drill_result("ack 3\nquit\n")
        entry = entry_from_result(result, "ana")
        self.assertTrue(entry.abandoned)
        self.assertFalse(entry.resolved)
        self.assertEqual(entry.time_to_ack_min, 3)
        self.assertIsNone(entry.time_to_mitigate_min)

    def test_entry_from_unacked_drill_scores_zero(self):
        result = self._drill_result("wait\nwait\nwait\n")
        entry = entry_from_result(result, "ana")
        self.assertEqual(entry.points, 0)
        self.assertEqual(entry.grade, "D")
        self.assertIsNone(entry.time_to_ack_min)
        self.assertFalse(entry.abandoned)

    def test_record_and_load_round_trips(self):
        path = os.path.join(tempfile.mkdtemp(), "history.json")
        entry = entry_from_result(
            self._drill_result("ack 3\nmitigate 20\nresolve 12\n"), "ana",
            recorded_at="2026-11-23T12:00:00+00:00")
        record_run(path, entry)
        record_run(path, entry_from_result(
            self._drill_result("wait\nack 4\nmitigate 35\nresolve 20\n",
                               scenario="latency-spike"), "ben",
            recorded_at="2026-11-23T13:00:00+00:00"))
        entries = load_history(path)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0], entry)
        self.assertEqual(entries[1].operator, "ben")
        self.assertEqual(entries[1].scenario, "latency-spike")

    def test_load_missing_history_is_empty(self):
        self.assertEqual(
            load_history(os.path.join(tempfile.mkdtemp(), "nope.json")),
            [])

    def test_load_bad_json_fails(self):
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        handle.write("{not json")
        handle.close()
        with self.assertRaises(json.JSONDecodeError):
            load_history(handle.name)

    def test_load_wrong_version_fails(self):
        path = self._write_history({"version": 99, "runs": []})
        with self.assertRaises(ValueError):
            load_history(path)

    def test_load_invalid_entry_fails(self):
        entry = entry_from_result(
            self._drill_result("ack 3\nmitigate 20\nresolve 12\n"), "ana")
        data = {"version": 1, "runs": [entry.to_dict()]}
        data["runs"][0]["points"] = "ninety-six"
        with self.assertRaises(ValueError):
            load_history(self._write_history(data))

    def test_summarize_operator_tracks_improvement(self):
        # Scores 50, 70, 90: first half mean 50, second half mean 80.
        entries = []
        for index, points in enumerate((50, 70, 90)):
            base = entry_from_result(
                self._drill_result("ack 3\nmitigate 20\nresolve 12\n"),
                "ana", recorded_at=f"2026-11-2{index}T12:00:00+00:00")
            entries.append(replace(base, points=points,
                                   grade=grade(points)))
        summary = summarize_operator(entries, "ana")
        self.assertEqual(summary.runs, 3)
        self.assertEqual(summary.points_mean, 70)
        self.assertEqual(summary.points_best, 90)
        self.assertEqual(summary.points_first, 50)
        self.assertEqual(summary.points_latest, 90)
        self.assertEqual(summary.points_delta, 40)
        self.assertEqual(summary.trend, "improving")
        self.assertEqual(summary.mean_time_to_ack_min, 3)
        self.assertEqual(summary.resolved, 3)
        self.assertEqual(summary.abandoned, 0)
        rendered = summary.render(entries)
        self.assertIn("ana (3 drill(s))", rendered)
        self.assertIn("first -> latest: 50 -> 90 (+40 pts)", rendered)
        self.assertIn("trend: improving", rendered)

    def test_summarize_operator_declining_and_steady(self):
        def _entries(points_list):
            entries = []
            for index, points in enumerate(points_list):
                base = entry_from_result(
                    self._drill_result("ack 3\nmitigate 20\nresolve 12\n"),
                    "ana")
                entries.append(replace(base, points=points,
                                       grade=grade(points)))
            return entries
        self.assertEqual(
            summarize_operator(_entries((90, 70, 50)), "ana").trend,
            "declining")
        self.assertEqual(
            summarize_operator(_entries((80, 80, 80)), "ana").trend,
            "steady")

    def test_summarize_single_run_has_no_trend(self):
        entry = entry_from_result(
            self._drill_result("ack 3\nmitigate 20\nresolve 12\n"), "ana")
        summary = summarize_operator([entry], "ana")
        self.assertEqual(summary.trend, "not enough runs yet")
        self.assertEqual(summary.points_delta, 0)

    def test_summarize_unknown_operator_fails(self):
        entry = entry_from_result(
            self._drill_result("ack 3\nmitigate 20\nresolve 12\n"), "ana")
        with self.assertRaises(ValueError):
            summarize_operator([entry], "ben")

    def test_summarize_all_lists_operators_in_first_run_order(self):
        entries = [
            entry_from_result(
                self._drill_result("ack 3\nmitigate 20\nresolve 12\n"),
                "ana"),
            entry_from_result(
                self._drill_result("ack 3\nmitigate 20\nresolve 12\n"),
                "ben"),
            entry_from_result(
                self._drill_result("ack 3\nmitigate 20\nresolve 12\n"),
                "ana"),
        ]
        summaries = summarize_all(entries)
        self.assertEqual([s.operator for s in summaries], ["ana", "ben"])
        self.assertEqual(summaries[0].runs, 2)
        self.assertEqual(summaries[1].runs, 1)
        overview = render_all_operators(summaries)
        self.assertIn("ana", overview)
        self.assertIn("2 drill(s)", overview)
        self.assertIn("ben", overview)

    def test_cli_drill_with_operator_records_history(self):
        decisions = self._write_decisions(
            "ack 3\nmitigate 20\nresolve 12\n")
        history_path = os.path.join(tempfile.mkdtemp(), "history.json")
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(
                main(["drill", "disk-full", "--input", decisions,
                      "--operator", "ana", "--history-file", history_path,
                      "--json"]), 0)
        # Stdout stays clean JSON; the recording note goes to stderr.
        self.assertEqual(json.loads(out.getvalue())["score"]["points"], 96)
        self.assertIn("recorded drill for operator 'ana'", err.getvalue())
        entries = load_history(history_path)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].operator, "ana")
        self.assertEqual(entries[0].points, 96)

    def test_cli_drill_without_operator_records_nothing(self):
        from unittest import mock
        decisions = self._write_decisions(
            "ack 3\nmitigate 20\nresolve 12\n")
        history_path = os.path.join(tempfile.mkdtemp(), "history.json")
        with mock.patch("incident_lab.cli.DEFAULT_HISTORY_PATH",
                        history_path), \
                redirect_stdout(io.StringIO()), \
                redirect_stderr(io.StringIO()):
            self.assertEqual(
                main(["drill", "disk-full", "--input", decisions]), 0)
        self.assertFalse(os.path.exists(history_path))

    def test_cli_drill_history_file_without_operator_fails(self):
        decisions = self._write_decisions(
            "ack 3\nmitigate 20\nresolve 12\n")
        with redirect_stderr(io.StringIO()):
            self.assertEqual(
                main(["drill", "disk-full", "--input", decisions,
                      "--history-file", "/tmp/history.json"]), 2)

    def test_cli_history_operator_view(self):
        decisions = self._write_decisions(
            "ack 3\nmitigate 20\nresolve 12\n")
        history_path = os.path.join(tempfile.mkdtemp(), "history.json")
        for _ in range(2):
            with redirect_stdout(io.StringIO()), \
                    redirect_stderr(io.StringIO()):
                self.assertEqual(
                    main(["drill", "disk-full", "--input", decisions,
                          "--operator", "ana",
                          "--history-file", history_path]), 0)
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            self.assertEqual(
                main(["history", "--operator", "ana",
                      "--history-file", history_path]), 0)
        self.assertIn("ana (2 drill(s))", out.getvalue())
        self.assertIn("96/100", out.getvalue())
        self.assertIn("trend: steady", out.getvalue())

    def test_cli_history_overview_and_json(self):
        decisions = self._write_decisions(
            "ack 3\nmitigate 20\nresolve 12\n")
        history_path = os.path.join(tempfile.mkdtemp(), "history.json")
        for operator in ("ana", "ben"):
            with redirect_stdout(io.StringIO()), \
                    redirect_stderr(io.StringIO()):
                self.assertEqual(
                    main(["drill", "disk-full", "--input", decisions,
                          "--operator", operator,
                          "--history-file", history_path]), 0)
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            self.assertEqual(
                main(["history", "--history-file", history_path]), 0)
        self.assertIn("ana", out.getvalue())
        self.assertIn("ben", out.getvalue())
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            self.assertEqual(
                main(["history", "--operator", "ana",
                      "--history-file", history_path, "--json"]), 0)
        data = json.loads(out.getvalue())
        self.assertEqual(data["summary"]["operator"], "ana")
        self.assertEqual(len(data["runs"]), 1)

    def test_cli_history_empty_file_reports_no_drills(self):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            self.assertEqual(
                main(["history", "--history-file",
                      os.path.join(tempfile.mkdtemp(), "history.json")]),
                0)
        self.assertIn("no drills recorded yet", out.getvalue())

    def test_cli_history_unknown_operator_fails(self):
        decisions = self._write_decisions(
            "ack 3\nmitigate 20\nresolve 12\n")
        history_path = os.path.join(tempfile.mkdtemp(), "history.json")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(
                main(["drill", "disk-full", "--input", decisions,
                      "--operator", "ana",
                      "--history-file", history_path]), 0)
        with redirect_stderr(io.StringIO()):
            self.assertEqual(
                main(["history", "--operator", "ben",
                      "--history-file", history_path]), 2)


class TestSev1EscalationChain(unittest.TestCase):
    def _run(self, scenario="payments-outage", policy=None, **kwargs):
        if policy is None:
            policy = get_policy("sev1")
        return simulate(get(scenario), policy, **kwargs)

    def _write_run(self, result):
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(result.to_dict(), handle)
        return handle.name

    def test_sev1_policy_chain(self):
        policy = get_policy("sev1")
        self.assertEqual(
            [level.responder.role for level in policy.levels],
            ["on-call", "senior", "incident-commander"])
        self.assertEqual(
            [level.ack_timeout_min for level in policy.levels],
            [3, 5, 10])

    def test_payments_outage_scenario(self):
        scenario = get("payments-outage")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.ack_delay_min, (None, None, 4))
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertGreaterEqual(len(scenario.hints), 1)

    def test_full_run_walks_the_whole_chain(self):
        result = self._run()
        score = result.score
        self.assertEqual(score.escalations, 2)
        # 3m on-call timeout + 5m senior timeout + 4m commander ack.
        self.assertEqual(score.time_to_ack_min, 12)
        self.assertEqual(score.time_to_mitigate_min, 62)
        self.assertEqual(score.time_to_resolve_min, 92)
        self.assertTrue(score.resolved)
        # 100 - 30 (two escalations) - 7 (ack past the 5m grace) -
        # (62-15)//2 = 23 -> 40.
        self.assertEqual(score.points, 40)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 3)
        self.assertEqual([step.outcome for step in chain],
                         ["missed", "missed", "acked"])
        self.assertEqual(
            [step.responder_role for step in chain],
            ["on-call", "senior", "incident-commander"])
        self.assertEqual([step.paged_at_min for step in chain], [0, 3, 8])
        self.assertEqual(chain[2].acked_at_min, 12)
        self.assertEqual(chain[2].ack_late_min, 0)
        self.assertIsNone(chain[0].acked_at_min)
        self.assertIsNone(chain[0].ack_late_min)
        self.assertEqual(
            [step.impact for step in chain],
            list(get("payments-outage").impact_stages))

    def test_impact_grows_on_escalation_events(self):
        result = self._run()
        escalated = [event for event in result.timeline.events
                     if event.kind == "escalated"]
        self.assertEqual(len(escalated), 2)
        self.assertIn("impact now: Checkout down:",
                      escalated[0].detail)
        self.assertIn("impact now: Payments fully down:",
                      escalated[1].detail)

    def test_chain_in_json_and_replay_round_trip(self):
        result = self._run()
        data = result.to_dict()
        self.assertEqual(len(data["escalation_chain"]), 3)
        self.assertEqual(data["escalation_chain"][0]["outcome"],
                         "missed")
        self.assertEqual(data["escalation_chain"][2]["acked_at_min"], 12)
        self.assertEqual(
            data["escalation_chain"][2]["impact"],
            "Payments fully down: checkout and refunds failing, "
            "revenue impact growing")
        path = self._write_run(result)
        loaded = load_result(path)
        self.assertEqual(loaded.escalation_chain,
                         result.escalation_chain)
        self.assertEqual(loaded.to_dict(), data)

    def test_old_run_without_chain_loads_as_empty(self):
        data = self._run().to_dict()
        del data["escalation_chain"]
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(data, handle)
        self.assertEqual(load_result(handle.name).escalation_chain, [])

    def test_bad_chain_in_replay_file_raises(self):
        data = self._run().to_dict()
        data["escalation_chain"] = [{"level": 1, "outcome": "maybe"}]
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(data, handle)
        with self.assertRaises(ValueError):
            load_result(handle.name)

    def test_chain_printed_in_human_output(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "payments-outage", "--policy", "sev1"]), 0)
        out = buf.getvalue()
        self.assertIn("escalation chain:", out)
        self.assertIn("L1 ana (on-call) paged 0m, missed after 3m", out)
        self.assertIn("L3 carla (incident-commander) paged 8m, acked 12m",
                      out)

    def test_scenarios_without_stages_have_empty_impact(self):
        result = simulate(get("disk-full"), DEFAULT_POLICY)
        self.assertEqual(len(result.escalation_chain), 1)
        self.assertEqual(result.escalation_chain[0].outcome, "acked")
        self.assertEqual(result.escalation_chain[0].impact, "")
        self.assertNotIn("impact now:", result.timeline.render())

    def test_unacked_run_records_every_level_missed(self):
        scenario = Scenario(
            name="ghost", service="svc", title="ghost",
            severity="critical", description="",
            ack_delay_min=(None, None, None),
            mitigate_delay_min=10, resolve_delay_min=10,
            impact_stages=("bad", "worse", "worst"))
        result = simulate(scenario, get_policy("sev1"))
        self.assertEqual([step.outcome for step in result.escalation_chain],
                         ["missed"] * 3)
        self.assertEqual([step.impact for step in result.escalation_chain],
                         ["bad", "worse", "worst"])
        self.assertEqual(result.score.points, 0)

    def test_impact_clamps_to_last_stage(self):
        scenario = Scenario(
            name="ghost", service="svc", title="ghost",
            severity="critical", description="",
            ack_delay_min=(None, None, None),
            mitigate_delay_min=10, resolve_delay_min=10,
            impact_stages=("only-stage",))
        result = simulate(scenario, get_policy("sev1"))
        self.assertEqual([step.impact for step in result.escalation_chain],
                         ["only-stage"] * 3)
        # One stage means no growth, so no "impact now" on the events.
        self.assertNotIn("impact now:", result.timeline.render())

    def test_debrief_reports_impact_growth(self):
        debrief = generate_debrief(self._run())
        self.assertIn("Impact grew while the page went unanswered",
                      " ".join(debrief.went_badly))
        self.assertTrue(any("Escalate sooner" in item["action"]
                            for item in debrief.action_items))
        # A clean run reports no impact growth.
        clean = generate_debrief(simulate(get("disk-full"),
                                          DEFAULT_POLICY))
        self.assertNotIn("Impact grew", " ".join(clean.went_badly))

    def test_compare_diffs_chains(self):
        a = self._run()  # sev1: 3/5/10, acked 12m
        b = self._run(policy=DEFAULT_POLICY)  # standard: 5/5/10, acked 14m
        comparison = compare_results(a, b)
        self.assertFalse(comparison.chains_identical)
        self.assertIn("escalation chain:", comparison.render())
        self.assertIn("acked 12m", comparison.render())
        self.assertIn("acked 14m", comparison.render())
        data = comparison.to_dict()
        self.assertEqual(len(data["escalation_chain"]["a"]), 3)
        self.assertFalse(data["escalation_chain"]["identical"])
        # The same run compared with itself has an identical chain.
        same = compare_results(a, a)
        self.assertTrue(same.chains_identical)
        self.assertNotIn("escalation chain:", same.render())

    def test_stats_records_final_impact_and_growth(self):
        sev1 = self._run()
        clean = simulate(get("disk-full"), DEFAULT_POLICY)
        stats = aggregate_stats([sev1, clean])
        self.assertEqual(stats.impact_growth_runs, 1)
        self.assertEqual(
            stats.runs[0]["impact"],
            "Payments fully down: checkout and refunds failing, "
            "revenue impact growing")
        self.assertIsNone(stats.runs[1]["impact"])
        self.assertIn("impact grew while paging: 1 run(s)",
                      stats.render())
        self.assertEqual(stats.to_dict()["impact_growth_runs"], 1)

    def test_what_if_keeps_impact_stages(self):
        original = self._run()
        outcome = what_if(original, ack_timeout=5)
        replayed = outcome.replayed
        self.assertEqual(
            [step.impact for step in replayed.escalation_chain],
            [step.impact for step in original.escalation_chain])
        self.assertEqual(
            [step.outcome for step in replayed.escalation_chain],
            [step.outcome for step in original.escalation_chain])
        # The wider timeouts move the ack later (5+5+4=14m), but the
        # impact growth is the same.
        self.assertEqual(replayed.score.time_to_ack_min, 14)
        self.assertEqual(
            replayed.escalation_chain[2].impact,
            "Payments fully down: checkout and refunds failing, "
            "revenue impact growing")

    def test_drill_records_the_chain(self):
        decisions = io.StringIO(
            "wait\nwait\nack 4\nmitigate 50\nresolve 30\n")
        result = run_drill(get("payments-outage"), get_policy("sev1"),
                           input_stream=decisions,
                           prompt_stream=io.StringIO())
        self.assertEqual([step.outcome for step in result.escalation_chain],
                         ["missed", "missed", "acked"])
        self.assertEqual(result.score.points, 40)
        self.assertEqual(
            [step.impact for step in result.escalation_chain],
            list(get("payments-outage").impact_stages))

    def test_drill_quit_before_decision_records_no_step(self):
        decisions = io.StringIO("quit\n")
        result = run_drill(get("payments-outage"), get_policy("sev1"),
                           input_stream=decisions,
                           prompt_stream=io.StringIO())
        self.assertEqual(result.escalation_chain, [])

    def test_template_round_trips_impact_stages(self):
        data = scenario_to_dict(get("payments-outage"))
        self.assertEqual(data["impact_stages"],
                         list(get("payments-outage").impact_stages))
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump({"scenarios": {"payments-outage": data}}, handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["payments-outage"].impact_stages,
                         get("payments-outage").impact_stages)

    def test_scenario_file_rejects_bad_impact_stages(self):
        base = scenario_to_dict(get("payments-outage"))
        for bad in ("not-a-list", ["", "ok"], [3]):
            data = dict(base, impact_stages=bad)
            handle = tempfile.NamedTemporaryFile(
                "w", suffix=".json", delete=False, encoding="utf-8")
            with handle:
                json.dump({"scenarios": {"bad": data}}, handle)
            with self.assertRaises(ValueError):
                load_scenario_file(handle.name)

    def test_named_timeout_override_by_sev1_role(self):
        # --ack-timeouts on-call=5 names the sev1 role.
        policy = parse_ack_timeout_overrides(["on-call=5"],
                                             get_policy("sev1"))
        self.assertEqual([level.ack_timeout_min for level in policy.levels],
                         [5, 5, 10])


class TestSsoOutageScenario(unittest.TestCase):
    """sso-outage: the first built-in scenario nobody acks.

    The pages go to a stale on-call rotation, so every level misses
    and the incident ends unacked with a score of 0 — the library's
    only built-in run of the unacked path.
    """

    def test_sso_outage_scenario(self):
        scenario = get("sso-outage")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "identity-sso")
        self.assertEqual(scenario.ack_delay_min, (None, None, None))
        self.assertEqual(scenario.slo_percent, 99.95)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertGreaterEqual(len(scenario.hints), 1)

    def test_unacked_run_walks_the_whole_chain_and_scores_zero(self):
        result = simulate(get("sso-outage"), DEFAULT_POLICY)
        score = result.score
        self.assertIsNone(score.time_to_ack_min)
        self.assertIsNone(score.time_to_mitigate_min)
        self.assertIsNone(score.time_to_resolve_min)
        self.assertFalse(score.resolved)
        self.assertEqual(score.points, 0)
        # Two escalations: primary -> secondary -> manager, then the
        # manager's miss ends the incident unacked.
        self.assertEqual(score.escalations, 2)
        self.assertIsNone(score.downtime_min)
        self.assertIsNone(score.error_budget_burn_pct)
        self.assertIn("unacked", result.timeline.kinds())
        chain = result.escalation_chain
        self.assertEqual(len(chain), 3)
        self.assertEqual([step.outcome for step in chain],
                         ["missed", "missed", "missed"])
        # Standard timeouts 5m, 5m, 10m: paged at 0m, 5m, 10m.
        self.assertEqual([step.paged_at_min for step in chain], [0, 5, 10])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("sso-outage").impact_stages))

    def test_impact_grows_on_escalation_events(self):
        result = simulate(get("sso-outage"), DEFAULT_POLICY)
        escalated = [event for event in result.timeline.events
                     if event.kind == "escalated"]
        self.assertEqual(len(escalated), 2)
        self.assertIn("impact now: Logins down:", escalated[0].detail)
        self.assertIn("impact now: Sessions expiring:", escalated[1].detail)

    def test_debrief_of_unacked_run_adds_fallback_page_action(self):
        result = simulate(get("sso-outage"), DEFAULT_POLICY)
        text = generate_debrief(result).render()
        self.assertIn("nobody acked", text)
        self.assertIn("fallback", text)
        for name in ("ana", "ben", "carla"):
            self.assertIn(name, text)

    def test_template_round_trips_sso_outage(self):
        data = scenario_to_dict(get("sso-outage"))
        self.assertEqual(data["ack_delay_min"], [None, None, None])
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump({"scenarios": {"sso-outage": data}}, handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["sso-outage"], get("sso-outage"))

    def test_cli_runs_sso_outage(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["run", "sso-outage"]), 0)
        out = buf.getvalue()
        self.assertIn("unacked", out)
        self.assertIn("0/100", out)


class TestConfigPushScenario(unittest.TestCase):
    """config-push: a bad config push, not a code deploy.

    The primary misses the page and the secondary acks 3m late, so
    this is the library's first built-in run that exercises a miss
    and a late ack together — the impact grows while the page goes
    unanswered, and the late ack keeps only 40% of the score.
    """

    def test_config_push_scenario(self):
        scenario = get("config-push")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "edge-config")
        self.assertEqual(scenario.ack_delay_min, (None, 8, None))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 2, "us-west": 4, "eu-west": 7})
        self.assertEqual(scenario.verify_delay_min_total(), 13)
        self.assertEqual(len(scenario.impact_stages), 2)
        self.assertGreaterEqual(len(scenario.hints), 1)

    def test_verified_per_region_costs_config_push(self):
        result = simulate(get("config-push"), DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(result.score.verify_delay_min, 13)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 2, "us-west": 4, "eu-west": 7})
        # The secondary acks at 13m, so the checks land at 15m,
        # 19m and 26m: the 7m eu-west check is what pushes
        # mitigation to 56m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(15, "us-east"), (19, "us-west"), (26, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (2m)",
             "fix confirmed in us-west (4m)",
             "fix confirmed in eu-west (7m)"])
        self.assertEqual(score.time_to_mitigate_min, 56)
        self.assertEqual(score.time_to_resolve_min, 76)
        # 100 - 15 (one escalation) - 8 (13m to ack past the 5m
        # grace) - 20 (56m to mitigate past the 15m grace, halved)
        # = 57, scaled by the 40% late-ack credit: round(57 * 0.4)
        # = 23 — one point below the 24 the 3m-default costs scored.
        self.assertEqual(score.points, 23)
        self.assertEqual(score.downtime_min, 56)
        self.assertEqual(score.error_budget_burn_pct, 129.6)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 2m, us-west 4m, eu-west 7m, +13m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 2, "us-west": 4, "eu-west": 7})

    def test_what_if_turning_verification_on_costs_two_points(self):
        base = simulate(get("config-push"), DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 23)
        self.assertEqual(outcome.points_delta, -2)

    def test_drill_matches_run_with_per_region_costs(self):
        drill = run_drill(
            get("config-push"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "wait\nack 8\nmitigate 30\nresolve 20\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("config-push"), DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 23)

    def test_shift_with_per_region_costs(self):
        shift = simulate_shift(
            [get("config-push")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual([run.score.points for run in shift.runs], [23])
        self.assertEqual(shift.total_burn_pct, 129.6)

    def test_cli_run_shows_per_region_breakdown(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "config-push",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     13m "
            "(us-east 2m, us-west 4m, eu-west 7m)", out)
        self.assertIn("23/100", out)

    def test_miss_then_late_ack_scores_with_partial_credit(self):
        result = simulate(get("config-push"), DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary misses at 5m and
        # the secondary acks 8m after being paged, at 13m — 3m late.
        self.assertEqual(score.time_to_ack_min, 13)
        self.assertEqual(score.time_to_mitigate_min, 43)
        self.assertEqual(score.time_to_resolve_min, 63)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 1)
        self.assertEqual(score.ack_late_min, 3)
        self.assertAlmostEqual(score.ack_credit, 0.4)
        # 100 - 15 (one escalation) - 8 (13m to ack past the 5m
        # grace) - 14 (43m to mitigate past the 15m grace, halved)
        # = 63, scaled by the 40% late-ack credit.
        self.assertEqual(score.points, 25)
        # Downtime 43m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 43)
        self.assertEqual(score.error_budget_burn_pct, 99.5)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 2)
        self.assertEqual([step.outcome for step in chain],
                         ["missed", "acked"])
        self.assertEqual([step.paged_at_min for step in chain], [0, 5])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("config-push").impact_stages))

    def test_impact_grows_on_escalation_event(self):
        result = simulate(get("config-push"), DEFAULT_POLICY)
        escalated = [event for event in result.timeline.events
                     if event.kind == "escalated"]
        self.assertEqual(len(escalated), 1)
        self.assertIn("impact now: Checkout down in all regions:",
                      escalated[0].detail)

    def test_debrief_of_late_ack_names_the_lateness_and_credit(self):
        result = simulate(get("config-push"), DEFAULT_POLICY)
        text = generate_debrief(result).render()
        self.assertIn("3m late", text)
        self.assertIn("40%", text)
        self.assertIn("ben", text)

    def test_template_round_trips_config_push(self):
        data = scenario_to_dict(get("config-push"))
        self.assertEqual(data["ack_delay_min"], [None, 8, None])
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump({"scenarios": {"config-push": data}}, handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["config-push"], get("config-push"))

    def test_cli_runs_config_push(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["run", "config-push"]), 0)
        out = buf.getvalue()
        self.assertIn("late by 3m", out)
        self.assertIn("25/100", out)


class TestDiskFullPerRegionCosts(unittest.TestCase):
    """disk-full: per-region verification costs for the reclaimed
    volume.

    The storage team confirms the freed space in every region
    before the incident is declared mitigated, and the check is
    slowest where the fleet is largest — 3m in us-east, 5m in
    us-west and 9m in eu-west — so the verified run costs 8m
    more than the 3m default and scores 88/100 where the
    default-cost run scored 92.
    """

    def test_disk_full_scenario(self):
        scenario = get("disk-full")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "payments-db")
        self.assertEqual(scenario.ack_delay_min, (3, None, None))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 5, "eu-west": 9})
        self.assertEqual(scenario.verify_delay_min_total(), 17)
        self.assertGreaterEqual(len(scenario.hints), 1)

    def test_verified_per_region_costs_disk_full(self):
        result = simulate(get("disk-full"), DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(result.score.verify_delay_min, 17)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 5, "eu-west": 9})
        # The primary acks at 3m, so the checks land at 6m, 11m
        # and 20m: the 9m eu-west check is what pushes mitigation
        # to 40m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(6, "us-east"), (11, "us-west"), (20, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (3m)",
             "fix confirmed in us-west (5m)",
             "fix confirmed in eu-west (9m)"])
        self.assertEqual(score.time_to_mitigate_min, 40)
        self.assertEqual(score.time_to_resolve_min, 52)
        # 100 - 12 (40m to mitigate past the 15m grace, halved)
        # = 88 — four points below the 92 the 3m-default costs
        # scored.
        self.assertEqual(score.points, 88)
        self.assertEqual(score.downtime_min, 40)
        self.assertEqual(score.error_budget_burn_pct, 92.6)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 3m, us-west 5m, eu-west 9m, +17m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 3, "us-west": 5, "eu-west": 9})

    def test_what_if_turning_verification_on_costs_eight_points(self):
        base = simulate(get("disk-full"), DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 88)
        self.assertEqual(outcome.points_delta, -8)

    def test_drill_matches_run_with_per_region_costs(self):
        drill = run_drill(
            get("disk-full"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 20\nresolve 12\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("disk-full"), DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 88)

    def test_shift_with_per_region_costs(self):
        shift = simulate_shift(
            [get("disk-full")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual([run.score.points for run in shift.runs], [88])
        self.assertEqual(shift.total_burn_pct, 92.6)

    def test_cli_run_shows_per_region_breakdown(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "disk-full",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     17m "
            "(us-east 3m, us-west 5m, eu-west 9m)", out)
        self.assertIn("88/100", out)


class TestDbFailoverScenario(unittest.TestCase):
    """db-failover: the primary database fails over to a replica.

    The primary and the secondary both miss the page and the manager
    acks 2m late, so this is the library's first built-in run that
    exercises two misses and a late ack together — the impact grows
    across all three stages while the page goes unanswered, and the
    late ack keeps 80% of the score.
    """

    def test_db_failover_scenario(self):
        scenario = get("db-failover")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "orders-db")
        self.assertEqual(scenario.ack_delay_min, (None, None, 12))
        self.assertEqual(scenario.slo_percent, 99.95)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertGreaterEqual(len(scenario.hints), 1)

    def test_two_misses_then_late_ack_scores_with_partial_credit(self):
        result = simulate(get("db-failover"), DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary misses at 5m,
        # the secondary misses at 10m and the manager acks 12m after
        # being paged, at 22m — 2m late.
        self.assertEqual(score.time_to_ack_min, 22)
        self.assertEqual(score.time_to_mitigate_min, 62)
        self.assertEqual(score.time_to_resolve_min, 87)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 2)
        self.assertEqual(score.ack_late_min, 2)
        self.assertAlmostEqual(score.ack_credit, 0.8)
        # 100 - 30 (two escalations) - 17 (22m to ack past the 5m
        # grace) - 23 (62m to mitigate past the 15m grace, halved)
        # = 30, scaled by the 80% late-ack credit.
        self.assertEqual(score.points, 24)
        # Downtime 62m against a 99.95% budget of 21.6m.
        self.assertEqual(score.downtime_min, 62)
        self.assertEqual(score.error_budget_burn_pct, 287.0)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 3)
        self.assertEqual([step.outcome for step in chain],
                         ["missed", "missed", "acked"])
        self.assertEqual([step.paged_at_min for step in chain], [0, 5, 10])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("db-failover").impact_stages))

    def test_impact_grows_on_each_escalation_event(self):
        result = simulate(get("db-failover"), DEFAULT_POLICY)
        escalated = [event for event in result.timeline.events
                     if event.kind == "escalated"]
        self.assertEqual(len(escalated), 2)
        self.assertIn("impact now: Orders failing: replica promotion "
                      "started, cache expiring", escalated[0].detail)
        self.assertIn("impact now: Failover in progress: replica "
                      "catching up, reads degrading as the cache "
                      "drains", escalated[1].detail)

    def test_debrief_of_late_ack_names_the_lateness_and_credit(self):
        result = simulate(get("db-failover"), DEFAULT_POLICY)
        text = generate_debrief(result).render()
        self.assertIn("2m late", text)
        self.assertIn("80%", text)
        self.assertIn("carla", text)

    def test_template_round_trips_db_failover(self):
        data = scenario_to_dict(get("db-failover"))
        self.assertEqual(data["ack_delay_min"], [None, None, 12])
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump({"scenarios": {"db-failover": data}}, handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["db-failover"], get("db-failover"))

    def test_cli_runs_db_failover(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["run", "db-failover"]), 0)
        out = buf.getvalue()
        self.assertIn("late by 2m", out)
        self.assertIn("24/100", out)


class TestDbFailoverPerRegionCosts(unittest.TestCase):
    """db-failover: per-region verification costs for the failover.

    The storage team confirms the reclaimed volume in every region
    before the incident is declared mitigated, and the check is
    slowest where the fleet is largest — 3m in us-east, 5m in
    us-west and 9m in eu-west — so the verified run costs 8m
    more than the 3m default and scores 17/100 where the
    default-cost run scored 20.
    """

    def test_db_failover_scenario(self):
        scenario = get("db-failover")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "orders-db")
        self.assertEqual(scenario.ack_delay_min, (None, None, 12))
        self.assertEqual(scenario.slo_percent, 99.95)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 5, "eu-west": 9})
        self.assertEqual(scenario.verify_delay_min_total(), 17)
        self.assertGreaterEqual(len(scenario.hints), 1)

    def test_verified_per_region_costs_db_failover(self):
        result = simulate(get("db-failover"), DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(result.score.verify_delay_min, 17)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 5, "eu-west": 9})
        # The manager acks at 22m, so the checks land at 25m, 30m
        # and 39m: the 9m eu-west check is what pushes mitigation
        # to 79m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(25, "us-east"), (30, "us-west"), (39, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (3m)",
             "fix confirmed in us-west (5m)",
             "fix confirmed in eu-west (9m)"])
        self.assertEqual(score.time_to_mitigate_min, 79)
        self.assertEqual(score.time_to_resolve_min, 104)
        # 100 - 30 (two escalations) - 17 (22m to ack past the 5m
        # grace) - 32 (79m to mitigate past the 15m grace, halved)
        # = 21, scaled by the 80% late-ack credit — three points
        # below the 20 the 3m-default costs scored.
        self.assertEqual(score.points, 17)
        self.assertEqual(score.downtime_min, 79)
        self.assertEqual(score.error_budget_burn_pct, 365.7)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 3m, us-west 5m, eu-west 9m, +17m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 3, "us-west": 5, "eu-west": 9})

    def test_what_if_turning_verification_on_costs_seven_points(self):
        base = simulate(get("db-failover"), DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 17)
        self.assertEqual(outcome.points_delta, -7)

    def test_drill_matches_run_with_per_region_costs(self):
        drill = run_drill(
            get("db-failover"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "wait\nwait\nack 12\nmitigate 40\nresolve 25\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("db-failover"), DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 17)

    def test_shift_with_per_region_costs(self):
        shift = simulate_shift(
            [get("db-failover")], DEFAULT_POLICY,
            slo_percent=99.95, purge_verification="per-region")
        self.assertEqual([run.score.points for run in shift.runs], [17])
        self.assertEqual(shift.total_burn_pct, 365.7)

    def test_cli_run_shows_per_region_breakdown(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "db-failover",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     17m "
            "(us-east 3m, us-west 5m, eu-west 9m)", out)
        self.assertIn("17/100", out)


class TestPaymentsOutagePerRegionCosts(unittest.TestCase):
    """payments-outage: per-region verification costs for the failover.

    A test payment must clear in every region before the failover
    counts, and the check is slowest where the standby cluster
    has to re-authenticate before it can take a test charge —
    4m in us-east, 7m in us-west and 11m in eu-west — so the
    verified run costs 13m more than the 3m default and scores
    26/100 where the default-cost run scored 32.
    """

    def test_payments_outage_scenario(self):
        scenario = get("payments-outage")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "payments-api")
        self.assertEqual(scenario.ack_delay_min, (None, None, 4))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 7, "eu-west": 11})
        self.assertEqual(scenario.verify_delay_min_total(), 22)
        self.assertGreaterEqual(len(scenario.hints), 1)

    def test_verified_per_region_costs_payments_outage(self):
        result = simulate(get("payments-outage"), DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(result.score.verify_delay_min, 22)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 7, "eu-west": 11})
        # The incident commander acks at 14m, so the checks land
        # at 18m, 25m and 36m: the 11m eu-west check is what
        # pushes mitigation to 86m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(18, "us-east"), (25, "us-west"), (36, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (4m)",
             "fix confirmed in us-west (7m)",
             "fix confirmed in eu-west (11m)"])
        self.assertEqual(score.time_to_mitigate_min, 86)
        self.assertEqual(score.time_to_resolve_min, 116)
        # 100 - 30 (two escalations) - 9 (14m to ack past the 5m
        # grace) - 35 (86m to mitigate past the 15m grace, halved)
        # = 26, six points below the 32 the 3m-default costs
        # scored.
        self.assertEqual(score.points, 26)
        self.assertEqual(score.downtime_min, 86)
        self.assertEqual(score.error_budget_burn_pct, 199.1)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 4m, us-west 7m, eu-west 11m, +22m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 4, "us-west": 7, "eu-west": 11})

    def test_what_if_turning_verification_on_costs_eleven_points(self):
        base = simulate(get("payments-outage"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 26)
        self.assertEqual(outcome.points_delta, -11)

    def test_drill_matches_run_with_per_region_costs(self):
        drill = run_drill(
            get("payments-outage"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "wait\nwait\nack 4\nmitigate 50\nresolve 30\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("payments-outage"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 26)

    def test_shift_with_per_region_costs(self):
        shift = simulate_shift(
            [get("payments-outage")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual([run.score.points for run in shift.runs], [26])
        self.assertEqual(shift.total_burn_pct, 199.1)

    def test_cli_run_shows_per_region_breakdown(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "payments-outage",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     22m "
            "(us-east 4m, us-west 7m, eu-west 11m)", out)
        self.assertIn("26/100", out)


class TestLatencySpikePerRegionCosts(unittest.TestCase):
    """latency-spike: per-region verification costs for the fix.

    A canary checkout must complete inside the p99 threshold in
    every region before the incident counts as mitigated, and the
    check is slowest where the slow downstream dependency takes
    longest to drain its backlog — 3m in us-east, 6m in us-west
    and 10m in eu-west — so the verified run costs 10m more than
    the 3m default and scores 57/100 where the default-cost run
    scored 62.
    """

    def test_latency_spike_scenario(self):
        scenario = get("latency-spike")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "checkout-api")
        self.assertEqual(scenario.ack_delay_min, (None, 4, None))
        self.assertEqual(scenario.slo_percent, 99.95)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 6, "eu-west": 10})
        self.assertEqual(scenario.verify_delay_min_total(), 19)
        self.assertGreaterEqual(len(scenario.hints), 1)

    def test_verified_per_region_costs_latency_spike(self):
        result = simulate(get("latency-spike"), DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(result.score.verify_delay_min, 19)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 6, "eu-west": 10})
        # The secondary acks at 9m, so the checks land at 12m,
        # 18m and 28m: the 10m eu-west check is what pushes
        # mitigation to 63m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(12, "us-east"), (18, "us-west"), (28, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (3m)",
             "fix confirmed in us-west (6m)",
             "fix confirmed in eu-west (10m)"])
        self.assertEqual(score.time_to_mitigate_min, 63)
        self.assertEqual(score.time_to_resolve_min, 83)
        # 100 - 15 (one escalation) - 4 (9m to ack past the 5m
        # grace) - 24 (63m to mitigate past the 15m grace, halved)
        # = 57, five points below the 62 the 3m-default costs
        # scored.
        self.assertEqual(score.points, 57)
        self.assertEqual(score.downtime_min, 63)
        self.assertEqual(score.error_budget_burn_pct, 291.7)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 3m, us-west 6m, eu-west 10m, +19m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 3, "us-west": 6, "eu-west": 10})

    def test_what_if_turning_verification_on_costs_ten_points(self):
        base = simulate(get("latency-spike"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 57)
        self.assertEqual(outcome.points_delta, -10)

    def test_drill_matches_run_with_per_region_costs(self):
        drill = run_drill(
            get("latency-spike"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "wait\nack 4\nmitigate 35\nresolve 20\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("latency-spike"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 57)

    def test_shift_with_per_region_costs(self):
        shift = simulate_shift(
            [get("latency-spike")], DEFAULT_POLICY,
            slo_percent=99.95, purge_verification="per-region")
        self.assertEqual([run.score.points for run in shift.runs], [57])
        self.assertEqual(shift.total_burn_pct, 291.7)

    def test_cli_run_shows_per_region_breakdown(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "latency-spike",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     19m "
            "(us-east 3m, us-west 6m, eu-west 10m)", out)
        self.assertIn("57/100", out)


class TestCertExpiryPerRegionCosts(unittest.TestCase):
    """cert-expiry: per-region verification costs for the renewal.

    The renewed certificate must actually be serving in every
    region before the incident counts as mitigated, and the check
    is slowest where the edge PoPs hold the old cert longest —
    2m in us-east, 4m in us-west and 7m in eu-west — so the
    verified run costs 4m more than the 3m default and scores
    96/100 where the default-cost run scored 98.
    """

    def test_cert_expiry_scenario(self):
        scenario = get("cert-expiry")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "edge-tls")
        self.assertEqual(scenario.ack_delay_min, (2, None, None))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 2, "us-west": 4, "eu-west": 7})
        self.assertEqual(scenario.verify_delay_min_total(), 13)
        self.assertGreaterEqual(len(scenario.hints), 1)

    def test_verified_per_region_costs_cert_expiry(self):
        result = simulate(get("cert-expiry"), DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(result.score.verify_delay_min, 13)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 2, "us-west": 4, "eu-west": 7})
        # The primary acks at 2m, so the checks land at 4m, 8m
        # and 15m: the 7m eu-west check is what pushes
        # mitigation to 23m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(4, "us-east"), (8, "us-west"), (15, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (2m)",
             "fix confirmed in us-west (4m)",
             "fix confirmed in eu-west (7m)"])
        self.assertEqual(score.time_to_mitigate_min, 23)
        self.assertEqual(score.time_to_resolve_min, 28)
        # 100 - 0 (no escalations, ack on time) - 4 (23m to
        # mitigate past the 15m grace, halved) = 96, two points
        # below the 98 the 3m-default costs scored.
        self.assertEqual(score.points, 96)
        self.assertEqual(score.downtime_min, 23)
        self.assertEqual(score.error_budget_burn_pct, 53.2)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 2m, us-west 4m, eu-west 7m, +13m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 2, "us-west": 4, "eu-west": 7})

    def test_what_if_turning_verification_on_costs_four_points(self):
        base = simulate(get("cert-expiry"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 96)
        self.assertEqual(outcome.points_delta, -4)

    def test_drill_matches_run_with_per_region_costs(self):
        drill = run_drill(
            get("cert-expiry"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 2\nmitigate 8\nresolve 5\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("cert-expiry"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 96)

    def test_shift_with_per_region_costs(self):
        shift = simulate_shift(
            [get("cert-expiry")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual([run.score.points for run in shift.runs], [96])
        self.assertEqual(shift.total_burn_pct, 53.2)

    def test_cli_run_shows_per_region_breakdown(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "cert-expiry",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     13m "
            "(us-east 2m, us-west 4m, eu-west 7m)", out)
        self.assertIn("96/100", out)


class TestDeployRegressionPerRegionCosts(unittest.TestCase):
    """deploy-regression: per-region verification costs for the rollback.

    The rolled-back version must actually be serving in every region
    before the incident counts as mitigated, and the check is slowest
    where the search nodes hold the bad version longest — 3m in
    us-east, 5m in us-west and 8m in eu-west — so the verified run
    costs 7m more than the 3m default and scores 28/100 where the
    default-cost run scored 32.
    """

    def test_deploy_regression_scenario(self):
        scenario = get("deploy-regression")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "search-api")
        self.assertEqual(scenario.ack_delay_min, (None, None, 6))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 5, "eu-west": 8})
        self.assertEqual(scenario.verify_delay_min_total(), 16)
        self.assertGreaterEqual(len(scenario.hints), 1)

    def test_verified_per_region_costs_deploy_regression(self):
        result = simulate(get("deploy-regression"), DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(result.score.verify_delay_min, 16)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 5, "eu-west": 8})
        # The manager acks at 16m, so the checks land at 19m, 24m
        # and 32m: the 8m eu-west check is what pushes
        # mitigation to 77m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(19, "us-east"), (24, "us-west"), (32, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (3m)",
             "fix confirmed in us-west (5m)",
             "fix confirmed in eu-west (8m)"])
        self.assertEqual(score.time_to_mitigate_min, 77)
        self.assertEqual(score.time_to_resolve_min, 107)
        # 100 - 30 (two escalations) - 11 (16m to ack past the 5m
        # grace) - 31 (77m to mitigate past the 15m grace, halved)
        # = 28, four points below the 32 the 3m-default costs
        # scored.
        self.assertEqual(score.points, 28)
        self.assertEqual(score.downtime_min, 77)
        self.assertEqual(score.error_budget_burn_pct, 178.2)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 3m, us-west 5m, eu-west 8m, +16m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 3, "us-west": 5, "eu-west": 8})

    def test_what_if_turning_verification_on_costs_eight_points(self):
        base = simulate(get("deploy-regression"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 28)
        self.assertEqual(outcome.points_delta, -8)

    def test_drill_matches_run_with_per_region_costs(self):
        drill = run_drill(
            get("deploy-regression"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "wait\nwait\nack 6\nmitigate 45\nresolve 30\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("deploy-regression"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 28)

    def test_shift_with_per_region_costs(self):
        shift = simulate_shift(
            [get("deploy-regression")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual([run.score.points for run in shift.runs], [28])
        self.assertEqual(shift.total_burn_pct, 178.2)

    def test_cli_run_shows_per_region_breakdown(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "deploy-regression",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     16m "
            "(us-east 3m, us-west 5m, eu-west 8m)", out)
        self.assertIn("28/100", out)


class TestQueueBacklogPerRegionCosts(unittest.TestCase):
    """queue-backlog: per-region verification costs for the drain.

    The scaled-up consumers must actually be draining the backlog
    in every region before the incident counts as mitigated, and
    the check is slowest where the downstream is slowest and the
    backlog deepest — 3m in us-east, 6m in us-west and 9m in
    eu-west — so the verified run costs 9m more than the 3m
    default and scores 84/100 where the default-cost run scored
    89.
    """

    def test_queue_backlog_scenario(self):
        scenario = get("queue-backlog")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "orders-queue")
        self.assertEqual(scenario.ack_delay_min, (4, None, None))
        self.assertEqual(scenario.slo_percent, 99.5)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 6, "eu-west": 9})
        self.assertEqual(scenario.verify_delay_min_total(), 18)
        self.assertGreaterEqual(len(scenario.hints), 1)

    def test_verified_per_region_costs_queue_backlog(self):
        result = simulate(get("queue-backlog"), DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(result.score.verify_delay_min, 18)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 6, "eu-west": 9})
        # The primary acks at 4m, so the checks land at 7m, 13m
        # and 22m: the 9m eu-west check is what pushes
        # mitigation to 47m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(7, "us-east"), (13, "us-west"), (22, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (3m)",
             "fix confirmed in us-west (6m)",
             "fix confirmed in eu-west (9m)"])
        self.assertEqual(score.time_to_mitigate_min, 47)
        self.assertEqual(score.time_to_resolve_min, 62)
        # 100 - 0 (no escalations, ack on time) - 16 (47m to
        # mitigate past the 15m grace, halved) = 84, five points
        # below the 89 the 3m-default costs scored.
        self.assertEqual(score.points, 84)
        self.assertEqual(score.downtime_min, 47)
        self.assertEqual(score.error_budget_burn_pct, 21.8)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 3m, us-west 6m, eu-west 9m, +18m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 3, "us-west": 6, "eu-west": 9})

    def test_what_if_turning_verification_on_costs_nine_points(self):
        base = simulate(get("queue-backlog"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 84)
        self.assertEqual(outcome.points_delta, -9)

    def test_drill_matches_run_with_per_region_costs(self):
        drill = run_drill(
            get("queue-backlog"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 25\nresolve 15\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("queue-backlog"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 84)

    def test_shift_with_per_region_costs(self):
        shift = simulate_shift(
            [get("queue-backlog")], DEFAULT_POLICY,
            slo_percent=99.5, purge_verification="per-region")
        self.assertEqual([run.score.points for run in shift.runs], [84])
        self.assertEqual(shift.total_burn_pct, 21.8)

    def test_cli_run_shows_per_region_breakdown(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "queue-backlog",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     18m "
            "(us-east 3m, us-west 6m, eu-west 9m)", out)
        self.assertIn("84/100", out)


class TestSsoOutagePerRegionCosts(unittest.TestCase):
    """sso-outage: per-region verification costs for the failover.

    The failover to the backup identity provider is only real once
    a test login clears in every region, and the check is slowest
    where sessions must re-validate against the EU directory — 3m
    in us-east, 5m in us-west and 8m in eu-west — so the verified
    drill costs 7m more than the 3m default and scores 84/100
    where the default-cost drill scored 87. A `run` never reaches
    the checks: nobody acks, so the incident ends unacked at 0
    with no verification recorded — the costs are exercised
    through a drill, where the operator acks and mitigates.
    """

    def test_sso_outage_scenario(self):
        scenario = get("sso-outage")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "identity-sso")
        self.assertEqual(scenario.ack_delay_min, (None, None, None))
        self.assertEqual(scenario.slo_percent, 99.95)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 5, "eu-west": 8})
        self.assertEqual(scenario.verify_delay_min_total(), 16)
        self.assertGreaterEqual(len(scenario.hints), 1)

    def test_run_still_ends_unacked_with_verification_on(self):
        # The flag is accepted now that the scenario has regions,
        # but the run never reaches the checks: nobody acks, so
        # the incident ends unacked at 0 with no verification time.
        result = simulate(get("sso-outage"), DEFAULT_POLICY,
                          purge_verification="per-region")
        self.assertEqual(result.purge_verification, "per-region")
        self.assertEqual(result.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 5, "eu-west": 8})
        self.assertEqual(result.score.verify_delay_min, 0)
        self.assertEqual(result.score.points, 0)
        self.assertIsNone(result.score.time_to_mitigate_min)
        self.assertEqual(
            [event for event in result.timeline.events
             if event.kind == "verified"], [])

    def test_verified_drill_costs_sso_outage(self):
        drill = run_drill(
            get("sso-outage"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 2\nmitigate 30\nresolve 20\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        score = drill.score
        self.assertEqual(drill.score.verify_delay_min, 16)
        self.assertEqual(drill.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 5, "eu-west": 8})
        # The primary acks at 2m, so the checks land at 5m, 10m
        # and 18m: the 8m eu-west check is what pushes
        # mitigation to 48m.
        verified = [event for event in drill.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(5, "us-east"), (10, "us-west"), (18, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (3m)",
             "fix confirmed in us-west (5m)",
             "fix confirmed in eu-west (8m)"])
        self.assertEqual(score.time_to_mitigate_min, 48)
        self.assertEqual(score.time_to_resolve_min, 68)
        # 100 - 16 (48m to mitigate past the 15m grace, halved)
        # = 84, three points below the 87 the 3m-default costs
        # scored.
        self.assertEqual(score.points, 84)
        self.assertEqual(score.downtime_min, 48)
        self.assertEqual(score.error_budget_burn_pct, 222.2)
        debrief = generate_debrief(drill)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 3m, us-west 5m, eu-west 8m, +16m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 3, "us-west": 5, "eu-west": 8})

    def test_default_cost_drill_scores_higher(self):
        default = replace(get("sso-outage"),
                          verify_delay_min_by_region={})
        drill = run_drill(
            default, DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 2\nmitigate 30\nresolve 20\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        # The 3m default in every region: checks at 5m, 8m and
        # 11m for a 9m total, mitigation at 41m.
        self.assertEqual(drill.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in drill.timeline.events
             if event.kind == "verified"],
            [(5, "us-east"), (8, "us-west"), (11, "eu-west")])
        self.assertEqual(drill.score.time_to_mitigate_min, 41)
        self.assertEqual(drill.score.time_to_resolve_min, 61)
        self.assertEqual(drill.score.points, 87)
        self.assertEqual(drill.score.error_budget_burn_pct, 189.8)

    def test_what_if_turning_verification_off_on_drill(self):
        drill = run_drill(
            get("sso-outage"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 2\nmitigate 30\nresolve 20\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        outcome = what_if(drill, purge_verification="off")
        self.assertEqual(outcome.replayed.score.points, 92)
        self.assertEqual(outcome.points_delta, 8)
        self.assertEqual(outcome.replayed.score.verify_delay_min, 0)
        self.assertEqual(outcome.replayed.score.time_to_mitigate_min, 32)

    def test_cli_drill_shows_per_region_breakdown(self):
        from unittest import mock
        out = io.StringIO()
        with mock.patch.object(
                sys, "stdin",
                io.StringIO("ack 2\nmitigate 30\nresolve 20\n")), \
                redirect_stdout(out), redirect_stderr(io.StringIO()):
            self.assertEqual(main([
                "drill", "sso-outage",
                "--verify-purge", "per-region"]), 0)
        out = out.getvalue()
        self.assertIn(
            "verify delay:     16m "
            "(us-east 3m, us-west 5m, eu-west 8m)", out)
        self.assertIn("84/100", out)

    def test_cli_run_verification_accepted_but_unacked(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "sso-outage",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "purge verification: per-region (3 regions, +0m)", out)
        self.assertIn("unacked", out)
        self.assertIn("0/100", out)


class TestNetworkPartitionPerRegionCosts(unittest.TestCase):
    """network-partition: per-region verification costs for the failover.

    A test checkout must complete in every region before the
    failover counts, and the check is slowest where the partition
    spans the most AZs — 2m in us-east, where traffic already
    routes, 6m in us-west, across the healed link, and 9m in
    eu-west — so the verified run costs 8m more than the 3m
    default and scores 25/100 where the default-cost run scored
    29.
    """

    def test_network_partition_scenario(self):
        scenario = get("network-partition")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "checkout-mesh")
        self.assertEqual(scenario.ack_delay_min, (None, None, 8))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 2, "us-west": 6, "eu-west": 9})
        self.assertEqual(scenario.verify_delay_min_total(), 17)
        self.assertGreaterEqual(len(scenario.hints), 1)

    def test_verified_per_region_costs_network_partition(self):
        result = simulate(get("network-partition"), DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(result.score.verify_delay_min, 17)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 2, "us-west": 6, "eu-west": 9})
        # The manager acks at 18m, so the checks land at 20m, 26m
        # and 35m: the 9m eu-west check is what pushes mitigation
        # to 80m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(20, "us-east"), (26, "us-west"), (35, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (2m)",
             "fix confirmed in us-west (6m)",
             "fix confirmed in eu-west (9m)"])
        self.assertEqual(score.time_to_mitigate_min, 80)
        self.assertEqual(score.time_to_resolve_min, 105)
        # 100 - 30 (two escalations) - 13 (18m to ack past the 5m
        # grace) - 32 (80m to mitigate past the 15m grace, halved)
        # = 25, with the full ack credit kept — four points below
        # the 29 the 3m-default costs scored.
        self.assertEqual(score.points, 25)
        self.assertEqual(score.downtime_min, 80)
        self.assertEqual(score.error_budget_burn_pct, 185.2)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 2m, us-west 6m, eu-west 9m, +17m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 2, "us-west": 6, "eu-west": 9})

    def test_what_if_turning_verification_on_costs_eight_points(self):
        base = simulate(get("network-partition"), DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 25)
        self.assertEqual(outcome.points_delta, -8)

    def test_drill_matches_run_with_per_region_costs(self):
        drill = run_drill(
            get("network-partition"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "wait\nwait\nack 8\nmitigate 45\nresolve 25\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("network-partition"), DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 25)

    def test_shift_with_per_region_costs(self):
        shift = simulate_shift(
            [get("network-partition")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual([run.score.points for run in shift.runs], [25])
        self.assertEqual(shift.total_burn_pct, 185.2)

    def test_cli_run_shows_per_region_breakdown(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "network-partition",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     17m "
            "(us-east 2m, us-west 6m, eu-west 9m)", out)
        self.assertIn("25/100", out)


class TestPoisonPillPerRegionCosts(unittest.TestCase):
    """poison-pill: per-region verification costs for the dead-letter.

    The queue must be confirmed draining in every region before
    the fix counts, and the check is slowest where the bad deploy
    rolled out widest — 2m in us-east, 4m in us-west and 8m in
    eu-west — so the verified run costs 5m more than the 3m
    default and scores 52/100 where the default-cost run scored
    55.
    """

    def test_poison_pill_scenario(self):
        scenario = get("poison-pill")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "billing-queue")
        self.assertEqual(scenario.ack_delay_min, (None, 4))
        self.assertEqual(scenario.slo_percent, 99.5)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 2, "us-west": 4, "eu-west": 8})
        self.assertEqual(scenario.verify_delay_min_total(), 14)
        self.assertGreaterEqual(len(scenario.hints), 1)

    def test_verified_per_region_costs_poison_pill(self):
        result = simulate(get("poison-pill"), DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(result.score.verify_delay_min, 14)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 2, "us-west": 4, "eu-west": 8})
        # The secondary acks at 9m, so the checks land at 11m, 15m
        # and 23m: the 8m eu-west check is what pushes mitigation
        # to 73m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(11, "us-east"), (15, "us-west"), (23, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (2m)",
             "fix confirmed in us-west (4m)",
             "fix confirmed in eu-west (8m)"])
        self.assertEqual(score.time_to_mitigate_min, 73)
        self.assertEqual(score.time_to_resolve_min, 93)
        # 100 - 15 (one escalation) - 4 (9m to ack past the 5m
        # grace) - 29 (73m to mitigate past the 15m grace, halved)
        # = 52, with the full ack credit kept — three points below
        # the 55 the 3m-default costs scored.
        self.assertEqual(score.points, 52)
        self.assertEqual(score.downtime_min, 73)
        self.assertEqual(score.error_budget_burn_pct, 33.8)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 2m, us-west 4m, eu-west 8m, +14m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 2, "us-west": 4, "eu-west": 8})

    def test_what_if_turning_verification_on_costs_seven_points(self):
        base = simulate(get("poison-pill"), DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 52)
        self.assertEqual(outcome.points_delta, -7)

    def test_drill_matches_run_with_per_region_costs(self):
        drill = run_drill(
            get("poison-pill"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "wait\nack 4\nmitigate 50\nresolve 20\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("poison-pill"), DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 52)

    def test_shift_with_per_region_costs(self):
        shift = simulate_shift(
            [get("poison-pill")], DEFAULT_POLICY,
            slo_percent=99.5, purge_verification="per-region")
        self.assertEqual([run.score.points for run in shift.runs], [52])
        self.assertEqual(shift.total_burn_pct, 33.8)

    def test_cli_run_shows_per_region_breakdown(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "poison-pill",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     14m "
            "(us-east 2m, us-west 4m, eu-west 8m)", out)
        self.assertIn("52/100", out)


class TestDnsOutagePerRegionCosts(unittest.TestCase):
    """dns-outage: per-region verification costs for the failover.

    DNS has to resolve in every region before the failover counts,
    and the check is slowest where resolvers hold the old SERVFAIL
    longest — 2m in us-east, 5m in us-west and 8m in eu-west — so
    the verified run costs 6m more than the 3m default and scores
    58/100 where the default-cost run scored 61.
    """

    def test_dns_outage_scenario(self):
        scenario = get("dns-outage")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "edge-dns")
        self.assertEqual(scenario.ack_delay_min, (None, 3, None))
        self.assertEqual(scenario.slo_percent, 99.99)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 2, "us-west": 5, "eu-west": 8})
        self.assertEqual(scenario.verify_delay_min_total(), 15)
        self.assertGreaterEqual(len(scenario.hints), 1)

    def test_verified_per_region_costs_dns_outage(self):
        result = simulate(get("dns-outage"), DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(result.score.verify_delay_min, 15)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 2, "us-west": 5, "eu-west": 8})
        # The secondary acks at 8m, so the checks land at 10m, 15m
        # and 23m: the 8m eu-west check is what pushes mitigation
        # to 63m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(10, "us-east"), (15, "us-west"), (23, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (2m)",
             "fix confirmed in us-west (5m)",
             "fix confirmed in eu-west (8m)"])
        self.assertEqual(score.time_to_mitigate_min, 63)
        self.assertEqual(score.time_to_resolve_min, 88)
        # 100 - 15 (one escalation) - 3 (8m to ack past the 5m
        # grace) - 24 (63m to mitigate past the 15m grace, halved)
        # = 58, with the full ack credit kept — three points below
        # the 61 the 3m-default costs scored.
        self.assertEqual(score.points, 58)
        self.assertEqual(score.downtime_min, 63)
        self.assertEqual(score.error_budget_burn_pct, 1458.3)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 2m, us-west 5m, eu-west 8m, +15m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 2, "us-west": 5, "eu-west": 8})

    def test_what_if_turning_verification_on_costs_eight_points(self):
        base = simulate(get("dns-outage"), DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 58)
        self.assertEqual(outcome.points_delta, -8)

    def test_drill_matches_run_with_per_region_costs(self):
        drill = run_drill(
            get("dns-outage"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "wait\nack 3\nmitigate 40\nresolve 25\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("dns-outage"), DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 58)

    def test_shift_with_per_region_costs(self):
        shift = simulate_shift(
            [get("dns-outage")], DEFAULT_POLICY,
            slo_percent=99.99, purge_verification="per-region")
        self.assertEqual([run.score.points for run in shift.runs], [58])
        # The shift rounds the 99.99% budget to 4.3m (from 4.32m),
        # so the shift burn is 63m / 4.3m = 1465.1%, not the
        # single run's 1458.3%.
        self.assertEqual(shift.total_burn_pct, 1465.1)

    def test_cli_run_shows_per_region_breakdown(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "dns-outage",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     15m "
            "(us-east 2m, us-west 5m, eu-west 8m)", out)
        self.assertIn("58/100", out)


class TestNetworkPartitionScenario(unittest.TestCase):
    """network-partition: the datacenters cannot reach each other.

    The primary and the secondary both miss the page — their paging
    tooling sits on the unreachable side — and the manager acks on
    time, so this is the library's first built-in run that exercises
    two misses with an on-time ack: the impact grows across all three
    stages while the page goes unanswered, and the full ack credit
    is kept.
    """

    def test_network_partition_scenario(self):
        scenario = get("network-partition")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "checkout-mesh")
        self.assertEqual(scenario.ack_delay_min, (None, None, 8))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_two_misses_then_on_time_ack_scores_with_full_credit(self):
        result = simulate(get("network-partition"), DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary misses at 5m,
        # the secondary misses at 10m and the manager acks 8m after
        # being paged, at 18m — on time against the 10m timeout.
        self.assertEqual(score.time_to_ack_min, 18)
        self.assertEqual(score.time_to_mitigate_min, 63)
        self.assertEqual(score.time_to_resolve_min, 88)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 2)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        # 100 - 30 (two escalations) - 13 (18m to ack past the 5m
        # grace) - 24 (63m to mitigate past the 15m grace, halved)
        # = 33, with the full ack credit kept.
        self.assertEqual(score.points, 33)
        # Downtime 63m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 63)
        self.assertEqual(score.error_budget_burn_pct, 145.8)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 3)
        self.assertEqual([step.outcome for step in chain],
                         ["missed", "missed", "acked"])
        self.assertEqual([step.paged_at_min for step in chain], [0, 5, 10])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("network-partition").impact_stages))

    def test_impact_grows_on_each_escalation_event(self):
        result = simulate(get("network-partition"), DEFAULT_POLICY)
        escalated = [event for event in result.timeline.events
                     if event.kind == "escalated"]
        self.assertEqual(len(escalated), 2)
        self.assertIn("impact now: Orders stuck: writes cannot reach "
                      "the primary datacenter, checkout queue growing",
                      escalated[0].detail)
        self.assertIn("impact now: Split-brain risk: both sides still "
                      "serving reads, reconciliation needed once the "
                      "link returns", escalated[1].detail)

    def test_debrief_of_unanswered_pages_names_the_missed_responders(self):
        result = simulate(get("network-partition"), DEFAULT_POLICY)
        text = generate_debrief(result).render()
        self.assertIn("ana", text)
        self.assertIn("ben", text)
        self.assertIn("Split-brain", text)

    def test_template_round_trips_network_partition(self):
        data = scenario_to_dict(get("network-partition"))
        self.assertEqual(data["ack_delay_min"], [None, None, 8])
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump({"scenarios": {"network-partition": data}}, handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["network-partition"],
                         get("network-partition"))

    def test_cli_runs_network_partition(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["run", "network-partition"]), 0)
        out = buf.getvalue()
        self.assertIn("33/100", out)

    def test_cli_runs_network_partition_with_hints(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "network-partition", "--hints", "3"]), 0)
        out = buf.getvalue()
        self.assertIn("inter-datacenter link", out)
        self.assertIn("18/100", out)


class TestPoisonPillScenario(unittest.TestCase):
    """poison-pill: one bad message crash-loops the consumers.

    The primary misses the page — the alert storm buries it — and
    the secondary acks on time, so this is the library's first
    built-in run that exercises a single miss with an on-time ack
    on a high-severity (not critical) service with a 99.5% SLO:
    the impact grows across both stages while the queue backs up,
    and the full ack credit is kept.
    """

    def test_poison_pill_scenario(self):
        scenario = get("poison-pill")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "billing-queue")
        self.assertEqual(scenario.ack_delay_min, (None, 4))
        self.assertEqual(scenario.slo_percent, 99.5)
        self.assertEqual(len(scenario.impact_stages), 2)
        self.assertEqual(len(scenario.hints), 3)

    def test_miss_then_on_time_ack_scores_with_full_credit(self):
        result = simulate(get("poison-pill"), DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary misses at 5m
        # and the secondary acks 4m after being paged, at 9m — on
        # time against the 5m timeout.
        self.assertEqual(score.time_to_ack_min, 9)
        self.assertEqual(score.time_to_mitigate_min, 59)
        self.assertEqual(score.time_to_resolve_min, 79)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 1)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        # 100 - 15 (one escalation) - 4 (9m to ack past the 5m
        # grace) - 22 (59m to mitigate past the 15m grace, halved)
        # = 59, with the full ack credit kept.
        self.assertEqual(score.points, 59)
        # Downtime 59m against a 99.5% budget of 216m.
        self.assertEqual(score.downtime_min, 59)
        self.assertEqual(score.error_budget_burn_pct, 27.3)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 2)
        self.assertEqual([step.outcome for step in chain],
                         ["missed", "acked"])
        self.assertEqual([step.paged_at_min for step in chain], [0, 5])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("poison-pill").impact_stages))

    def test_impact_grows_on_the_escalation_event(self):
        result = simulate(get("poison-pill"), DEFAULT_POLICY)
        escalated = [event for event in result.timeline.events
                     if event.kind == "escalated"]
        self.assertEqual(len(escalated), 1)
        self.assertIn("impact now: Billing events stuck: orders placed "
                      "but not billed, invoices delayed",
                      escalated[0].detail)

    def test_debrief_of_missed_page_names_the_missed_responder(self):
        result = simulate(get("poison-pill"), DEFAULT_POLICY)
        text = generate_debrief(result).render()
        self.assertIn("ana", text)
        self.assertIn("ben", text)
        self.assertIn("Billing events", text)

    def test_template_round_trips_poison_pill(self):
        data = scenario_to_dict(get("poison-pill"))
        self.assertEqual(data["ack_delay_min"], [None, 4])
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump({"scenarios": {"poison-pill": data}}, handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["poison-pill"], get("poison-pill"))

    def test_cli_runs_poison_pill(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["run", "poison-pill"]), 0)
        out = buf.getvalue()
        self.assertIn("59/100", out)

    def test_cli_runs_poison_pill_with_hints(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "poison-pill", "--hints", "3"]), 0)
        out = buf.getvalue()
        self.assertIn("dead-letter queue", out)
        self.assertIn("44/100", out)


class TestCdnPurgeFailureScenario(unittest.TestCase):
    """cdn-purge-failure: a purge that silently fails, stale assets
    keep serving.

    The primary acks late — the purge dashboard says the purge
    worked, so the primary does not believe the page at first and
    takes 8m against a 5m timeout — so this is the library's first
    built-in run that exercises a late ack by the primary, with no
    miss at all: no escalation, a single chain step carrying the
    first impact stage, and the late ack keeping only 40% of the
    score. The impact stages spell out the stale-content spread
    while the primary is slow to ack. Verifying the fix is not the
    same price everywhere: a cold edge node fetches the new asset
    in 2m in us-east, 4m in us-west, 6m in eu-west and 8m in
    ap-southeast, so the verified run costs 20m of checks and
    scores 30/100 where the default-cost run scored 32.
    """

    def test_cdn_purge_failure_scenario(self):
        scenario = get("cdn-purge-failure")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "edge-cdn")
        self.assertEqual(scenario.ack_delay_min, (8, None, None))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west", "ap-southeast"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 2, "us-west": 4, "eu-west": 6,
                          "ap-southeast": 8})
        self.assertEqual(scenario.verify_delay_min_total(), 20)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_verified_per_region_costs_cdn_purge_failure(self):
        result = simulate(get("cdn-purge-failure"), DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(result.score.verify_delay_min, 20)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 2, "us-west": 4, "eu-west": 6,
                          "ap-southeast": 8})
        # The primary acks at 8m, so the checks land at 10m, 14m,
        # 20m and 28m: the 8m ap-southeast check is what pushes
        # mitigation to 58m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(10, "us-east"), (14, "us-west"),
             (20, "eu-west"), (28, "ap-southeast")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (2m)",
             "fix confirmed in us-west (4m)",
             "fix confirmed in eu-west (6m)",
             "fix confirmed in ap-southeast (8m)"])
        self.assertEqual(score.time_to_mitigate_min, 58)
        self.assertEqual(score.time_to_resolve_min, 73)
        # 100 - 3 (8m to ack past the 5m grace) - 21 (58m to
        # mitigate past the 15m grace, halved) = 76, scaled by the
        # 0.4 late-ack credit: round(76 * 0.4) = 30 — two points
        # below the 32 the 3m-default costs scored.
        self.assertEqual(score.points, 30)
        self.assertEqual(score.downtime_min, 58)
        self.assertEqual(score.error_budget_burn_pct, 134.3)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 2m, us-west 4m, eu-west 6m, ap-southeast 8m, +20m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 2, "us-west": 4, "eu-west": 6,
             "ap-southeast": 8})

    def test_what_if_turning_verification_on_costs_four_points(self):
        base = simulate(get("cdn-purge-failure"), DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 30)
        self.assertEqual(outcome.points_delta, -4)

    def test_primary_late_ack_scores_with_partial_credit(self):
        result = simulate(get("cdn-purge-failure"), DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 8m after
        # being paged — 3m late against the 5m timeout — so nobody
        # misses and the incident never escalates.
        self.assertEqual(score.time_to_ack_min, 8)
        self.assertEqual(score.time_to_mitigate_min, 38)
        self.assertEqual(score.time_to_resolve_min, 53)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 3)
        self.assertAlmostEqual(score.ack_credit, 0.4)
        # 100 - 3 (8m to ack past the 5m grace) - 11 (38m to
        # mitigate past the 15m grace, halved) = 86, scaled by the
        # 0.4 late-ack credit = 34.
        self.assertEqual(score.points, 34)
        # Downtime 38m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 38)
        self.assertEqual(score.error_budget_burn_pct, 88.0)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain], ["acked"])
        self.assertEqual([step.paged_at_min for step in chain], [0])
        # No miss means only the first impact stage ever applies.
        self.assertEqual(chain[0].impact,
                         get("cdn-purge-failure").impact_stages[0])

    def test_debrief_names_the_late_primary(self):
        result = simulate(get("cdn-purge-failure"), DEFAULT_POLICY)
        text = generate_debrief(result).render()
        self.assertIn("ana", text)
        self.assertIn("stale assets", text)
        self.assertIn("late", text)

    def test_template_round_trips_cdn_purge_failure(self):
        data = scenario_to_dict(get("cdn-purge-failure"))
        self.assertEqual(data["ack_delay_min"], [8, None, None])
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump({"scenarios": {"cdn-purge-failure": data}}, handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["cdn-purge-failure"],
                         get("cdn-purge-failure"))

    def test_cli_runs_cdn_purge_failure(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["run", "cdn-purge-failure"]), 0)
        out = buf.getvalue()
        self.assertIn("34/100", out)

    def test_cli_runs_cdn_purge_failure_with_hints(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "cdn-purge-failure", "--hints", "3"]), 0)
        out = buf.getvalue()
        self.assertIn("purge dashboard", out)
        self.assertIn("19/100", out)


class TestFraudRulesMisfireScenario(unittest.TestCase):
    """fraud-rules-misfire: a fraud-rules update declines every payment.

    The primary misses the page — phone on silent in the rules-deploy
    review — and the secondary acks in 2m, inside the fast policy's 2m
    window, so this is the library's first built-in run designed for
    the fast policy: the chain fires after just 2m, the incident is
    acked in 4m with the full credit kept, and the impact grows across
    both stages while payments are declined.
    """

    def test_fraud_rules_misfire_scenario(self):
        scenario = get("fraud-rules-misfire")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "payments-fraud")
        self.assertEqual(scenario.ack_delay_min, (None, 2))
        self.assertEqual(scenario.slo_percent, 99.95)
        self.assertEqual(len(scenario.impact_stages), 2)
        self.assertEqual(len(scenario.hints), 3)

    def test_miss_then_fast_on_time_ack_scores_with_full_credit(self):
        result = simulate(get("fraud-rules-misfire"), get_policy("fast"))
        score = result.score
        # Fast timeouts 2m, 2m, 5m: the primary misses at 2m and the
        # secondary acks 2m after being paged, at 4m — on time against
        # the 2m timeout.
        self.assertEqual(score.time_to_ack_min, 4)
        self.assertEqual(score.time_to_mitigate_min, 34)
        self.assertEqual(score.time_to_resolve_min, 49)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 1)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        # 100 - 15 (one escalation) - 0 (4m to ack inside the 5m
        # grace) - 9 (34m to mitigate past the 15m grace, halved)
        # = 76, with the full ack credit kept.
        self.assertEqual(score.points, 76)
        # Downtime 34m against a 99.95% budget of 21.6m.
        self.assertEqual(score.downtime_min, 34)
        self.assertEqual(score.error_budget_burn_pct, 157.4)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 2)
        self.assertEqual([step.outcome for step in chain],
                         ["missed", "acked"])
        self.assertEqual([step.paged_at_min for step in chain], [0, 2])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("fraud-rules-misfire").impact_stages))

    def test_impact_grows_on_the_escalation_event(self):
        result = simulate(get("fraud-rules-misfire"), get_policy("fast"))
        escalated = [event for event in result.timeline.events
                     if event.kind == "escalated"]
        self.assertEqual(len(escalated), 1)
        self.assertIn("impact now: Checkout blocked: most payments "
                      "declined, orders failing, revenue stopped",
                      escalated[0].detail)

    def test_debrief_of_missed_page_names_the_missed_responder(self):
        result = simulate(get("fraud-rules-misfire"), get_policy("fast"))
        text = generate_debrief(result).render()
        self.assertIn("ana", text)
        self.assertIn("ben", text)
        self.assertIn("Checkout blocked", text)

    def test_template_round_trips_fraud_rules_misfire(self):
        data = scenario_to_dict(get("fraud-rules-misfire"))
        self.assertEqual(data["ack_delay_min"], [None, 2])
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump({"scenarios": {"fraud-rules-misfire": data}}, handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["fraud-rules-misfire"],
                         get("fraud-rules-misfire"))

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("fraud-rules-misfire"), get_policy("fast"),
            input_stream=io.StringIO(
                "wait\nack 2\nmitigate 30\nresolve 15\n"),
            prompt_stream=io.StringIO())
        run = simulate(get("fraud-rules-misfire"), get_policy("fast"))
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 76)

    def test_cli_runs_fraud_rules_misfire_fast(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "fraud-rules-misfire", "--policy", "fast"]),
                0)
        out = buf.getvalue()
        self.assertIn("76/100", out)

    def test_cli_runs_fraud_rules_misfire_fast_with_hints(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "fraud-rules-misfire", "--policy", "fast",
                      "--hints", "3"]), 0)
        out = buf.getvalue()
        self.assertIn("fraud-rules deploy", out)
        self.assertIn("61/100", out)


class TestWafRulesBlockScenario(unittest.TestCase):
    """waf-rules-block: a WAF rules update blocks legitimate checkout.

    The primary acks in 2m, on time, and the rollback itself takes
    13m, so without verification the incident mitigates in 15m —
    exactly inside the 15m grace — and scores 100 (grade A). But the
    rollback is only real once it is confirmed in every region, and
    the far region is slow: ap-southeast takes 14m to confirm,
    because its edge PoP only pulls WAF rules every 15 minutes, so
    verifying in every region costs 22m, mitigation lands at 37m
    and the score drops to 89 (grade B) — the slow far region costs
    a whole grade relative to the same incident mitigated on time.
    """

    def test_waf_rules_block_scenario(self):
        scenario = get("waf-rules-block")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "edge-waf")
        self.assertEqual(scenario.ack_delay_min, (2, None, None))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "eu-west", "ap-southeast"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 3, "eu-west": 5, "ap-southeast": 14})
        self.assertEqual(scenario.verify_delay_min_total(), 22)
        self.assertEqual(len(scenario.impact_stages), 2)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_mitigates_inside_the_grace_and_scores_100(self):
        result = simulate(get("waf-rules-block"), DEFAULT_POLICY)
        score = result.score
        self.assertEqual(score.time_to_ack_min, 2)
        self.assertEqual(score.time_to_mitigate_min, 15)
        self.assertEqual(score.time_to_resolve_min, 25)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 - 0 (2m to ack inside the 5m grace) - 0 (15m to
        # mitigate inside the 15m grace) = 100, grade A.
        self.assertEqual(score.points, 100)
        self.assertEqual(grade(score.points), "A")
        # Downtime 15m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 15)
        self.assertEqual(score.error_budget_burn_pct, 34.7)

    def test_verified_per_region_costs_a_grade(self):
        result = simulate(get("waf-rules-block"), DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 22)
        # The checks land at 5m, 10m and 24m: the 14m ap-southeast
        # check is what pushes mitigation past the grace.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(5, "us-east"), (10, "eu-west"), (24, "ap-southeast")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (3m)",
             "fix confirmed in eu-west (5m)",
             "fix confirmed in ap-southeast (14m)"])
        self.assertEqual(score.time_to_mitigate_min, 37)
        self.assertEqual(score.time_to_resolve_min, 47)
        # 100 - 11 (37m to mitigate past the 15m grace, halved)
        # = 89, grade B — one grade below the unverified run.
        self.assertEqual(score.points, 89)
        self.assertEqual(grade(score.points), "B")
        self.assertEqual(score.downtime_min, 37)
        self.assertEqual(score.error_budget_burn_pct, 85.6)

    def test_what_if_turning_verification_on_costs_a_grade(self):
        base = simulate(get("waf-rules-block"), DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 89)
        self.assertEqual(outcome.points_delta, -11)
        self.assertEqual(grade(outcome.replayed.score.points), "B")

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("waf-rules-block"), DEFAULT_POLICY,
            input_stream=io.StringIO("ack 2\nmitigate 13\nresolve 10\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("waf-rules-block"), DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 89)
        plain_drill = run_drill(
            get("waf-rules-block"), DEFAULT_POLICY,
            input_stream=io.StringIO("ack 2\nmitigate 13\nresolve 10\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("waf-rules-block"), DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 100)

    def test_template_round_trips_waf_rules_block(self):
        data = scenario_to_dict(get("waf-rules-block"))
        self.assertEqual(data["ack_delay_min"], [2, None, None])
        self.assertEqual(data["regions"],
                         ["us-east", "eu-west", "ap-southeast"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 3, "eu-west": 5, "ap-southeast": 14})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump({"scenarios": {"waf-rules-block": data}}, handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["waf-rules-block"],
                         get("waf-rules-block"))

    def test_shift_runs_waf_rules_block_like_a_run(self):
        shift = simulate_shift(
            [get("waf-rules-block"), get("disk-full")], DEFAULT_POLICY,
            slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [100, 96])
        verified = simulate_shift(
            [get("waf-rules-block")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [89])
        self.assertEqual(verified.total_burn_pct, 85.6)

    def test_cli_runs_waf_rules_block(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["run", "waf-rules-block"]), 0)
        self.assertIn("100/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "waf-rules-block",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     22m "
            "(us-east 3m, eu-west 5m, ap-southeast 14m)", out)
        self.assertIn("89/100", out)


class TestCachePoisoningScenario(unittest.TestCase):
    """cache-poisoning: a bad deploy writes cache entries that collide
    across stores, so shoppers see another store's prices.

    The primary's page is buried under cache-eviction alerts, so they
    miss; the secondary acks 2m late (7m against the 5m timeout), so
    the late ack keeps only 60% of the score. Without verification
    the incident mitigates in 42m and scores 39; verifying the fix in
    every region costs 19m — a test request returns fresh prices in
    4m in us-east, 6m in us-west and 9m in eu-west, where edge caches
    hold the poisoned entries longest on their TTLs — so mitigation
    lands at 61m and the score drops to 33, 3 points below the 36
    the 3m-default costs scored.
    """

    def test_cache_poisoning_scenario(self):
        scenario = get("cache-poisoning")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "storefront-cache")
        self.assertEqual(scenario.ack_delay_min, (None, 7))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 6, "eu-west": 9})
        self.assertEqual(scenario.verify_delay_min_total(), 19)
        self.assertEqual(len(scenario.impact_stages), 2)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_39_with_late_ack_credit(self):
        result = simulate(get("cache-poisoning"), DEFAULT_POLICY)
        score = result.score
        self.assertEqual(score.time_to_ack_min, 12)
        self.assertEqual(score.time_to_mitigate_min, 42)
        self.assertEqual(score.time_to_resolve_min, 57)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 1)
        self.assertEqual(score.ack_late_min, 2)
        self.assertAlmostEqual(score.ack_credit, 0.6)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 15 (one escalation) - 7 (12m to ack past the 5m
        # grace) - 13 (42m to mitigate past the 15m grace, halved)
        # = 65, scaled by the 60% ack credit = 39.
        self.assertEqual(score.points, 39)
        # Downtime 42m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 42)
        self.assertEqual(score.error_budget_burn_pct, 97.2)

    def test_verified_per_region_scores_33(self):
        result = simulate(get("cache-poisoning"), DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 19)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 6, "eu-west": 9})
        # The secondary acks at 12m, so the checks land at 16m,
        # 22m and 31m: the 9m eu-west check is what pushes
        # mitigation to 61m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(16, "us-east"), (22, "us-west"), (31, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (4m)",
             "fix confirmed in us-west (6m)",
             "fix confirmed in eu-west (9m)"])
        self.assertEqual(score.time_to_mitigate_min, 61)
        self.assertEqual(score.time_to_resolve_min, 76)
        # 100 - 15 (one escalation) - 7 (12m to ack past the 5m
        # grace) - 23 (61m to mitigate past the 15m grace, halved)
        # = 55, scaled by the 60% ack credit = 33 — three points
        # below the 36 the 3m-default costs scored.
        self.assertEqual(score.points, 33)
        self.assertEqual(score.downtime_min, 61)
        self.assertEqual(score.error_budget_burn_pct, 141.2)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 4m, us-west 6m, eu-west 9m, +19m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 4, "us-west": 6, "eu-west": 9})

    def test_what_if_turning_verification_on_costs_six_points(self):
        base = simulate(get("cache-poisoning"), DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 33)
        self.assertEqual(outcome.points_delta, -6)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("cache-poisoning"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "wait\nack 7\nmitigate 30\nresolve 15\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("cache-poisoning"), DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 33)
        plain_drill = run_drill(
            get("cache-poisoning"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "wait\nack 7\nmitigate 30\nresolve 15\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("cache-poisoning"), DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 39)

    def test_template_round_trips_cache_poisoning(self):
        data = scenario_to_dict(get("cache-poisoning"))
        self.assertEqual(data["ack_delay_min"], [None, 7])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 4, "us-west": 6, "eu-west": 9})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump({"scenarios": {"cache-poisoning": data}}, handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["cache-poisoning"],
                         get("cache-poisoning"))

    def test_shift_runs_cache_poisoning_like_a_run(self):
        shift = simulate_shift(
            [get("cache-poisoning"), get("disk-full")], DEFAULT_POLICY,
            slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [39, 96])
        verified = simulate_shift(
            [get("cache-poisoning")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [33])
        self.assertEqual(verified.total_burn_pct, 141.2)

    def test_cli_runs_cache_poisoning(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["run", "cache-poisoning"]), 0)
        self.assertIn("39/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "cache-poisoning",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     19m "
            "(us-east 4m, us-west 6m, eu-west 9m)", out)
        self.assertIn("33/100", out)


class TestWebhookOutageScenario(unittest.TestCase):
    """webhook-outage: the third-party webhook provider goes down, so
    outbound event deliveries fail and queue up.

    The primary's page is buried under delivery-failure alerts, so
    they miss; the secondary acks 1m late (6m against the 5m
    timeout), so the late ack keeps 80% of the score. Without
    verification the incident mitigates in 46m and scores 51;
    verifying the fix in every region costs 16m — a test webhook
    delivers in 3m in us-east, 5m in us-west and 8m in eu-west,
    where the provider's EU endpoint comes back last and each
    queued payload has to be re-signed — so mitigation lands at
    62m and the score drops to 45, 2 points below the 47 the
    3m-default costs scored.
    """

    def test_webhook_outage_scenario(self):
        scenario = get("webhook-outage")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "webhooks-outbound")
        self.assertEqual(scenario.ack_delay_min, (None, 6))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 5, "eu-west": 8})
        self.assertEqual(scenario.verify_delay_min_total(), 16)
        self.assertEqual(len(scenario.impact_stages), 2)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_51_with_late_ack_credit(self):
        result = simulate(get("webhook-outage"), DEFAULT_POLICY)
        score = result.score
        self.assertEqual(score.time_to_ack_min, 11)
        self.assertEqual(score.time_to_mitigate_min, 46)
        self.assertEqual(score.time_to_resolve_min, 66)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 1)
        self.assertEqual(score.ack_late_min, 1)
        self.assertAlmostEqual(score.ack_credit, 0.8)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 15 (one escalation) - 6 (11m to ack past the 5m
        # grace) - 15 (46m to mitigate past the 15m grace, halved)
        # = 64, scaled by the 80% ack credit = 51.
        self.assertEqual(score.points, 51)
        # Downtime 46m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 46)
        self.assertEqual(score.error_budget_burn_pct, 106.5)

    def test_verified_per_region_scores_45(self):
        result = simulate(get("webhook-outage"), DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 16)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 5, "eu-west": 8})
        # The secondary acks at 11m, so the checks land at 14m,
        # 19m and 27m: the 8m eu-west check is what pushes
        # mitigation to 62m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(14, "us-east"), (19, "us-west"), (27, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (3m)",
             "fix confirmed in us-west (5m)",
             "fix confirmed in eu-west (8m)"])
        self.assertEqual(score.time_to_mitigate_min, 62)
        self.assertEqual(score.time_to_resolve_min, 82)
        # 100 - 15 (one escalation) - 6 (11m to ack past the 5m
        # grace) - 23 (62m to mitigate past the 15m grace, halved)
        # = 56, scaled by the 80% ack credit = 45 — two points
        # below the 47 the 3m-default costs scored.
        self.assertEqual(score.points, 45)
        self.assertEqual(score.downtime_min, 62)
        self.assertEqual(score.error_budget_burn_pct, 143.5)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 3m, us-west 5m, eu-west 8m, +16m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 3, "us-west": 5, "eu-west": 8})

    def test_what_if_turning_verification_on_costs_six_points(self):
        base = simulate(get("webhook-outage"), DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 45)
        self.assertEqual(outcome.points_delta, -6)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("webhook-outage"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "wait\nack 6\nmitigate 35\nresolve 20\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("webhook-outage"), DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 45)
        plain_drill = run_drill(
            get("webhook-outage"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "wait\nack 6\nmitigate 35\nresolve 20\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("webhook-outage"), DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 51)

    def test_template_round_trips_webhook_outage(self):
        data = scenario_to_dict(get("webhook-outage"))
        self.assertEqual(data["ack_delay_min"], [None, 6])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 3, "us-west": 5, "eu-west": 8})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump({"scenarios": {"webhook-outage": data}}, handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["webhook-outage"],
                         get("webhook-outage"))

    def test_shift_runs_webhook_outage_like_a_run(self):
        # webhook-outage alone burns 106.5% of the budget, so a shift
        # that schedules it first ends early: disk-full is skipped.
        shift = simulate_shift(
            [get("webhook-outage"), get("disk-full")], DEFAULT_POLICY,
            slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [51])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["disk-full"])
        self.assertEqual(shift.total_burn_pct, 106.5)
        verified = simulate_shift(
            [get("webhook-outage")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [45])
        self.assertEqual(verified.total_burn_pct, 143.5)

    def test_cli_runs_webhook_outage(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["run", "webhook-outage"]), 0)
        self.assertIn("51/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "webhook-outage",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     16m "
            "(us-east 3m, us-west 5m, eu-west 8m)", out)
        self.assertIn("45/100", out)


class TestFeatureFlagMisfireScenario(unittest.TestCase):
    """feature-flag-misfire: a flag rollout enables the unfinished
    checkout for everyone.

    The primary's page is buried under flag-evaluation error alerts,
    so they miss; the secondary acks in 4m, on time, so the full ack
    credit is kept. Without verification the incident mitigates in
    39m and scores 69; verifying the fix in every region costs 25m
    — the flag cache holds the bad value longest in ap-southeast,
    so a test checkout clears in 3m in us-east, 5m in us-west, 7m
    in eu-west and 10m in ap-southeast — so mitigation lands at
    64m and the score drops to 57, 6 points below the 63 the
    3m-default costs scored.
    """

    def test_feature_flag_misfire_scenario(self):
        scenario = get("feature-flag-misfire")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "checkout-flags")
        self.assertEqual(scenario.ack_delay_min, (None, 4))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west", "ap-southeast"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 5, "eu-west": 7,
                          "ap-southeast": 10})
        self.assertEqual(scenario.verify_delay_min_total(), 25)
        self.assertEqual(len(scenario.impact_stages), 2)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_69_with_full_ack_credit(self):
        result = simulate(get("feature-flag-misfire"), DEFAULT_POLICY)
        score = result.score
        self.assertEqual(score.time_to_ack_min, 9)
        self.assertEqual(score.time_to_mitigate_min, 39)
        self.assertEqual(score.time_to_resolve_min, 54)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 1)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 15 (one escalation) - 4 (9m to ack past the 5m
        # grace) - 12 (39m to mitigate past the 15m grace, halved)
        # = 69, with the full ack credit kept.
        self.assertEqual(score.points, 69)
        # Downtime 39m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 39)
        self.assertEqual(score.error_budget_burn_pct, 90.3)

    def test_verified_per_region_scores_57(self):
        result = simulate(get("feature-flag-misfire"), DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 25)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 5, "eu-west": 7,
                          "ap-southeast": 10})
        # The secondary acks at 9m, so the checks land at 12m,
        # 17m, 24m and 34m: the 10m ap-southeast check is what
        # pushes mitigation to 64m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(12, "us-east"), (17, "us-west"), (24, "eu-west"),
             (34, "ap-southeast")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (3m)",
             "fix confirmed in us-west (5m)",
             "fix confirmed in eu-west (7m)",
             "fix confirmed in ap-southeast (10m)"])
        self.assertEqual(score.time_to_mitigate_min, 64)
        self.assertEqual(score.time_to_resolve_min, 79)
        # 100 - 15 (one escalation) - 4 (9m to ack past the 5m
        # grace) - 24 (64m to mitigate past the 15m grace, halved)
        # = 57 — six points below the 63 the 3m-default costs
        # scored.
        self.assertEqual(score.points, 57)
        self.assertEqual(score.downtime_min, 64)
        self.assertEqual(score.error_budget_burn_pct, 148.1)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 3m, us-west 5m, eu-west 7m, ap-southeast 10m, "
            "+25m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 3, "us-west": 5, "eu-west": 7,
             "ap-southeast": 10})

    def test_what_if_turning_verification_on_costs_twelve_points(self):
        base = simulate(get("feature-flag-misfire"), DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 57)
        self.assertEqual(outcome.points_delta, -12)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("feature-flag-misfire"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "wait\nack 4\nmitigate 30\nresolve 15\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("feature-flag-misfire"), DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 57)
        plain_drill = run_drill(
            get("feature-flag-misfire"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "wait\nack 4\nmitigate 30\nresolve 15\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("feature-flag-misfire"), DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 69)

    def test_template_round_trips_feature_flag_misfire(self):
        data = scenario_to_dict(get("feature-flag-misfire"))
        self.assertEqual(data["ack_delay_min"], [None, 4])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west", "ap-southeast"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 3, "us-west": 5, "eu-west": 7,
                          "ap-southeast": 10})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump({"scenarios": {"feature-flag-misfire": data}}, handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["feature-flag-misfire"],
                         get("feature-flag-misfire"))

    def test_shift_runs_feature_flag_misfire_like_a_run(self):
        # feature-flag-misfire burns 90.3% of the budget, so a shift
        # that schedules it first still runs disk-full — but the two
        # together burn 143.5%, exhausting the budget.
        shift = simulate_shift(
            [get("feature-flag-misfire"), get("disk-full")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [69, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, [])
        self.assertEqual(shift.total_burn_pct, 143.5)
        verified = simulate_shift(
            [get("feature-flag-misfire")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [57])
        self.assertEqual(verified.total_burn_pct, 148.1)

    def test_cli_runs_feature_flag_misfire(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["run", "feature-flag-misfire"]), 0)
        self.assertIn("69/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "feature-flag-misfire",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     25m "
            "(us-east 3m, us-west 5m, eu-west 7m, ap-southeast 10m)", out)
        self.assertIn("57/100", out)


class TestPaymentProcessorOutageScenario(unittest.TestCase):
    """payment-processor-outage: the third-party card processor goes
    down, so checkout cannot take payments.

    The primary's page is buried under checkout-error alerts, so
    they miss; the secondary acks 2m late, so the late ack keeps
    only 60% of the score. Without verification the incident
    mitigates in 40m and scores 40; verifying the fix in every
    region costs 18m — a test charge clears in 3m in us-east, 6m
    in us-west and 9m in eu-west, where the secondary processor's
    EU endpoint settles slowest — so mitigation lands at 58m and
    the score drops to 34, 3 points below the 37 the 3m-default
    costs scored.
    """

    def test_payment_processor_outage_scenario(self):
        scenario = get("payment-processor-outage")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "checkout-payments")
        self.assertEqual(scenario.ack_delay_min, (None, 7))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 6, "eu-west": 9})
        self.assertEqual(scenario.verify_delay_min_total(), 18)
        self.assertEqual(len(scenario.impact_stages), 2)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_40_with_60_percent_ack_credit(self):
        result = simulate(get("payment-processor-outage"), DEFAULT_POLICY)
        score = result.score
        self.assertEqual(score.time_to_ack_min, 12)
        self.assertEqual(score.time_to_mitigate_min, 40)
        self.assertEqual(score.time_to_resolve_min, 58)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 1)
        self.assertEqual(score.ack_late_min, 2)
        self.assertAlmostEqual(score.ack_credit, 0.6)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 15 (one escalation) - 7 (12m to ack past the 5m
        # grace) - 12 (40m to mitigate past the 15m grace, halved)
        # = 66, and the 2m-late ack keeps 60% of it: 66 x 0.6 =
        # 39.6, rounded to 40.
        self.assertEqual(score.points, 40)
        # Downtime 40m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 40)
        self.assertEqual(score.error_budget_burn_pct, 92.6)

    def test_verified_per_region_scores_34(self):
        result = simulate(get("payment-processor-outage"), DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 18)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 6, "eu-west": 9})
        # The secondary acks at 12m, so the checks land at 15m,
        # 21m and 30m: the 9m eu-west check is what pushes
        # mitigation to 58m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(15, "us-east"), (21, "us-west"), (30, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (3m)",
             "fix confirmed in us-west (6m)",
             "fix confirmed in eu-west (9m)"])
        self.assertEqual(score.time_to_mitigate_min, 58)
        self.assertEqual(score.time_to_resolve_min, 76)
        # 100 - 15 (one escalation) - 7 (12m to ack past the 5m
        # grace) - 21 (58m to mitigate past the 15m grace, halved)
        # = 57, and the 2m-late ack keeps 60% of it: 57 x 0.6 =
        # 34.2, rounded to 34 — three points below the 37 the
        # 3m-default costs scored.
        self.assertEqual(score.points, 34)
        self.assertEqual(score.downtime_min, 58)
        self.assertEqual(score.error_budget_burn_pct, 134.3)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 3m, us-west 6m, eu-west 9m, +18m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 3, "us-west": 6, "eu-west": 9})

    def test_what_if_turning_verification_on_costs_six_points(self):
        base = simulate(get("payment-processor-outage"), DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 34)
        self.assertEqual(outcome.points_delta, -6)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("payment-processor-outage"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "wait\nack 7\nmitigate 28\nresolve 18\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("payment-processor-outage"), DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 34)
        plain_drill = run_drill(
            get("payment-processor-outage"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "wait\nack 7\nmitigate 28\nresolve 18\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("payment-processor-outage"), DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 40)

    def test_template_round_trips_payment_processor_outage(self):
        data = scenario_to_dict(get("payment-processor-outage"))
        self.assertEqual(data["ack_delay_min"], [None, 7])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 3, "us-west": 6, "eu-west": 9})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump({"scenarios": {"payment-processor-outage": data}},
                      handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["payment-processor-outage"],
                         get("payment-processor-outage"))

    def test_shift_runs_payment_processor_outage_like_a_run(self):
        # payment-processor-outage burns 92.6% of the budget, so a
        # shift that schedules it first still runs disk-full — but
        # the two together burn 145.8%, exhausting the budget.
        shift = simulate_shift(
            [get("payment-processor-outage"), get("disk-full")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [40, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, [])
        self.assertEqual(shift.total_burn_pct, 145.8)
        verified = simulate_shift(
            [get("payment-processor-outage")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [34])
        self.assertEqual(verified.total_burn_pct, 134.3)

    def test_cli_runs_payment_processor_outage(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["run", "payment-processor-outage"]), 0)
        self.assertIn("40/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "payment-processor-outage",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     18m "
            "(us-east 3m, us-west 6m, eu-west 9m)", out)
        self.assertIn("34/100", out)


class TestVaultOutageScenario(unittest.TestCase):
    """vault-outage: the secrets manager goes down, so services
    cannot fetch secrets and any restart crash-loops.

    The primary's page is buried under crash-loop alerts, so they
    miss; the secondary is in the storage-backend review and misses
    too; the manager acks 3m late against the fast policy's 5m
    window, so the late ack keeps only 40% of the score — the
    first built-in run exercising two misses with a late ack on the
    fast policy. Without verification the incident mitigates in 42m
    and scores 20; verifying the fix in every region costs 16m — a
    test secret fetches in 2m in us-east, 5m in us-west and 9m in
    eu-west, where the replica lags the primary longest — so
    mitigation lands at 58m and the score drops to 17, 1 point
    below the 18 the 3m-default costs scored.
    """

    def test_vault_outage_scenario(self):
        scenario = get("vault-outage")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "secrets-vault")
        self.assertEqual(scenario.ack_delay_min, (None, None, 8))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 2, "us-west": 5, "eu-west": 9})
        self.assertEqual(scenario.verify_delay_min_total(), 16)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_20_with_40_percent_ack_credit(self):
        result = simulate(get("vault-outage"), get_policy("fast"))
        score = result.score
        # Fast timeouts 2m, 2m, 5m: the primary misses at 2m, the
        # secondary misses at 4m, and the manager acks 8m after
        # being paged, at 12m — 3m late against the 5m timeout.
        self.assertEqual(score.time_to_ack_min, 12)
        self.assertEqual(score.time_to_mitigate_min, 42)
        self.assertEqual(score.time_to_resolve_min, 62)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 2)
        self.assertEqual(score.ack_late_min, 3)
        self.assertAlmostEqual(score.ack_credit, 0.4)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 30 (two escalations) - 7 (12m to ack past the 5m
        # grace) - 13 (42m to mitigate past the 15m grace, halved)
        # = 50, and the 3m-late ack keeps 40% of it: 50 x 0.4 =
        # 20.
        self.assertEqual(score.points, 20)
        # Downtime 42m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 42)
        self.assertEqual(score.error_budget_burn_pct, 97.2)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 3)
        self.assertEqual([step.outcome for step in chain],
                         ["missed", "missed", "acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0, 2, 4])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("vault-outage").impact_stages))

    def test_verified_per_region_scores_17(self):
        result = simulate(get("vault-outage"), get_policy("fast"),
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 16)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 2, "us-west": 5, "eu-west": 9})
        # The manager acks at 12m, so the checks land at 14m,
        # 19m and 28m: the 9m eu-west check is what pushes
        # mitigation to 58m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(14, "us-east"), (19, "us-west"), (28, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (2m)",
             "fix confirmed in us-west (5m)",
             "fix confirmed in eu-west (9m)"])
        self.assertEqual(score.time_to_mitigate_min, 58)
        self.assertEqual(score.time_to_resolve_min, 78)
        # 100 - 30 (two escalations) - 7 (12m to ack past the 5m
        # grace) - 21 (58m to mitigate past the 15m grace, halved)
        # = 42, and the 3m-late ack keeps 40% of it: 42 x 0.4 =
        # 16.8, rounded to 17 — one point below the 18 the
        # 3m-default costs scored.
        self.assertEqual(score.points, 17)
        self.assertEqual(score.downtime_min, 58)
        self.assertEqual(score.error_budget_burn_pct, 134.3)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 2m, us-west 5m, eu-west 9m, +16m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 2, "us-west": 5, "eu-west": 9})

    def test_what_if_turning_verification_on_costs_three_points(self):
        base = simulate(get("vault-outage"), get_policy("fast"))
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 17)
        self.assertEqual(outcome.points_delta, -3)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("vault-outage"), get_policy("fast"),
            input_stream=io.StringIO(
                "wait\nwait\nack 8\nmitigate 30\nresolve 20\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("vault-outage"), get_policy("fast"),
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 17)
        plain_drill = run_drill(
            get("vault-outage"), get_policy("fast"),
            input_stream=io.StringIO(
                "wait\nwait\nack 8\nmitigate 30\nresolve 20\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("vault-outage"), get_policy("fast"))
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 20)

    def test_template_round_trips_vault_outage(self):
        data = scenario_to_dict(get("vault-outage"))
        self.assertEqual(data["ack_delay_min"], [None, None, 8])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 2, "us-west": 5, "eu-west": 9})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump({"scenarios": {"vault-outage": data}},
                      handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["vault-outage"],
                         get("vault-outage"))

    def test_shift_runs_vault_outage_like_a_run(self):
        # vault-outage burns 97.2% of the budget, so a shift that
        # schedules it first still runs disk-full — but the two
        # together burn 150.5%, exhausting the budget.
        shift = simulate_shift(
            [get("vault-outage"), get("disk-full")],
            get_policy("fast"), slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [20, 48])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, [])
        self.assertEqual(shift.total_burn_pct, 150.5)
        verified = simulate_shift(
            [get("vault-outage")], get_policy("fast"),
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [17])
        self.assertEqual(verified.total_burn_pct, 134.3)

    def test_cli_runs_vault_outage_fast(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "vault-outage", "--policy", "fast"]), 0)
        self.assertIn("20/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "vault-outage", "--policy", "fast",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     16m "
            "(us-east 2m, us-west 5m, eu-west 9m)", out)
        self.assertIn("17/100", out)


class TestSchemaMigrationScenario(unittest.TestCase):
    """schema-migration: a deploy runs a schema migration that takes an
    exclusive lock on the orders table, so every write queues behind
    it and times out.

    The primary's page is buried under slow-query alerts, so they
    miss; the senior is mid-deploy-review and acks 2m late against
    the sev1 policy's 5m window, so the late ack keeps only 60% of
    the score — the first built-in run exercising a miss with a late
    ack by the second level on the sev1 policy. Without verification
    the incident mitigates in 50m and scores 38; verifying the fix
    in every region costs 17m — a test order writes in 3m in
    us-east, 6m in us-west and 8m in eu-west, where the replica
    applies the rollback slowest — so mitigation lands at 67m and
    the score drops to 32, 3 points below the 35 the 3m-default
    costs scored.
    """

    def test_schema_migration_scenario(self):
        scenario = get("schema-migration")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "orders-api")
        self.assertEqual(scenario.ack_delay_min, (None, 7))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 6, "eu-west": 8})
        self.assertEqual(scenario.verify_delay_min_total(), 17)
        self.assertEqual(len(scenario.impact_stages), 2)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_38_with_60_percent_ack_credit(self):
        result = simulate(get("schema-migration"), get_policy("sev1"))
        score = result.score
        # sev1 timeouts 3m, 5m, 10m: the on-call misses at 3m and
        # the senior acks 7m after being paged, at 10m — 2m late
        # against the 5m timeout.
        self.assertEqual(score.time_to_ack_min, 10)
        self.assertEqual(score.time_to_mitigate_min, 50)
        self.assertEqual(score.time_to_resolve_min, 70)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 1)
        self.assertEqual(score.ack_late_min, 2)
        self.assertAlmostEqual(score.ack_credit, 0.6)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 15 (one escalation) - 5 (10m to ack past the 5m
        # grace) - 17 (50m to mitigate past the 15m grace, halved)
        # = 63, and the 2m-late ack keeps 60% of it: 63 x 0.6 =
        # 37.8, rounded to 38.
        self.assertEqual(score.points, 38)
        # Downtime 50m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 50)
        self.assertEqual(score.error_budget_burn_pct, 115.7)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 2)
        self.assertEqual([step.outcome for step in chain],
                         ["missed", "acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0, 3])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("schema-migration").impact_stages))

    def test_verified_per_region_scores_32(self):
        result = simulate(get("schema-migration"), get_policy("sev1"),
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 17)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 6, "eu-west": 8})
        # The senior acks at 10m, so the checks land at 13m,
        # 19m and 27m: the 8m eu-west check is what pushes
        # mitigation to 67m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(13, "us-east"), (19, "us-west"), (27, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (3m)",
             "fix confirmed in us-west (6m)",
             "fix confirmed in eu-west (8m)"])
        self.assertEqual(score.time_to_mitigate_min, 67)
        self.assertEqual(score.time_to_resolve_min, 87)
        # 100 - 15 (one escalation) - 5 (10m to ack past the 5m
        # grace) - 26 (67m to mitigate past the 15m grace, halved)
        # = 54, and the 2m-late ack keeps 60% of it: 54 x 0.6 =
        # 32.4, rounded to 32 — three points below the 35 the
        # 3m-default costs scored.
        self.assertEqual(score.points, 32)
        self.assertEqual(score.downtime_min, 67)
        self.assertEqual(score.error_budget_burn_pct, 155.1)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 3m, us-west 6m, eu-west 8m, +17m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 3, "us-west": 6, "eu-west": 8})

    def test_what_if_turning_verification_on_costs_six_points(self):
        base = simulate(get("schema-migration"), get_policy("sev1"))
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 32)
        self.assertEqual(outcome.points_delta, -6)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("schema-migration"), get_policy("sev1"),
            input_stream=io.StringIO(
                "wait\nack 7\nmitigate 40\nresolve 20\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("schema-migration"), get_policy("sev1"),
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 32)
        plain_drill = run_drill(
            get("schema-migration"), get_policy("sev1"),
            input_stream=io.StringIO(
                "wait\nack 7\nmitigate 40\nresolve 20\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("schema-migration"), get_policy("sev1"))
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 38)

    def test_template_round_trips_schema_migration(self):
        data = scenario_to_dict(get("schema-migration"))
        self.assertEqual(data["ack_delay_min"], [None, 7])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 3, "us-west": 6, "eu-west": 8})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump({"scenarios": {"schema-migration": data}},
                      handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["schema-migration"],
                         get("schema-migration"))

    def test_shift_runs_schema_migration_like_a_run(self):
        # schema-migration alone burns 115.7% of the budget, so a
        # shift that schedules it first ends early: disk-full is
        # skipped.
        shift = simulate_shift(
            [get("schema-migration"), get("disk-full")],
            get_policy("sev1"), slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [38])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["disk-full"])
        self.assertEqual(shift.total_burn_pct, 115.7)
        self.assertEqual(shift.shift_points, 19)
        verified = simulate_shift(
            [get("schema-migration")], get_policy("sev1"),
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [32])
        self.assertEqual(verified.total_burn_pct, 155.1)

    def test_cli_runs_schema_migration_sev1(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "schema-migration", "--policy", "sev1"]), 0)
        self.assertIn("38/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "schema-migration", "--policy", "sev1",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     17m "
            "(us-east 3m, us-west 6m, eu-west 8m)", out)
        self.assertIn("32/100", out)


class TestEmailProviderOutageScenario(unittest.TestCase):
    """email-provider-outage: the transactional email provider goes
    down, so password resets, order confirmations and receipts
    never send.

    The on-call's page is buried under delivery-failure alerts, so
    they miss; the senior is on the vendor status call and misses
    too; the incident commander acks 3m late against the sev1
    policy's 10m window, so the late ack keeps only 70% of the
    score — the first built-in run exercising two misses with a
    late ack by the third level on the sev1 policy. Without
    verification the incident mitigates in 61m and scores 22;
    verifying the fix in every region costs 16m — a test email
    delivers in 3m in us-east, 5m in us-west and 8m in eu-west,
    where the relay re-authenticates every queued message — so
    mitigation lands at 77m and the score drops to 16, 3 points
    below the 19 the 3m-default costs scored.
    """

    def test_email_provider_outage_scenario(self):
        scenario = get("email-provider-outage")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "comms-email")
        self.assertEqual(scenario.ack_delay_min, (None, None, 13))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 5, "eu-west": 8})
        self.assertEqual(scenario.verify_delay_min_total(), 16)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_22_with_70_percent_ack_credit(self):
        result = simulate(get("email-provider-outage"),
                          get_policy("sev1"))
        score = result.score
        # sev1 timeouts 3m, 5m, 10m: the on-call misses at 3m, the
        # senior misses at 8m, and the incident commander acks 13m
        # after being paged, at 21m — 3m late against the 10m
        # timeout.
        self.assertEqual(score.time_to_ack_min, 21)
        self.assertEqual(score.time_to_mitigate_min, 61)
        self.assertEqual(score.time_to_resolve_min, 81)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 2)
        self.assertEqual(score.ack_late_min, 3)
        self.assertAlmostEqual(score.ack_credit, 0.7)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 30 (two escalations) - 16 (21m to ack past the 5m
        # grace) - 23 (61m to mitigate past the 15m grace, halved)
        # = 31, and the 3m-late ack keeps 70% of it: 31 x 0.7 =
        # 21.7, rounded to 22.
        self.assertEqual(score.points, 22)
        # Downtime 61m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 61)
        self.assertEqual(score.error_budget_burn_pct, 141.2)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 3)
        self.assertEqual([step.outcome for step in chain],
                         ["missed", "missed", "acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0, 3, 8])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("email-provider-outage").impact_stages))

    def test_verified_per_region_scores_16(self):
        result = simulate(get("email-provider-outage"),
                          get_policy("sev1"),
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 16)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 5, "eu-west": 8})
        # The incident commander acks at 21m, so the checks land
        # at 24m, 29m and 37m: the 8m eu-west check is what pushes
        # mitigation to 77m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(24, "us-east"), (29, "us-west"), (37, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (3m)",
             "fix confirmed in us-west (5m)",
             "fix confirmed in eu-west (8m)"])
        self.assertEqual(score.time_to_mitigate_min, 77)
        self.assertEqual(score.time_to_resolve_min, 97)
        # 100 - 30 (two escalations) - 16 (21m to ack past the 5m
        # grace) - 31 (77m to mitigate past the 15m grace, halved)
        # = 23, and the 3m-late ack keeps 70% of it: 23 x 0.7 =
        # 16.1, rounded to 16 — three points below the 19 the
        # 3m-default costs scored.
        self.assertEqual(score.points, 16)
        self.assertEqual(score.downtime_min, 77)
        self.assertEqual(score.error_budget_burn_pct, 178.2)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 3m, us-west 5m, eu-west 8m, +16m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 3, "us-west": 5, "eu-west": 8})

    def test_what_if_turning_verification_on_costs_six_points(self):
        base = simulate(get("email-provider-outage"),
                        get_policy("sev1"))
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 16)
        self.assertEqual(outcome.points_delta, -6)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("email-provider-outage"), get_policy("sev1"),
            input_stream=io.StringIO(
                "wait\nwait\nack 13\nmitigate 40\nresolve 20\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("email-provider-outage"),
                       get_policy("sev1"),
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 16)
        plain_drill = run_drill(
            get("email-provider-outage"), get_policy("sev1"),
            input_stream=io.StringIO(
                "wait\nwait\nack 13\nmitigate 40\nresolve 20\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("email-provider-outage"),
                             get_policy("sev1"))
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 22)

    def test_template_round_trips_email_provider_outage(self):
        data = scenario_to_dict(get("email-provider-outage"))
        self.assertEqual(data["ack_delay_min"], [None, None, 13])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 3, "us-west": 5, "eu-west": 8})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump({"scenarios": {"email-provider-outage": data}},
                      handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["email-provider-outage"],
                         get("email-provider-outage"))

    def test_shift_runs_email_provider_outage_like_a_run(self):
        # email-provider-outage alone burns 141.2% of the budget, so
        # a shift that schedules it first ends early: disk-full is
        # skipped.
        shift = simulate_shift(
            [get("email-provider-outage"), get("disk-full")],
            get_policy("sev1"), slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [22])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["disk-full"])
        self.assertEqual(shift.total_burn_pct, 141.2)
        self.assertEqual(shift.shift_points, 11)
        verified = simulate_shift(
            [get("email-provider-outage")], get_policy("sev1"),
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [16])
        self.assertEqual(verified.total_burn_pct, 178.2)

    def test_cli_runs_email_provider_outage_sev1(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "email-provider-outage", "--policy", "sev1"]), 0)
        self.assertIn("22/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "email-provider-outage", "--policy", "sev1",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     16m "
            "(us-east 3m, us-west 5m, eu-west 8m)", out)
        self.assertIn("16/100", out)


class TestClockSkewScenario(unittest.TestCase):
    """clock-skew: a dead NTP daemon lets the fleet's clocks drift
    minutes apart, so leases expire early, ordering breaks and
    leader election flaps.

    The on-call's page is buried under duplicate-charge alerts, so
    they miss; the senior is chasing a payments discrepancy and
    acks 4m late against the sev1 policy's 5m window, so the late
    ack keeps only 20% of the score — the first built-in run
    exercising a miss with a late ack by the second level that keeps
    just a fifth of the score. Without verification the incident
    mitigates in 52m and scores 12; verifying the clocks agree in
    every region costs 19m — 4m in us-east, 6m in us-west and 9m
    in eu-west, where the hosts drifted furthest — so mitigation
    lands at 71m and the score drops to 10, 1 point below the 11
    the 3m-default costs scored.
    """

    def test_clock_skew_scenario(self):
        scenario = get("clock-skew")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "checkout-api")
        self.assertEqual(scenario.ack_delay_min, (None, 9))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 6, "eu-west": 9})
        self.assertEqual(scenario.verify_delay_min_total(), 19)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_12_with_20_percent_ack_credit(self):
        result = simulate(get("clock-skew"),
                          get_policy("sev1"))
        score = result.score
        # sev1 timeouts 3m, 5m, 10m: the on-call misses at 3m and
        # the senior acks 9m after being paged, at 12m — 4m late
        # against the 5m timeout.
        self.assertEqual(score.time_to_ack_min, 12)
        self.assertEqual(score.time_to_mitigate_min, 52)
        self.assertEqual(score.time_to_resolve_min, 72)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 1)
        self.assertEqual(score.ack_late_min, 4)
        self.assertAlmostEqual(score.ack_credit, 0.2)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 15 (one escalation) - 7 (12m to ack past the 5m
        # grace) - 18 (52m to mitigate past the 15m grace, halved)
        # = 60, and the 4m-late ack keeps 20% of it: 60 x 0.2 =
        # 12.
        self.assertEqual(score.points, 12)
        # Downtime 52m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 52)
        self.assertEqual(score.error_budget_burn_pct, 120.4)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 2)
        self.assertEqual([step.outcome for step in chain],
                         ["missed", "acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0, 3])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("clock-skew").impact_stages[:2]))

    def test_verified_per_region_scores_10(self):
        result = simulate(get("clock-skew"),
                          get_policy("sev1"),
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 19)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 6, "eu-west": 9})
        # The senior acks at 12m, so the checks land at 16m, 22m
        # and 31m: the 9m eu-west check is what pushes mitigation
        # to 71m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(16, "us-east"), (22, "us-west"), (31, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (4m)",
             "fix confirmed in us-west (6m)",
             "fix confirmed in eu-west (9m)"])
        self.assertEqual(score.time_to_mitigate_min, 71)
        self.assertEqual(score.time_to_resolve_min, 91)
        # 100 - 15 (one escalation) - 7 (12m to ack past the 5m
        # grace) - 28 (71m to mitigate past the 15m grace, halved)
        # = 50, and the 4m-late ack keeps 20% of it: 50 x 0.2 =
        # 10 — one point below the 11 the 3m-default costs scored.
        self.assertEqual(score.points, 10)
        self.assertEqual(score.downtime_min, 71)
        self.assertEqual(score.error_budget_burn_pct, 164.4)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 4m, us-west 6m, eu-west 9m, +19m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 4, "us-west": 6, "eu-west": 9})

    def test_what_if_turning_verification_on_costs_two_points(self):
        base = simulate(get("clock-skew"),
                        get_policy("sev1"))
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 10)
        self.assertEqual(outcome.points_delta, -2)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("clock-skew"), get_policy("sev1"),
            input_stream=io.StringIO(
                "wait\nack 9\nmitigate 40\nresolve 20\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("clock-skew"),
                       get_policy("sev1"),
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 10)
        plain_drill = run_drill(
            get("clock-skew"), get_policy("sev1"),
            input_stream=io.StringIO(
                "wait\nack 9\nmitigate 40\nresolve 20\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("clock-skew"),
                             get_policy("sev1"))
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 12)

    def test_template_round_trips_clock_skew(self):
        data = scenario_to_dict(get("clock-skew"))
        self.assertEqual(data["ack_delay_min"], [None, 9])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 4, "us-west": 6, "eu-west": 9})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump({"scenarios": {"clock-skew": data}},
                      handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["clock-skew"],
                         get("clock-skew"))

    def test_shift_runs_clock_skew_like_a_run(self):
        # clock-skew alone burns 120.4% of the budget, so a shift
        # that schedules it first ends early: disk-full is skipped.
        shift = simulate_shift(
            [get("clock-skew"), get("disk-full")],
            get_policy("sev1"), slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [12])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["disk-full"])
        self.assertEqual(shift.total_burn_pct, 120.4)
        self.assertEqual(shift.shift_points, 6)
        verified = simulate_shift(
            [get("clock-skew")], get_policy("sev1"),
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [10])
        self.assertEqual(verified.total_burn_pct, 164.4)

    def test_cli_runs_clock_skew_sev1(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "clock-skew", "--policy", "sev1"]), 0)
        self.assertIn("12/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "clock-skew", "--policy", "sev1",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     19m "
            "(us-east 4m, us-west 6m, eu-west 9m)", out)
        self.assertIn("10/100", out)


class TestSearchIndexCorruptionScenario(unittest.TestCase):
    """search-index-corruption: a bad deploy and a disk fault corrupt
    the search index, so queries return stale or wrong results.

    There is no clean alert — the queries succeed, they just return
    the wrong answers — so the team only finds out from user reports.
    The on-call's page is buried under zero-result-search alerts, so
    they miss; the senior is chasing a checkout discrepancy and acks
    2m late against the sev1 policy's 5m window, so the late ack
    keeps 60% of the score. Without verification the incident
    mitigates in 55m and scores 36; verifying a sample of known
    queries in every region costs 22m — 5m in us-east, 7m in us-west
    and 10m in eu-west, where the index shard is largest and takes
    longest to rebuild — so mitigation lands at 77m and the score
    drops to 29, 5 points below the 34 the 3m-default costs scored.
    """

    def test_search_index_corruption_scenario(self):
        scenario = get("search-index-corruption")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "search-index")
        self.assertEqual(scenario.ack_delay_min, (None, 7))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 5, "us-west": 7, "eu-west": 10})
        self.assertEqual(scenario.verify_delay_min_total(), 22)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_36_with_60_percent_ack_credit(self):
        result = simulate(get("search-index-corruption"),
                          get_policy("sev1"))
        score = result.score
        # sev1 timeouts 3m, 5m, 10m: the on-call misses at 3m and
        # the senior acks 7m after being paged, at 10m — 2m late
        # against the 5m timeout.
        self.assertEqual(score.time_to_ack_min, 10)
        self.assertEqual(score.time_to_mitigate_min, 55)
        self.assertEqual(score.time_to_resolve_min, 70)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 1)
        self.assertEqual(score.ack_late_min, 2)
        self.assertAlmostEqual(score.ack_credit, 0.6)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 15 (one escalation) - 5 (10m to ack past the 5m
        # grace) - 20 (55m to mitigate past the 15m grace, halved)
        # = 60, and the 2m-late ack keeps 60% of it: 60 x 0.6 =
        # 36.
        self.assertEqual(score.points, 36)
        # Downtime 55m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 55)
        self.assertEqual(score.error_budget_burn_pct, 127.3)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 2)
        self.assertEqual([step.outcome for step in chain],
                         ["missed", "acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0, 3])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("search-index-corruption").impact_stages[:2]))

    def test_verified_per_region_scores_29(self):
        result = simulate(get("search-index-corruption"),
                          get_policy("sev1"),
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 22)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 5, "us-west": 7, "eu-west": 10})
        # The senior acks at 10m, so the checks land at 15m, 22m
        # and 32m: the 10m eu-west check is what pushes mitigation
        # to 77m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(15, "us-east"), (22, "us-west"), (32, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (5m)",
             "fix confirmed in us-west (7m)",
             "fix confirmed in eu-west (10m)"])
        self.assertEqual(score.time_to_mitigate_min, 77)
        self.assertEqual(score.time_to_resolve_min, 92)
        # 100 - 15 (one escalation) - 5 (10m to ack past the 5m
        # grace) - 31 (77m to mitigate past the 15m grace, halved)
        # = 49, and the 2m-late ack keeps 60% of it: 49 x 0.6 =
        # 29.4, rounded to 29 — five points below the 34 the
        # 3m-default costs scored.
        self.assertEqual(score.points, 29)
        self.assertEqual(score.downtime_min, 77)
        self.assertEqual(score.error_budget_burn_pct, 178.2)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 5m, us-west 7m, eu-west 10m, +22m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 5, "us-west": 7, "eu-west": 10})

    def test_what_if_turning_verification_on_costs_seven_points(self):
        base = simulate(get("search-index-corruption"),
                        get_policy("sev1"))
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 29)
        self.assertEqual(outcome.points_delta, -7)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("search-index-corruption"), get_policy("sev1"),
            input_stream=io.StringIO(
                "wait\nack 7\nmitigate 45\nresolve 15\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("search-index-corruption"),
                       get_policy("sev1"),
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 29)
        plain_drill = run_drill(
            get("search-index-corruption"), get_policy("sev1"),
            input_stream=io.StringIO(
                "wait\nack 7\nmitigate 45\nresolve 15\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("search-index-corruption"),
                             get_policy("sev1"))
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 36)

    def test_template_round_trips_search_index_corruption(self):
        data = scenario_to_dict(get("search-index-corruption"))
        self.assertEqual(data["ack_delay_min"], [None, 7])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 5, "us-west": 7, "eu-west": 10})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump({"scenarios": {"search-index-corruption": data}},
                      handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["search-index-corruption"],
                         get("search-index-corruption"))

    def test_shift_runs_search_index_corruption_like_a_run(self):
        # search-index-corruption alone burns 127.3% of the budget,
        # so a shift that schedules it first ends early: disk-full
        # is skipped.
        shift = simulate_shift(
            [get("search-index-corruption"), get("disk-full")],
            get_policy("sev1"), slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [36])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["disk-full"])
        self.assertEqual(shift.total_burn_pct, 127.3)
        self.assertEqual(shift.shift_points, 18)
        verified = simulate_shift(
            [get("search-index-corruption")], get_policy("sev1"),
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [29])
        self.assertEqual(verified.total_burn_pct, 178.2)

    def test_cli_runs_search_index_corruption_sev1(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "search-index-corruption", "--policy", "sev1"]), 0)
        self.assertIn("36/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "search-index-corruption", "--policy", "sev1",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     22m "
            "(us-east 5m, us-west 7m, eu-west 10m)", out)
        self.assertIn("29/100", out)


class TestObjectStorageOutageScenario(unittest.TestCase):
    """object-storage-outage: a bad gateway deploy corrupts the
    object store's metadata index, so product images 404, uploads
    return 500s and receipts cannot be fetched.

    The primary acks in 3m, on time against the standard policy's 5m
    window, so there is no miss and no escalation and the full ack
    credit is kept — the first built-in run whose score is driven by
    a long mitigation rather than by ack trouble: it mitigates in
    43m and scores 86, burning 99.5% of the monthly error budget —
    just under the whole budget unverified. Verifying a sample of
    known objects in every region costs 19m — 4m in us-east, 6m in
    us-west and 9m in eu-west, where the replica lags the primary
    longest — so mitigation lands at 62m and the score drops to 77,
    5 points below the 82 the 3m-default costs scored, and the burn
    crosses the budget at 143.5%.
    """

    def test_object_storage_outage_scenario(self):
        scenario = get("object-storage-outage")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "media-store")
        self.assertEqual(scenario.ack_delay_min, (3,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 6, "eu-west": 9})
        self.assertEqual(scenario.verify_delay_min_total(), 19)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_86_with_full_ack_credit(self):
        result = simulate(get("object-storage-outage"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 3m after
        # being paged, on time, so nobody escalates.
        self.assertEqual(score.time_to_ack_min, 3)
        self.assertEqual(score.time_to_mitigate_min, 43)
        self.assertEqual(score.time_to_resolve_min, 58)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (no escalations) - 0 (3m to ack inside the 5m
        # grace) - 14 (43m to mitigate past the 15m grace, halved)
        # = 86, and the on-time ack keeps all of it.
        self.assertEqual(score.points, 86)
        # Downtime 43m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 43)
        self.assertEqual(score.error_budget_burn_pct, 99.5)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain], [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("object-storage-outage").impact_stages[:1]))

    def test_verified_per_region_scores_77(self):
        result = simulate(get("object-storage-outage"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 19)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 6, "eu-west": 9})
        # The primary acks at 3m, so the checks land at 7m, 13m
        # and 22m: the 9m eu-west check is what pushes mitigation
        # to 62m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(7, "us-east"), (13, "us-west"), (22, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (4m)",
             "fix confirmed in us-west (6m)",
             "fix confirmed in eu-west (9m)"])
        self.assertEqual(score.time_to_mitigate_min, 62)
        self.assertEqual(score.time_to_resolve_min, 77)
        # 100 - 0 - 0 - 23 (62m to mitigate past the 15m grace,
        # halved) = 77 — five points below the 82 the 3m-default
        # costs scored.
        self.assertEqual(score.points, 77)
        self.assertEqual(score.downtime_min, 62)
        self.assertEqual(score.error_budget_burn_pct, 143.5)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 4m, us-west 6m, eu-west 9m, +19m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 4, "us-west": 6, "eu-west": 9})

    def test_what_if_turning_verification_on_costs_nine_points(self):
        base = simulate(get("object-storage-outage"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 77)
        self.assertEqual(outcome.points_delta, -9)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("object-storage-outage"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 40\nresolve 15\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("object-storage-outage"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 77)
        plain_drill = run_drill(
            get("object-storage-outage"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 40\nresolve 15\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("object-storage-outage"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 86)

    def test_template_round_trips_object_storage_outage(self):
        data = scenario_to_dict(get("object-storage-outage"))
        self.assertEqual(data["ack_delay_min"], [3])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 4, "us-west": 6, "eu-west": 9})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump({"scenarios": {"object-storage-outage": data}},
                      handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["object-storage-outage"],
                         get("object-storage-outage"))

    def test_shift_runs_object_storage_outage_like_a_run(self):
        # object-storage-outage burns 99.5% of the budget, so a shift
        # that schedules it first still runs disk-full — the two
        # together burn 152.8%, so the shift ends exhausted and
        # latency-spike is skipped.
        shift = simulate_shift(
            [get("object-storage-outage"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [86, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 152.8)
        self.assertEqual(shift.shift_points, 60.7)
        verified = simulate_shift(
            [get("object-storage-outage")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [77])
        self.assertEqual(verified.total_burn_pct, 143.5)

    def test_cli_runs_object_storage_outage(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "object-storage-outage"]), 0)
        self.assertIn("86/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "object-storage-outage",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     19m "
            "(us-east 4m, us-west 6m, eu-west 9m)", out)
        self.assertIn("77/100", out)


class TestContainerRegistryOutageScenario(unittest.TestCase):
    """container-registry-outage: the container registry stops
    serving image pulls, so new deploys fail at the pull step,
    rollbacks are blocked and any node that restarts cannot pull
    its image and stays down.

    The primary acks in 4m, on time against the standard policy's
    5m window, so there is no miss and no escalation and the full
    ack credit is kept — the second built-in run whose score is
    driven by a long mitigation rather than by ack trouble: it
    mitigates in 39m and scores 88, burning 90.3% of the monthly
    error budget. Verifying a known image pulls and starts in
    every region costs 20m — 3m in us-east, 6m in us-west and 11m
    in eu-west, where the mirror is coldest — so mitigation lands
    at 59m and the score drops to 78, 6 points below the 84 the
    3m-default costs scored, and the burn crosses the budget at
    136.6%.
    """

    def test_container_registry_outage_scenario(self):
        scenario = get("container-registry-outage")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "image-registry")
        self.assertEqual(scenario.ack_delay_min, (4,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 6, "eu-west": 11})
        self.assertEqual(scenario.verify_delay_min_total(), 20)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_88_with_full_ack_credit(self):
        result = simulate(get("container-registry-outage"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 4m after
        # being paged, on time, so nobody escalates.
        self.assertEqual(score.time_to_ack_min, 4)
        self.assertEqual(score.time_to_mitigate_min, 39)
        self.assertEqual(score.time_to_resolve_min, 54)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (no escalations) - 0 (4m to ack inside the 5m
        # grace) - 12 (39m to mitigate past the 15m grace, halved)
        # = 88, and the on-time ack keeps all of it.
        self.assertEqual(score.points, 88)
        # Downtime 39m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 39)
        self.assertEqual(score.error_budget_burn_pct, 90.3)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain], [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("container-registry-outage").impact_stages[:1]))

    def test_verified_per_region_scores_78(self):
        result = simulate(get("container-registry-outage"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 20)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 6, "eu-west": 11})
        # The primary acks at 4m, so the checks land at 7m, 13m
        # and 24m: the 11m eu-west check is what pushes mitigation
        # to 59m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(7, "us-east"), (13, "us-west"), (24, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (3m)",
             "fix confirmed in us-west (6m)",
             "fix confirmed in eu-west (11m)"])
        self.assertEqual(score.time_to_mitigate_min, 59)
        self.assertEqual(score.time_to_resolve_min, 74)
        # 100 - 0 - 0 - 22 (59m to mitigate past the 15m grace,
        # halved) = 78 — six points below the 84 the 3m-default
        # costs scored.
        self.assertEqual(score.points, 78)
        self.assertEqual(score.downtime_min, 59)
        self.assertEqual(score.error_budget_burn_pct, 136.6)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 3m, us-west 6m, eu-west 11m, +20m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 3, "us-west": 6, "eu-west": 11})

    def test_what_if_turning_verification_on_costs_ten_points(self):
        base = simulate(get("container-registry-outage"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 78)
        self.assertEqual(outcome.points_delta, -10)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("container-registry-outage"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 35\nresolve 15\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("container-registry-outage"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 78)
        plain_drill = run_drill(
            get("container-registry-outage"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 35\nresolve 15\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("container-registry-outage"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 88)

    def test_template_round_trips_container_registry_outage(self):
        data = scenario_to_dict(get("container-registry-outage"))
        self.assertEqual(data["ack_delay_min"], [4])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 3, "us-west": 6, "eu-west": 11})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump({"scenarios": {"container-registry-outage": data}},
                      handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["container-registry-outage"],
                         get("container-registry-outage"))

    def test_shift_runs_container_registry_outage_like_a_run(self):
        # container-registry-outage burns 90.3% of the budget, so
        # a shift that schedules it first still runs disk-full —
        # the two together burn 143.5%, so the shift ends exhausted
        # and latency-spike is skipped.
        shift = simulate_shift(
            [get("container-registry-outage"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [88, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 143.5)
        self.assertEqual(shift.shift_points, 61.3)
        verified = simulate_shift(
            [get("container-registry-outage")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [78])
        self.assertEqual(verified.total_burn_pct, 136.6)

    def test_cli_runs_container_registry_outage(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "container-registry-outage"]), 0)
        self.assertIn("88/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "container-registry-outage",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     20m "
            "(us-east 3m, us-west 6m, eu-west 11m)", out)
        self.assertIn("78/100", out)


class TestKafkaOutageScenario(unittest.TestCase):
    """kafka-outage: the message broker cluster loses quorum, so
    producers cannot publish and consumers stall, and order events
    stop flowing — orders are still placed, but fulfilment, email
    and inventory never hear about them.

    The primary acks in 3m, on time against the standard policy's
    5m window, so there is no miss and no escalation and the full
    ack credit is kept — the third built-in run whose score is
    driven by a long mitigation rather than by ack trouble: it
    mitigates in 33m and scores 91, burning 76.4% of the monthly
    error budget. Verifying a test event publishes and is consumed
    in every region costs 16m — 2m in us-east, 5m in us-west and 9m
    in eu-west, where the consumers lag longest — so mitigation
    lands at 49m and the score drops to 83, 4 points below the 87
    the 3m-default costs scored, and the burn crosses the budget
    at 113.4%.
    """

    def test_kafka_outage_scenario(self):
        scenario = get("kafka-outage")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "orders-events")
        self.assertEqual(scenario.ack_delay_min, (3,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 2, "us-west": 5, "eu-west": 9})
        self.assertEqual(scenario.verify_delay_min_total(), 16)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_91_with_full_ack_credit(self):
        result = simulate(get("kafka-outage"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 3m after
        # being paged, on time, so nobody escalates.
        self.assertEqual(score.time_to_ack_min, 3)
        self.assertEqual(score.time_to_mitigate_min, 33)
        self.assertEqual(score.time_to_resolve_min, 45)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (no escalations) - 0 (3m to ack inside the 5m
        # grace) - 9 (33m to mitigate past the 15m grace, halved)
        # = 91, and the on-time ack keeps all of it.
        self.assertEqual(score.points, 91)
        # Downtime 33m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 33)
        self.assertEqual(score.error_budget_burn_pct, 76.4)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain], [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("kafka-outage").impact_stages[:1]))

    def test_verified_per_region_scores_83(self):
        result = simulate(get("kafka-outage"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 16)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 2, "us-west": 5, "eu-west": 9})
        # The primary acks at 3m, so the checks land at 5m, 10m
        # and 19m: the 9m eu-west check is what pushes mitigation
        # to 49m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(5, "us-east"), (10, "us-west"), (19, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (2m)",
             "fix confirmed in us-west (5m)",
             "fix confirmed in eu-west (9m)"])
        self.assertEqual(score.time_to_mitigate_min, 49)
        self.assertEqual(score.time_to_resolve_min, 61)
        # 100 - 0 - 0 - 17 (49m to mitigate past the 15m grace,
        # halved) = 83 — four points below the 87 the 3m-default
        # costs scored.
        self.assertEqual(score.points, 83)
        self.assertEqual(score.downtime_min, 49)
        self.assertEqual(score.error_budget_burn_pct, 113.4)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 2m, us-west 5m, eu-west 9m, +16m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 2, "us-west": 5, "eu-west": 9})

    def test_what_if_turning_verification_on_costs_eight_points(self):
        base = simulate(get("kafka-outage"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 83)
        self.assertEqual(outcome.points_delta, -8)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("kafka-outage"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 30\nresolve 12\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("kafka-outage"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 83)
        plain_drill = run_drill(
            get("kafka-outage"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 30\nresolve 12\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("kafka-outage"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 91)

    def test_template_round_trips_kafka_outage(self):
        data = scenario_to_dict(get("kafka-outage"))
        self.assertEqual(data["ack_delay_min"], [3])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 2, "us-west": 5, "eu-west": 9})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump({"scenarios": {"kafka-outage": data}},
                      handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["kafka-outage"],
                         get("kafka-outage"))

    def test_shift_runs_kafka_outage_like_a_run(self):
        # kafka-outage burns 76.4% of the budget, so a shift that
        # schedules it first still runs disk-full — the two
        # together burn 129.6%, so the shift ends exhausted and
        # latency-spike is skipped.
        shift = simulate_shift(
            [get("kafka-outage"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [91, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 129.6)
        self.assertEqual(shift.shift_points, 62.3)
        verified = simulate_shift(
            [get("kafka-outage")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [83])
        self.assertEqual(verified.total_burn_pct, 113.4)

    def test_cli_runs_kafka_outage(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "kafka-outage"]), 0)
        self.assertIn("91/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "kafka-outage",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     16m "
            "(us-east 2m, us-west 5m, eu-west 9m)", out)
        self.assertIn("83/100", out)


class TestKubernetesControlPlaneOutageScenario(unittest.TestCase):
    """kubernetes-control-plane-outage: the Kubernetes control
    plane goes down, so kubectl commands fail, rollouts stick and
    no new pods can be scheduled — deploys and scaling are blocked,
    while running workloads keep serving until they need a restart
    or a new replica.

    The primary acks in 3m, on time against the standard policy's
    5m window, so there is no miss and no escalation and the full
    ack credit is kept — the fourth built-in run whose score is
    driven by a long mitigation rather than by ack trouble: it
    mitigates in 41m and scores 87, burning 94.9% of the monthly
    error budget. Verifying a test deploy rolls out and scales in
    every region costs 19m — 3m in us-east, 6m in us-west and 10m
    in eu-west, where the standby control plane is coldest — so
    mitigation lands at 60m and the score drops to 78, 5 points
    below the 83 the 3m-default costs scored, and the burn crosses
    the budget at 138.9%.
    """

    def test_kubernetes_control_plane_outage_scenario(self):
        scenario = get("kubernetes-control-plane-outage")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "kubernetes-control-plane")
        self.assertEqual(scenario.ack_delay_min, (3,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 6, "eu-west": 10})
        self.assertEqual(scenario.verify_delay_min_total(), 19)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_87_with_full_ack_credit(self):
        result = simulate(get("kubernetes-control-plane-outage"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 3m after
        # being paged, on time, so nobody escalates.
        self.assertEqual(score.time_to_ack_min, 3)
        self.assertEqual(score.time_to_mitigate_min, 41)
        self.assertEqual(score.time_to_resolve_min, 53)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (no escalations) - 0 (3m to ack inside the 5m
        # grace) - 13 (41m to mitigate past the 15m grace, halved)
        # = 87, and the on-time ack keeps all of it.
        self.assertEqual(score.points, 87)
        # Downtime 41m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 41)
        self.assertEqual(score.error_budget_burn_pct, 94.9)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain], [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("kubernetes-control-plane-outage")
                 .impact_stages[:1]))

    def test_verified_per_region_scores_78(self):
        result = simulate(get("kubernetes-control-plane-outage"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 19)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 6, "eu-west": 10})
        # The primary acks at 3m, so the checks land at 6m, 12m
        # and 22m: the 10m eu-west check is what pushes mitigation
        # to 60m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(6, "us-east"), (12, "us-west"), (22, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (3m)",
             "fix confirmed in us-west (6m)",
             "fix confirmed in eu-west (10m)"])
        self.assertEqual(score.time_to_mitigate_min, 60)
        self.assertEqual(score.time_to_resolve_min, 72)
        # 100 - 0 - 0 - 22 (60m to mitigate past the 15m grace,
        # halved) = 78 — five points below the 83 the 3m-default
        # costs scored.
        self.assertEqual(score.points, 78)
        self.assertEqual(score.downtime_min, 60)
        self.assertEqual(score.error_budget_burn_pct, 138.9)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 3m, us-west 6m, eu-west 10m, +19m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 3, "us-west": 6, "eu-west": 10})

    def test_what_if_turning_verification_on_costs_nine_points(self):
        base = simulate(get("kubernetes-control-plane-outage"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 78)
        self.assertEqual(outcome.points_delta, -9)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("kubernetes-control-plane-outage"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 38\nresolve 12\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("kubernetes-control-plane-outage"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 78)
        plain_drill = run_drill(
            get("kubernetes-control-plane-outage"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 38\nresolve 12\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("kubernetes-control-plane-outage"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 87)

    def test_template_round_trips_kubernetes_control_plane_outage(self):
        data = scenario_to_dict(
            get("kubernetes-control-plane-outage"))
        self.assertEqual(data["ack_delay_min"], [3])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 3, "us-west": 6, "eu-west": 10})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {
                    "kubernetes-control-plane-outage": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["kubernetes-control-plane-outage"],
                         get("kubernetes-control-plane-outage"))

    def test_shift_runs_kubernetes_control_plane_outage_like_a_run(self):
        # kubernetes-control-plane-outage burns 94.9% of the
        # budget, so a shift that schedules it first still runs
        # disk-full — the two together burn 148.1%, so the shift
        # ends exhausted and latency-spike is skipped.
        shift = simulate_shift(
            [get("kubernetes-control-plane-outage"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [87, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 148.1)
        # Skipped incidents count as 0 in the shift mean:
        # (87 + 96 + 0) / 3 = 61.0.
        self.assertEqual(shift.shift_points, 61.0)
        verified = simulate_shift(
            [get("kubernetes-control-plane-outage")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [78])
        self.assertEqual(verified.total_burn_pct, 138.9)

    def test_cli_runs_kubernetes_control_plane_outage(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "kubernetes-control-plane-outage"]), 0)
        self.assertIn("87/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "kubernetes-control-plane-outage",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     19m "
            "(us-east 3m, us-west 6m, eu-west 10m)", out)
        self.assertIn("78/100", out)


class TestLoadBalancerIngressOutageScenario(unittest.TestCase):
    """load-balancer-ingress-outage: a bad ingress config deploy
    sends all external traffic to a decommissioned backend pool,
    so every request 502s or times out at the edge while the
    services behind the load balancer stay healthy.

    The primary acks in 3m, on time against the standard policy's
    5m window, so there is no miss and no escalation and the full
    ack credit is kept — the fifth built-in run whose score is
    driven by a long mitigation rather than by ack trouble: it
    mitigates in 37m and scores 89, burning 85.6% of the monthly
    error budget. Verifying a staged test request through the load
    balancer in every region costs 21m — 3m in us-east, 7m in
    us-west and 11m in eu-west, where the standby ingress has to
    drain the bad config from its cache and re-register its
    backends — so mitigation lands at 58m and the score drops to
    79, 6 points below the 85 the 3m-default costs scored, and the
    burn crosses the budget at 134.3%.
    """

    def test_load_balancer_ingress_outage_scenario(self):
        scenario = get("load-balancer-ingress-outage")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "edge-ingress")
        self.assertEqual(scenario.ack_delay_min, (3,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 7, "eu-west": 11})
        self.assertEqual(scenario.verify_delay_min_total(), 21)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_89_with_full_ack_credit(self):
        result = simulate(get("load-balancer-ingress-outage"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 3m after
        # being paged, on time, so nobody escalates.
        self.assertEqual(score.time_to_ack_min, 3)
        self.assertEqual(score.time_to_mitigate_min, 37)
        self.assertEqual(score.time_to_resolve_min, 51)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (no escalations) - 0 (3m to ack inside the 5m
        # grace) - 11 (37m to mitigate past the 15m grace, halved)
        # = 89, and the on-time ack keeps all of it.
        self.assertEqual(score.points, 89)
        # Downtime 37m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 37)
        self.assertEqual(score.error_budget_burn_pct, 85.6)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain], [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("load-balancer-ingress-outage")
                 .impact_stages[:1]))

    def test_verified_per_region_scores_79(self):
        result = simulate(get("load-balancer-ingress-outage"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 21)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 7, "eu-west": 11})
        # The primary acks at 3m, so the checks land at 6m, 13m
        # and 24m: the 11m eu-west check is what pushes mitigation
        # to 58m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(6, "us-east"), (13, "us-west"), (24, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (3m)",
             "fix confirmed in us-west (7m)",
             "fix confirmed in eu-west (11m)"])
        self.assertEqual(score.time_to_mitigate_min, 58)
        self.assertEqual(score.time_to_resolve_min, 72)
        # 100 - 0 - 0 - 21 (58m to mitigate past the 15m grace,
        # halved) = 79 — six points below the 85 the 3m-default
        # costs scored.
        self.assertEqual(score.points, 79)
        self.assertEqual(score.downtime_min, 58)
        self.assertEqual(score.error_budget_burn_pct, 134.3)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 3m, us-west 7m, eu-west 11m, +21m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 3, "us-west": 7, "eu-west": 11})

    def test_what_if_turning_verification_on_costs_ten_points(self):
        base = simulate(get("load-balancer-ingress-outage"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 79)
        self.assertEqual(outcome.points_delta, -10)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("load-balancer-ingress-outage"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 34\nresolve 14\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("load-balancer-ingress-outage"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 79)
        plain_drill = run_drill(
            get("load-balancer-ingress-outage"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 34\nresolve 14\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("load-balancer-ingress-outage"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 89)

    def test_template_round_trips_load_balancer_ingress_outage(self):
        data = scenario_to_dict(
            get("load-balancer-ingress-outage"))
        self.assertEqual(data["ack_delay_min"], [3])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 3, "us-west": 7, "eu-west": 11})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {
                    "load-balancer-ingress-outage": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["load-balancer-ingress-outage"],
                         get("load-balancer-ingress-outage"))

    def test_shift_runs_load_balancer_ingress_outage_like_a_run(self):
        # load-balancer-ingress-outage burns 85.6% of the budget,
        # so a shift that schedules it first still runs disk-full
        # — the two together burn 138.9%, so the shift ends
        # exhausted and latency-spike is skipped.
        shift = simulate_shift(
            [get("load-balancer-ingress-outage"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [89, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 138.9)
        # Skipped incidents count as 0 in the shift mean:
        # (89 + 96 + 0) / 3 = 61.7.
        self.assertEqual(shift.shift_points, 61.7)
        verified = simulate_shift(
            [get("load-balancer-ingress-outage")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [79])
        self.assertEqual(verified.total_burn_pct, 134.3)

    def test_cli_runs_load_balancer_ingress_outage(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "load-balancer-ingress-outage"]), 0)
        self.assertIn("89/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "load-balancer-ingress-outage",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     21m "
            "(us-east 3m, us-west 7m, eu-west 11m)", out)
        self.assertIn("79/100", out)


class TestCicdPipelineOutageScenario(unittest.TestCase):
    """cicd-pipeline-outage: a bad runner-fleet upgrade takes the
    CI/CD runners offline and corrupts the job queue's scheduler
    state, so builds queue and never start, deploys block and
    rollbacks are unavailable because the rollback path runs
    through the same pipeline, while the services already running
    stay healthy.

    The primary acks in 3m, on time against the standard policy's
    5m window, so there is no miss and no escalation and the full
    ack credit is kept — the sixth built-in run whose score is
    driven by a long mitigation rather than by ack trouble: it
    mitigates in 39m and scores 88, burning 90.3% of the monthly
    error budget. Verifying a test pipeline runs green in every
    region costs 20m — 4m in us-east, 6m in us-west and 10m in
    eu-west, where the standby fleet has to rebuild its image
    cache before a build can run — so mitigation lands at 59m and
    the score drops to 78, 6 points below the 84 the 3m-default
    costs scored, and the burn crosses the budget at 136.6%.
    """

    def test_cicd_pipeline_outage_scenario(self):
        scenario = get("cicd-pipeline-outage")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "ci-cd-pipeline")
        self.assertEqual(scenario.ack_delay_min, (3,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 6, "eu-west": 10})
        self.assertEqual(scenario.verify_delay_min_total(), 20)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_88_with_full_ack_credit(self):
        result = simulate(get("cicd-pipeline-outage"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 3m after
        # being paged, on time, so nobody escalates.
        self.assertEqual(score.time_to_ack_min, 3)
        self.assertEqual(score.time_to_mitigate_min, 39)
        self.assertEqual(score.time_to_resolve_min, 54)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (no escalations) - 0 (3m to ack inside the 5m
        # grace) - 12 (39m to mitigate past the 15m grace, halved)
        # = 88, and the on-time ack keeps all of it.
        self.assertEqual(score.points, 88)
        # Downtime 39m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 39)
        self.assertEqual(score.error_budget_burn_pct, 90.3)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain], [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("cicd-pipeline-outage")
                 .impact_stages[:1]))

    def test_verified_per_region_scores_78(self):
        result = simulate(get("cicd-pipeline-outage"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 20)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 6, "eu-west": 10})
        # The primary acks at 3m, so the checks land at 7m, 13m
        # and 23m: the 10m eu-west check is what pushes mitigation
        # to 59m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(7, "us-east"), (13, "us-west"), (23, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (4m)",
             "fix confirmed in us-west (6m)",
             "fix confirmed in eu-west (10m)"])
        self.assertEqual(score.time_to_mitigate_min, 59)
        self.assertEqual(score.time_to_resolve_min, 74)
        # 100 - 0 - 0 - 22 (59m to mitigate past the 15m grace,
        # halved) = 78 — six points below the 84 the 3m-default
        # costs scored.
        self.assertEqual(score.points, 78)
        self.assertEqual(score.downtime_min, 59)
        self.assertEqual(score.error_budget_burn_pct, 136.6)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 4m, us-west 6m, eu-west 10m, +20m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 4, "us-west": 6, "eu-west": 10})

    def test_what_if_turning_verification_on_costs_ten_points(self):
        base = simulate(get("cicd-pipeline-outage"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 78)
        self.assertEqual(outcome.points_delta, -10)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("cicd-pipeline-outage"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 36\nresolve 15\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("cicd-pipeline-outage"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 78)
        plain_drill = run_drill(
            get("cicd-pipeline-outage"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 36\nresolve 15\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("cicd-pipeline-outage"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 88)

    def test_template_round_trips_cicd_pipeline_outage(self):
        data = scenario_to_dict(
            get("cicd-pipeline-outage"))
        self.assertEqual(data["ack_delay_min"], [3])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 4, "us-west": 6, "eu-west": 10})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {
                    "cicd-pipeline-outage": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["cicd-pipeline-outage"],
                         get("cicd-pipeline-outage"))

    def test_shift_runs_cicd_pipeline_outage_like_a_run(self):
        # cicd-pipeline-outage burns 90.3% of the budget,
        # so a shift that schedules it first still runs disk-full
        # — the two together burn 143.5%, so the shift ends
        # exhausted and latency-spike is skipped.
        shift = simulate_shift(
            [get("cicd-pipeline-outage"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [88, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 143.5)
        # Skipped incidents count as 0 in the shift mean:
        # (88 + 96 + 0) / 3 = 61.3.
        self.assertEqual(shift.shift_points, 61.3)
        verified = simulate_shift(
            [get("cicd-pipeline-outage")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [78])
        self.assertEqual(verified.total_burn_pct, 136.6)

    def test_cli_runs_cicd_pipeline_outage(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "cicd-pipeline-outage"]), 0)
        self.assertIn("88/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "cicd-pipeline-outage",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     20m "
            "(us-east 4m, us-west 6m, eu-west 10m)", out)
        self.assertIn("78/100", out)


class TestObservabilityOutageScenario(unittest.TestCase):
    """observability-outage: the metrics and logs pipeline goes down,
    so dashboards go blank and alerts stop firing — the alerting
    that would have paged the team rides the same pipeline that
    just died, so the primary's page never arrives and the chain
    moves on after the timeout.

    The secondary notices the blank dashboards and acks 1m late
    against the standard policy's 5m window, so the late ack keeps
    only 80% of the score — the first built-in run exercising a
    miss by the first level with a 1m-late ack by the second level:
    it acks at 11m, mitigates in 46m and scores 51, burning 106.5%
    of the monthly error budget. Verifying a test metric actually
    lands in every region costs 19m — 3m in us-east, 6m in us-west
    and 10m in eu-west, where the standby ingesters have to drain
    the deepest backlog before a fresh metric is accepted — so
    mitigation lands at 65m and the score drops to 43, 4 points
    below the 47 the 3m-default costs scored, and the burn crosses
    the budget at 150.5%.
    """

    def test_observability_outage_scenario(self):
        scenario = get("observability-outage")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "telemetry-pipeline")
        self.assertEqual(scenario.ack_delay_min, (None, 6))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 6, "eu-west": 10})
        self.assertEqual(scenario.verify_delay_min_total(), 19)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_51_with_late_ack(self):
        result = simulate(get("observability-outage"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary never gets
        # paged — the alerting rides the dead pipeline — so the
        # chain moves on after the 5m timeout, and the secondary
        # acks 6m after being paged, 1m late.
        self.assertEqual(score.time_to_ack_min, 11)
        self.assertEqual(score.time_to_mitigate_min, 46)
        self.assertEqual(score.time_to_resolve_min, 61)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 1)
        self.assertEqual(score.ack_late_min, 1)
        self.assertAlmostEqual(score.ack_credit, 0.8)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 15 (one escalation) - 6 (11m to ack past the 5m
        # grace) - 15 (46m to mitigate past the 15m grace, halved)
        # = 64, scaled by the 80% ack credit to 51.
        self.assertEqual(score.points, 51)
        # Downtime 46m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 46)
        self.assertEqual(score.error_budget_burn_pct, 106.5)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 2)
        self.assertEqual([step.outcome for step in chain],
                         ["missed", "acked"])
        self.assertEqual([step.paged_at_min for step in chain], [0, 5])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("observability-outage")
                 .impact_stages[:2]))

    def test_verified_per_region_scores_43(self):
        result = simulate(get("observability-outage"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 19)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 6, "eu-west": 10})
        # The secondary acks at 11m, so the checks land at 14m,
        # 20m and 30m: the 10m eu-west check is what pushes
        # mitigation to 65m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(14, "us-east"), (20, "us-west"), (30, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (3m)",
             "fix confirmed in us-west (6m)",
             "fix confirmed in eu-west (10m)"])
        self.assertEqual(score.time_to_mitigate_min, 65)
        self.assertEqual(score.time_to_resolve_min, 80)
        # 100 - 15 - 6 - 25 (65m to mitigate past the 15m grace,
        # halved) = 54, scaled by the 80% ack credit to 43 — four
        # points below the 47 the 3m-default costs scored.
        self.assertEqual(score.points, 43)
        self.assertEqual(score.downtime_min, 65)
        self.assertEqual(score.error_budget_burn_pct, 150.5)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 3m, us-west 6m, eu-west 10m, +19m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 3, "us-west": 6, "eu-west": 10})

    def test_default_cost_run_scores_47(self):
        default = replace(get("observability-outage"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 14m, 17m and
        # 20m for a 9m total, mitigation at 55m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(14, "us-east"), (17, "us-west"), (20, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 55)
        self.assertEqual(result.score.time_to_resolve_min, 70)
        self.assertEqual(result.score.points, 47)
        self.assertEqual(result.score.error_budget_burn_pct, 127.3)

    def test_what_if_turning_verification_on_costs_eight_points(self):
        base = simulate(get("observability-outage"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 43)
        self.assertEqual(outcome.points_delta, -8)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("observability-outage"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "wait\nack 6\nmitigate 35\nresolve 15\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("observability-outage"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 43)
        plain_drill = run_drill(
            get("observability-outage"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "wait\nack 6\nmitigate 35\nresolve 15\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("observability-outage"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 51)

    def test_template_round_trips_observability_outage(self):
        data = scenario_to_dict(
            get("observability-outage"))
        self.assertEqual(data["ack_delay_min"], [None, 6])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 3, "us-west": 6, "eu-west": 10})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {
                    "observability-outage": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["observability-outage"],
                         get("observability-outage"))

    def test_shift_runs_observability_outage_like_a_run(self):
        # observability-outage burns 106.5% of the budget on its
        # own, so a shift that schedules it first skips the
        # incidents after it.
        shift = simulate_shift(
            [get("observability-outage"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [51])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["disk-full", "latency-spike"])
        self.assertEqual(shift.total_burn_pct, 106.5)
        # Skipped incidents count as 0 in the shift mean:
        # (51 + 0 + 0) / 3 = 17.0.
        self.assertEqual(shift.shift_points, 17.0)
        verified = simulate_shift(
            [get("observability-outage")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [43])
        self.assertEqual(verified.total_burn_pct, 150.5)

    def test_cli_runs_observability_outage(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "observability-outage"]), 0)
        self.assertIn("51/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "observability-outage",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     19m "
            "(us-east 3m, us-west 6m, eu-west 10m)", out)
        self.assertIn("43/100", out)


class TestBackupRestoreFailureScenario(unittest.TestCase):
    """backup-restore-failure: the nightly backups silently failed for
    six days, so a bad deploy that corrupts the orders database can
    only be restored from a six-day-old snapshot plus a WAL replay.

    The primary acks 1m late against the standard policy's 5m window,
    so the late ack keeps only 80% of the score — the first built-in
    run exercising a 1m-late ack by the primary: it acks at 6m,
    mitigates in 46m and scores 67, burning 106.5% of the monthly
    error budget. Verifying a restored order reads back in every
    region costs 21m — 4m in us-east, 7m in us-west and 10m in
    eu-west, where the replica restore lags the primary longest —
    so mitigation lands at 67m and the score drops to 58, 5 points
    below the 63 the 3m-default costs scored, and the burn crosses
    the budget at 155.1%.
    """

    def test_backup_restore_failure_scenario(self):
        scenario = get("backup-restore-failure")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "data-backups")
        self.assertEqual(scenario.ack_delay_min, (6,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 7, "eu-west": 10})
        self.assertEqual(scenario.verify_delay_min_total(), 21)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_67_with_late_ack(self):
        result = simulate(get("backup-restore-failure"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 6m after
        # being paged, 1m late — the page arrives while they are
        # staring at a restore console showing no recent backups.
        self.assertEqual(score.time_to_ack_min, 6)
        self.assertEqual(score.time_to_mitigate_min, 46)
        self.assertEqual(score.time_to_resolve_min, 66)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 1)
        self.assertAlmostEqual(score.ack_credit, 0.8)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 1 (6m to ack past the 5m grace) - 15 (46m to
        # mitigate past the 15m grace, halved) = 84, scaled by the
        # 80% ack credit to 67.
        self.assertEqual(score.points, 67)
        # Downtime 46m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 46)
        self.assertEqual(score.error_budget_burn_pct, 106.5)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain], [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("backup-restore-failure")
                 .impact_stages[:1]))

    def test_verified_per_region_scores_58(self):
        result = simulate(get("backup-restore-failure"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 21)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 7, "eu-west": 10})
        # The primary acks at 6m, so the checks land at 10m,
        # 17m and 27m: the 10m eu-west check is what pushes
        # mitigation to 67m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(10, "us-east"), (17, "us-west"), (27, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (4m)",
             "fix confirmed in us-west (7m)",
             "fix confirmed in eu-west (10m)"])
        self.assertEqual(score.time_to_mitigate_min, 67)
        self.assertEqual(score.time_to_resolve_min, 87)
        # 100 - 1 - 26 (67m to mitigate past the 15m grace,
        # halved) = 73, scaled by the 80% ack credit to 58 — five
        # points below the 63 the 3m-default costs scored.
        self.assertEqual(score.points, 58)
        self.assertEqual(score.downtime_min, 67)
        self.assertEqual(score.error_budget_burn_pct, 155.1)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 4m, us-west 7m, eu-west 10m, +21m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 4, "us-west": 7, "eu-west": 10})

    def test_default_cost_run_scores_63(self):
        default = replace(get("backup-restore-failure"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 9m, 12m and
        # 15m for a 9m total, mitigation at 55m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(9, "us-east"), (12, "us-west"), (15, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 55)
        self.assertEqual(result.score.time_to_resolve_min, 75)
        self.assertEqual(result.score.points, 63)
        self.assertEqual(result.score.error_budget_burn_pct, 127.3)

    def test_what_if_turning_verification_on_costs_nine_points(self):
        base = simulate(get("backup-restore-failure"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 58)
        self.assertEqual(outcome.points_delta, -9)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("backup-restore-failure"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 6\nmitigate 40\nresolve 20\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("backup-restore-failure"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 58)
        plain_drill = run_drill(
            get("backup-restore-failure"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 6\nmitigate 40\nresolve 20\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("backup-restore-failure"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 67)

    def test_template_round_trips_backup_restore_failure(self):
        data = scenario_to_dict(
            get("backup-restore-failure"))
        self.assertEqual(data["ack_delay_min"], [6])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 4, "us-west": 7, "eu-west": 10})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {
                    "backup-restore-failure": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["backup-restore-failure"],
                         get("backup-restore-failure"))

    def test_shift_runs_backup_restore_failure_like_a_run(self):
        # backup-restore-failure burns 106.5% of the budget on its
        # own, so a shift that schedules it first skips the
        # incidents after it.
        shift = simulate_shift(
            [get("backup-restore-failure"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [67])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["disk-full", "latency-spike"])
        self.assertEqual(shift.total_burn_pct, 106.5)
        # Skipped incidents count as 0 in the shift mean:
        # (67 + 0 + 0) / 3 = 22.3.
        self.assertEqual(shift.shift_points, 22.3)
        verified = simulate_shift(
            [get("backup-restore-failure")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [58])
        self.assertEqual(verified.total_burn_pct, 155.1)

    def test_cli_runs_backup_restore_failure(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "backup-restore-failure"]), 0)
        self.assertIn("67/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "backup-restore-failure",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     21m "
            "(us-east 4m, us-west 7m, eu-west 10m)", out)
        self.assertIn("58/100", out)


class TestConnectionPoolExhaustionScenario(unittest.TestCase):
    """connection-pool-exhaustion: a slow reporting query holds
    checkout's database connections open until the pool drains
    and new checkouts queue and time out.

    The primary acks on time in 4m against the standard policy's
    5m window, mitigates in 34m and scores 91, burning 78.7% of
    the monthly error budget. Verifying a test checkout completes
    in every region costs 17m — 3m in us-east, 5m in us-west and
    9m in eu-west, where the replica pool drains slowest — so
    mitigation lands at 51m and the score drops to 82, 4 points
    below the 86 the 3m-default costs scored, and the burn
    crosses the budget at 118.1%.
    """

    def test_connection_pool_exhaustion_scenario(self):
        scenario = get("connection-pool-exhaustion")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "checkout-db")
        self.assertEqual(scenario.ack_delay_min, (4,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 5, "eu-west": 9})
        self.assertEqual(scenario.verify_delay_min_total(), 17)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_91_with_on_time_ack(self):
        result = simulate(get("connection-pool-exhaustion"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 4m after
        # being paged, inside the 5m window — the page arrives
        # while the pool dashboard shows connections in use but
        # not why they are held.
        self.assertEqual(score.time_to_ack_min, 4)
        self.assertEqual(score.time_to_mitigate_min, 34)
        self.assertEqual(score.time_to_resolve_min, 49)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (4m to ack inside the 5m grace) - 9 (34m to
        # mitigate past the 15m grace, halved) = 91.
        self.assertEqual(score.points, 91)
        # Downtime 34m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 34)
        self.assertEqual(score.error_budget_burn_pct, 78.7)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain], [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("connection-pool-exhaustion")
                 .impact_stages[:1]))

    def test_verified_per_region_scores_82(self):
        result = simulate(get("connection-pool-exhaustion"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 17)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 5, "eu-west": 9})
        # The primary acks at 4m, so the checks land at 7m,
        # 12m and 21m: the 9m eu-west check is what pushes
        # mitigation to 51m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(7, "us-east"), (12, "us-west"), (21, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (3m)",
             "fix confirmed in us-west (5m)",
             "fix confirmed in eu-west (9m)"])
        self.assertEqual(score.time_to_mitigate_min, 51)
        self.assertEqual(score.time_to_resolve_min, 66)
        # 100 - 0 - 18 (51m to mitigate past the 15m grace,
        # halved) = 82 — four points below the 86 the 3m-default
        # costs scored.
        self.assertEqual(score.points, 82)
        self.assertEqual(score.downtime_min, 51)
        self.assertEqual(score.error_budget_burn_pct, 118.1)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 3m, us-west 5m, eu-west 9m, +17m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 3, "us-west": 5, "eu-west": 9})

    def test_default_cost_run_scores_86(self):
        default = replace(get("connection-pool-exhaustion"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 7m, 10m and
        # 13m for a 9m total, mitigation at 43m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(7, "us-east"), (10, "us-west"), (13, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 43)
        self.assertEqual(result.score.time_to_resolve_min, 58)
        self.assertEqual(result.score.points, 86)
        self.assertEqual(result.score.error_budget_burn_pct, 99.5)

    def test_what_if_turning_verification_on_costs_nine_points(self):
        base = simulate(get("connection-pool-exhaustion"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 82)
        self.assertEqual(outcome.points_delta, -9)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("connection-pool-exhaustion"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 30\nresolve 15\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("connection-pool-exhaustion"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 82)
        plain_drill = run_drill(
            get("connection-pool-exhaustion"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 30\nresolve 15\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("connection-pool-exhaustion"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 91)

    def test_template_round_trips_connection_pool_exhaustion(self):
        data = scenario_to_dict(
            get("connection-pool-exhaustion"))
        self.assertEqual(data["ack_delay_min"], [4])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 3, "us-west": 5, "eu-west": 9})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {
                    "connection-pool-exhaustion": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["connection-pool-exhaustion"],
                         get("connection-pool-exhaustion"))

    def test_shift_runs_connection_pool_exhaustion_like_a_run(self):
        # connection-pool-exhaustion burns 78.7% of the budget and
        # disk-full another 53.2%, so a shift that schedules it
        # first runs disk-full too and skips latency-spike.
        shift = simulate_shift(
            [get("connection-pool-exhaustion"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [91, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 131.9)
        # Skipped incidents count as 0 in the shift mean:
        # (91 + 96 + 0) / 3 = 62.3.
        self.assertEqual(shift.shift_points, 62.3)
        verified = simulate_shift(
            [get("connection-pool-exhaustion")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [82])
        self.assertEqual(verified.total_burn_pct, 118.1)

    def test_cli_runs_connection_pool_exhaustion(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "connection-pool-exhaustion"]), 0)
        self.assertIn("91/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "connection-pool-exhaustion",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     17m "
            "(us-east 3m, us-west 5m, eu-west 9m)", out)
        self.assertIn("82/100", out)


class TestMemoryLeakScenario(unittest.TestCase):
    """memory-leak: a new recommendations deploy leaks memory on
    every request until pods OOM-kill and loop through restarts.

    The primary acks on time in 3m against the standard policy's
    5m window, mitigates in 28m and scores 94, burning 64.8% of
    the monthly error budget. Watching memory stay flat in every
    region costs 20m — 4m in us-east, 6m in us-west and 10m in
    eu-west, where the largest fleet takes longest to settle — so
    mitigation lands at 48m and the score drops to 84, 5 points
    below the 89 the 3m-default costs scored, and the burn
    crosses the budget at 111.1%.
    """

    def test_memory_leak_scenario(self):
        scenario = get("memory-leak")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "recommendations-api")
        self.assertEqual(scenario.ack_delay_min, (3,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 6, "eu-west": 10})
        self.assertEqual(scenario.verify_delay_min_total(), 20)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_94_with_on_time_ack(self):
        result = simulate(get("memory-leak"), DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 3m after
        # being paged, inside the 5m window — the page arrives
        # while restarts still look healthy because the pod comes
        # back up.
        self.assertEqual(score.time_to_ack_min, 3)
        self.assertEqual(score.time_to_mitigate_min, 28)
        self.assertEqual(score.time_to_resolve_min, 43)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (3m to ack inside the 5m grace) - 6 (28m to
        # mitigate past the 15m grace, halved) = 94.
        self.assertEqual(score.points, 94)
        # Downtime 28m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 28)
        self.assertEqual(score.error_budget_burn_pct, 64.8)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain], [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("memory-leak").impact_stages[:1]))

    def test_verified_per_region_scores_84(self):
        result = simulate(get("memory-leak"), DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 20)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 6, "eu-west": 10})
        # The primary acks at 3m, so the checks land at 7m,
        # 13m and 23m: the 10m eu-west check is what pushes
        # mitigation to 48m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(7, "us-east"), (13, "us-west"), (23, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (4m)",
             "fix confirmed in us-west (6m)",
             "fix confirmed in eu-west (10m)"])
        self.assertEqual(score.time_to_mitigate_min, 48)
        self.assertEqual(score.time_to_resolve_min, 63)
        # 100 - 0 - 16 (48m to mitigate past the 15m grace,
        # halved) = 84 — five points below the 89 the 3m-default
        # costs scored.
        self.assertEqual(score.points, 84)
        self.assertEqual(score.downtime_min, 48)
        self.assertEqual(score.error_budget_burn_pct, 111.1)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 4m, us-west 6m, eu-west 10m, +20m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 4, "us-west": 6, "eu-west": 10})

    def test_default_cost_run_scores_89(self):
        default = replace(get("memory-leak"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 6m, 9m and
        # 12m for a 9m total, mitigation at 37m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(6, "us-east"), (9, "us-west"), (12, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 37)
        self.assertEqual(result.score.time_to_resolve_min, 52)
        self.assertEqual(result.score.points, 89)
        self.assertEqual(result.score.error_budget_burn_pct, 85.6)

    def test_what_if_turning_verification_on_costs_ten_points(self):
        base = simulate(get("memory-leak"), DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 84)
        self.assertEqual(outcome.points_delta, -10)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("memory-leak"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 25\nresolve 15\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("memory-leak"), DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 84)
        plain_drill = run_drill(
            get("memory-leak"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 25\nresolve 15\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("memory-leak"), DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 94)

    def test_template_round_trips_memory_leak(self):
        data = scenario_to_dict(get("memory-leak"))
        self.assertEqual(data["ack_delay_min"], [3])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 4, "us-west": 6, "eu-west": 10})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {"memory-leak": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["memory-leak"], get("memory-leak"))

    def test_shift_runs_memory_leak_like_a_run(self):
        # memory-leak burns 64.8% of the budget and disk-full
        # another 53.2%, so a shift that schedules it first runs
        # disk-full too and skips latency-spike.
        shift = simulate_shift(
            [get("memory-leak"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [94, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 118.1)
        # Skipped incidents count as 0 in the shift mean:
        # (94 + 96 + 0) / 3 = 63.3.
        self.assertEqual(shift.shift_points, 63.3)
        verified = simulate_shift(
            [get("memory-leak")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [84])
        self.assertEqual(verified.total_burn_pct, 111.1)

    def test_cli_runs_memory_leak(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["run", "memory-leak"]), 0)
        self.assertIn("94/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "memory-leak",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     20m "
            "(us-east 4m, us-west 6m, eu-west 10m)", out)
        self.assertIn("84/100", out)


class TestColdCacheStampedeScenario(unittest.TestCase):
    """cold-cache-stampede: a cache fleet restart leaves every node
    cold at once, so every request misses and the thundering herd
    saturates the origin, which never gets a chance to warm the
    cache back up.

    The primary acks on time in 3m against the standard policy's
    5m window, mitigates in 33m and scores 91, burning 76.4% of
    the monthly error budget. Confirming the hit rate has
    recovered in every region costs 18m — 3m in us-east, 6m in
    us-west and 9m in eu-west, where the largest catalog takes
    longest to warm — so mitigation lands at 51m and the score
    drops to 82, 5 points below the 87 the 3m-default costs
    scored, and the burn crosses the budget at 118.1%.
    """

    def test_cold_cache_stampede_scenario(self):
        scenario = get("cold-cache-stampede")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "catalog-api")
        self.assertEqual(scenario.ack_delay_min, (3,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 6, "eu-west": 9})
        self.assertEqual(scenario.verify_delay_min_total(), 18)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_91_with_on_time_ack(self):
        result = simulate(get("cold-cache-stampede"), DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 3m after
        # being paged, inside the 5m window — the page arrives
        # while the hit-rate dip still looks like a normal
        # post-deploy dip.
        self.assertEqual(score.time_to_ack_min, 3)
        self.assertEqual(score.time_to_mitigate_min, 33)
        self.assertEqual(score.time_to_resolve_min, 48)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (3m to ack inside the 5m grace) - 9 (33m to
        # mitigate past the 15m grace, halved) = 91.
        self.assertEqual(score.points, 91)
        # Downtime 33m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 33)
        self.assertEqual(score.error_budget_burn_pct, 76.4)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain], [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("cold-cache-stampede").impact_stages[:1]))

    def test_verified_per_region_scores_82(self):
        result = simulate(get("cold-cache-stampede"), DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 18)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 6, "eu-west": 9})
        # The primary acks at 3m, so the checks land at 6m,
        # 12m and 21m: the 9m eu-west check is what pushes
        # mitigation to 51m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(6, "us-east"), (12, "us-west"), (21, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (3m)",
             "fix confirmed in us-west (6m)",
             "fix confirmed in eu-west (9m)"])
        self.assertEqual(score.time_to_mitigate_min, 51)
        self.assertEqual(score.time_to_resolve_min, 66)
        # 100 - 0 - 18 (51m to mitigate past the 15m grace,
        # halved) = 82 — five points below the 87 the 3m-default
        # costs scored.
        self.assertEqual(score.points, 82)
        self.assertEqual(score.downtime_min, 51)
        self.assertEqual(score.error_budget_burn_pct, 118.1)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 3m, us-west 6m, eu-west 9m, +18m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 3, "us-west": 6, "eu-west": 9})

    def test_default_cost_run_scores_87(self):
        default = replace(get("cold-cache-stampede"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 6m, 9m and
        # 12m for a 9m total, mitigation at 42m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(6, "us-east"), (9, "us-west"), (12, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 42)
        self.assertEqual(result.score.time_to_resolve_min, 57)
        self.assertEqual(result.score.points, 87)
        self.assertEqual(result.score.error_budget_burn_pct, 97.2)

    def test_what_if_turning_verification_on_costs_nine_points(self):
        base = simulate(get("cold-cache-stampede"), DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 82)
        self.assertEqual(outcome.points_delta, -9)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("cold-cache-stampede"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 30\nresolve 15\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("cold-cache-stampede"), DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 82)
        plain_drill = run_drill(
            get("cold-cache-stampede"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 30\nresolve 15\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("cold-cache-stampede"), DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 91)

    def test_template_round_trips_cold_cache_stampede(self):
        data = scenario_to_dict(get("cold-cache-stampede"))
        self.assertEqual(data["ack_delay_min"], [3])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 3, "us-west": 6, "eu-west": 9})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {"cold-cache-stampede": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["cold-cache-stampede"],
                         get("cold-cache-stampede"))

    def test_shift_runs_cold_cache_stampede_like_a_run(self):
        # cold-cache-stampede burns 76.4% of the budget and
        # disk-full another 53.2%, so a shift that schedules it
        # first runs disk-full too and skips latency-spike.
        shift = simulate_shift(
            [get("cold-cache-stampede"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [91, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 129.6)
        # Skipped incidents count as 0 in the shift mean:
        # (91 + 96 + 0) / 3 = 62.3.
        self.assertEqual(shift.shift_points, 62.3)
        verified = simulate_shift(
            [get("cold-cache-stampede")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [82])
        self.assertEqual(verified.total_burn_pct, 118.1)

    def test_cli_runs_cold_cache_stampede(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["run", "cold-cache-stampede"]), 0)
        self.assertIn("91/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "cold-cache-stampede",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     18m "
            "(us-east 3m, us-west 6m, eu-west 9m)", out)
        self.assertIn("82/100", out)


class TestRunawayAutoscalerScenario(unittest.TestCase):
    """runaway-autoscaler: a bad deploy puts a hot loop in the
    checkout request path, and the autoscaler scales on CPU, so
    each new replica spikes CPU and triggers more scaling — a
    feedback loop that grows the fleet until the nodes are full
    and new pods sit pending.

    The primary acks on time in 3m against the standard policy's
    5m window, mitigates in 31m and scores 92, burning 71.8% of
    the monthly error budget. Confirming the replica count has
    stabilised in every region costs 21m — 4m in us-east, 7m in
    us-west and 10m in eu-west, where the largest fleet takes
    longest to settle — so mitigation lands at 52m and the score
    drops to 82, 6 points below the 88 the 3m-default costs
    scored, and the burn crosses the budget at 120.4%.
    """

    def test_runaway_autoscaler_scenario(self):
        scenario = get("runaway-autoscaler")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "checkout-api")
        self.assertEqual(scenario.ack_delay_min, (3,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 7, "eu-west": 10})
        self.assertEqual(scenario.verify_delay_min_total(), 21)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_92_with_on_time_ack(self):
        result = simulate(get("runaway-autoscaler"), DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 3m after
        # being paged, inside the 5m window — the replica count
        # climbing still looks like the autoscaler doing its job
        # against real demand.
        self.assertEqual(score.time_to_ack_min, 3)
        self.assertEqual(score.time_to_mitigate_min, 31)
        self.assertEqual(score.time_to_resolve_min, 46)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (3m to ack inside the 5m grace) - 8 (31m to
        # mitigate past the 15m grace, halved) = 92.
        self.assertEqual(score.points, 92)
        # Downtime 31m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 31)
        self.assertEqual(score.error_budget_burn_pct, 71.8)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain], [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("runaway-autoscaler").impact_stages[:1]))

    def test_verified_per_region_scores_82(self):
        result = simulate(get("runaway-autoscaler"), DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 21)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 7, "eu-west": 10})
        # The primary acks at 3m, so the checks land at 7m,
        # 14m and 24m: the 10m eu-west check is what pushes
        # mitigation to 52m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(7, "us-east"), (14, "us-west"), (24, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (4m)",
             "fix confirmed in us-west (7m)",
             "fix confirmed in eu-west (10m)"])
        self.assertEqual(score.time_to_mitigate_min, 52)
        self.assertEqual(score.time_to_resolve_min, 67)
        # 100 - 0 - 18 (52m to mitigate past the 15m grace,
        # halved) = 82 — six points below the 88 the 3m-default
        # costs scored.
        self.assertEqual(score.points, 82)
        self.assertEqual(score.downtime_min, 52)
        self.assertEqual(score.error_budget_burn_pct, 120.4)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 4m, us-west 7m, eu-west 10m, +21m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 4, "us-west": 7, "eu-west": 10})

    def test_default_cost_run_scores_88(self):
        default = replace(get("runaway-autoscaler"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 6m, 9m and
        # 12m for a 9m total, mitigation at 40m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(6, "us-east"), (9, "us-west"), (12, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 40)
        self.assertEqual(result.score.time_to_resolve_min, 55)
        self.assertEqual(result.score.points, 88)
        self.assertEqual(result.score.error_budget_burn_pct, 92.6)

    def test_what_if_turning_verification_on_costs_ten_points(self):
        base = simulate(get("runaway-autoscaler"), DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 82)
        self.assertEqual(outcome.points_delta, -10)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("runaway-autoscaler"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 28\nresolve 15\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("runaway-autoscaler"), DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 82)
        plain_drill = run_drill(
            get("runaway-autoscaler"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 28\nresolve 15\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("runaway-autoscaler"), DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 92)

    def test_template_round_trips_runaway_autoscaler(self):
        data = scenario_to_dict(get("runaway-autoscaler"))
        self.assertEqual(data["ack_delay_min"], [3])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 4, "us-west": 7, "eu-west": 10})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {"runaway-autoscaler": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["runaway-autoscaler"],
                         get("runaway-autoscaler"))

    def test_shift_runs_runaway_autoscaler_like_a_run(self):
        # runaway-autoscaler burns 71.8% of the budget and
        # disk-full another 53.2%, so a shift that schedules it
        # first runs disk-full too and skips latency-spike.
        shift = simulate_shift(
            [get("runaway-autoscaler"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [92, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 125.0)
        # Skipped incidents count as 0 in the shift mean:
        # (92 + 96 + 0) / 3 = 62.7.
        self.assertEqual(shift.shift_points, 62.7)
        verified = simulate_shift(
            [get("runaway-autoscaler")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [82])
        self.assertEqual(verified.total_burn_pct, 120.4)

    def test_cli_runs_runaway_autoscaler(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["run", "runaway-autoscaler"]), 0)
        self.assertIn("92/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "runaway-autoscaler",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     21m "
            "(us-east 4m, us-west 7m, eu-west 10m)", out)
        self.assertIn("82/100", out)


class TestThirdPartyApiQuotaOutageScenario(unittest.TestCase):
    """third-party-api-quota-outage: the month's tax-API quota is
    gone — a bulk import job burned most of it overnight and a
    retry loop in the new deploy spent the rest — so every tax
    lookup answers 429 and no order can complete.

    The primary acks on time in 3m against the standard policy's
    5m window, mitigates in 29m and scores 93, burning 67.1% of
    the monthly error budget. Confirming a test order prices tax
    correctly in every region costs 17m — 3m in us-east, 5m in
    us-west and 9m in eu-west, where the VAT rates come from the
    vendor's rate card and take longest to re-fetch — so
    mitigation lands at 46m and the score drops to 85, 4 points
    below the 89 the 3m-default costs scored, and the burn
    crosses the budget at 106.5%.
    """

    def test_third_party_api_quota_outage_scenario(self):
        scenario = get("third-party-api-quota-outage")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "checkout-tax")
        self.assertEqual(scenario.ack_delay_min, (3,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 5, "eu-west": 9})
        self.assertEqual(scenario.verify_delay_min_total(), 17)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_93_with_on_time_ack(self):
        result = simulate(get("third-party-api-quota-outage"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 3m after
        # being paged, inside the 5m window — the 429s still look
        # like the vendor having a bad day.
        self.assertEqual(score.time_to_ack_min, 3)
        self.assertEqual(score.time_to_mitigate_min, 29)
        self.assertEqual(score.time_to_resolve_min, 43)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (3m to ack inside the 5m grace) - 7 (29m to
        # mitigate past the 15m grace, halved) = 93.
        self.assertEqual(score.points, 93)
        # Downtime 29m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 29)
        self.assertEqual(score.error_budget_burn_pct, 67.1)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain], [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("third-party-api-quota-outage").impact_stages[:1]))

    def test_verified_per_region_scores_85(self):
        result = simulate(get("third-party-api-quota-outage"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 17)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 5, "eu-west": 9})
        # The primary acks at 3m, so the checks land at 6m,
        # 11m and 20m: the 9m eu-west check is what pushes
        # mitigation to 46m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(6, "us-east"), (11, "us-west"), (20, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (3m)",
             "fix confirmed in us-west (5m)",
             "fix confirmed in eu-west (9m)"])
        self.assertEqual(score.time_to_mitigate_min, 46)
        self.assertEqual(score.time_to_resolve_min, 60)
        # 100 - 0 - 15 (46m to mitigate past the 15m grace,
        # halved) = 85 — four points below the 89 the 3m-default
        # costs scored.
        self.assertEqual(score.points, 85)
        self.assertEqual(score.downtime_min, 46)
        self.assertEqual(score.error_budget_burn_pct, 106.5)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 3m, us-west 5m, eu-west 9m, +17m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 3, "us-west": 5, "eu-west": 9})

    def test_default_cost_run_scores_89(self):
        default = replace(get("third-party-api-quota-outage"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 6m, 9m and
        # 12m for a 9m total, mitigation at 38m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(6, "us-east"), (9, "us-west"), (12, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 38)
        self.assertEqual(result.score.time_to_resolve_min, 52)
        self.assertEqual(result.score.points, 89)
        self.assertEqual(result.score.error_budget_burn_pct, 88.0)

    def test_what_if_turning_verification_on_costs_eight_points(self):
        base = simulate(get("third-party-api-quota-outage"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 85)
        self.assertEqual(outcome.points_delta, -8)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("third-party-api-quota-outage"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 26\nresolve 14\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("third-party-api-quota-outage"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 85)
        plain_drill = run_drill(
            get("third-party-api-quota-outage"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 26\nresolve 14\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("third-party-api-quota-outage"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 93)

    def test_template_round_trips_quota_outage(self):
        data = scenario_to_dict(get("third-party-api-quota-outage"))
        self.assertEqual(data["ack_delay_min"], [3])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 3, "us-west": 5, "eu-west": 9})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {"third-party-api-quota-outage": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["third-party-api-quota-outage"],
                         get("third-party-api-quota-outage"))

    def test_shift_runs_quota_outage_like_a_run(self):
        # third-party-api-quota-outage burns 67.1% of the budget
        # and disk-full another 53.2%, so a shift that schedules
        # it first runs disk-full too and skips latency-spike.
        shift = simulate_shift(
            [get("third-party-api-quota-outage"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [93, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 120.4)
        # Skipped incidents count as 0 in the shift mean:
        # (93 + 96 + 0) / 3 = 63.0.
        self.assertEqual(shift.shift_points, 63.0)
        verified = simulate_shift(
            [get("third-party-api-quota-outage")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [85])
        self.assertEqual(verified.total_burn_pct, 106.5)

    def test_cli_runs_quota_outage(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "third-party-api-quota-outage"]), 0)
        self.assertIn("93/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "third-party-api-quota-outage",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     17m "
            "(us-east 3m, us-west 5m, eu-west 9m)", out)
        self.assertIn("85/100", out)


class TestSessionStoreOutageScenario(unittest.TestCase):
    """session-store-outage: the session store's primary dies and
    the replica that takes over is hours behind on replication, so
    every session created since the lag point is gone and all users
    are logged out at once, and the stampede of everyone re-logging
    in keeps logins failing.

    The primary acks on time in 4m against the standard policy's
    5m window, mitigates in 28m and scores 94, burning 64.8% of
    the monthly error budget. Confirming a test login succeeds
    and the session survives a refresh in every region costs
    15m — 3m in us-east, 4m in us-west and 8m in eu-west, where
    sessions must re-validate against the EU directory and take
    longest to confirm — so mitigation lands at 43m and the score
    drops to 86, 3 points below the 89 the 3m-default costs
    scored, and the burn reaches 99.5%, just under the budget.
    """

    def test_session_store_outage_scenario(self):
        scenario = get("session-store-outage")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "auth-sessions")
        self.assertEqual(scenario.ack_delay_min, (4,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 4, "eu-west": 8})
        self.assertEqual(scenario.verify_delay_min_total(), 15)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_94_with_on_time_ack(self):
        result = simulate(get("session-store-outage"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 4m after
        # being paged, inside the 5m window — the login failures
        # still look like the login service having a bad day.
        self.assertEqual(score.time_to_ack_min, 4)
        self.assertEqual(score.time_to_mitigate_min, 28)
        self.assertEqual(score.time_to_resolve_min, 40)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (4m to ack inside the 5m grace) - 6 (28m to
        # mitigate past the 15m grace, halved) = 94.
        self.assertEqual(score.points, 94)
        # Downtime 28m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 28)
        self.assertEqual(score.error_budget_burn_pct, 64.8)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain], [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("session-store-outage").impact_stages[:1]))

    def test_verified_per_region_scores_86(self):
        result = simulate(get("session-store-outage"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 15)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 4, "eu-west": 8})
        # The primary acks at 4m, so the checks land at 7m,
        # 11m and 19m: the 8m eu-west check is what pushes
        # mitigation to 43m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(7, "us-east"), (11, "us-west"), (19, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (3m)",
             "fix confirmed in us-west (4m)",
             "fix confirmed in eu-west (8m)"])
        self.assertEqual(score.time_to_mitigate_min, 43)
        self.assertEqual(score.time_to_resolve_min, 55)
        # 100 - 0 - 14 (43m to mitigate past the 15m grace,
        # halved) = 86 — three points below the 89 the 3m-default
        # costs scored.
        self.assertEqual(score.points, 86)
        self.assertEqual(score.downtime_min, 43)
        self.assertEqual(score.error_budget_burn_pct, 99.5)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 3m, us-west 4m, eu-west 8m, +15m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 3, "us-west": 4, "eu-west": 8})

    def test_default_cost_run_scores_89(self):
        default = replace(get("session-store-outage"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 7m, 10m and
        # 13m for a 9m total, mitigation at 37m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(7, "us-east"), (10, "us-west"), (13, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 37)
        self.assertEqual(result.score.time_to_resolve_min, 49)
        self.assertEqual(result.score.points, 89)
        self.assertEqual(result.score.error_budget_burn_pct, 85.6)

    def test_what_if_turning_verification_on_costs_eight_points(self):
        base = simulate(get("session-store-outage"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 86)
        self.assertEqual(outcome.points_delta, -8)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("session-store-outage"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 24\nresolve 12\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("session-store-outage"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 86)
        plain_drill = run_drill(
            get("session-store-outage"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 24\nresolve 12\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("session-store-outage"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 94)

    def test_template_round_trips_session_store_outage(self):
        data = scenario_to_dict(get("session-store-outage"))
        self.assertEqual(data["ack_delay_min"], [4])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 3, "us-west": 4, "eu-west": 8})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {"session-store-outage": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["session-store-outage"],
                         get("session-store-outage"))

    def test_shift_runs_session_store_outage_like_a_run(self):
        # session-store-outage burns 64.8% of the budget
        # and disk-full another 53.2%, so a shift that schedules
        # it first runs disk-full too and skips latency-spike.
        shift = simulate_shift(
            [get("session-store-outage"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [94, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 118.1)
        # Skipped incidents count as 0 in the shift mean:
        # (94 + 96 + 0) / 3 = 63.3.
        self.assertEqual(shift.shift_points, 63.3)
        verified = simulate_shift(
            [get("session-store-outage")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [86])
        self.assertEqual(verified.total_burn_pct, 99.5)

    def test_cli_runs_session_store_outage(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "session-store-outage"]), 0)
        self.assertIn("94/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "session-store-outage",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     15m "
            "(us-east 3m, us-west 4m, eu-west 8m)", out)
        self.assertIn("86/100", out)


class TestRateLimiterMisfireScenario(unittest.TestCase):
    """rate-limiter-misfire: a config change to the API gateway's
    rate limiter drops the global checkout limit from 1000 requests
    a minute per client to 10, so every checkout past the tenth
    answers 429 and no order can complete.

    The primary acks on time in 3m against the standard policy's
    5m window, mitigates in 25m and scores 95, burning 57.9% of
    the monthly error budget. Confirming a test checkout clears
    in every region costs 16m — 3m in us-east, 5m in us-west and
    8m in eu-west, where the limiter's distributed counters take
    longest to converge — so mitigation lands at 41m and the score
    drops to 87, 4 points below the 91 the 3m-default costs
    scored, and the burn reaches 94.9%.
    """

    def test_rate_limiter_misfire_scenario(self):
        scenario = get("rate-limiter-misfire")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "checkout-gateway")
        self.assertEqual(scenario.ack_delay_min, (3,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 5, "eu-west": 8})
        self.assertEqual(scenario.verify_delay_min_total(), 16)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_95_with_on_time_ack(self):
        result = simulate(get("rate-limiter-misfire"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 3m after
        # being paged, inside the 5m window — the 429s still look
        # like clients retrying too hard.
        self.assertEqual(score.time_to_ack_min, 3)
        self.assertEqual(score.time_to_mitigate_min, 25)
        self.assertEqual(score.time_to_resolve_min, 37)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (3m to ack inside the 5m grace) - 5 (25m to
        # mitigate past the 15m grace, halved) = 95.
        self.assertEqual(score.points, 95)
        # Downtime 25m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 25)
        self.assertEqual(score.error_budget_burn_pct, 57.9)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain], [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("rate-limiter-misfire").impact_stages[:1]))

    def test_verified_per_region_scores_87(self):
        result = simulate(get("rate-limiter-misfire"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 16)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 5, "eu-west": 8})
        # The primary acks at 3m, so the checks land at 6m,
        # 11m and 19m: the 8m eu-west check is what pushes
        # mitigation to 41m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(6, "us-east"), (11, "us-west"), (19, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (3m)",
             "fix confirmed in us-west (5m)",
             "fix confirmed in eu-west (8m)"])
        self.assertEqual(score.time_to_mitigate_min, 41)
        self.assertEqual(score.time_to_resolve_min, 53)
        # 100 - 0 - 13 (41m to mitigate past the 15m grace,
        # halved) = 87 — four points below the 91 the 3m-default
        # costs scored.
        self.assertEqual(score.points, 87)
        self.assertEqual(score.downtime_min, 41)
        self.assertEqual(score.error_budget_burn_pct, 94.9)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 3m, us-west 5m, eu-west 8m, +16m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 3, "us-west": 5, "eu-west": 8})

    def test_default_cost_run_scores_91(self):
        default = replace(get("rate-limiter-misfire"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 6m, 9m and
        # 12m for a 9m total, mitigation at 34m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(6, "us-east"), (9, "us-west"), (12, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 34)
        self.assertEqual(result.score.time_to_resolve_min, 46)
        self.assertEqual(result.score.points, 91)
        self.assertEqual(result.score.error_budget_burn_pct, 78.7)

    def test_what_if_turning_verification_on_costs_eight_points(self):
        base = simulate(get("rate-limiter-misfire"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 87)
        self.assertEqual(outcome.points_delta, -8)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("rate-limiter-misfire"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 22\nresolve 12\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("rate-limiter-misfire"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 87)
        plain_drill = run_drill(
            get("rate-limiter-misfire"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 22\nresolve 12\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("rate-limiter-misfire"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 95)

    def test_template_round_trips_rate_limiter_misfire(self):
        data = scenario_to_dict(get("rate-limiter-misfire"))
        self.assertEqual(data["ack_delay_min"], [3])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 3, "us-west": 5, "eu-west": 8})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {"rate-limiter-misfire": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["rate-limiter-misfire"],
                         get("rate-limiter-misfire"))

    def test_shift_runs_rate_limiter_misfire_like_a_run(self):
        # rate-limiter-misfire burns 57.9% of the budget
        # and disk-full another 53.2%, so a shift that schedules
        # it first runs disk-full too and skips latency-spike.
        shift = simulate_shift(
            [get("rate-limiter-misfire"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [95, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 111.1)
        # Skipped incidents count as 0 in the shift mean:
        # (95 + 96 + 0) / 3 = 63.7.
        self.assertEqual(shift.shift_points, 63.7)
        verified = simulate_shift(
            [get("rate-limiter-misfire")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [87])
        self.assertEqual(verified.total_burn_pct, 94.9)

    def test_cli_runs_rate_limiter_misfire(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "rate-limiter-misfire"]), 0)
        self.assertIn("95/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "rate-limiter-misfire",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     16m "
            "(us-east 3m, us-west 5m, eu-west 8m)", out)
        self.assertIn("87/100", out)

    """cloud-region-outage: the cloud provider's us-east region
    goes dark — a power and control-plane event takes every
    service hosted there down at once — and the primary's page
    never arrives, because the paging path rides the same region
    that just died.

    The primary misses, the secondary acks on time in 4m after
    being paged, mitigates in 39m and scores 69, burning 90.3%
    of the monthly error budget. Confirming a test checkout
    completes through the failover in every surviving region
    costs 21m — 4m in us-west, 7m in eu-west and 10m in
    ap-southeast, where the standby database takes longest to
    catch up on replication before it can take a write — so
    mitigation lands at 60m and the score drops to 59, 6 points
    below the 65 the 3m-default costs scored, and the burn
    reaches 138.9%.
    """

    def test_cloud_region_outage_scenario(self):
        scenario = get("cloud-region-outage")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "checkout-platform")
        self.assertEqual(scenario.ack_delay_min, (None, 4))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-west", "eu-west", "ap-southeast"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-west": 4, "eu-west": 7,
                          "ap-southeast": 10})
        self.assertEqual(scenario.verify_delay_min_total(), 21)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_69_with_missed_primary(self):
        result = simulate(get("cloud-region-outage"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary's page never
        # arrives — the paging path rides the dead region — so the
        # chain moves on after the 5m timeout and the secondary
        # acks 4m after being paged, inside its 5m window.
        self.assertEqual(score.time_to_ack_min, 9)
        self.assertEqual(score.time_to_mitigate_min, 39)
        self.assertEqual(score.time_to_resolve_min, 54)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 1)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 15 (one escalation) - 4 (9m to ack past the 5m
        # grace) - 12 (39m to mitigate past the 15m grace,
        # halved) = 69.
        self.assertEqual(score.points, 69)
        # Downtime 39m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 39)
        self.assertEqual(score.error_budget_burn_pct, 90.3)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 2)
        self.assertEqual([step.outcome for step in chain],
                         ["missed", "acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0, 5])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("cloud-region-outage").impact_stages[:2]))

    def test_verified_per_region_scores_59(self):
        result = simulate(get("cloud-region-outage"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 21)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-west": 4, "eu-west": 7,
                          "ap-southeast": 10})
        # The secondary acks at 9m, so the checks land at 13m,
        # 20m and 30m: the 10m ap-southeast check is what pushes
        # mitigation to 60m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(13, "us-west"), (20, "eu-west"),
             (30, "ap-southeast")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-west (4m)",
             "fix confirmed in eu-west (7m)",
             "fix confirmed in ap-southeast (10m)"])
        self.assertEqual(score.time_to_mitigate_min, 60)
        self.assertEqual(score.time_to_resolve_min, 75)
        # 100 - 15 - 4 - 22 (60m to mitigate past the 15m grace,
        # halved) = 59 — six points below the 65 the 3m-default
        # costs scored.
        self.assertEqual(score.points, 59)
        self.assertEqual(score.downtime_min, 60)
        self.assertEqual(score.error_budget_burn_pct, 138.9)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-west 4m, eu-west 7m, ap-southeast 10m, +21m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-west": 4, "eu-west": 7, "ap-southeast": 10})

    def test_default_cost_run_scores_65(self):
        default = replace(get("cloud-region-outage"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 12m, 15m and
        # 18m for a 9m total, mitigation at 48m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(12, "us-west"), (15, "eu-west"),
             (18, "ap-southeast")])
        self.assertEqual(result.score.time_to_mitigate_min, 48)
        self.assertEqual(result.score.time_to_resolve_min, 63)
        self.assertEqual(result.score.points, 65)
        self.assertEqual(result.score.error_budget_burn_pct, 111.1)

    def test_what_if_turning_verification_on_costs_ten_points(self):
        base = simulate(get("cloud-region-outage"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 59)
        self.assertEqual(outcome.points_delta, -10)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("cloud-region-outage"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "wait\nack 4\nmitigate 30\nresolve 15\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("cloud-region-outage"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 59)
        plain_drill = run_drill(
            get("cloud-region-outage"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "wait\nack 4\nmitigate 30\nresolve 15\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("cloud-region-outage"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 69)

    def test_template_round_trips_cloud_region_outage(self):
        data = scenario_to_dict(get("cloud-region-outage"))
        self.assertEqual(data["ack_delay_min"], [None, 4])
        self.assertEqual(data["regions"],
                         ["us-west", "eu-west", "ap-southeast"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-west": 4, "eu-west": 7,
                          "ap-southeast": 10})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {"cloud-region-outage": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["cloud-region-outage"],
                         get("cloud-region-outage"))

    def test_shift_runs_cloud_region_outage_like_a_run(self):
        # cloud-region-outage burns 90.3% of the budget
        # and disk-full another 53.2%, so a shift that schedules
        # it first runs disk-full too and skips latency-spike.
        shift = simulate_shift(
            [get("cloud-region-outage"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [69, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 143.5)
        # Skipped incidents count as 0 in the shift mean:
        # (69 + 96 + 0) / 3 = 55.0.
        self.assertEqual(shift.shift_points, 55.0)
        verified = simulate_shift(
            [get("cloud-region-outage")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [59])
        self.assertEqual(verified.total_burn_pct, 138.9)

    def test_cli_runs_cloud_region_outage(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "cloud-region-outage"]), 0)
        self.assertIn("69/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "cloud-region-outage",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     21m "
            "(us-west 4m, eu-west 7m, ap-southeast 10m)", out)
        self.assertIn("59/100", out)

    """billing-cron-silent-failure: the nightly billing cron
    runs, exits 0, and issues zero invoices — a config change
    pointed it at a read replica that holds no due invoices,
    so the run finds nothing to bill and reports success.

    The primary acks on time in 3m, mitigates in 25m and scores
    94, burning 64.8% of the monthly error budget. Confirming
    an invoice is issued in every region costs 18m — 3m in
    us-east, 6m in us-west and 9m in eu-west, where the ledger
    takes longest to reconcile before it confirms a charge — so
    mitigation lands at 46m and the score drops to 85, 4 points
    below the 89 the 3m-default costs scored, and the burn
    reaches 106.5%.
    """

    def test_billing_cron_silent_failure_scenario(self):
        scenario = get("billing-cron-silent-failure")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "billing-platform")
        self.assertEqual(scenario.ack_delay_min, (3,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 6,
                          "eu-west": 9})
        self.assertEqual(scenario.verify_delay_min_total(), 18)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_94(self):
        result = simulate(get("billing-cron-silent-failure"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 3m
        # after being paged, inside its 5m window.
        self.assertEqual(score.time_to_ack_min, 3)
        self.assertEqual(score.time_to_mitigate_min, 28)
        self.assertEqual(score.time_to_resolve_min, 38)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (no escalation) - 0 (3m to ack inside the 5m
        # grace) - 6 (28m to mitigate past the 15m grace,
        # halved) = 94.
        self.assertEqual(score.points, 94)
        # Downtime 28m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 28)
        self.assertEqual(score.error_budget_burn_pct, 64.8)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("billing-cron-silent-failure").impact_stages[:1]))

    def test_verified_per_region_scores_85(self):
        result = simulate(get("billing-cron-silent-failure"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 18)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 6,
                          "eu-west": 9})
        # The primary acks at 3m, so the checks land at 6m,
        # 12m and 21m: the 9m eu-west check is what pushes
        # mitigation to 46m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(6, "us-east"), (12, "us-west"),
             (21, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (3m)",
             "fix confirmed in us-west (6m)",
             "fix confirmed in eu-west (9m)"])
        self.assertEqual(score.time_to_mitigate_min, 46)
        self.assertEqual(score.time_to_resolve_min, 56)
        # 100 - 0 - 0 - 15 (46m to mitigate past the 15m grace,
        # halved) = 85 — four points below the 89 the 3m-default
        # costs scored.
        self.assertEqual(score.points, 85)
        self.assertEqual(score.downtime_min, 46)
        self.assertEqual(score.error_budget_burn_pct, 106.5)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 3m, us-west 6m, eu-west 9m, +18m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 3, "us-west": 6, "eu-west": 9})

    def test_default_cost_run_scores_89(self):
        default = replace(get("billing-cron-silent-failure"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 6m, 9m and
        # 12m for a 9m total, mitigation at 37m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(6, "us-east"), (9, "us-west"),
             (12, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 37)
        self.assertEqual(result.score.time_to_resolve_min, 47)
        self.assertEqual(result.score.points, 89)
        self.assertEqual(result.score.error_budget_burn_pct, 85.6)

    def test_what_if_turning_verification_on_costs_nine_points(self):
        base = simulate(get("billing-cron-silent-failure"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 85)
        self.assertEqual(outcome.points_delta, -9)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("billing-cron-silent-failure"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 25\nresolve 10\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("billing-cron-silent-failure"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 85)
        plain_drill = run_drill(
            get("billing-cron-silent-failure"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 25\nresolve 10\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("billing-cron-silent-failure"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 94)

    def test_template_round_trips_billing_cron_silent_failure(self):
        data = scenario_to_dict(get("billing-cron-silent-failure"))
        self.assertEqual(data["ack_delay_min"], [3])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 3, "us-west": 6,
                          "eu-west": 9})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {"billing-cron-silent-failure": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["billing-cron-silent-failure"],
                         get("billing-cron-silent-failure"))

    def test_shift_runs_billing_cron_silent_failure_like_a_run(self):
        # billing-cron-silent-failure burns 64.8% of the budget
        # and disk-full another 53.2%, so a shift that schedules
        # it first runs disk-full too and skips latency-spike.
        shift = simulate_shift(
            [get("billing-cron-silent-failure"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [94, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 118.1)
        # Skipped incidents count as 0 in the shift mean:
        # (94 + 96 + 0) / 3 = 63.3.
        self.assertEqual(shift.shift_points, 63.3)
        verified = simulate_shift(
            [get("billing-cron-silent-failure")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [85])
        self.assertEqual(verified.total_burn_pct, 106.5)

    def test_cli_runs_billing_cron_silent_failure(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "billing-cron-silent-failure"]), 0)
        self.assertIn("94/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "billing-cron-silent-failure",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     18m "
            "(us-east 3m, us-west 6m, eu-west 9m)", out)
        self.assertIn("85/100", out)


class TestEtlSchemaDriftSilentDropScenario(unittest.TestCase):
    """etl-schema-drift-silent-drop: a source service renames a
    field and the nightly ETL job's strict schema filter drops
    every event carrying the new name, so the warehouse stops
    receiving new rows while the job stays green and exits 0.

    The primary acks on time in 4m, mitigates in 30m and scores
    91, burning 78.7% of the monthly error budget. Confirming
    a fresh row has landed in every region costs 24m — 5m in
    us-east, 8m in us-west and 11m in eu-west, where the
    warehouse replica takes longest to refresh before a row
    count confirms the landing — so mitigation lands at 58m and
    the score drops to 79, 7 points below the 86 the 3m-default
    costs scored, and the burn reaches 134.3%.
    """

    def test_etl_schema_drift_silent_drop_scenario(self):
        scenario = get("etl-schema-drift-silent-drop")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "data-platform")
        self.assertEqual(scenario.ack_delay_min, (4,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 5, "us-west": 8,
                          "eu-west": 11})
        self.assertEqual(scenario.verify_delay_min_total(), 24)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_91(self):
        result = simulate(get("etl-schema-drift-silent-drop"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 4m
        # after being paged, inside its 5m window.
        self.assertEqual(score.time_to_ack_min, 4)
        self.assertEqual(score.time_to_mitigate_min, 34)
        self.assertEqual(score.time_to_resolve_min, 49)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (no escalation) - 0 (4m to ack inside the 5m
        # grace) - 9 (34m to mitigate past the 15m grace,
        # halved) = 91.
        self.assertEqual(score.points, 91)
        # Downtime 34m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 34)
        self.assertEqual(score.error_budget_burn_pct, 78.7)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("etl-schema-drift-silent-drop")
                 .impact_stages[:1]))

    def test_verified_per_region_scores_79(self):
        result = simulate(get("etl-schema-drift-silent-drop"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 24)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 5, "us-west": 8,
                          "eu-west": 11})
        # The primary acks at 4m, so the checks land at 9m,
        # 17m and 28m: the 11m eu-west check is what pushes
        # mitigation to 58m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(9, "us-east"), (17, "us-west"),
             (28, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (5m)",
             "fix confirmed in us-west (8m)",
             "fix confirmed in eu-west (11m)"])
        self.assertEqual(score.time_to_mitigate_min, 58)
        self.assertEqual(score.time_to_resolve_min, 73)
        # 100 - 0 - 0 - 21 (58m to mitigate past the 15m grace,
        # halved) = 79 — seven points below the 86 the 3m-default
        # costs scored.
        self.assertEqual(score.points, 79)
        self.assertEqual(score.downtime_min, 58)
        self.assertEqual(score.error_budget_burn_pct, 134.3)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 5m, us-west 8m, eu-west 11m, +24m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 5, "us-west": 8, "eu-west": 11})

    def test_default_cost_run_scores_86(self):
        default = replace(get("etl-schema-drift-silent-drop"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 7m, 10m and
        # 13m for a 9m total, mitigation at 43m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(7, "us-east"), (10, "us-west"),
             (13, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 43)
        self.assertEqual(result.score.time_to_resolve_min, 58)
        self.assertEqual(result.score.points, 86)
        self.assertEqual(result.score.error_budget_burn_pct, 99.5)

    def test_what_if_turning_verification_on_costs_twelve_points(self):
        base = simulate(get("etl-schema-drift-silent-drop"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 79)
        self.assertEqual(outcome.points_delta, -12)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("etl-schema-drift-silent-drop"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 30\nresolve 15\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("etl-schema-drift-silent-drop"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 79)
        plain_drill = run_drill(
            get("etl-schema-drift-silent-drop"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 30\nresolve 15\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("etl-schema-drift-silent-drop"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 91)

    def test_template_round_trips_etl_schema_drift_silent_drop(self):
        data = scenario_to_dict(
            get("etl-schema-drift-silent-drop"))
        self.assertEqual(data["ack_delay_min"], [4])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 5, "us-west": 8,
                          "eu-west": 11})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {"etl-schema-drift-silent-drop": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["etl-schema-drift-silent-drop"],
                         get("etl-schema-drift-silent-drop"))

    def test_shift_runs_etl_schema_drift_silent_drop_like_a_run(self):
        # etl-schema-drift-silent-drop burns 78.7% of the budget
        # and disk-full another 53.2%, so a shift that schedules
        # it first runs disk-full too and skips latency-spike.
        shift = simulate_shift(
            [get("etl-schema-drift-silent-drop"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [91, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 131.9)
        # Skipped incidents count as 0 in the shift mean:
        # (91 + 96 + 0) / 3 = 62.3.
        self.assertEqual(shift.shift_points, 62.3)
        verified = simulate_shift(
            [get("etl-schema-drift-silent-drop")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [79])
        self.assertEqual(verified.total_burn_pct, 134.3)

    def test_cli_runs_etl_schema_drift_silent_drop(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "etl-schema-drift-silent-drop"]), 0)
        self.assertIn("91/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "etl-schema-drift-silent-drop",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     24m "
            "(us-east 5m, us-west 8m, eu-west 11m)", out)
        self.assertIn("79/100", out)


class TestEtlReplayDoubleCountScenario(unittest.TestCase):
    """etl-replay-double-count: a broker rebalance resets the
    warehouse load job's consumer-group offset twelve hours back,
    so the job replays a day of order events it already loaded —
    and the load has no dedup key, so every replayed event lands
    a second time and order counts and revenue double while the
    job stays green and exits 0.

    The primary acks on time in 3m, mitigates in 35m and scores
    89, burning 88.0% of the monthly error budget. Confirming
    a reconciliation query shows exactly-once counts in every
    region costs 21m — 4m in us-east, 7m in us-west and 10m in
    eu-west, where the warehouse replica takes longest to
    refresh before a row count confirms the dedup — so
    mitigation lands at 59m and the score drops to 78, 6 points
    below the 84 the 3m-default costs scored, and the burn
    reaches 136.6%.
    """

    def test_etl_replay_double_count_scenario(self):
        scenario = get("etl-replay-double-count")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "data-platform")
        self.assertEqual(scenario.ack_delay_min, (3,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 7,
                          "eu-west": 10})
        self.assertEqual(scenario.verify_delay_min_total(), 21)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_89(self):
        result = simulate(get("etl-replay-double-count"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 3m
        # after being paged, inside its 5m window.
        self.assertEqual(score.time_to_ack_min, 3)
        self.assertEqual(score.time_to_mitigate_min, 38)
        self.assertEqual(score.time_to_resolve_min, 53)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (no escalation) - 0 (3m to ack inside the 5m
        # grace) - 11 (38m to mitigate past the 15m grace,
        # halved) = 89.
        self.assertEqual(score.points, 89)
        # Downtime 38m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 38)
        self.assertEqual(score.error_budget_burn_pct, 88.0)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("etl-replay-double-count").impact_stages[:1]))

    def test_verified_per_region_scores_78(self):
        result = simulate(get("etl-replay-double-count"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 21)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 7,
                          "eu-west": 10})
        # The primary acks at 3m, so the checks land at 7m,
        # 14m and 24m: the 10m eu-west check is what pushes
        # mitigation to 59m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(7, "us-east"), (14, "us-west"),
             (24, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (4m)",
             "fix confirmed in us-west (7m)",
             "fix confirmed in eu-west (10m)"])
        self.assertEqual(score.time_to_mitigate_min, 59)
        self.assertEqual(score.time_to_resolve_min, 74)
        # 100 - 0 - 0 - 22 (59m to mitigate past the 15m grace,
        # halved) = 78 — six points below the 84 the 3m-default
        # costs scored.
        self.assertEqual(score.points, 78)
        self.assertEqual(score.downtime_min, 59)
        self.assertEqual(score.error_budget_burn_pct, 136.6)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 4m, us-west 7m, eu-west 10m, +21m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 4, "us-west": 7, "eu-west": 10})

    def test_default_cost_run_scores_84(self):
        default = replace(get("etl-replay-double-count"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 6m, 9m and
        # 12m for a 9m total, mitigation at 47m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(6, "us-east"), (9, "us-west"),
             (12, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 47)
        self.assertEqual(result.score.time_to_resolve_min, 62)
        self.assertEqual(result.score.points, 84)
        self.assertEqual(result.score.error_budget_burn_pct, 108.8)

    def test_what_if_turning_verification_on_costs_eleven_points(self):
        base = simulate(get("etl-replay-double-count"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 78)
        self.assertEqual(outcome.points_delta, -11)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("etl-replay-double-count"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 35\nresolve 15\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("etl-replay-double-count"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 78)
        plain_drill = run_drill(
            get("etl-replay-double-count"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 35\nresolve 15\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("etl-replay-double-count"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 89)

    def test_template_round_trips_etl_replay_double_count(self):
        data = scenario_to_dict(
            get("etl-replay-double-count"))
        self.assertEqual(data["ack_delay_min"], [3])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 4, "us-west": 7,
                          "eu-west": 10})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {"etl-replay-double-count": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["etl-replay-double-count"],
                         get("etl-replay-double-count"))

    def test_shift_runs_etl_replay_double_count_like_a_run(self):
        # etl-replay-double-count burns 88.0% of the budget
        # and disk-full another 53.2%, so a shift that schedules
        # it first runs disk-full too and skips latency-spike.
        shift = simulate_shift(
            [get("etl-replay-double-count"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [89, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 141.2)
        # Skipped incidents count as 0 in the shift mean:
        # (89 + 96 + 0) / 3 = 61.7.
        self.assertEqual(shift.shift_points, 61.7)
        verified = simulate_shift(
            [get("etl-replay-double-count")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [78])
        self.assertEqual(verified.total_burn_pct, 136.6)

    def test_cli_runs_etl_replay_double_count(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "etl-replay-double-count"]), 0)
        self.assertIn("89/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "etl-replay-double-count",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     21m "
            "(us-east 4m, us-west 7m, eu-west 10m)", out)
        self.assertIn("78/100", out)


class TestEtlWatermarkStuckLateDropScenario(unittest.TestCase):
    """etl-watermark-stuck-late-drop: a stalled source partition
    freezes the streaming ETL job's event-time watermark, so every
    event arriving after the frozen watermark is treated as too
    late and silently dropped while the job stays green and
    exits 0.

    The primary acks on time in 5m, mitigates in 25m and scores
    93, burning 69.4% of the monthly error budget. Confirming
    a fresh row has landed in every region costs 27m — 6m in
    us-east, 9m in us-west and 12m in eu-west, where the
    warehouse replica takes longest to refresh before a row
    count confirms the landing — so mitigation lands at 57m
    and the score drops to 79, 9 points below the 88 the
    3m-default costs scored, and the burn reaches 131.9%.
    """

    def test_etl_watermark_stuck_late_drop_scenario(self):
        scenario = get("etl-watermark-stuck-late-drop")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "data-platform")
        self.assertEqual(scenario.ack_delay_min, (5,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 6, "us-west": 9,
                          "eu-west": 12})
        self.assertEqual(scenario.verify_delay_min_total(), 27)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_93(self):
        result = simulate(get("etl-watermark-stuck-late-drop"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 5m
        # after being paged, exactly inside its 5m window.
        self.assertEqual(score.time_to_ack_min, 5)
        self.assertEqual(score.time_to_mitigate_min, 30)
        self.assertEqual(score.time_to_resolve_min, 45)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (no escalation) - 0 (5m to ack inside the 5m
        # grace) - 7 (30m to mitigate past the 15m grace,
        # halved) = 93.
        self.assertEqual(score.points, 93)
        # Downtime 30m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 30)
        self.assertEqual(score.error_budget_burn_pct, 69.4)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("etl-watermark-stuck-late-drop").impact_stages[:1]))

    def test_verified_per_region_scores_79(self):
        result = simulate(get("etl-watermark-stuck-late-drop"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 27)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 6, "us-west": 9,
                          "eu-west": 12})
        # The primary acks at 5m, so the checks land at 11m,
        # 20m and 32m: the 12m eu-west check is what pushes
        # mitigation to 57m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(11, "us-east"), (20, "us-west"),
             (32, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (6m)",
             "fix confirmed in us-west (9m)",
             "fix confirmed in eu-west (12m)"])
        self.assertEqual(score.time_to_mitigate_min, 57)
        self.assertEqual(score.time_to_resolve_min, 72)
        # 100 - 0 - 0 - 21 (57m to mitigate past the 15m grace,
        # halved) = 79 — nine points below the 88 the 3m-default
        # costs scored.
        self.assertEqual(score.points, 79)
        self.assertEqual(score.downtime_min, 57)
        self.assertEqual(score.error_budget_burn_pct, 131.9)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 6m, us-west 9m, eu-west 12m, +27m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 6, "us-west": 9, "eu-west": 12})

    def test_default_cost_run_scores_88(self):
        default = replace(get("etl-watermark-stuck-late-drop"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 8m, 11m and
        # 14m for a 9m total, mitigation at 39m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(8, "us-east"), (11, "us-west"),
             (14, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 39)
        self.assertEqual(result.score.time_to_resolve_min, 54)
        self.assertEqual(result.score.points, 88)
        self.assertEqual(result.score.error_budget_burn_pct, 90.3)

    def test_what_if_turning_verification_on_costs_fourteen_points(self):
        base = simulate(get("etl-watermark-stuck-late-drop"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 79)
        self.assertEqual(outcome.points_delta, -14)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("etl-watermark-stuck-late-drop"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 5\nmitigate 25\nresolve 15\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("etl-watermark-stuck-late-drop"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 79)
        plain_drill = run_drill(
            get("etl-watermark-stuck-late-drop"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 5\nmitigate 25\nresolve 15\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("etl-watermark-stuck-late-drop"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 93)

    def test_template_round_trips_etl_watermark_stuck_late_drop(self):
        data = scenario_to_dict(
            get("etl-watermark-stuck-late-drop"))
        self.assertEqual(data["ack_delay_min"], [5])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 6, "us-west": 9,
                          "eu-west": 12})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {"etl-watermark-stuck-late-drop": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["etl-watermark-stuck-late-drop"],
                         get("etl-watermark-stuck-late-drop"))

    def test_shift_runs_etl_watermark_stuck_late_drop_like_a_run(self):
        # etl-watermark-stuck-late-drop burns 69.4% of the budget
        # and disk-full another 53.2%, so a shift that schedules
        # it first runs disk-full too and skips latency-spike.
        shift = simulate_shift(
            [get("etl-watermark-stuck-late-drop"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [93, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 122.7)
        # Skipped incidents count as 0 in the shift mean:
        # (93 + 96 + 0) / 3 = 63.0.
        self.assertEqual(shift.shift_points, 63.0)
        verified = simulate_shift(
            [get("etl-watermark-stuck-late-drop")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [79])
        self.assertEqual(verified.total_burn_pct, 131.9)

    def test_cli_runs_etl_watermark_stuck_late_drop(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "etl-watermark-stuck-late-drop"]), 0)
        self.assertIn("93/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "etl-watermark-stuck-late-drop",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     27m "
            "(us-east 6m, us-west 9m, eu-west 12m)", out)
        self.assertIn("79/100", out)


class TestReplicaLagStaleReadsScenario(unittest.TestCase):
    """replica-lag-stale-reads: a long-running analytics query
    blocks replication apply on the orders read replica, so the
    replica falls further behind the primary while still
    answering every read, and customers who just paid see
    their order stuck on processing.

    The primary acks on time in 4m, mitigates in 35m and scores
    88, burning 90.3% of the monthly error budget. Confirming
    a canary write is readable on the replica in every region
    costs 25m — 5m in us-east, 8m in us-west and 12m in
    eu-west, where the replica takes longest to drain its apply
    queue before a read confirms the write is visible — so
    mitigation lands at 64m and the score drops to 76, 8 points
    below the 84 the 3m-default costs scored, and the burn
    reaches 148.1%.
    """

    def test_replica_lag_stale_reads_scenario(self):
        scenario = get("replica-lag-stale-reads")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "orders-db-replica")
        self.assertEqual(scenario.ack_delay_min, (4,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 5, "us-west": 8,
                          "eu-west": 12})
        self.assertEqual(scenario.verify_delay_min_total(), 25)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_88(self):
        result = simulate(get("replica-lag-stale-reads"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 4m
        # after being paged, inside its 5m window.
        self.assertEqual(score.time_to_ack_min, 4)
        self.assertEqual(score.time_to_mitigate_min, 39)
        self.assertEqual(score.time_to_resolve_min, 59)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (no escalation) - 0 (4m to ack inside the 5m
        # grace) - 12 (39m to mitigate past the 15m grace,
        # halved) = 88.
        self.assertEqual(score.points, 88)
        # Downtime 39m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 39)
        self.assertEqual(score.error_budget_burn_pct, 90.3)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("replica-lag-stale-reads").impact_stages[:1]))

    def test_verified_per_region_scores_76(self):
        result = simulate(get("replica-lag-stale-reads"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 25)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 5, "us-west": 8,
                          "eu-west": 12})
        # The primary acks at 4m, so the checks land at 9m,
        # 17m and 29m: the 12m eu-west check is what pushes
        # mitigation to 64m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(9, "us-east"), (17, "us-west"),
             (29, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (5m)",
             "fix confirmed in us-west (8m)",
             "fix confirmed in eu-west (12m)"])
        self.assertEqual(score.time_to_mitigate_min, 64)
        self.assertEqual(score.time_to_resolve_min, 84)
        # 100 - 0 - 0 - 24 (64m to mitigate past the 15m grace,
        # halved) = 76 — eight points below the 84 the 3m-default
        # costs scored.
        self.assertEqual(score.points, 76)
        self.assertEqual(score.downtime_min, 64)
        self.assertEqual(score.error_budget_burn_pct, 148.1)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 5m, us-west 8m, eu-west 12m, +25m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 5, "us-west": 8, "eu-west": 12})

    def test_default_cost_run_scores_84(self):
        default = replace(get("replica-lag-stale-reads"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 7m, 10m and
        # 13m for a 9m total, mitigation at 48m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(7, "us-east"), (10, "us-west"),
             (13, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 48)
        self.assertEqual(result.score.time_to_resolve_min, 68)
        self.assertEqual(result.score.points, 84)
        self.assertEqual(result.score.error_budget_burn_pct, 111.1)

    def test_what_if_turning_verification_on_costs_twelve_points(self):
        base = simulate(get("replica-lag-stale-reads"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 76)
        self.assertEqual(outcome.points_delta, -12)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("replica-lag-stale-reads"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 35\nresolve 20\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("replica-lag-stale-reads"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 76)
        plain_drill = run_drill(
            get("replica-lag-stale-reads"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 35\nresolve 20\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("replica-lag-stale-reads"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 88)

    def test_template_round_trips_replica_lag_stale_reads(self):
        data = scenario_to_dict(
            get("replica-lag-stale-reads"))
        self.assertEqual(data["ack_delay_min"], [4])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 5, "us-west": 8,
                          "eu-west": 12})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {"replica-lag-stale-reads": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["replica-lag-stale-reads"],
                         get("replica-lag-stale-reads"))

    def test_shift_runs_replica_lag_stale_reads_like_a_run(self):
        # replica-lag-stale-reads burns 90.3% of the budget and
        # disk-full another 53.2%, so a shift that schedules it
        # first runs disk-full too and skips latency-spike.
        shift = simulate_shift(
            [get("replica-lag-stale-reads"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [88, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 143.5)
        # Skipped incidents count as 0 in the shift mean:
        # (88 + 96 + 0) / 3 = 61.3.
        self.assertEqual(shift.shift_points, 61.3)
        verified = simulate_shift(
            [get("replica-lag-stale-reads")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [76])
        self.assertEqual(verified.total_burn_pct, 148.1)

    def test_cli_runs_replica_lag_stale_reads(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "replica-lag-stale-reads"]), 0)
        self.assertIn("88/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "replica-lag-stale-reads",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     25m "
            "(us-east 5m, us-west 8m, eu-west 12m)", out)
        self.assertIn("76/100", out)


class TestGrpcDeadlineCascadeScenario(unittest.TestCase):
    """grpc-deadline-cascade: the checkout gateway propagates
    the caller's remaining deadline to every downstream gRPC
    hop, so one slow inventory lookup eats the whole budget
    and every checkout call in the chain fails with
    DEADLINE_EXCEEDED while each service on its own looks
    healthy.

    The primary acks on time in 3m, mitigates in 30m and scores
    91, burning 76.4% of the monthly error budget. Confirming
    a canary checkout completes inside its deadline in every
    region costs 29m — 6m in us-east, 9m in us-west and 14m in
    eu-west, where the slowest downstream hop takes longest to
    re-tune before a probe confirms the call completes inside
    its deadline — so mitigation lands at 62m and the score
    drops to 77, 14 points below the 87 the 3m-default costs
    scored, and the burn reaches 143.5%.
    """

    def test_grpc_deadline_cascade_scenario(self):
        scenario = get("grpc-deadline-cascade")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "checkout-grpc")
        self.assertEqual(scenario.ack_delay_min, (3,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 6, "us-west": 9,
                          "eu-west": 14})
        self.assertEqual(scenario.verify_delay_min_total(), 29)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_91(self):
        result = simulate(get("grpc-deadline-cascade"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 3m
        # after being paged, inside its 5m window.
        self.assertEqual(score.time_to_ack_min, 3)
        self.assertEqual(score.time_to_mitigate_min, 33)
        self.assertEqual(score.time_to_resolve_min, 58)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (no escalation) - 0 (3m to ack inside the 5m
        # grace) - 9 (33m to mitigate past the 15m grace,
        # halved) = 91.
        self.assertEqual(score.points, 91)
        # Downtime 33m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 33)
        self.assertEqual(score.error_budget_burn_pct, 76.4)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("grpc-deadline-cascade").impact_stages[:1]))

    def test_verified_per_region_scores_77(self):
        result = simulate(get("grpc-deadline-cascade"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 29)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 6, "us-west": 9,
                          "eu-west": 14})
        # The primary acks at 3m, so the checks land at 9m,
        # 18m and 32m: the 14m eu-west check is what pushes
        # mitigation to 62m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(9, "us-east"), (18, "us-west"),
             (32, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (6m)",
             "fix confirmed in us-west (9m)",
             "fix confirmed in eu-west (14m)"])
        self.assertEqual(score.time_to_mitigate_min, 62)
        self.assertEqual(score.time_to_resolve_min, 87)
        # 100 - 0 - 0 - 23 (62m to mitigate past the 15m grace,
        # halved) = 77 — fourteen points below the 87 the
        # 3m-default costs scored.
        self.assertEqual(score.points, 77)
        self.assertEqual(score.downtime_min, 62)
        self.assertEqual(score.error_budget_burn_pct, 143.5)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 6m, us-west 9m, eu-west 14m, +29m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 6, "us-west": 9, "eu-west": 14})

    def test_default_cost_run_scores_87(self):
        default = replace(get("grpc-deadline-cascade"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 6m, 9m and
        # 12m for a 9m total, mitigation at 42m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(6, "us-east"), (9, "us-west"),
             (12, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 42)
        self.assertEqual(result.score.time_to_resolve_min, 67)
        self.assertEqual(result.score.points, 87)
        self.assertEqual(result.score.error_budget_burn_pct, 97.2)

    def test_what_if_turning_verification_on_costs_fourteen_points(self):
        base = simulate(get("grpc-deadline-cascade"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 77)
        self.assertEqual(outcome.points_delta, -14)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("grpc-deadline-cascade"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 30\nresolve 25\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("grpc-deadline-cascade"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 77)
        plain_drill = run_drill(
            get("grpc-deadline-cascade"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 30\nresolve 25\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("grpc-deadline-cascade"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 91)

    def test_template_round_trips_grpc_deadline_cascade(self):
        data = scenario_to_dict(
            get("grpc-deadline-cascade"))
        self.assertEqual(data["ack_delay_min"], [3])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 6, "us-west": 9,
                          "eu-west": 14})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {"grpc-deadline-cascade": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["grpc-deadline-cascade"],
                         get("grpc-deadline-cascade"))

    def test_shift_runs_grpc_deadline_cascade_like_a_run(self):
        # grpc-deadline-cascade burns 76.4% of the budget and
        # disk-full another 53.2%, so a shift that schedules it
        # first runs disk-full too and skips latency-spike.
        shift = simulate_shift(
            [get("grpc-deadline-cascade"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [91, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 129.6)
        # Skipped incidents count as 0 in the shift mean:
        # (91 + 96 + 0) / 3 = 62.3.
        self.assertEqual(shift.shift_points, 62.3)
        verified = simulate_shift(
            [get("grpc-deadline-cascade")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [77])
        self.assertEqual(verified.total_burn_pct, 143.5)

    def test_cli_runs_grpc_deadline_cascade(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "grpc-deadline-cascade"]), 0)
        self.assertIn("91/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "grpc-deadline-cascade",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     29m "
            "(us-east 6m, us-west 9m, eu-west 14m)", out)
        self.assertIn("77/100", out)


class TestDnsStaleRecordMigrationScenario(unittest.TestCase):
    """dns-stale-record-migration: a datacenter migration moves
    the storefront to a new origin and updates the DNS record,
    but the old record was published with a 24-hour TTL, so
    resolvers worldwide keep answering the old address and send
    shoppers to the decommissioned origin while the new origin
    is healthy and DNS itself answers correctly.

    The primary acks on time in 4m, mitigates in 35m and scores
    88, burning 90.3% of the monthly error budget. Confirming
    a lookup from a cold public resolver returns the new address
    in every region costs 27m — 5m in us-east, 9m in us-west and
    13m in eu-west, where the big ISP resolvers hold the old
    record longest before it expires — so mitigation lands at
    66m and the score drops to 75, 9 points below the 84 the
    3m-default costs scored, and the burn reaches 152.8%.
    """

    def test_dns_stale_record_migration_scenario(self):
        scenario = get("dns-stale-record-migration")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "storefront-dns")
        self.assertEqual(scenario.ack_delay_min, (4,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 5, "us-west": 9,
                          "eu-west": 13})
        self.assertEqual(scenario.verify_delay_min_total(), 27)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_88(self):
        result = simulate(get("dns-stale-record-migration"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 4m
        # after being paged, inside its 5m window.
        self.assertEqual(score.time_to_ack_min, 4)
        self.assertEqual(score.time_to_mitigate_min, 39)
        self.assertEqual(score.time_to_resolve_min, 59)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (no escalation) - 0 (4m to ack inside the 5m
        # grace) - 12 (39m to mitigate past the 15m grace,
        # halved) = 88.
        self.assertEqual(score.points, 88)
        # Downtime 39m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 39)
        self.assertEqual(score.error_budget_burn_pct, 90.3)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("dns-stale-record-migration").impact_stages[:1]))

    def test_verified_per_region_scores_75(self):
        result = simulate(get("dns-stale-record-migration"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 27)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 5, "us-west": 9,
                          "eu-west": 13})
        # The primary acks at 4m, so the checks land at 9m,
        # 18m and 31m: the 13m eu-west check is what pushes
        # mitigation to 66m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(9, "us-east"), (18, "us-west"),
             (31, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (5m)",
             "fix confirmed in us-west (9m)",
             "fix confirmed in eu-west (13m)"])
        self.assertEqual(score.time_to_mitigate_min, 66)
        self.assertEqual(score.time_to_resolve_min, 86)
        # 100 - 0 - 0 - 25 (66m to mitigate past the 15m grace,
        # halved) = 75 — nine points below the 84 the 3m-default
        # costs scored.
        self.assertEqual(score.points, 75)
        self.assertEqual(score.downtime_min, 66)
        self.assertEqual(score.error_budget_burn_pct, 152.8)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 5m, us-west 9m, eu-west 13m, +27m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 5, "us-west": 9, "eu-west": 13})

    def test_default_cost_run_scores_84(self):
        default = replace(get("dns-stale-record-migration"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 7m, 10m and
        # 13m for a 9m total, mitigation at 48m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(7, "us-east"), (10, "us-west"),
             (13, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 48)
        self.assertEqual(result.score.time_to_resolve_min, 68)
        self.assertEqual(result.score.points, 84)
        self.assertEqual(result.score.error_budget_burn_pct, 111.1)

    def test_what_if_turning_verification_on_costs_thirteen_points(self):
        base = simulate(get("dns-stale-record-migration"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 75)
        self.assertEqual(outcome.points_delta, -13)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("dns-stale-record-migration"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 35\nresolve 20\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("dns-stale-record-migration"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 75)
        plain_drill = run_drill(
            get("dns-stale-record-migration"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 35\nresolve 20\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("dns-stale-record-migration"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 88)

    def test_template_round_trips_dns_stale_record_migration(self):
        data = scenario_to_dict(
            get("dns-stale-record-migration"))
        self.assertEqual(data["ack_delay_min"], [4])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 5, "us-west": 9,
                          "eu-west": 13})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {"dns-stale-record-migration": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["dns-stale-record-migration"],
                         get("dns-stale-record-migration"))

    def test_shift_runs_dns_stale_record_migration_like_a_run(self):
        # dns-stale-record-migration burns 90.3% of the budget and
        # disk-full another 53.2%, so a shift that schedules it
        # first runs disk-full too and skips latency-spike.
        shift = simulate_shift(
            [get("dns-stale-record-migration"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [88, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 143.5)
        # Skipped incidents count as 0 in the shift mean:
        # (88 + 96 + 0) / 3 = 61.3.
        self.assertEqual(shift.shift_points, 61.3)
        verified = simulate_shift(
            [get("dns-stale-record-migration")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [75])
        self.assertEqual(verified.total_burn_pct, 152.8)

    def test_cli_runs_dns_stale_record_migration(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "dns-stale-record-migration"]), 0)
        self.assertIn("88/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "dns-stale-record-migration",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     27m "
            "(us-east 5m, us-west 9m, eu-west 13m)", out)
        self.assertIn("75/100", out)


class TestWebhookRetryDedupFailureScenario(unittest.TestCase):
    """webhook-retry-dedup-failure: a deploy to our own outbound
    webhook dispatcher changes the retry path so a failed delivery
    is retried without its idempotency key, so when a big
    subscriber's endpoint starts timing out every timed-out event
    is redelivered as a brand-new event and the subscriber
    processes each order-confirmed event two or three times.

    Distinct from webhook-outage (the provider is down, so nothing
    delivers at all), from retry-storm (the retries flood and
    rate-limit the provider, so again nothing delivers) and from
    etl-replay-double-count (the duplicates are doubled rows in
    the warehouse, not live deliveries landing on subscribers):
    here the provider is up, the queue drains fine and deliveries
    succeed — too many times.

    The primary acks on time in 4m, mitigates in 30m and scores
    91, burning 78.7% of the monthly error budget. Confirming a
    test event is delivered exactly once in every region costs
    24m — 4m in us-east, 8m in us-west and 12m in eu-west, where
    the subscriber's EU endpoint takes longest to confirm an
    exactly-once delivery before it trusts the feed again — so
    mitigation lands at 58m and the score drops to 79, 7 points
    below the 86 the 3m-default costs scored, and the burn reaches
    134.3%.
    """

    def test_webhook_retry_dedup_failure_scenario(self):
        scenario = get("webhook-retry-dedup-failure")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "webhooks-dispatch")
        self.assertEqual(scenario.ack_delay_min, (4,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 8,
                          "eu-west": 12})
        self.assertEqual(scenario.verify_delay_min_total(), 24)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_91(self):
        result = simulate(get("webhook-retry-dedup-failure"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 4m
        # after being paged, inside its 5m window.
        self.assertEqual(score.time_to_ack_min, 4)
        self.assertEqual(score.time_to_mitigate_min, 34)
        self.assertEqual(score.time_to_resolve_min, 49)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (no escalation) - 0 (4m to ack inside the 5m
        # grace) - 9 (34m to mitigate past the 15m grace,
        # halved) = 91.
        self.assertEqual(score.points, 91)
        # Downtime 34m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 34)
        self.assertEqual(score.error_budget_burn_pct, 78.7)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("webhook-retry-dedup-failure").impact_stages[:1]))

    def test_verified_per_region_scores_79(self):
        result = simulate(get("webhook-retry-dedup-failure"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 24)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 8,
                          "eu-west": 12})
        # The primary acks at 4m, so the checks land at 8m,
        # 16m and 28m: the 12m eu-west check is what pushes
        # mitigation to 58m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(8, "us-east"), (16, "us-west"),
             (28, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (4m)",
             "fix confirmed in us-west (8m)",
             "fix confirmed in eu-west (12m)"])
        self.assertEqual(score.time_to_mitigate_min, 58)
        self.assertEqual(score.time_to_resolve_min, 73)
        # 100 - 0 - 0 - 21 (58m to mitigate past the 15m grace,
        # halved) = 79 — seven points below the 86 the 3m-default
        # costs scored.
        self.assertEqual(score.points, 79)
        self.assertEqual(score.downtime_min, 58)
        self.assertEqual(score.error_budget_burn_pct, 134.3)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 4m, us-west 8m, eu-west 12m, +24m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 4, "us-west": 8, "eu-west": 12})

    def test_default_cost_run_scores_86(self):
        default = replace(get("webhook-retry-dedup-failure"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 7m, 10m and
        # 13m for a 9m total, mitigation at 43m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(7, "us-east"), (10, "us-west"),
             (13, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 43)
        self.assertEqual(result.score.time_to_resolve_min, 58)
        self.assertEqual(result.score.points, 86)
        self.assertEqual(result.score.error_budget_burn_pct, 99.5)

    def test_what_if_turning_verification_on_costs_twelve_points(self):
        base = simulate(get("webhook-retry-dedup-failure"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 79)
        self.assertEqual(outcome.points_delta, -12)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("webhook-retry-dedup-failure"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 30\nresolve 15\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("webhook-retry-dedup-failure"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 79)
        plain_drill = run_drill(
            get("webhook-retry-dedup-failure"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 30\nresolve 15\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("webhook-retry-dedup-failure"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 91)

    def test_template_round_trips_webhook_retry_dedup_failure(self):
        data = scenario_to_dict(
            get("webhook-retry-dedup-failure"))
        self.assertEqual(data["ack_delay_min"], [4])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 4, "us-west": 8,
                          "eu-west": 12})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {"webhook-retry-dedup-failure": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["webhook-retry-dedup-failure"],
                         get("webhook-retry-dedup-failure"))

    def test_shift_runs_webhook_retry_dedup_failure_like_a_run(self):
        # webhook-retry-dedup-failure burns 78.7% of the budget and
        # disk-full another 53.2%, so a shift that schedules it
        # first runs disk-full too and skips latency-spike.
        shift = simulate_shift(
            [get("webhook-retry-dedup-failure"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [91, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 131.9)
        # Skipped incidents count as 0 in the shift mean:
        # (91 + 96 + 0) / 3 = 62.3.
        self.assertEqual(shift.shift_points, 62.3)
        verified = simulate_shift(
            [get("webhook-retry-dedup-failure")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [79])
        self.assertEqual(verified.total_burn_pct, 134.3)

    def test_cli_runs_webhook_retry_dedup_failure(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "webhook-retry-dedup-failure"]), 0)
        self.assertIn("91/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "webhook-retry-dedup-failure",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     24m "
            "(us-east 4m, us-west 8m, eu-west 12m)", out)
        self.assertIn("79/100", out)


class TestDependencyReleaseBreakageScenario(unittest.TestCase):
    """dependency-release-breakage: a patch release of the shared
    money library checkout depends on — 2.14.1, auto-merged by the
    dependency bot because patch bumps merge without review —
    changes how decimal amounts serialize, so the payments API
    rejects the malformed amounts and checkout fails for every
    order with cents, which is nearly all of them.

    Distinct from deploy-regression (our own code regressed; here
    our code did not change), from container-registry-outage (the
    registry is up and pulls work fine; the pulled artifact is the
    problem) and from payment-processor-outage (the processor is up
    and accepting charges; it is rejecting the amounts we send it):
    here the regression arrives inside a dependency.

    The primary acks on time in 4m, mitigates in 36m and scores
    88, burning 92.6% of the monthly error budget. Confirming a
    test checkout with a cents amount completes in every region
    costs 28m — 5m in us-east, 9m in us-west and 14m in eu-west,
    where the EU checkout workers hold the cached library longest
    before they pick up the pinned version — so mitigation lands
    at 68m and the score drops to 74, 9 points below the 83 the
    3m-default costs scored, and the burn reaches 157.4%.
    """

    def test_dependency_release_breakage_scenario(self):
        scenario = get("dependency-release-breakage")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "checkout-deps")
        self.assertEqual(scenario.ack_delay_min, (4,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 5, "us-west": 9,
                          "eu-west": 14})
        self.assertEqual(scenario.verify_delay_min_total(), 28)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_88(self):
        result = simulate(get("dependency-release-breakage"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 4m
        # after being paged, inside its 5m window.
        self.assertEqual(score.time_to_ack_min, 4)
        self.assertEqual(score.time_to_mitigate_min, 40)
        self.assertEqual(score.time_to_resolve_min, 55)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (no escalation) - 0 (4m to ack inside the 5m
        # grace) - 12 (40m to mitigate past the 15m grace,
        # halved) = 88.
        self.assertEqual(score.points, 88)
        # Downtime 40m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 40)
        self.assertEqual(score.error_budget_burn_pct, 92.6)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("dependency-release-breakage").impact_stages[:1]))

    def test_verified_per_region_scores_74(self):
        result = simulate(get("dependency-release-breakage"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 28)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 5, "us-west": 9,
                          "eu-west": 14})
        # The primary acks at 4m, so the checks land at 9m,
        # 18m and 32m: the 14m eu-west check is what pushes
        # mitigation to 68m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(9, "us-east"), (18, "us-west"),
             (32, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (5m)",
             "fix confirmed in us-west (9m)",
             "fix confirmed in eu-west (14m)"])
        self.assertEqual(score.time_to_mitigate_min, 68)
        self.assertEqual(score.time_to_resolve_min, 83)
        # 100 - 0 - 0 - 26 (68m to mitigate past the 15m grace,
        # halved) = 74 — nine points below the 83 the 3m-default
        # costs scored.
        self.assertEqual(score.points, 74)
        self.assertEqual(score.downtime_min, 68)
        self.assertEqual(score.error_budget_burn_pct, 157.4)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 5m, us-west 9m, eu-west 14m, +28m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 5, "us-west": 9, "eu-west": 14})

    def test_default_cost_run_scores_83(self):
        default = replace(get("dependency-release-breakage"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 7m, 10m and
        # 13m for a 9m total, mitigation at 49m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(7, "us-east"), (10, "us-west"),
             (13, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 49)
        self.assertEqual(result.score.time_to_resolve_min, 64)
        self.assertEqual(result.score.points, 83)
        self.assertEqual(result.score.error_budget_burn_pct, 113.4)

    def test_what_if_turning_verification_on_costs_fourteen_points(self):
        base = simulate(get("dependency-release-breakage"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 74)
        self.assertEqual(outcome.points_delta, -14)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("dependency-release-breakage"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 36\nresolve 15\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("dependency-release-breakage"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 74)
        plain_drill = run_drill(
            get("dependency-release-breakage"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 36\nresolve 15\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("dependency-release-breakage"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 88)

    def test_template_round_trips_dependency_release_breakage(self):
        data = scenario_to_dict(
            get("dependency-release-breakage"))
        self.assertEqual(data["ack_delay_min"], [4])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 5, "us-west": 9,
                          "eu-west": 14})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {"dependency-release-breakage": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["dependency-release-breakage"],
                         get("dependency-release-breakage"))

    def test_shift_runs_dependency_release_breakage_like_a_run(self):
        # dependency-release-breakage burns 92.6% of the budget and
        # disk-full another 53.2%, so a shift that schedules it
        # first runs disk-full too and skips latency-spike.
        shift = simulate_shift(
            [get("dependency-release-breakage"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [88, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 145.8)
        # Skipped incidents count as 0 in the shift mean:
        # (88 + 96 + 0) / 3 = 61.3.
        self.assertEqual(shift.shift_points, 61.3)
        verified = simulate_shift(
            [get("dependency-release-breakage")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [74])
        self.assertEqual(verified.total_burn_pct, 157.4)

    def test_cli_runs_dependency_release_breakage(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "dependency-release-breakage"]), 0)
        self.assertIn("88/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "dependency-release-breakage",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     28m "
            "(us-east 5m, us-west 9m, eu-west 14m)", out)
        self.assertIn("74/100", out)


class TestDnssecSignatureExpiryScenario(unittest.TestCase):
    """dnssec-signature-expiry: the zone signer stopped
    re-signing the storefront zone after a key rotation left it
    pointing at a retired key, so the RRSIG validity windows
    lapsed and DNSSEC-validating resolvers return SERVFAIL for
    the storefront while non-validating resolvers answer fine
    and the site itself is healthy — some customers see the
    store as down and others load it normally, split by which
    resolver their ISP runs.

    Distinct from dns-outage (DNS returns SERVFAIL for every
    domain and nothing resolves anywhere), from
    dns-stale-record-migration (lookups return a valid record
    that points at a dead origin; here the record is right and
    current, the signatures proving it are what expired) and
    from cert-expiry (TLS fails after the name resolves; here
    the name never resolves for validating resolvers, so TLS is
    never reached).

    The primary acks on time in 4m, mitigates in 34m and scores
    89, burning 88.0% of the monthly error budget. Confirming
    a lookup through a validating resolver succeeds in every
    region costs 31m — 6m in us-east, 10m in us-west and 15m
    in eu-west, where the big ISP resolvers hold the expired
    signatures longest before they accept the fresh ones — so
    mitigation lands at 69m and the score drops to 73, 11
    points below the 84 the 3m-default costs scored, and the
    burn reaches 159.7%.
    """

    def test_dnssec_signature_expiry_scenario(self):
        scenario = get("dnssec-signature-expiry")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "storefront-dns")
        self.assertEqual(scenario.ack_delay_min, (4,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 6, "us-west": 10,
                          "eu-west": 15})
        self.assertEqual(scenario.verify_delay_min_total(), 31)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_89(self):
        result = simulate(get("dnssec-signature-expiry"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 4m
        # after being paged, inside its 5m window.
        self.assertEqual(score.time_to_ack_min, 4)
        self.assertEqual(score.time_to_mitigate_min, 38)
        self.assertEqual(score.time_to_resolve_min, 53)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (no escalation) - 0 (4m to ack inside the 5m
        # grace) - 11 (38m to mitigate past the 15m grace,
        # halved) = 89.
        self.assertEqual(score.points, 89)
        # Downtime 38m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 38)
        self.assertEqual(score.error_budget_burn_pct, 88.0)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("dnssec-signature-expiry").impact_stages[:1]))

    def test_verified_per_region_scores_73(self):
        result = simulate(get("dnssec-signature-expiry"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 31)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 6, "us-west": 10,
                          "eu-west": 15})
        # The primary acks at 4m, so the checks land at 10m,
        # 20m and 35m: the 15m eu-west check is what pushes
        # mitigation to 69m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(10, "us-east"), (20, "us-west"),
             (35, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (6m)",
             "fix confirmed in us-west (10m)",
             "fix confirmed in eu-west (15m)"])
        self.assertEqual(score.time_to_mitigate_min, 69)
        self.assertEqual(score.time_to_resolve_min, 84)
        # 100 - 0 - 0 - 27 (69m to mitigate past the 15m grace,
        # halved) = 73 — eleven points below the 84 the
        # 3m-default costs scored.
        self.assertEqual(score.points, 73)
        self.assertEqual(score.downtime_min, 69)
        self.assertEqual(score.error_budget_burn_pct, 159.7)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 6m, us-west 10m, eu-west 15m, +31m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 6, "us-west": 10, "eu-west": 15})

    def test_default_cost_run_scores_84(self):
        default = replace(get("dnssec-signature-expiry"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 7m, 10m and
        # 13m for a 9m total, mitigation at 47m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(7, "us-east"), (10, "us-west"),
             (13, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 47)
        self.assertEqual(result.score.time_to_resolve_min, 62)
        self.assertEqual(result.score.points, 84)
        self.assertEqual(result.score.error_budget_burn_pct, 108.8)

    def test_what_if_turning_verification_on_costs_sixteen_points(self):
        base = simulate(get("dnssec-signature-expiry"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 73)
        self.assertEqual(outcome.points_delta, -16)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("dnssec-signature-expiry"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 34\nresolve 15\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("dnssec-signature-expiry"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 73)
        plain_drill = run_drill(
            get("dnssec-signature-expiry"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 34\nresolve 15\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("dnssec-signature-expiry"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 89)

    def test_template_round_trips_dnssec_signature_expiry(self):
        data = scenario_to_dict(
            get("dnssec-signature-expiry"))
        self.assertEqual(data["ack_delay_min"], [4])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 6, "us-west": 10,
                          "eu-west": 15})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {"dnssec-signature-expiry": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["dnssec-signature-expiry"],
                         get("dnssec-signature-expiry"))

    def test_shift_runs_dnssec_signature_expiry_like_a_run(self):
        # dnssec-signature-expiry burns 88.0% of the budget and
        # disk-full another 53.2%, so a shift that schedules it
        # first runs disk-full too and skips latency-spike.
        shift = simulate_shift(
            [get("dnssec-signature-expiry"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [89, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 141.2)
        # Skipped incidents count as 0 in the shift mean:
        # (89 + 96 + 0) / 3 = 61.7.
        self.assertEqual(shift.shift_points, 61.7)
        verified = simulate_shift(
            [get("dnssec-signature-expiry")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [73])
        self.assertEqual(verified.total_burn_pct, 159.7)

    def test_cli_runs_dnssec_signature_expiry(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "dnssec-signature-expiry"]), 0)
        self.assertIn("89/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "dnssec-signature-expiry",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     31m "
            "(us-east 6m, us-west 10m, eu-west 15m)", out)
        self.assertIn("73/100", out)


class TestDbLockContentionScenario(unittest.TestCase):
    """db-lock-contention: a runaway analytics query took an
    exclusive lock on the orders table, so checkout writes queue
    behind the lock while reads keep answering fast — the
    database is up, connections are plentiful and the product
    pages load, but no order can be placed.

    Distinct from connection-pool-exhaustion (connections run
    out and everything fails, reads included; here connections
    are free and reads are fine, only writes wait), from
    db-failover (the primary is down and nothing answers; here
    the primary is healthy and serving reads) and from
    schema-migration (a DDL change breaks the table; here the
    schema never changed, a query is holding the lock).

    The primary acks on time in 4m, mitigates in 36m and scores
    88, burning 92.6% of the monthly error budget. Confirming
    a test write lands on the orders table in every region
    costs 28m — 5m in us-east, 9m in us-west and 14m in
    eu-west, where the queued writers take longest to drain
    before a fresh write commits — so mitigation lands at 68m
    and the score drops to 74, 9 points below the 83 the
    3m-default costs scored, and the burn reaches 157.4%.
    """

    def test_db_lock_contention_scenario(self):
        scenario = get("db-lock-contention")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "checkout-db")
        self.assertEqual(scenario.ack_delay_min, (4,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 5, "us-west": 9,
                          "eu-west": 14})
        self.assertEqual(scenario.verify_delay_min_total(), 28)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_88(self):
        result = simulate(get("db-lock-contention"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 4m
        # after being paged, inside its 5m window.
        self.assertEqual(score.time_to_ack_min, 4)
        self.assertEqual(score.time_to_mitigate_min, 40)
        self.assertEqual(score.time_to_resolve_min, 54)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (no escalation) - 0 (4m to ack inside the 5m
        # grace) - 12 (40m to mitigate past the 15m grace,
        # halved) = 88.
        self.assertEqual(score.points, 88)
        # Downtime 40m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 40)
        self.assertEqual(score.error_budget_burn_pct, 92.6)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("db-lock-contention").impact_stages[:1]))

    def test_verified_per_region_scores_74(self):
        result = simulate(get("db-lock-contention"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 28)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 5, "us-west": 9,
                          "eu-west": 14})
        # The primary acks at 4m, so the checks land at 9m,
        # 18m and 32m: the 14m eu-west check is what pushes
        # mitigation to 68m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(9, "us-east"), (18, "us-west"),
             (32, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (5m)",
             "fix confirmed in us-west (9m)",
             "fix confirmed in eu-west (14m)"])
        self.assertEqual(score.time_to_mitigate_min, 68)
        self.assertEqual(score.time_to_resolve_min, 82)
        # 100 - 0 - 0 - 26 (68m to mitigate past the 15m grace,
        # halved) = 74 — nine points below the 83 the
        # 3m-default costs scored.
        self.assertEqual(score.points, 74)
        self.assertEqual(score.downtime_min, 68)
        self.assertEqual(score.error_budget_burn_pct, 157.4)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 5m, us-west 9m, eu-west 14m, +28m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 5, "us-west": 9, "eu-west": 14})

    def test_default_cost_run_scores_83(self):
        default = replace(get("db-lock-contention"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 7m, 10m and
        # 13m for a 9m total, mitigation at 49m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(7, "us-east"), (10, "us-west"),
             (13, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 49)
        self.assertEqual(result.score.time_to_resolve_min, 63)
        self.assertEqual(result.score.points, 83)
        self.assertEqual(result.score.error_budget_burn_pct, 113.4)

    def test_what_if_turning_verification_on_costs_fourteen_points(self):
        base = simulate(get("db-lock-contention"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 74)
        self.assertEqual(outcome.points_delta, -14)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("db-lock-contention"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 36\nresolve 14\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("db-lock-contention"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 74)
        plain_drill = run_drill(
            get("db-lock-contention"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 36\nresolve 14\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("db-lock-contention"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 88)

    def test_template_round_trips_db_lock_contention(self):
        data = scenario_to_dict(
            get("db-lock-contention"))
        self.assertEqual(data["ack_delay_min"], [4])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 5, "us-west": 9,
                          "eu-west": 14})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {"db-lock-contention": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["db-lock-contention"],
                         get("db-lock-contention"))

    def test_shift_runs_db_lock_contention_like_a_run(self):
        # db-lock-contention burns 92.6% of the budget and
        # disk-full another 53.2%, so a shift that schedules it
        # first runs disk-full too and skips latency-spike.
        shift = simulate_shift(
            [get("db-lock-contention"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [88, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 145.8)
        # Skipped incidents count as 0 in the shift mean:
        # (88 + 96 + 0) / 3 = 61.3.
        self.assertEqual(shift.shift_points, 61.3)
        verified = simulate_shift(
            [get("db-lock-contention")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [74])
        self.assertEqual(verified.total_burn_pct, 157.4)

    def test_cli_runs_db_lock_contention(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "db-lock-contention"]), 0)
        self.assertIn("88/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "db-lock-contention",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     28m "
            "(us-east 5m, us-west 9m, eu-west 14m)", out)
        self.assertIn("74/100", out)


class TestModelServingDriftScenario(unittest.TestCase):
    """model-serving-drift: a retrained recommendations model
    ships with a training/serving skew, so it serves plausible
    but irrelevant recommendations while every health check
    stays green — no errors, no latency change, just conversion
    quietly sliding while the service looks healthy.

    Distinct from memory-leak (same service, but the pods
    OOM-kill until nothing answers; here the pods are healthy
    and answering fast, only the output is wrong), from
    deploy-regression (a code change spikes the error rate;
    here no code changed, a model artifact changed, and there
    are no errors at all) and from search-index-corruption
    (the index data is broken and queries return stale or
    missing results; here the catalog data is fine, the
    ranking model is what scores the recommendations wrong).

    The primary acks on time in 4m, mitigates in 38m and scores
    87, burning 97.2% of the monthly error budget. Confirming
    a probe shopper gets relevant recommendations in every
    region costs 33m — 6m in us-east, 11m in us-west and 16m
    in eu-west, where the model artifact propagates slowest
    before a relevance check means anything — so mitigation
    lands at 75m and the score drops to 70, 12 points below
    the 82 the 3m-default costs scored, and the burn reaches
    173.6%.
    """

    def test_model_serving_drift_scenario(self):
        scenario = get("model-serving-drift")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "recommendations-api")
        self.assertEqual(scenario.ack_delay_min, (4,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 6, "us-west": 11,
                          "eu-west": 16})
        self.assertEqual(scenario.verify_delay_min_total(), 33)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_87(self):
        result = simulate(get("model-serving-drift"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 4m
        # after being paged, inside its 5m window.
        self.assertEqual(score.time_to_ack_min, 4)
        self.assertEqual(score.time_to_mitigate_min, 42)
        self.assertEqual(score.time_to_resolve_min, 58)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (no escalation) - 0 (4m to ack inside the 5m
        # grace) - 13 (42m to mitigate past the 15m grace,
        # halved) = 87.
        self.assertEqual(score.points, 87)
        # Downtime 42m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 42)
        self.assertEqual(score.error_budget_burn_pct, 97.2)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("model-serving-drift").impact_stages[:1]))

    def test_verified_per_region_scores_70(self):
        result = simulate(get("model-serving-drift"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 33)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 6, "us-west": 11,
                          "eu-west": 16})
        # The primary acks at 4m, so the checks land at 10m,
        # 21m and 37m: the 16m eu-west check is what pushes
        # mitigation to 75m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(10, "us-east"), (21, "us-west"),
             (37, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (6m)",
             "fix confirmed in us-west (11m)",
             "fix confirmed in eu-west (16m)"])
        self.assertEqual(score.time_to_mitigate_min, 75)
        self.assertEqual(score.time_to_resolve_min, 91)
        # 100 - 0 - 0 - 30 (75m to mitigate past the 15m grace,
        # halved) = 70 — twelve points below the 82 the
        # 3m-default costs scored.
        self.assertEqual(score.points, 70)
        self.assertEqual(score.downtime_min, 75)
        self.assertEqual(score.error_budget_burn_pct, 173.6)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 6m, us-west 11m, eu-west 16m, +33m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 6, "us-west": 11, "eu-west": 16})

    def test_default_cost_run_scores_82(self):
        default = replace(get("model-serving-drift"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 7m, 10m and
        # 13m for a 9m total, mitigation at 51m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(7, "us-east"), (10, "us-west"),
             (13, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 51)
        self.assertEqual(result.score.time_to_resolve_min, 67)
        self.assertEqual(result.score.points, 82)
        self.assertEqual(result.score.error_budget_burn_pct, 118.1)

    def test_what_if_turning_verification_on_costs_seventeen_points(self):
        base = simulate(get("model-serving-drift"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 70)
        self.assertEqual(outcome.points_delta, -17)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("model-serving-drift"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 38\nresolve 16\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("model-serving-drift"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 70)
        plain_drill = run_drill(
            get("model-serving-drift"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 38\nresolve 16\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("model-serving-drift"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 87)

    def test_template_round_trips_model_serving_drift(self):
        data = scenario_to_dict(
            get("model-serving-drift"))
        self.assertEqual(data["ack_delay_min"], [4])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 6, "us-west": 11,
                          "eu-west": 16})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {"model-serving-drift": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["model-serving-drift"],
                         get("model-serving-drift"))

    def test_shift_runs_model_serving_drift_like_a_run(self):
        # model-serving-drift burns 97.2% of the budget and
        # disk-full another 53.2%, so a shift that schedules it
        # first runs disk-full too and skips latency-spike.
        shift = simulate_shift(
            [get("model-serving-drift"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [87, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 150.5)
        # Skipped incidents count as 0 in the shift mean:
        # (87 + 96 + 0) / 3 = 61.0.
        self.assertEqual(shift.shift_points, 61.0)
        verified = simulate_shift(
            [get("model-serving-drift")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [70])
        self.assertEqual(verified.total_burn_pct, 173.6)

    def test_cli_runs_model_serving_drift(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "model-serving-drift"]), 0)
        self.assertIn("87/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "model-serving-drift",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     33m "
            "(us-east 6m, us-west 11m, eu-west 16m)", out)
        self.assertIn("70/100", out)


class TestIdempotencyKeyCollisionScenario(unittest.TestCase):
    """idempotency-key-collision: a deploy changes how
    idempotency keys are generated, so distinct orders from
    one shopper share a key and the processor returns the
    first order's charge for the second — the second order
    ships with no payment taken while checkout and the
    processor both return 200.

    Distinct from dependency-release-breakage (the payments
    API rejects malformed amounts with loud errors; here
    every request succeeds), from payment-processor-outage
    (the processor is down and nothing charges; here the
    processor is up and charging the wrong order) and from
    webhook-retry-dedup-failure (subscribers process the
    same event twice; here no event is duplicated, a second
    order is never charged at all).

    The primary acks on time in 4m, mitigates in 36m and scores
    88, burning 92.6% of the monthly error budget. Confirming
    a probe order's charge lands as its own charge in every
    region costs 25m — 4m in us-east, 8m in us-west and 13m
    in eu-west, where the EU workers hold the cached key
    derivation longest — so mitigation lands at 65m and the
    score drops to 75, 8 points below the 83 the 3m-default
    costs scored, and the burn reaches 150.5%.
    """

    def test_idempotency_key_collision_scenario(self):
        scenario = get("idempotency-key-collision")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "payments-idempotency")
        self.assertEqual(scenario.ack_delay_min, (4,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 8,
                          "eu-west": 13})
        self.assertEqual(scenario.verify_delay_min_total(), 25)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_88(self):
        result = simulate(get("idempotency-key-collision"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 4m
        # after being paged, inside its 5m window.
        self.assertEqual(score.time_to_ack_min, 4)
        self.assertEqual(score.time_to_mitigate_min, 40)
        self.assertEqual(score.time_to_resolve_min, 54)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (no escalation) - 0 (4m to ack inside the 5m
        # grace) - 12 (40m to mitigate past the 15m grace,
        # halved) = 88.
        self.assertEqual(score.points, 88)
        # Downtime 40m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 40)
        self.assertEqual(score.error_budget_burn_pct, 92.6)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("idempotency-key-collision").impact_stages[:1]))

    def test_verified_per_region_scores_75(self):
        result = simulate(get("idempotency-key-collision"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 25)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 8,
                          "eu-west": 13})
        # The primary acks at 4m, so the checks land at 8m,
        # 16m and 29m: the 13m eu-west check is what pushes
        # mitigation to 65m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(8, "us-east"), (16, "us-west"),
             (29, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (4m)",
             "fix confirmed in us-west (8m)",
             "fix confirmed in eu-west (13m)"])
        self.assertEqual(score.time_to_mitigate_min, 65)
        self.assertEqual(score.time_to_resolve_min, 79)
        # 100 - 0 - 0 - 25 (65m to mitigate past the 15m grace,
        # halved) = 75 — eight points below the 83 the
        # 3m-default costs scored.
        self.assertEqual(score.points, 75)
        self.assertEqual(score.downtime_min, 65)
        self.assertEqual(score.error_budget_burn_pct, 150.5)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 4m, us-west 8m, eu-west 13m, +25m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 4, "us-west": 8, "eu-west": 13})

    def test_default_cost_run_scores_83(self):
        default = replace(get("idempotency-key-collision"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 7m, 10m and
        # 13m for a 9m total, mitigation at 49m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(7, "us-east"), (10, "us-west"),
             (13, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 49)
        self.assertEqual(result.score.time_to_resolve_min, 63)
        self.assertEqual(result.score.points, 83)
        self.assertEqual(result.score.error_budget_burn_pct, 113.4)

    def test_what_if_turning_verification_on_costs_thirteen_points(self):
        base = simulate(get("idempotency-key-collision"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 75)
        self.assertEqual(outcome.points_delta, -13)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("idempotency-key-collision"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 36\nresolve 14\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("idempotency-key-collision"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 75)
        plain_drill = run_drill(
            get("idempotency-key-collision"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 36\nresolve 14\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("idempotency-key-collision"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 88)

    def test_template_round_trips_idempotency_key_collision(self):
        data = scenario_to_dict(
            get("idempotency-key-collision"))
        self.assertEqual(data["ack_delay_min"], [4])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 4, "us-west": 8,
                          "eu-west": 13})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {"idempotency-key-collision": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["idempotency-key-collision"],
                         get("idempotency-key-collision"))

    def test_shift_runs_idempotency_key_collision_like_a_run(self):
        # idempotency-key-collision burns 92.6% of the budget and
        # disk-full another 53.2%, so a shift that schedules it
        # first runs disk-full too and skips latency-spike.
        shift = simulate_shift(
            [get("idempotency-key-collision"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [88, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 145.8)
        # Skipped incidents count as 0 in the shift mean:
        # (88 + 96 + 0) / 3 = 61.3.
        self.assertEqual(shift.shift_points, 61.3)
        verified = simulate_shift(
            [get("idempotency-key-collision")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [75])
        self.assertEqual(verified.total_burn_pct, 150.5)

    def test_cli_runs_idempotency_key_collision(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "idempotency-key-collision"]), 0)
        self.assertIn("88/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "idempotency-key-collision",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     25m "
            "(us-east 4m, us-west 8m, eu-west 13m)", out)
        self.assertIn("75/100", out)


class TestMtlsCaBundleLagScenario(unittest.TestCase):
    """mtls-ca-bundle-lag: a rotation ships new mTLS client
    certificates signed by a new CA, but the CA bundle on the
    sidecars still trusts only the old CA, so every
    service-to-service handshake fails with certificate-unknown
    while each service's own health check stays green and the
    public edge answers fine.

    Distinct from cert-expiry (the public TLS certificate
    lapses and external clients cannot connect at all; here the
    edge certificate is valid and only the services cannot talk
    to each other), from key-rotation (saved-card decryption
    breaks because data was encrypted under a retired key; here
    nothing is encrypted or decrypted wrongly, the services
    reject each other's identity before any request is sent)
    and from network-partition (the datacenter link drops and
    traffic physically cannot reach the other side; here the
    network is fine and the packets flow, the handshake fails
    on trust, not on reachability).

    The primary acks on time in 4m, mitigates in 37m and scores
    87, burning 94.9% of the monthly error budget. Confirming
    a probe call between checkout and payments succeeds in
    every region costs 28m — 5m in us-east, 9m in us-west and
    14m in eu-west, where the sidecars pick up the new CA
    bundle slowest — so mitigation lands at 69m and the score
    drops to 73, 10 points below the 83 the 3m-default costs
    scored, and the burn reaches 159.7%.
    """

    def test_mtls_ca_bundle_lag_scenario(self):
        scenario = get("mtls-ca-bundle-lag")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "service-mesh")
        self.assertEqual(scenario.ack_delay_min, (4,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 5, "us-west": 9,
                          "eu-west": 14})
        self.assertEqual(scenario.verify_delay_min_total(), 28)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_87(self):
        result = simulate(get("mtls-ca-bundle-lag"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 4m
        # after being paged, inside its 5m window.
        self.assertEqual(score.time_to_ack_min, 4)
        self.assertEqual(score.time_to_mitigate_min, 41)
        self.assertEqual(score.time_to_resolve_min, 56)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (no escalation) - 0 (4m to ack inside the 5m
        # grace) - 13 (41m to mitigate past the 15m grace,
        # halved) = 87.
        self.assertEqual(score.points, 87)
        # Downtime 41m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 41)
        self.assertEqual(score.error_budget_burn_pct, 94.9)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("mtls-ca-bundle-lag").impact_stages[:1]))

    def test_verified_per_region_scores_73(self):
        result = simulate(get("mtls-ca-bundle-lag"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 28)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 5, "us-west": 9,
                          "eu-west": 14})
        # The primary acks at 4m, so the checks land at 9m,
        # 18m and 32m: the 14m eu-west check is what pushes
        # mitigation to 69m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(9, "us-east"), (18, "us-west"),
             (32, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (5m)",
             "fix confirmed in us-west (9m)",
             "fix confirmed in eu-west (14m)"])
        self.assertEqual(score.time_to_mitigate_min, 69)
        self.assertEqual(score.time_to_resolve_min, 84)
        # 100 - 0 - 0 - 27 (69m to mitigate past the 15m grace,
        # halved) = 73 — ten points below the 83 the
        # 3m-default costs scored.
        self.assertEqual(score.points, 73)
        self.assertEqual(score.downtime_min, 69)
        self.assertEqual(score.error_budget_burn_pct, 159.7)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 5m, us-west 9m, eu-west 14m, +28m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 5, "us-west": 9, "eu-west": 14})

    def test_default_cost_run_scores_83(self):
        default = replace(get("mtls-ca-bundle-lag"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 7m, 10m and
        # 13m for a 9m total, mitigation at 50m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(7, "us-east"), (10, "us-west"),
             (13, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 50)
        self.assertEqual(result.score.time_to_resolve_min, 65)
        self.assertEqual(result.score.points, 83)
        self.assertEqual(result.score.error_budget_burn_pct, 115.7)

    def test_what_if_turning_verification_on_costs_fourteen_points(self):
        base = simulate(get("mtls-ca-bundle-lag"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 73)
        self.assertEqual(outcome.points_delta, -14)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("mtls-ca-bundle-lag"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 37\nresolve 15\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("mtls-ca-bundle-lag"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 73)
        plain_drill = run_drill(
            get("mtls-ca-bundle-lag"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 37\nresolve 15\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("mtls-ca-bundle-lag"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 87)

    def test_template_round_trips_mtls_ca_bundle_lag(self):
        data = scenario_to_dict(
            get("mtls-ca-bundle-lag"))
        self.assertEqual(data["ack_delay_min"], [4])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 5, "us-west": 9,
                          "eu-west": 14})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {"mtls-ca-bundle-lag": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["mtls-ca-bundle-lag"],
                         get("mtls-ca-bundle-lag"))

    def test_shift_runs_mtls_ca_bundle_lag_like_a_run(self):
        # mtls-ca-bundle-lag burns 94.9% of the budget and
        # disk-full another 53.2%, so a shift that schedules it
        # first runs disk-full too and skips latency-spike.
        shift = simulate_shift(
            [get("mtls-ca-bundle-lag"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [87, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 148.1)
        # Skipped incidents count as 0 in the shift mean:
        # (87 + 96 + 0) / 3 = 61.0.
        self.assertEqual(shift.shift_points, 61.0)
        verified = simulate_shift(
            [get("mtls-ca-bundle-lag")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [73])
        self.assertEqual(verified.total_burn_pct, 159.7)

    def test_cli_runs_mtls_ca_bundle_lag(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "mtls-ca-bundle-lag"]), 0)
        self.assertIn("87/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "mtls-ca-bundle-lag",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     28m "
            "(us-east 5m, us-west 9m, eu-west 14m)", out)
        self.assertIn("73/100", out)


class TestOrderIdSequenceExhaustionScenario(unittest.TestCase):
    """order-id-sequence-exhaustion: a retry loop burns the
    orders table's 32-bit order-id sequence to the top of its
    range, so the next order has no ID left to take and every
    insert fails — checkout fails at the final step, after the
    payment is authorised, while the storefront loads, reads
    answer fast and the database reports healthy.

    Distinct from db-lock-contention (writes queue behind an
    exclusive lock; here no lock is held and the writes fail
    outright because the sequence is exhausted), from
    connection-pool-exhaustion (connections run out and
    everything fails; here connections are free and reads are
    fine, only inserts fail) and from schema-migration (a
    schema change breaks the table; here the schema never
    changed, the ID space ran out).

    The primary acks on time in 4m, mitigates in 34m and scores
    89, burning 88.0% of the monthly error budget. Confirming
    a test order inserts and reads back in every region costs
    28m — 5m in us-east, 9m in us-west and 14m in eu-west,
    where the replica applies the bigint migration slowest —
    so mitigation lands at 66m and the score drops to 75, 9
    points below the 84 the 3m-default costs scored, and the
    burn reaches 152.8%.
    """

    def test_order_id_sequence_exhaustion_scenario(self):
        scenario = get("order-id-sequence-exhaustion")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "orders-db")
        self.assertEqual(scenario.ack_delay_min, (4,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 5, "us-west": 9,
                          "eu-west": 14})
        self.assertEqual(scenario.verify_delay_min_total(), 28)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_89(self):
        result = simulate(get("order-id-sequence-exhaustion"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 4m
        # after being paged, inside its 5m window.
        self.assertEqual(score.time_to_ack_min, 4)
        self.assertEqual(score.time_to_mitigate_min, 38)
        self.assertEqual(score.time_to_resolve_min, 56)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (no escalation) - 0 (4m to ack inside the 5m
        # grace) - 11 (38m to mitigate past the 15m grace,
        # halved) = 89.
        self.assertEqual(score.points, 89)
        # Downtime 38m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 38)
        self.assertEqual(score.error_budget_burn_pct, 88.0)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("order-id-sequence-exhaustion")
                 .impact_stages[:1]))

    def test_verified_per_region_scores_75(self):
        result = simulate(get("order-id-sequence-exhaustion"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 28)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 5, "us-west": 9,
                          "eu-west": 14})
        # The primary acks at 4m, so the checks land at 9m,
        # 18m and 32m: the 14m eu-west check is what pushes
        # mitigation to 66m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(9, "us-east"), (18, "us-west"),
             (32, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (5m)",
             "fix confirmed in us-west (9m)",
             "fix confirmed in eu-west (14m)"])
        self.assertEqual(score.time_to_mitigate_min, 66)
        self.assertEqual(score.time_to_resolve_min, 84)
        # 100 - 0 - 0 - 25 (66m to mitigate past the 15m grace,
        # halved) = 75 — nine points below the 84 the
        # 3m-default costs scored.
        self.assertEqual(score.points, 75)
        self.assertEqual(score.downtime_min, 66)
        self.assertEqual(score.error_budget_burn_pct, 152.8)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 5m, us-west 9m, eu-west 14m, +28m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 5, "us-west": 9, "eu-west": 14})

    def test_default_cost_run_scores_84(self):
        default = replace(get("order-id-sequence-exhaustion"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 7m, 10m and
        # 13m for a 9m total, mitigation at 47m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(7, "us-east"), (10, "us-west"),
             (13, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 47)
        self.assertEqual(result.score.time_to_resolve_min, 65)
        self.assertEqual(result.score.points, 84)
        self.assertEqual(result.score.error_budget_burn_pct, 108.8)

    def test_what_if_turning_verification_on_costs_fourteen_points(self):
        base = simulate(get("order-id-sequence-exhaustion"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 75)
        self.assertEqual(outcome.points_delta, -14)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("order-id-sequence-exhaustion"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 34\nresolve 18\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("order-id-sequence-exhaustion"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 75)
        plain_drill = run_drill(
            get("order-id-sequence-exhaustion"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 34\nresolve 18\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("order-id-sequence-exhaustion"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 89)

    def test_template_round_trips_order_id_sequence_exhaustion(self):
        data = scenario_to_dict(
            get("order-id-sequence-exhaustion"))
        self.assertEqual(data["ack_delay_min"], [4])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 5, "us-west": 9,
                          "eu-west": 14})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {"order-id-sequence-exhaustion": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["order-id-sequence-exhaustion"],
                         get("order-id-sequence-exhaustion"))

    def test_shift_runs_order_id_sequence_exhaustion_like_a_run(self):
        # order-id-sequence-exhaustion burns 88.0% of the
        # budget and disk-full another 53.2%, so a shift that
        # schedules it first runs disk-full too and skips
        # latency-spike.
        shift = simulate_shift(
            [get("order-id-sequence-exhaustion"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [89, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 141.2)
        # Skipped incidents count as 0 in the shift mean:
        # (89 + 96 + 0) / 3 = 61.7.
        self.assertEqual(shift.shift_points, 61.7)
        verified = simulate_shift(
            [get("order-id-sequence-exhaustion")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [75])
        self.assertEqual(verified.total_burn_pct, 152.8)

    def test_cli_runs_order_id_sequence_exhaustion(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "order-id-sequence-exhaustion"]), 0)
        self.assertIn("89/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "order-id-sequence-exhaustion",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     28m "
            "(us-east 5m, us-west 9m, eu-west 14m)", out)
        self.assertIn("75/100", out)


class TestSpotInstanceReclamationScenario(unittest.TestCase):
    """spot-instance-reclamation: a spot-price spike reclaims
    the render fleet's spot instances, so queued jobs stall
    while the API and the region stay up.

    Distinct from cloud-region-outage (the provider takes
    every service in the region down; here the region is fine
    and the API answers, only the spot capacity is gone), from
    runaway-autoscaler (the autoscaler adds capacity it should
    not; here it does nothing wrong, capacity is taken away
    from underneath it and its replacements are spot again and
    get reclaimed too) and from queue-backlog (workers run but
    cannot keep up; here the queue grows because the workers
    are gone, not because they are slow).

    The primary acks on time in 3m, mitigates in 37m and scores
    88, burning 92.6% of the monthly error budget. Confirming
    render throughput has recovered in every region costs 32m
    — 6m in us-east, 10m in us-west and 16m in eu-west, where
    the on-demand pool fills slowest — so mitigation lands at
    72m and the score drops to 72, 11 points below the 83 the
    3m-default costs scored, and the burn reaches 166.7%.
    """

    def test_spot_instance_reclamation_scenario(self):
        scenario = get("spot-instance-reclamation")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "render-fleet")
        self.assertEqual(scenario.ack_delay_min, (3,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 6, "us-west": 10,
                          "eu-west": 16})
        self.assertEqual(scenario.verify_delay_min_total(), 32)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_88(self):
        result = simulate(get("spot-instance-reclamation"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 3m
        # after being paged, inside its 5m window.
        self.assertEqual(score.time_to_ack_min, 3)
        self.assertEqual(score.time_to_mitigate_min, 40)
        self.assertEqual(score.time_to_resolve_min, 60)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (no escalation) - 0 (3m to ack inside the 5m
        # grace) - 12 (40m to mitigate past the 15m grace,
        # halved) = 88.
        self.assertEqual(score.points, 88)
        # Downtime 40m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 40)
        self.assertEqual(score.error_budget_burn_pct, 92.6)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("spot-instance-reclamation")
                 .impact_stages[:1]))

    def test_verified_per_region_scores_72(self):
        result = simulate(get("spot-instance-reclamation"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 32)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 6, "us-west": 10,
                          "eu-west": 16})
        # The primary acks at 3m, so the checks land at 9m,
        # 19m and 35m: the 16m eu-west check is what pushes
        # mitigation to 72m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(9, "us-east"), (19, "us-west"),
             (35, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (6m)",
             "fix confirmed in us-west (10m)",
             "fix confirmed in eu-west (16m)"])
        self.assertEqual(score.time_to_mitigate_min, 72)
        self.assertEqual(score.time_to_resolve_min, 92)
        # 100 - 0 - 0 - 28 (72m to mitigate past the 15m grace,
        # halved) = 72 — eleven points below the 83 the
        # 3m-default costs scored.
        self.assertEqual(score.points, 72)
        self.assertEqual(score.downtime_min, 72)
        self.assertEqual(score.error_budget_burn_pct, 166.7)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 6m, us-west 10m, eu-west 16m, +32m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 6, "us-west": 10, "eu-west": 16})

    def test_default_cost_run_scores_83(self):
        default = replace(get("spot-instance-reclamation"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 6m, 9m and
        # 12m for a 9m total, mitigation at 49m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(6, "us-east"), (9, "us-west"),
             (12, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 49)
        self.assertEqual(result.score.time_to_resolve_min, 69)
        self.assertEqual(result.score.points, 83)
        self.assertEqual(result.score.error_budget_burn_pct, 113.4)

    def test_what_if_turning_verification_on_costs_sixteen_points(self):
        base = simulate(get("spot-instance-reclamation"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 72)
        self.assertEqual(outcome.points_delta, -16)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("spot-instance-reclamation"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 37\nresolve 20\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("spot-instance-reclamation"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 72)
        plain_drill = run_drill(
            get("spot-instance-reclamation"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 37\nresolve 20\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("spot-instance-reclamation"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 88)

    def test_template_round_trips_spot_instance_reclamation(self):
        data = scenario_to_dict(
            get("spot-instance-reclamation"))
        self.assertEqual(data["ack_delay_min"], [3])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 6, "us-west": 10,
                          "eu-west": 16})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {"spot-instance-reclamation": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["spot-instance-reclamation"],
                         get("spot-instance-reclamation"))

    def test_shift_runs_spot_instance_reclamation_like_a_run(self):
        # spot-instance-reclamation burns 92.6% of the
        # budget and disk-full another 53.2%, so a shift that
        # schedules it first runs disk-full too and skips
        # latency-spike.
        shift = simulate_shift(
            [get("spot-instance-reclamation"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [88, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 145.8)
        # Skipped incidents count as 0 in the shift mean:
        # (88 + 96 + 0) / 3 = 61.3.
        self.assertEqual(shift.shift_points, 61.3)
        verified = simulate_shift(
            [get("spot-instance-reclamation")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [72])
        self.assertEqual(verified.total_burn_pct, 166.7)

    def test_cli_runs_spot_instance_reclamation(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "spot-instance-reclamation"]), 0)
        self.assertIn("88/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "spot-instance-reclamation",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     32m "
            "(us-east 6m, us-west 10m, eu-west 16m)", out)
        self.assertIn("72/100", out)


class TestMetricsCardinalityExplosionScenario(unittest.TestCase):
    """metrics-cardinality-explosion: a deploy adds a user_id
    label to a checkout metric, so the series count explodes
    and the TSDB stops ingesting while every dashboard stays
    green.

    Distinct from observability-outage (the metrics and logs
    pipeline is down and nothing is collected at all; here the
    pipeline is up and collecting, it is choking on the series
    it is being asked to store), from memory-leak (a deploy
    leaks memory on every request until the pods OOM-kill and
    loop through restarts; here the pods are healthy and
    answering fast, the store is what grows without bound, one
    new series per shopper) and from
    etl-watermark-stuck-late-drop (a frozen watermark discards
    events as too late; here nothing is discarded as late, the
    metrics never land because the TSDB cannot ingest them,
    and the dashboards go stale because the queries time out
    across millions of series).

    The primary acks on time in 4m, mitigates in 34m and scores
    89, burning 88.0% of the monthly error budget. Confirming
    a canary metric lands and is queryable in every region
    costs 26m — 5m in us-east, 8m in us-west and 13m in
    eu-west, where the TSDB holds the most series — so
    mitigation lands at 64m and the score drops to 76, 8 points
    below the 84 the 3m-default costs scored, and the burn
    reaches 148.1%.
    """

    def test_metrics_cardinality_explosion_scenario(self):
        scenario = get("metrics-cardinality-explosion")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "telemetry-metrics")
        self.assertEqual(scenario.ack_delay_min, (4,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 5, "us-west": 8,
                          "eu-west": 13})
        self.assertEqual(scenario.verify_delay_min_total(), 26)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_89(self):
        result = simulate(get("metrics-cardinality-explosion"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 4m
        # after being paged, inside its 5m window.
        self.assertEqual(score.time_to_ack_min, 4)
        self.assertEqual(score.time_to_mitigate_min, 38)
        self.assertEqual(score.time_to_resolve_min, 56)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (no escalation) - 0 (4m to ack inside the 5m
        # grace) - 11 (38m to mitigate past the 15m grace,
        # halved) = 89.
        self.assertEqual(score.points, 89)
        # Downtime 38m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 38)
        self.assertEqual(score.error_budget_burn_pct, 88.0)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("metrics-cardinality-explosion")
                 .impact_stages[:1]))

    def test_verified_per_region_scores_76(self):
        result = simulate(get("metrics-cardinality-explosion"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 26)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 5, "us-west": 8,
                          "eu-west": 13})
        # The primary acks at 4m, so the checks land at 9m,
        # 17m and 30m: the 13m eu-west check is what pushes
        # mitigation to 64m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(9, "us-east"), (17, "us-west"),
             (30, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (5m)",
             "fix confirmed in us-west (8m)",
             "fix confirmed in eu-west (13m)"])
        self.assertEqual(score.time_to_mitigate_min, 64)
        self.assertEqual(score.time_to_resolve_min, 82)
        # 100 - 0 - 0 - 24 (64m to mitigate past the 15m grace,
        # halved) = 76 — eight points below the 84 the
        # 3m-default costs scored.
        self.assertEqual(score.points, 76)
        self.assertEqual(score.downtime_min, 64)
        self.assertEqual(score.error_budget_burn_pct, 148.1)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 5m, us-west 8m, eu-west 13m, +26m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 5, "us-west": 8, "eu-west": 13})

    def test_default_cost_run_scores_84(self):
        default = replace(get("metrics-cardinality-explosion"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 7m, 10m and
        # 13m for a 9m total, mitigation at 47m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(7, "us-east"), (10, "us-west"),
             (13, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 47)
        self.assertEqual(result.score.time_to_resolve_min, 65)
        self.assertEqual(result.score.points, 84)
        self.assertEqual(result.score.error_budget_burn_pct, 108.8)

    def test_what_if_turning_verification_on_costs_thirteen_points(self):
        base = simulate(get("metrics-cardinality-explosion"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 76)
        self.assertEqual(outcome.points_delta, -13)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("metrics-cardinality-explosion"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 34\nresolve 18\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("metrics-cardinality-explosion"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 76)
        plain_drill = run_drill(
            get("metrics-cardinality-explosion"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 34\nresolve 18\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("metrics-cardinality-explosion"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 89)

    def test_template_round_trips_metrics_cardinality_explosion(self):
        data = scenario_to_dict(
            get("metrics-cardinality-explosion"))
        self.assertEqual(data["ack_delay_min"], [4])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 5, "us-west": 8,
                          "eu-west": 13})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {"metrics-cardinality-explosion": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["metrics-cardinality-explosion"],
                         get("metrics-cardinality-explosion"))

    def test_shift_runs_metrics_cardinality_explosion_like_a_run(self):
        # metrics-cardinality-explosion burns 88.0% of the
        # budget and disk-full another 53.2%, so a shift that
        # schedules it first runs disk-full too and skips
        # latency-spike.
        shift = simulate_shift(
            [get("metrics-cardinality-explosion"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [89, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 141.2)
        # Skipped incidents count as 0 in the shift mean:
        # (89 + 96 + 0) / 3 = 61.7.
        self.assertEqual(shift.shift_points, 61.7)
        verified = simulate_shift(
            [get("metrics-cardinality-explosion")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [76])
        self.assertEqual(verified.total_burn_pct, 148.1)

    def test_cli_runs_metrics_cardinality_explosion(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "metrics-cardinality-explosion"]), 0)
        self.assertIn("89/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "metrics-cardinality-explosion",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     26m "
            "(us-east 5m, us-west 8m, eu-west 13m)", out)
        self.assertIn("76/100", out)


class TestWebhookSignatureFailureScenario(unittest.TestCase):
    """webhook-signature-failure: the payments provider rotates
    its webhook signing secret, so every inbound payment webhook
    fails verification and paid orders never confirm.

    Distinct from webhook-outage (the provider is down and
    deliveries fail and queue; here the provider is up and
    delivering every webhook on time, it is our side that
    rejects them), from key-rotation (a KMS key retires before
    it propagates and saved-card decryption breaks; here nothing
    is encrypted or decrypted, the HMAC is computed over a
    secret that no longer matches) and from
    idempotency-key-collision (two distinct orders share one
    idempotency key and the processor returns the first order's
    charge for the second; here every charge is its own charge,
    the payment is fine, only the confirmation webhook is
    dropped).

    The primary acks on time in 4m, mitigates in 30m and scores
    91, burning 78.7% of the monthly error budget. Confirming
    a test webhook verifies in every region costs 23m — 4m in
    us-east, 7m in us-west and 12m in eu-west, where the
    verifier caches the old secret longest — so mitigation
    lands at 57m and the score drops to 79, 7 points below the
    86 the 3m-default costs scored, and the burn reaches
    131.9%.
    """

    def test_webhook_signature_failure_scenario(self):
        scenario = get("webhook-signature-failure")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "payments-webhooks")
        self.assertEqual(scenario.ack_delay_min, (4,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 7,
                          "eu-west": 12})
        self.assertEqual(scenario.verify_delay_min_total(), 23)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_91(self):
        result = simulate(get("webhook-signature-failure"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 4m
        # after being paged, inside its 5m window.
        self.assertEqual(score.time_to_ack_min, 4)
        self.assertEqual(score.time_to_mitigate_min, 34)
        self.assertEqual(score.time_to_resolve_min, 50)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (no escalation) - 0 (4m to ack inside the 5m
        # grace) - 9 (34m to mitigate past the 15m grace,
        # halved) = 91.
        self.assertEqual(score.points, 91)
        # Downtime 34m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 34)
        self.assertEqual(score.error_budget_burn_pct, 78.7)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("webhook-signature-failure")
                 .impact_stages[:1]))

    def test_verified_per_region_scores_79(self):
        result = simulate(get("webhook-signature-failure"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 23)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 7,
                          "eu-west": 12})
        # The primary acks at 4m, so the checks land at 8m,
        # 15m and 27m: the 12m eu-west check is what pushes
        # mitigation to 57m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(8, "us-east"), (15, "us-west"),
             (27, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (4m)",
             "fix confirmed in us-west (7m)",
             "fix confirmed in eu-west (12m)"])
        self.assertEqual(score.time_to_mitigate_min, 57)
        self.assertEqual(score.time_to_resolve_min, 73)
        # 100 - 0 - 0 - 21 (57m to mitigate past the 15m grace,
        # halved) = 79 — seven points below the 86 the
        # 3m-default costs scored.
        self.assertEqual(score.points, 79)
        self.assertEqual(score.downtime_min, 57)
        self.assertEqual(score.error_budget_burn_pct, 131.9)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 4m, us-west 7m, eu-west 12m, +23m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 4, "us-west": 7, "eu-west": 12})

    def test_default_cost_run_scores_86(self):
        default = replace(get("webhook-signature-failure"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 7m, 10m and
        # 13m for a 9m total, mitigation at 43m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(7, "us-east"), (10, "us-west"),
             (13, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 43)
        self.assertEqual(result.score.time_to_resolve_min, 59)
        self.assertEqual(result.score.points, 86)
        self.assertEqual(result.score.error_budget_burn_pct, 99.5)

    def test_what_if_turning_verification_on_costs_twelve_points(self):
        base = simulate(get("webhook-signature-failure"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 79)
        self.assertEqual(outcome.points_delta, -12)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("webhook-signature-failure"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 30\nresolve 16\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("webhook-signature-failure"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 79)
        plain_drill = run_drill(
            get("webhook-signature-failure"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 30\nresolve 16\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("webhook-signature-failure"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 91)

    def test_template_round_trips_webhook_signature_failure(self):
        data = scenario_to_dict(
            get("webhook-signature-failure"))
        self.assertEqual(data["ack_delay_min"], [4])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 4, "us-west": 7,
                          "eu-west": 12})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {"webhook-signature-failure": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["webhook-signature-failure"],
                         get("webhook-signature-failure"))

    def test_shift_runs_webhook_signature_failure_like_a_run(self):
        # webhook-signature-failure burns 78.7% of the
        # budget and disk-full another 53.2%, so a shift that
        # schedules it first runs disk-full too and skips
        # latency-spike.
        shift = simulate_shift(
            [get("webhook-signature-failure"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [91, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 131.9)
        # Skipped incidents count as 0 in the shift mean:
        # (91 + 96 + 0) / 3 = 62.3.
        self.assertEqual(shift.shift_points, 62.3)
        verified = simulate_shift(
            [get("webhook-signature-failure")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [79])
        self.assertEqual(verified.total_burn_pct, 131.9)

    def test_cli_runs_webhook_signature_failure(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "webhook-signature-failure"]), 0)
        self.assertIn("91/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "webhook-signature-failure",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     23m "
            "(us-east 4m, us-west 7m, eu-west 12m)", out)
        self.assertIn("79/100", out)


class TestDbSplitBrainScenario(unittest.TestCase):
    """db-split-brain: a failed failover promotes a stale replica
    while the old primary keeps accepting writes, so two
    primaries diverge and orders land on both sides.

    Distinct from db-failover (the primary is down and the
    replica takes over alone; here the old primary is alive and
    writing too), from network-partition (the datacenter link
    drops and traffic fails over to one side; here the network
    is fine, both primaries are reachable and both accept
    writes) and from replica-lag-stale-reads (a replica falls
    behind and serves old data; here the replica is ahead as a
    second primary and the writes diverge, not the reads
    lagging).

    The primary acks on time in 4m, mitigates in 35m and scores
    88, burning 90.3% of the monthly error budget. Confirming
    a canary write on the surviving primary is readable in
    every region costs 27m — 5m in us-east, 9m in us-west and
    13m in eu-west, where the fence has to propagate furthest
    before a read confirms the old primary stopped accepting
    writes — so mitigation lands at 66m and the score drops to
    75, 9 points below the 84 the 3m-default costs scored, and
    the burn reaches 152.8%.
    """

    def test_db_split_brain_scenario(self):
        scenario = get("db-split-brain")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "orders-db")
        self.assertEqual(scenario.ack_delay_min, (4,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 5, "us-west": 9,
                          "eu-west": 13})
        self.assertEqual(scenario.verify_delay_min_total(), 27)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_88(self):
        result = simulate(get("db-split-brain"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 4m
        # after being paged, inside its 5m window.
        self.assertEqual(score.time_to_ack_min, 4)
        self.assertEqual(score.time_to_mitigate_min, 39)
        self.assertEqual(score.time_to_resolve_min, 57)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (no escalation) - 0 (4m to ack inside the 5m
        # grace) - 12 (39m to mitigate past the 15m grace,
        # halved) = 88.
        self.assertEqual(score.points, 88)
        # Downtime 39m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 39)
        self.assertEqual(score.error_budget_burn_pct, 90.3)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("db-split-brain")
                 .impact_stages[:1]))

    def test_verified_per_region_scores_75(self):
        result = simulate(get("db-split-brain"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 27)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 5, "us-west": 9,
                          "eu-west": 13})
        # The primary acks at 4m, so the checks land at 9m,
        # 18m and 31m: the 13m eu-west check is what pushes
        # mitigation to 66m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(9, "us-east"), (18, "us-west"),
             (31, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (5m)",
             "fix confirmed in us-west (9m)",
             "fix confirmed in eu-west (13m)"])
        self.assertEqual(score.time_to_mitigate_min, 66)
        self.assertEqual(score.time_to_resolve_min, 84)
        # 100 - 0 - 0 - 25 (66m to mitigate past the 15m grace,
        # halved) = 75 — nine points below the 84 the
        # 3m-default costs scored.
        self.assertEqual(score.points, 75)
        self.assertEqual(score.downtime_min, 66)
        self.assertEqual(score.error_budget_burn_pct, 152.8)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 5m, us-west 9m, eu-west 13m, +27m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 5, "us-west": 9, "eu-west": 13})

    def test_default_cost_run_scores_84(self):
        default = replace(get("db-split-brain"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 7m, 10m and
        # 13m for a 9m total, mitigation at 48m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(7, "us-east"), (10, "us-west"),
             (13, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 48)
        self.assertEqual(result.score.time_to_resolve_min, 66)
        self.assertEqual(result.score.points, 84)
        self.assertEqual(result.score.error_budget_burn_pct, 111.1)

    def test_what_if_turning_verification_on_costs_thirteen_points(self):
        base = simulate(get("db-split-brain"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 75)
        self.assertEqual(outcome.points_delta, -13)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("db-split-brain"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 35\nresolve 18\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("db-split-brain"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 75)
        plain_drill = run_drill(
            get("db-split-brain"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 35\nresolve 18\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("db-split-brain"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 88)

    def test_template_round_trips_db_split_brain(self):
        data = scenario_to_dict(
            get("db-split-brain"))
        self.assertEqual(data["ack_delay_min"], [4])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 5, "us-west": 9,
                          "eu-west": 13})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {"db-split-brain": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["db-split-brain"],
                         get("db-split-brain"))

    def test_shift_runs_db_split_brain_like_a_run(self):
        # db-split-brain burns 90.3% of the
        # budget and disk-full another 53.2%, so a shift that
        # schedules it first runs disk-full too and skips
        # latency-spike.
        shift = simulate_shift(
            [get("db-split-brain"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [88, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 143.5)
        # Skipped incidents count as 0 in the shift mean:
        # (88 + 96 + 0) / 3 = 61.3.
        self.assertEqual(shift.shift_points, 61.3)
        verified = simulate_shift(
            [get("db-split-brain")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [75])
        self.assertEqual(verified.total_burn_pct, 152.8)

    def test_cli_runs_db_split_brain(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "db-split-brain"]), 0)
        self.assertIn("88/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "db-split-brain",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     27m "
            "(us-east 5m, us-west 9m, eu-west 13m)", out)
        self.assertIn("75/100", out)


class TestKafkaConsumerRebalanceStormScenario(unittest.TestCase):
    """kafka-consumer-rebalance-storm: a deploy makes a batch
    take longer than max.poll.interval.ms, so consumers are
    expelled mid-batch, the group rebalances, and no batch
    ever commits while lag climbs.

    Distinct from kafka-outage (the broker cluster loses
    quorum and producers cannot publish; here the brokers
    are healthy and publishing works), from queue-backlog
    (consumers are behind but steadily draining and scaling
    up helps; here adding consumers triggers another
    rebalance and makes it worse) and from poison-pill (one
    malformed message crash-loops whoever reads it; here no
    message is bad and no consumer crashes, the group
    membership itself churns).

    The primary acks on time in 3m, mitigates in 32m and
    scores 90, burning 81.0% of the monthly error budget.
    Confirming a test order event is consumed and its offset
    committed with no rebalance in between in every region
    costs 24m — 4m in us-east, 8m in us-west and 12m in
    eu-west, where the largest consumer group takes longest
    to settle into a stable assignment — so mitigation lands
    at 59m and the score drops to 78, 8 points below the 86
    the 3m-default costs scored, and the burn reaches
    136.6%.
    """

    def test_kafka_consumer_rebalance_storm_scenario(self):
        scenario = get("kafka-consumer-rebalance-storm")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "orders-events")
        self.assertEqual(scenario.ack_delay_min, (3,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 8,
                          "eu-west": 12})
        self.assertEqual(scenario.verify_delay_min_total(), 24)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_90(self):
        result = simulate(get("kafka-consumer-rebalance-storm"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 3m
        # after being paged, inside its 5m window.
        self.assertEqual(score.time_to_ack_min, 3)
        self.assertEqual(score.time_to_mitigate_min, 35)
        self.assertEqual(score.time_to_resolve_min, 49)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (no escalation) - 0 (3m to ack inside the 5m
        # grace) - 10 (35m to mitigate past the 15m grace,
        # halved) = 90.
        self.assertEqual(score.points, 90)
        # Downtime 35m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 35)
        self.assertEqual(score.error_budget_burn_pct, 81.0)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("kafka-consumer-rebalance-storm")
                 .impact_stages[:1]))

    def test_verified_per_region_scores_78(self):
        result = simulate(get("kafka-consumer-rebalance-storm"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 24)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 8,
                          "eu-west": 12})
        # The primary acks at 3m, so the checks land at 7m,
        # 15m and 27m: the 12m eu-west check is what pushes
        # mitigation to 59m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(7, "us-east"), (15, "us-west"),
             (27, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (4m)",
             "fix confirmed in us-west (8m)",
             "fix confirmed in eu-west (12m)"])
        self.assertEqual(score.time_to_mitigate_min, 59)
        self.assertEqual(score.time_to_resolve_min, 73)
        # 100 - 0 - 0 - 22 (59m to mitigate past the 15m grace,
        # halved) = 78 — eight points below the 86 the
        # 3m-default costs scored.
        self.assertEqual(score.points, 78)
        self.assertEqual(score.downtime_min, 59)
        self.assertEqual(score.error_budget_burn_pct, 136.6)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 4m, us-west 8m, eu-west 12m, +24m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 4, "us-west": 8, "eu-west": 12})

    def test_default_cost_run_scores_86(self):
        default = replace(get("kafka-consumer-rebalance-storm"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 6m, 9m and
        # 12m for a 9m total, mitigation at 44m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(6, "us-east"), (9, "us-west"),
             (12, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 44)
        self.assertEqual(result.score.time_to_resolve_min, 58)
        self.assertEqual(result.score.points, 86)
        self.assertEqual(result.score.error_budget_burn_pct, 101.9)

    def test_what_if_turning_verification_on_costs_twelve_points(self):
        base = simulate(get("kafka-consumer-rebalance-storm"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 78)
        self.assertEqual(outcome.points_delta, -12)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("kafka-consumer-rebalance-storm"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 32\nresolve 14\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("kafka-consumer-rebalance-storm"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 78)
        plain_drill = run_drill(
            get("kafka-consumer-rebalance-storm"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 32\nresolve 14\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("kafka-consumer-rebalance-storm"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 90)

    def test_template_round_trips_kafka_consumer_rebalance_storm(self):
        data = scenario_to_dict(
            get("kafka-consumer-rebalance-storm"))
        self.assertEqual(data["ack_delay_min"], [3])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 4, "us-west": 8,
                          "eu-west": 12})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {
                    "kafka-consumer-rebalance-storm": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(
            loaded["kafka-consumer-rebalance-storm"],
            get("kafka-consumer-rebalance-storm"))

    def test_shift_runs_kafka_consumer_rebalance_storm_like_a_run(self):
        # kafka-consumer-rebalance-storm burns 81.0% of the
        # budget and disk-full another 53.3%, so a shift that
        # schedules it first runs disk-full too and skips
        # latency-spike.
        shift = simulate_shift(
            [get("kafka-consumer-rebalance-storm"),
             get("disk-full"), get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [90, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 134.3)
        # Skipped incidents count as 0 in the shift mean:
        # (90 + 96 + 0) / 3 = 62.0.
        self.assertEqual(shift.shift_points, 62.0)
        verified = simulate_shift(
            [get("kafka-consumer-rebalance-storm")],
            DEFAULT_POLICY, slo_percent=99.9,
            purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [78])
        self.assertEqual(verified.total_burn_pct, 136.6)

    def test_cli_runs_kafka_consumer_rebalance_storm(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "kafka-consumer-rebalance-storm"]), 0)
        self.assertIn("90/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "kafka-consumer-rebalance-storm",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     24m "
            "(us-east 4m, us-west 8m, eu-west 12m)", out)
        self.assertIn("78/100", out)


class TestThirdPartyApiVersionSunsetScenario(unittest.TestCase):
    """third-party-api-version-sunset: the shipping-rate
    vendor deletes API v2 on its announced sunset date, so
    the client pinned to /v2/rates gets 410 Gone on every
    quote while vendor v3 stays healthy.

    Distinct from third-party-api-quota-outage (the vendor
    API still exists and an emergency quota increase
    restores it; here no v2 is left to call), from
    dependency-release-breakage (a library we pulled changed
    and pinning it back restores behaviour; here nothing on
    our side changed and rollback restores a client for a
    deleted endpoint) and from cert-expiry (our own
    credential lapses and renewing it restores service; here
    the contract itself expired and can only be migrated
    forward to v3).

    The primary acks on time in 4m, mitigates in 34m and
    scores 89, burning 88.0% of the monthly error budget.
    Confirming a test checkout gets a live v3 shipping quote
    matching the carrier rate card in every region costs
    28m — 5m in us-east, 9m in us-west and 14m in eu-west,
    where the EU carrier rate cards and address formats
    revalidate slowest against v3 — so mitigation lands at
    66m and the score drops to 75, 9 points below the 84
    the 3m-default costs scored, and the burn reaches
    152.8%.
    """

    def test_third_party_api_version_sunset_scenario(self):
        scenario = get("third-party-api-version-sunset")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service,
                         "checkout-shipping-rates")
        self.assertEqual(scenario.ack_delay_min, (4,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 5, "us-west": 9,
                          "eu-west": 14})
        self.assertEqual(scenario.verify_delay_min_total(), 28)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_89(self):
        result = simulate(get("third-party-api-version-sunset"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 4m
        # after being paged, inside its 5m window.
        self.assertEqual(score.time_to_ack_min, 4)
        self.assertEqual(score.time_to_mitigate_min, 38)
        self.assertEqual(score.time_to_resolve_min, 53)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (no escalation) - 0 (4m to ack inside the 5m
        # grace) - 11 (38m to mitigate past the 15m grace,
        # halved) = 89.
        self.assertEqual(score.points, 89)
        # Downtime 38m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 38)
        self.assertEqual(score.error_budget_burn_pct, 88.0)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("third-party-api-version-sunset")
                 .impact_stages[:1]))

    def test_verified_per_region_scores_75(self):
        result = simulate(get("third-party-api-version-sunset"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 28)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 5, "us-west": 9,
                          "eu-west": 14})
        # The primary acks at 4m, so the checks land at 9m,
        # 18m and 32m: the 14m eu-west check is what pushes
        # mitigation to 66m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(9, "us-east"), (18, "us-west"),
             (32, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (5m)",
             "fix confirmed in us-west (9m)",
             "fix confirmed in eu-west (14m)"])
        self.assertEqual(score.time_to_mitigate_min, 66)
        self.assertEqual(score.time_to_resolve_min, 81)
        # 100 - 0 - 0 - 25 (66m to mitigate past the 15m grace,
        # halved) = 75 — nine points below the 84 the
        # 3m-default costs scored.
        self.assertEqual(score.points, 75)
        self.assertEqual(score.downtime_min, 66)
        self.assertEqual(score.error_budget_burn_pct, 152.8)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 5m, us-west 9m, eu-west 14m, +28m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 5, "us-west": 9, "eu-west": 14})

    def test_default_cost_run_scores_84(self):
        default = replace(get("third-party-api-version-sunset"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 7m, 10m
        # and 13m for a 9m total, mitigation at 47m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(7, "us-east"), (10, "us-west"),
             (13, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 47)
        self.assertEqual(result.score.time_to_resolve_min, 62)
        self.assertEqual(result.score.points, 84)
        self.assertEqual(result.score.error_budget_burn_pct, 108.8)

    def test_what_if_turning_verification_on_costs_fourteen_points(self):
        base = simulate(get("third-party-api-version-sunset"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 75)
        self.assertEqual(outcome.points_delta, -14)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("third-party-api-version-sunset"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 34\nresolve 15\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("third-party-api-version-sunset"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 75)
        plain_drill = run_drill(
            get("third-party-api-version-sunset"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 34\nresolve 15\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("third-party-api-version-sunset"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 89)

    def test_template_round_trips_third_party_api_version_sunset(self):
        data = scenario_to_dict(
            get("third-party-api-version-sunset"))
        self.assertEqual(data["ack_delay_min"], [4])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 5, "us-west": 9,
                          "eu-west": 14})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {
                    "third-party-api-version-sunset": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(
            loaded["third-party-api-version-sunset"],
            get("third-party-api-version-sunset"))

    def test_shift_runs_third_party_api_version_sunset_like_a_run(self):
        # third-party-api-version-sunset burns 88.0% of the
        # budget and disk-full another 53.3%, so a shift that
        # schedules it first runs disk-full too and skips
        # latency-spike.
        shift = simulate_shift(
            [get("third-party-api-version-sunset"),
             get("disk-full"), get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [89, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 141.2)
        # Skipped incidents count as 0 in the shift mean:
        # (89 + 96 + 0) / 3 = 61.7.
        self.assertEqual(shift.shift_points, 61.7)
        verified = simulate_shift(
            [get("third-party-api-version-sunset")],
            DEFAULT_POLICY, slo_percent=99.9,
            purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [75])
        self.assertEqual(verified.total_burn_pct, 152.8)

    def test_cli_runs_third_party_api_version_sunset(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "third-party-api-version-sunset"]), 0)
        self.assertIn("89/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "third-party-api-version-sunset",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     28m "
            "(us-east 5m, us-west 9m, eu-west 14m)", out)
        self.assertIn("75/100", out)



class TestOauthRefreshTokenReuseDetectionScenario(unittest.TestCase):
    """oauth-refresh-token-reuse-detection: strict reuse
    detection with zero leeway revokes whole token families
    when clients race a refresh, logging users out while
    login stays healthy.

    Distinct from sso-outage (the IdP is down and nobody
    can log in; here fresh login works and only existing
    families are revoked), from session-store-outage (the
    store cannot validate sessions; here it is healthy and
    revoking as configured) and from key-rotation (tokens
    fail signature verification; here every token is
    validly signed and family state kills the session).

    The primary acks on time in 3m, mitigates in 26m and
    scores 93, burning 67.1% of the monthly error budget.
    Confirming both halves — a raced refresh returns the
    same successor without revoking, and a post-grace
    replay still revokes — in every region costs 21m:
    3m in us-east, 7m in us-west and 11m in eu-west, where
    revocation propagates across data-residency shards
    slowest — so mitigation lands at 50m and the score
    drops to 83, 6 points below the 89 the 3m-default
    costs scored, and the burn reaches 115.7%.
    """

    def test_oauth_refresh_token_reuse_detection_scenario(self):
        scenario = get("oauth-refresh-token-reuse-detection")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "identity-oauth")
        self.assertEqual(scenario.ack_delay_min, (3,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 7,
                          "eu-west": 11})
        self.assertEqual(scenario.verify_delay_min_total(), 21)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_93(self):
        result = simulate(
            get("oauth-refresh-token-reuse-detection"),
            DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 3m
        # after being paged, inside its 5m window.
        self.assertEqual(score.time_to_ack_min, 3)
        self.assertEqual(score.time_to_mitigate_min, 29)
        self.assertEqual(score.time_to_resolve_min, 41)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (no escalation) - 0 (3m to ack inside the
        # 5m grace) - 7 (29m to mitigate past the 15m grace,
        # halved) = 93.
        self.assertEqual(score.points, 93)
        # Downtime 29m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 29)
        self.assertEqual(score.error_budget_burn_pct, 67.1)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("oauth-refresh-token-reuse-detection")
                 .impact_stages[:1]))

    def test_verified_per_region_scores_83(self):
        result = simulate(
            get("oauth-refresh-token-reuse-detection"),
            DEFAULT_POLICY, purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 21)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 7,
                          "eu-west": 11})
        # The primary acks at 3m, so the checks land at 6m,
        # 13m and 24m: the 11m eu-west check is what pushes
        # mitigation to 50m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(6, "us-east"), (13, "us-west"),
             (24, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (3m)",
             "fix confirmed in us-west (7m)",
             "fix confirmed in eu-west (11m)"])
        self.assertEqual(score.time_to_mitigate_min, 50)
        self.assertEqual(score.time_to_resolve_min, 62)
        # 100 - 0 - 0 - 17 (50m to mitigate past the 15m
        # grace, halved) = 83 — six points below the 89 the
        # 3m-default costs scored.
        self.assertEqual(score.points, 83)
        self.assertEqual(score.downtime_min, 50)
        self.assertEqual(score.error_budget_burn_pct, 115.7)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 3m, us-west 7m, eu-west 11m, +21m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 3, "us-west": 7, "eu-west": 11})

    def test_default_cost_run_scores_89(self):
        default = replace(
            get("oauth-refresh-token-reuse-detection"),
            verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 6m, 9m
        # and 12m for a 9m total, mitigation at 38m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(6, "us-east"), (9, "us-west"),
             (12, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 38)
        self.assertEqual(result.score.time_to_resolve_min, 50)
        self.assertEqual(result.score.points, 89)
        self.assertEqual(result.score.error_budget_burn_pct, 88.0)

    def test_what_if_turning_verification_on_costs_ten_points(self):
        base = simulate(
            get("oauth-refresh-token-reuse-detection"),
            DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 83)
        self.assertEqual(outcome.points_delta, -10)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("oauth-refresh-token-reuse-detection"),
            DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 26\nresolve 12\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(
            get("oauth-refresh-token-reuse-detection"),
            DEFAULT_POLICY, purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 83)
        plain_drill = run_drill(
            get("oauth-refresh-token-reuse-detection"),
            DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 26\nresolve 12\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(
            get("oauth-refresh-token-reuse-detection"),
            DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 93)

    def test_template_round_trips_oauth_refresh_token_reuse(self):
        data = scenario_to_dict(
            get("oauth-refresh-token-reuse-detection"))
        self.assertEqual(data["ack_delay_min"], [3])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 3, "us-west": 7,
                          "eu-west": 11})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {
                    "oauth-refresh-token-reuse-detection": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(
            loaded["oauth-refresh-token-reuse-detection"],
            get("oauth-refresh-token-reuse-detection"))

    def test_shift_runs_oauth_refresh_token_reuse_like_a_run(self):
        # oauth-refresh-token-reuse-detection burns 67.1% of
        # the budget and disk-full another 53.3%, so a shift
        # that schedules it first runs disk-full too and
        # skips latency-spike.
        shift = simulate_shift(
            [get("oauth-refresh-token-reuse-detection"),
             get("disk-full"), get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [93, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 120.4)
        # Skipped incidents count as 0 in the shift mean:
        # (93 + 96 + 0) / 3 = 63.0.
        self.assertEqual(shift.shift_points, 63.0)
        verified = simulate_shift(
            [get("oauth-refresh-token-reuse-detection")],
            DEFAULT_POLICY, slo_percent=99.9,
            purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [83])
        self.assertEqual(verified.total_burn_pct, 115.7)

    def test_cli_runs_oauth_refresh_token_reuse_detection(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run",
                      "oauth-refresh-token-reuse-detection"]), 0)
        self.assertIn("93/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "oauth-refresh-token-reuse-detection",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     21m "
            "(us-east 3m, us-west 7m, eu-west 11m)", out)
        self.assertIn("83/100", out)


class TestKubernetesPdbStuckDrainScenario(unittest.TestCase):
    """kubernetes-pdb-stuck-drain: a PDB set to minAvailable
    100% allows zero voluntary disruptions, so a node drain
    can never evict the checkout pods and the node-pool
    upgrade stalls while running pods stay healthy.

    Distinct from kubernetes-control-plane-outage (kubectl
    and the scheduler are down; here the API server is
    healthy and rejecting evictions as configured), from
    spot-instance-reclamation (involuntary termination takes
    the node and PDBs do not apply; here the node is present
    and only voluntary eviction is blocked) and from
    runaway-autoscaler (the replica count is out of control;
    here it is correct and the budget forbids moving it).

    The primary acks on time in 4m, mitigates in 34m and
    scores 89, burning 88.0% of the monthly error budget.
    Confirming both halves — a canary drain moves a pod only
    after its replacement is ready, and a second simultaneous
    disruption is still refused — in every region costs 25m:
    4m in us-east, 8m in us-west and 13m in eu-west, where
    the node pool is smallest and replacement readiness is
    slowest — so mitigation lands at 63m and the score
    drops to 76, 8 points below the 84 the 3m-default
    costs scored, and the burn reaches 145.8%.
    """

    def test_kubernetes_pdb_stuck_drain_scenario(self):
        scenario = get("kubernetes-pdb-stuck-drain")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "kubernetes-nodes")
        self.assertEqual(scenario.ack_delay_min, (4,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 8,
                          "eu-west": 13})
        self.assertEqual(scenario.verify_delay_min_total(), 25)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_89(self):
        result = simulate(
            get("kubernetes-pdb-stuck-drain"),
            DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 4m
        # after being paged, inside its 5m window.
        self.assertEqual(score.time_to_ack_min, 4)
        self.assertEqual(score.time_to_mitigate_min, 38)
        self.assertEqual(score.time_to_resolve_min, 54)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (no escalation) - 0 (4m to ack inside the
        # 5m grace) - 11 (38m to mitigate past the 15m grace,
        # halved) = 89.
        self.assertEqual(score.points, 89)
        # Downtime 38m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 38)
        self.assertEqual(score.error_budget_burn_pct, 88.0)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("kubernetes-pdb-stuck-drain")
                 .impact_stages[:1]))

    def test_verified_per_region_scores_76(self):
        result = simulate(
            get("kubernetes-pdb-stuck-drain"),
            DEFAULT_POLICY, purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 25)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 8,
                          "eu-west": 13})
        # The primary acks at 4m, so the checks land at 8m,
        # 16m and 29m: the 13m eu-west check is what pushes
        # mitigation to 63m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(8, "us-east"), (16, "us-west"),
             (29, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (4m)",
             "fix confirmed in us-west (8m)",
             "fix confirmed in eu-west (13m)"])
        self.assertEqual(score.time_to_mitigate_min, 63)
        self.assertEqual(score.time_to_resolve_min, 79)
        # 100 - 0 - 0 - 24 (63m to mitigate past the 15m
        # grace, halved) = 76 — eight points below the 84
        # the 3m-default costs scored.
        self.assertEqual(score.points, 76)
        self.assertEqual(score.downtime_min, 63)
        self.assertEqual(score.error_budget_burn_pct, 145.8)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 4m, us-west 8m, eu-west 13m, +25m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 4, "us-west": 8, "eu-west": 13})

    def test_default_cost_run_scores_84(self):
        default = replace(
            get("kubernetes-pdb-stuck-drain"),
            verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 7m, 10m
        # and 13m for a 9m total, mitigation at 47m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(7, "us-east"), (10, "us-west"),
             (13, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 47)
        self.assertEqual(result.score.time_to_resolve_min, 63)
        self.assertEqual(result.score.points, 84)
        self.assertEqual(result.score.error_budget_burn_pct, 108.8)

    def test_what_if_turning_verification_on_costs_13_points(self):
        base = simulate(
            get("kubernetes-pdb-stuck-drain"),
            DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 76)
        self.assertEqual(outcome.points_delta, -13)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("kubernetes-pdb-stuck-drain"),
            DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 34\nresolve 16\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(
            get("kubernetes-pdb-stuck-drain"),
            DEFAULT_POLICY, purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 76)
        plain_drill = run_drill(
            get("kubernetes-pdb-stuck-drain"),
            DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 34\nresolve 16\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(
            get("kubernetes-pdb-stuck-drain"),
            DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 89)

    def test_template_round_trips_kubernetes_pdb_stuck_drain(self):
        data = scenario_to_dict(
            get("kubernetes-pdb-stuck-drain"))
        self.assertEqual(data["ack_delay_min"], [4])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 4, "us-west": 8,
                          "eu-west": 13})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {
                    "kubernetes-pdb-stuck-drain": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(
            loaded["kubernetes-pdb-stuck-drain"],
            get("kubernetes-pdb-stuck-drain"))

    def test_shift_runs_kubernetes_pdb_stuck_drain_like_a_run(self):
        # kubernetes-pdb-stuck-drain burns 88.0% of the budget
        # and disk-full another 53.2%, so a shift that
        # schedules it first runs disk-full too and skips
        # latency-spike.
        shift = simulate_shift(
            [get("kubernetes-pdb-stuck-drain"),
             get("disk-full"), get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [89, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 141.2)
        # Skipped incidents count as 0 in the shift mean:
        # (89 + 96 + 0) / 3 = 61.7.
        self.assertEqual(shift.shift_points, 61.7)
        verified = simulate_shift(
            [get("kubernetes-pdb-stuck-drain")],
            DEFAULT_POLICY, slo_percent=99.9,
            purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [76])
        self.assertEqual(verified.total_burn_pct, 145.8)

    def test_cli_runs_kubernetes_pdb_stuck_drain(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run",
                      "kubernetes-pdb-stuck-drain"]), 0)
        self.assertIn("89/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "kubernetes-pdb-stuck-drain",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     25m "
            "(us-east 4m, us-west 8m, eu-west 13m)", out)
        self.assertIn("76/100", out)


class TestInodeExhaustionScenario(unittest.TestCase):
    """inode-exhaustion: millions of tiny thumbnail marker
    files exhaust every inode on the cache volume, so
    creating any new file fails with ENOSPC while df still
    shows most bytes free.

    Distinct from disk-full (the bytes are gone; here they
    were never the constraint), from
    connection-pool-exhaustion (one process runs out of
    pooled connections; here every process on the host
    fails to create files) and from memory-leak (RAM fills;
    here the filesystem metadata table filled).

    The primary acks on time in 3m, mitigates in 28m and
    scores 92, burning 71.8% of the monthly error budget.
    Confirming a probe can create, read back and delete a
    new marker with inode use below threshold in every
    region costs 23m: 4m in us-east, 7m in us-west and 12m
    in eu-west, where the tiny-file backlog is largest —
    so mitigation lands at 54m and the score drops to 81,
    7 points below the 88 the 3m-default costs scored, and
    the burn reaches 125.0%.
    """

    def test_inode_exhaustion_scenario(self):
        scenario = get("inode-exhaustion")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "thumbnail-cache")
        self.assertEqual(scenario.ack_delay_min, (3,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 7,
                          "eu-west": 12})
        self.assertEqual(scenario.verify_delay_min_total(), 23)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_92(self):
        result = simulate(
            get("inode-exhaustion"), DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 3m
        # after being paged, inside its 5m window.
        self.assertEqual(score.time_to_ack_min, 3)
        self.assertEqual(score.time_to_mitigate_min, 31)
        self.assertEqual(score.time_to_resolve_min, 45)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (no escalation) - 0 (3m to ack inside the
        # 5m grace) - 8 (31m to mitigate past the 15m grace,
        # halved) = 92.
        self.assertEqual(score.points, 92)
        # Downtime 31m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 31)
        self.assertEqual(score.error_budget_burn_pct, 71.8)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("inode-exhaustion").impact_stages[:1]))

    def test_verified_per_region_scores_81(self):
        result = simulate(
            get("inode-exhaustion"), DEFAULT_POLICY,
            purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 23)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 7,
                          "eu-west": 12})
        # The primary acks at 3m, so the checks land at 7m,
        # 14m and 26m: the 12m eu-west check is what pushes
        # mitigation to 54m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(7, "us-east"), (14, "us-west"),
             (26, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (4m)",
             "fix confirmed in us-west (7m)",
             "fix confirmed in eu-west (12m)"])
        self.assertEqual(score.time_to_mitigate_min, 54)
        self.assertEqual(score.time_to_resolve_min, 68)
        # 100 - 0 - 0 - 19 (54m to mitigate past the 15m
        # grace, halved) = 81 — seven points below the 88
        # the 3m-default costs scored.
        self.assertEqual(score.points, 81)
        self.assertEqual(score.downtime_min, 54)
        self.assertEqual(score.error_budget_burn_pct, 125.0)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 4m, us-west 7m, eu-west 12m, +23m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 4, "us-west": 7, "eu-west": 12})

    def test_default_cost_run_scores_88(self):
        default = replace(
            get("inode-exhaustion"),
            verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 6m, 9m
        # and 12m for a 9m total, mitigation at 40m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(6, "us-east"), (9, "us-west"),
             (12, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 40)
        self.assertEqual(result.score.time_to_resolve_min, 54)
        self.assertEqual(result.score.points, 88)
        self.assertEqual(result.score.error_budget_burn_pct, 92.6)

    def test_what_if_turning_verification_on_costs_11_points(self):
        base = simulate(
            get("inode-exhaustion"), DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 81)
        self.assertEqual(outcome.points_delta, -11)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("inode-exhaustion"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 28\nresolve 14\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(
            get("inode-exhaustion"), DEFAULT_POLICY,
            purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 81)
        plain_drill = run_drill(
            get("inode-exhaustion"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 28\nresolve 14\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(
            get("inode-exhaustion"), DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 92)

    def test_template_round_trips_inode_exhaustion(self):
        data = scenario_to_dict(get("inode-exhaustion"))
        self.assertEqual(data["ack_delay_min"], [3])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 4, "us-west": 7,
                          "eu-west": 12})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {"inode-exhaustion": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["inode-exhaustion"],
                         get("inode-exhaustion"))

    def test_shift_runs_inode_exhaustion_like_a_run(self):
        # inode-exhaustion burns 71.8% of the budget and
        # disk-full another 53.2%, so a shift that schedules
        # it first runs disk-full too and skips latency-spike.
        shift = simulate_shift(
            [get("inode-exhaustion"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [92, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 125.0)
        # Skipped incidents count as 0 in the shift mean:
        # (92 + 96 + 0) / 3 = 62.7.
        self.assertEqual(shift.shift_points, 62.7)
        verified = simulate_shift(
            [get("inode-exhaustion")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [81])
        self.assertEqual(verified.total_burn_pct, 125.0)

    def test_cli_runs_inode_exhaustion(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "inode-exhaustion"]), 0)
        self.assertIn("92/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "inode-exhaustion",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     23m "
            "(us-east 4m, us-west 7m, eu-west 12m)", out)
        self.assertIn("81/100", out)



class TestLogRotationFailureScenario(unittest.TestCase):
    """log-rotation-failure: rotation renames checkout-api's
    log but the process never reopens it, so it keeps
    writing to a deleted inode while the new log stays
    empty and the disk fills invisibly.

    Distinct from disk-full (visible WAL bytes; here an
    unlinked file only the process can release), from
    inode-exhaustion (metadata exhausted, bytes free; here
    one huge deleted file consumes the bytes) and from
    observability-outage (pipeline down; here the shipper
    faithfully tails an empty file).

    The primary acks on time in 4m, mitigates in 26m and
    scores 93, burning 69.4% of the monthly error budget.
    Confirming a forced rotation puts new lines in the
    fresh log, the shipper ingests them and deleted-open
    bytes fall to zero in every region costs 19m: 3m in
    us-east, 6m in us-west and 10m in eu-west, where the
    deleted-open backlog is largest — so mitigation lands
    at 49m and the score drops to 83, 5 points below the
    88 the 3m-default costs scored, and the burn reaches
    113.4%.
    """

    def test_log_rotation_failure_scenario(self):
        scenario = get("log-rotation-failure")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "checkout-api")
        self.assertEqual(scenario.ack_delay_min, (4,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 6,
                          "eu-west": 10})
        self.assertEqual(scenario.verify_delay_min_total(), 19)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_93(self):
        result = simulate(
            get("log-rotation-failure"), DEFAULT_POLICY)
        score = result.score
        self.assertEqual(score.time_to_ack_min, 4)
        self.assertEqual(score.time_to_mitigate_min, 30)
        self.assertEqual(score.time_to_resolve_min, 42)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 - 0 (4m ack inside 5m grace) - 7 (30m to
        # mitigate past the 15m grace, halved) = 93.
        self.assertEqual(score.points, 93)
        self.assertEqual(score.downtime_min, 30)
        self.assertEqual(score.error_budget_burn_pct, 69.4)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("log-rotation-failure").impact_stages[:1]))

    def test_verified_per_region_scores_83(self):
        result = simulate(
            get("log-rotation-failure"), DEFAULT_POLICY,
            purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 19)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 6,
                          "eu-west": 10})
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(7, "us-east"), (13, "us-west"),
             (23, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (3m)",
             "fix confirmed in us-west (6m)",
             "fix confirmed in eu-west (10m)"])
        self.assertEqual(score.time_to_mitigate_min, 49)
        self.assertEqual(score.time_to_resolve_min, 61)
        # 100 - 0 - 0 - 17 (49m past 15m grace, halved) = 83.
        self.assertEqual(score.points, 83)
        self.assertEqual(score.downtime_min, 49)
        self.assertEqual(score.error_budget_burn_pct, 113.4)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 3m, us-west 6m, eu-west 10m, +19m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 3, "us-west": 6, "eu-west": 10})

    def test_default_cost_run_scores_88(self):
        default = replace(
            get("log-rotation-failure"),
            verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(7, "us-east"), (10, "us-west"),
             (13, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 39)
        self.assertEqual(result.score.time_to_resolve_min, 51)
        self.assertEqual(result.score.points, 88)
        self.assertEqual(result.score.error_budget_burn_pct, 90.3)

    def test_what_if_turning_verification_on_costs_10_points(self):
        base = simulate(
            get("log-rotation-failure"), DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 83)
        self.assertEqual(outcome.points_delta, -10)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("log-rotation-failure"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 26\nresolve 12\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(
            get("log-rotation-failure"), DEFAULT_POLICY,
            purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 83)
        plain_drill = run_drill(
            get("log-rotation-failure"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 26\nresolve 12\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(
            get("log-rotation-failure"), DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 93)

    def test_template_round_trips_log_rotation_failure(self):
        data = scenario_to_dict(get("log-rotation-failure"))
        self.assertEqual(data["ack_delay_min"], [4])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 3, "us-west": 6,
                          "eu-west": 10})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {"log-rotation-failure": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["log-rotation-failure"],
                         get("log-rotation-failure"))

    def test_shift_runs_log_rotation_failure_like_a_run(self):
        # Burns 69.4% and disk-full another 53.2%, so a shift
        # scheduling it first runs disk-full, skips latency-spike.
        shift = simulate_shift(
            [get("log-rotation-failure"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [93, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 122.7)
        self.assertEqual(shift.shift_points, 63.0)
        verified = simulate_shift(
            [get("log-rotation-failure")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [83])
        self.assertEqual(verified.total_burn_pct, 113.4)

    def test_cli_runs_log_rotation_failure(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "log-rotation-failure"]), 0)
        self.assertIn("93/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "log-rotation-failure",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     19m "
            "(us-east 3m, us-west 6m, eu-west 10m)", out)
        self.assertIn("83/100", out)


class TestConnectionDrainFailureScenario(unittest.TestCase):
    """connection-drain-failure: rolling deploys reset
    in-flight checkouts because terminating checkout-api
    instances exit on SIGTERM without draining established
    keep-alive connections.

    Distinct from kubernetes-pdb-stuck-drain (eviction
    refused, pods keep serving; here eviction succeeds too
    abruptly), from load-balancer-ingress-outage (new
    traffic routed to a dead pool; here only established
    connections to terminating instances reset) and from
    deploy-regression (new code errors continuously; here
    spikes line up with termination timestamps).

    The primary acks on time in 4m, mitigates in 22m and
    scores 95, burning 60.2% of the monthly error budget.
    Confirming a canary drain completes an in-flight
    request, routes no new request to the draining
    instance and closes cleanly with no resets in every
    region costs 22m: 3m in us-east, 7m in us-west and
    12m in eu-west, where the fleet is largest — so
    mitigation lands at 48m and the score drops to 84,
    6 points below the 90 the 3m-default costs scored,
    and the burn reaches 111.1%.
    """

    def test_connection_drain_failure_scenario(self):
        scenario = get("connection-drain-failure")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "checkout-api")
        self.assertEqual(scenario.ack_delay_min, (4,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 7,
                          "eu-west": 12})
        self.assertEqual(scenario.verify_delay_min_total(), 22)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_95(self):
        result = simulate(
            get("connection-drain-failure"), DEFAULT_POLICY)
        score = result.score
        self.assertEqual(score.time_to_ack_min, 4)
        self.assertEqual(score.time_to_mitigate_min, 26)
        self.assertEqual(score.time_to_resolve_min, 37)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 - 0 (4m ack inside 5m grace) - 5 (26m to
        # mitigate past the 15m grace, halved) = 95.
        self.assertEqual(score.points, 95)
        self.assertEqual(score.downtime_min, 26)
        self.assertEqual(score.error_budget_burn_pct, 60.2)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("connection-drain-failure").impact_stages[:1]))

    def test_verified_per_region_scores_84(self):
        result = simulate(
            get("connection-drain-failure"), DEFAULT_POLICY,
            purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 22)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 7,
                          "eu-west": 12})
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(7, "us-east"), (14, "us-west"),
             (26, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (3m)",
             "fix confirmed in us-west (7m)",
             "fix confirmed in eu-west (12m)"])
        self.assertEqual(score.time_to_mitigate_min, 48)
        self.assertEqual(score.time_to_resolve_min, 59)
        # 100 - 0 - 0 - 16 (48m past 15m grace, halved) = 84.
        self.assertEqual(score.points, 84)
        self.assertEqual(score.downtime_min, 48)
        self.assertEqual(score.error_budget_burn_pct, 111.1)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 3m, us-west 7m, eu-west 12m, +22m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 3, "us-west": 7, "eu-west": 12})

    def test_default_cost_run_scores_90(self):
        default = replace(
            get("connection-drain-failure"),
            verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(7, "us-east"), (10, "us-west"),
             (13, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 35)
        self.assertEqual(result.score.time_to_resolve_min, 46)
        self.assertEqual(result.score.points, 90)
        self.assertEqual(result.score.error_budget_burn_pct, 81.0)

    def test_what_if_turning_verification_on_costs_11_points(self):
        base = simulate(
            get("connection-drain-failure"), DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 84)
        self.assertEqual(outcome.points_delta, -11)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("connection-drain-failure"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 22\nresolve 11\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(
            get("connection-drain-failure"), DEFAULT_POLICY,
            purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 84)
        plain_drill = run_drill(
            get("connection-drain-failure"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 22\nresolve 11\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(
            get("connection-drain-failure"), DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 95)

    def test_template_round_trips_connection_drain_failure(self):
        data = scenario_to_dict(get("connection-drain-failure"))
        self.assertEqual(data["ack_delay_min"], [4])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 3, "us-west": 7,
                          "eu-west": 12})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {"connection-drain-failure": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["connection-drain-failure"],
                         get("connection-drain-failure"))

    def test_shift_runs_connection_drain_failure_like_a_run(self):
        # Burns 60.2% and disk-full another 53.2%, so a shift
        # scheduling it first runs disk-full, skips latency-spike.
        shift = simulate_shift(
            [get("connection-drain-failure"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [95, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 113.4)
        self.assertEqual(shift.shift_points, 63.7)
        verified = simulate_shift(
            [get("connection-drain-failure")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [84])
        self.assertEqual(verified.total_burn_pct, 111.1)

    def test_cli_runs_connection_drain_failure(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "connection-drain-failure"]), 0)
        self.assertIn("95/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "connection-drain-failure",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     22m "
            "(us-east 3m, us-west 7m, eu-west 12m)", out)
        self.assertIn("84/100", out)



class TestThreadPoolStarvationScenario(unittest.TestCase):
    """thread-pool-starvation: a slow address-verification
    vendor pins every checkout-api request thread, so even
    cheap endpoints queue behind blocked workers while CPU
    and the database stay idle.

    Distinct from connection-pool-exhaustion (threads wait
    for a database connection; here connections sit idle
    and worker threads blocked on a socket are scarce),
    from latency-spike (requests slow but still progress;
    here concurrency collapses and queue wait dominates at
    low CPU) and from db-lock-contention (writes queue
    behind one lock while reads stay fast; here every
    endpoint sharing the pool stalls together).

    The primary acks on time in 4m, mitigates in 24m and
    scores 94, burning 64.8% of the monthly error budget.
    Confirming a saturation probe with the vendor delayed
    completes a canary checkout through the fallback, a
    cheap cart read answers inside its deadline and the
    queue drains to zero in every region costs 20m: 3m in
    us-east, 6m in us-west and 11m in eu-west, where the
    vendor endpoint is slowest — so mitigation lands at
    48m and the score drops to 84, 5 points below the 89
    the 3m-default costs scored, and the burn reaches
    111.1%.
    """

    def test_thread_pool_starvation_scenario(self):
        scenario = get("thread-pool-starvation")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "checkout-api")
        self.assertEqual(scenario.ack_delay_min, (4,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 6,
                          "eu-west": 11})
        self.assertEqual(scenario.verify_delay_min_total(), 20)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_94(self):
        result = simulate(
            get("thread-pool-starvation"), DEFAULT_POLICY)
        score = result.score
        self.assertEqual(score.time_to_ack_min, 4)
        self.assertEqual(score.time_to_mitigate_min, 28)
        self.assertEqual(score.time_to_resolve_min, 40)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 - 0 (4m ack inside 5m grace) - 6 (28m to
        # mitigate past the 15m grace, halved) = 94.
        self.assertEqual(score.points, 94)
        self.assertEqual(score.downtime_min, 28)
        self.assertEqual(score.error_budget_burn_pct, 64.8)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("thread-pool-starvation").impact_stages[:1]))

    def test_verified_per_region_scores_84(self):
        result = simulate(
            get("thread-pool-starvation"), DEFAULT_POLICY,
            purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 20)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 6,
                          "eu-west": 11})
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(7, "us-east"), (13, "us-west"),
             (24, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (3m)",
             "fix confirmed in us-west (6m)",
             "fix confirmed in eu-west (11m)"])
        self.assertEqual(score.time_to_mitigate_min, 48)
        self.assertEqual(score.time_to_resolve_min, 60)
        # 100 - 0 - 0 - 16 (48m past 15m grace, halved) = 84.
        self.assertEqual(score.points, 84)
        self.assertEqual(score.downtime_min, 48)
        self.assertEqual(score.error_budget_burn_pct, 111.1)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 3m, us-west 6m, eu-west 11m, +20m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 3, "us-west": 6, "eu-west": 11})

    def test_default_cost_run_scores_89(self):
        default = replace(
            get("thread-pool-starvation"),
            verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(7, "us-east"), (10, "us-west"),
             (13, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 37)
        self.assertEqual(result.score.time_to_resolve_min, 49)
        self.assertEqual(result.score.points, 89)
        self.assertEqual(result.score.error_budget_burn_pct, 85.6)

    def test_what_if_turning_verification_on_costs_10_points(self):
        base = simulate(
            get("thread-pool-starvation"), DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 84)
        self.assertEqual(outcome.points_delta, -10)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("thread-pool-starvation"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 24\nresolve 12\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(
            get("thread-pool-starvation"), DEFAULT_POLICY,
            purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 84)
        plain_drill = run_drill(
            get("thread-pool-starvation"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 24\nresolve 12\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(
            get("thread-pool-starvation"), DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 94)

    def test_template_round_trips_thread_pool_starvation(self):
        data = scenario_to_dict(get("thread-pool-starvation"))
        self.assertEqual(data["ack_delay_min"], [4])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 3, "us-west": 6,
                          "eu-west": 11})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {"thread-pool-starvation": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["thread-pool-starvation"],
                         get("thread-pool-starvation"))

    def test_shift_runs_thread_pool_starvation_like_a_run(self):
        # Burns 64.8% and disk-full another 53.2%, so a shift
        # scheduling it first runs disk-full, skips latency-spike.
        shift = simulate_shift(
            [get("thread-pool-starvation"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [94, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 118.1)
        self.assertEqual(shift.shift_points, 63.3)
        verified = simulate_shift(
            [get("thread-pool-starvation")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [84])
        self.assertEqual(verified.total_burn_pct, 111.1)

    def test_cli_runs_thread_pool_starvation(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "thread-pool-starvation"]), 0)
        self.assertIn("94/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "thread-pool-starvation",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     20m "
            "(us-east 3m, us-west 6m, eu-west 11m)", out)
        self.assertIn("84/100", out)


class TestFileDescriptorExhaustionScenario(unittest.TestCase):
    """file-descriptor-exhaustion: a leaked socket on
    checkout-api's audit-export error path exhausts its
    per-process descriptor limit, so accept() and every
    new file or connection fail with EMFILE while CPU,
    memory, disk and other processes stay healthy.

    Distinct from thread-pool-starvation (threads pin
    blocked and requests queue; here threads are idle
    but cannot accept or open anything), from
    connection-pool-exhaustion (threads wait for a
    pooled database connection while files and sockets
    still open; here the pool has idle connections and
    the descriptor table itself is scarce) and from
    inode-exhaustion (the filesystem runs out of inodes
    host-wide with ENOSPC; here inodes are plentiful
    and only this process hit its own limit).

    The primary acks on time in 4m, mitigates in 22m and
    scores 95, burning 60.2% of the monthly error
    budget. Confirming a canary checkout completes, the
    forced audit-error path returns descriptor and
    CLOSE_WAIT counts to baseline and fresh connections
    and files open in every region costs 23m: 4m in
    us-east, 7m in us-west and 12m in eu-west, where
    the audit endpoint errors most — so mitigation
    lands at 49m and the score drops to 83, 7 points
    below the 90 the 3m-default costs scored, and the
    burn reaches 113.4%.
    """

    def test_file_descriptor_exhaustion_scenario(self):
        scenario = get("file-descriptor-exhaustion")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "checkout-api")
        self.assertEqual(scenario.ack_delay_min, (4,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 7,
                          "eu-west": 12})
        self.assertEqual(scenario.verify_delay_min_total(), 23)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_95(self):
        result = simulate(
            get("file-descriptor-exhaustion"), DEFAULT_POLICY)
        score = result.score
        self.assertEqual(score.time_to_ack_min, 4)
        self.assertEqual(score.time_to_mitigate_min, 26)
        self.assertEqual(score.time_to_resolve_min, 38)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 - 0 (4m ack inside 5m grace) - 5 (26m to
        # mitigate past the 15m grace, halved) = 95.
        self.assertEqual(score.points, 95)
        self.assertEqual(score.downtime_min, 26)
        self.assertEqual(score.error_budget_burn_pct, 60.2)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("file-descriptor-exhaustion")
                 .impact_stages[:1]))

    def test_verified_per_region_scores_83(self):
        result = simulate(
            get("file-descriptor-exhaustion"), DEFAULT_POLICY,
            purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 23)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 7,
                          "eu-west": 12})
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(8, "us-east"), (15, "us-west"),
             (27, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (4m)",
             "fix confirmed in us-west (7m)",
             "fix confirmed in eu-west (12m)"])
        self.assertEqual(score.time_to_mitigate_min, 49)
        self.assertEqual(score.time_to_resolve_min, 61)
        # 100 - 0 - 0 - 17 (49m past 15m grace, halved) = 83.
        self.assertEqual(score.points, 83)
        self.assertEqual(score.downtime_min, 49)
        self.assertEqual(score.error_budget_burn_pct, 113.4)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 4m, us-west 7m, eu-west 12m, +23m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]
            ["verify_delay_min_by_region"],
            {"us-east": 4, "us-west": 7, "eu-west": 12})

    def test_default_cost_run_scores_90(self):
        default = replace(
            get("file-descriptor-exhaustion"),
            verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(7, "us-east"), (10, "us-west"),
             (13, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 35)
        self.assertEqual(result.score.time_to_resolve_min, 47)
        self.assertEqual(result.score.points, 90)
        self.assertEqual(result.score.error_budget_burn_pct, 81.0)

    def test_what_if_turning_verification_on_costs_12_points(self):
        base = simulate(
            get("file-descriptor-exhaustion"), DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 83)
        self.assertEqual(outcome.points_delta, -12)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("file-descriptor-exhaustion"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 22\nresolve 12\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(
            get("file-descriptor-exhaustion"), DEFAULT_POLICY,
            purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 83)
        plain_drill = run_drill(
            get("file-descriptor-exhaustion"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 22\nresolve 12\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(
            get("file-descriptor-exhaustion"), DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(),
                         plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 95)

    def test_template_round_trips_file_descriptor_exhaustion(self):
        data = scenario_to_dict(
            get("file-descriptor-exhaustion"))
        self.assertEqual(data["ack_delay_min"], [4])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 4, "us-west": 7,
                          "eu-west": 12})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {
                    "file-descriptor-exhaustion": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["file-descriptor-exhaustion"],
                         get("file-descriptor-exhaustion"))

    def test_shift_runs_file_descriptor_exhaustion_like_a_run(self):
        # Burns 60.2% and disk-full another 53.2%, so a shift
        # scheduling it first runs disk-full, skips latency-spike.
        shift = simulate_shift(
            [get("file-descriptor-exhaustion"),
             get("disk-full"), get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [95, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 113.4)
        self.assertEqual(shift.shift_points, 63.7)
        verified = simulate_shift(
            [get("file-descriptor-exhaustion")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [83])
        self.assertEqual(verified.total_burn_pct, 113.4)

    def test_cli_runs_file_descriptor_exhaustion(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "file-descriptor-exhaustion"]), 0)
        self.assertIn("95/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "file-descriptor-exhaustion",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     23m "
            "(us-east 4m, us-west 7m, eu-west 12m)", out)
        self.assertIn("83/100", out)



class TestEphemeralPortExhaustionScenario(unittest.TestCase):
    """ephemeral-port-exhaustion: disabling keep-alive makes
    every checkout open a fresh connection through one NAT
    gateway to a single inventory endpoint, exhausting its
    ephemeral ports so new outbound connections fail with
    EADDRNOTAVAIL while inbound and other destinations stay
    healthy.

    Distinct from file-descriptor-exhaustion (a process
    leaks descriptors to RLIMIT_NOFILE and accept() fails
    with EMFILE; here sockets close properly, descriptor
    counts are low and source-port space for one
    destination tuple is scarce), from
    connection-pool-exhaustion (threads queue for a pooled
    database connection; here there is no pool and no
    source port can be assigned at all) and from
    connection-drain-failure (terminating instances reset
    established keep-alive connections; here established
    connections survive and only new outbound connections
    to the one vendor endpoint fail).

    The primary acks on time in 3m, mitigates in 26m and
    scores 93, burning 67.1% of the monthly error budget.
    Confirming a canary checkout completes, peak-rate
    inventory checks reuse pooled connections, gateway
    mappings for the vendor tuple fall to baseline and
    fresh connections succeed in every region costs 26m:
    5m in us-east, 8m in us-west and 13m in eu-west, where
    checkout volume through the single gateway is highest
    — so mitigation lands at 55m and the score drops to
    80, 9 points below the 89 the 3m-default costs scored,
    and the burn reaches 127.3%.
    """

    def test_ephemeral_port_exhaustion_scenario(self):
        scenario = get("ephemeral-port-exhaustion")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "checkout-egress")
        self.assertEqual(scenario.ack_delay_min, (3,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 5, "us-west": 8,
                          "eu-west": 13})
        self.assertEqual(scenario.verify_delay_min_total(), 26)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_93(self):
        result = simulate(
            get("ephemeral-port-exhaustion"), DEFAULT_POLICY)
        score = result.score
        self.assertEqual(score.time_to_ack_min, 3)
        self.assertEqual(score.time_to_mitigate_min, 29)
        self.assertEqual(score.time_to_resolve_min, 42)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 - 0 (3m ack inside 5m grace) - 7 (29m to
        # mitigate past the 15m grace, halved) = 93.
        self.assertEqual(score.points, 93)
        self.assertEqual(score.downtime_min, 29)
        self.assertEqual(score.error_budget_burn_pct, 67.1)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("ephemeral-port-exhaustion")
                 .impact_stages[:1]))

    def test_verified_per_region_scores_80(self):
        result = simulate(
            get("ephemeral-port-exhaustion"), DEFAULT_POLICY,
            purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 26)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 5, "us-west": 8,
                          "eu-west": 13})
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(8, "us-east"), (16, "us-west"),
             (29, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (5m)",
             "fix confirmed in us-west (8m)",
             "fix confirmed in eu-west (13m)"])
        self.assertEqual(score.time_to_mitigate_min, 55)
        self.assertEqual(score.time_to_resolve_min, 68)
        # 100 - 0 - 0 - 20 (55m past 15m grace, halved) = 80.
        self.assertEqual(score.points, 80)
        self.assertEqual(score.downtime_min, 55)
        self.assertEqual(score.error_budget_burn_pct, 127.3)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 5m, us-west 8m, eu-west 13m, +26m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]
            ["verify_delay_min_by_region"],
            {"us-east": 5, "us-west": 8, "eu-west": 13})

    def test_default_cost_run_scores_89(self):
        default = replace(
            get("ephemeral-port-exhaustion"),
            verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(6, "us-east"), (9, "us-west"),
             (12, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 38)
        self.assertEqual(result.score.time_to_resolve_min, 51)
        self.assertEqual(result.score.points, 89)
        self.assertEqual(result.score.error_budget_burn_pct, 88.0)

    def test_what_if_turning_verification_on_costs_13_points(self):
        base = simulate(
            get("ephemeral-port-exhaustion"), DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 80)
        self.assertEqual(outcome.points_delta, -13)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("ephemeral-port-exhaustion"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 26\nresolve 13\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(
            get("ephemeral-port-exhaustion"), DEFAULT_POLICY,
            purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 80)
        plain_drill = run_drill(
            get("ephemeral-port-exhaustion"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 26\nresolve 13\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(
            get("ephemeral-port-exhaustion"), DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(),
                         plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 93)

    def test_template_round_trips_ephemeral_port_exhaustion(self):
        data = scenario_to_dict(
            get("ephemeral-port-exhaustion"))
        self.assertEqual(data["ack_delay_min"], [3])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 5, "us-west": 8,
                          "eu-west": 13})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {
                    "ephemeral-port-exhaustion": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["ephemeral-port-exhaustion"],
                         get("ephemeral-port-exhaustion"))

    def test_shift_runs_ephemeral_port_exhaustion_like_a_run(self):
        # Burns 67.1% and disk-full another 53.2% (120.4%
        # total after rounding), so a shift scheduling it
        # first runs disk-full, skips latency-spike.
        shift = simulate_shift(
            [get("ephemeral-port-exhaustion"),
             get("disk-full"), get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [93, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 120.4)
        self.assertEqual(shift.shift_points, 63)
        verified = simulate_shift(
            [get("ephemeral-port-exhaustion")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [80])
        self.assertEqual(verified.total_burn_pct, 127.3)

    def test_cli_runs_ephemeral_port_exhaustion(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "ephemeral-port-exhaustion"]), 0)
        self.assertIn("93/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "ephemeral-port-exhaustion",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     26m "
            "(us-east 5m, us-west 8m, eu-west 13m)", out)
        self.assertIn("80/100", out)



class TestDnsCachePoisoningScenario(unittest.TestCase):
    """dns-cache-poisoning: forged replies poison checkout's
    recursive resolver cache with an attacker address for
    the payment processor's hostname, so DNS answers
    successfully but wrongly and payment calls fail TLS
    validation while authoritative DNS stays correct.

    Distinct from dns-outage (lookups fail with SERVFAIL;
    here resolution succeeds with a lie), from
    dns-stale-record-migration (the cached answer was once
    correct; here it was planted), from
    dnssec-signature-expiry (validators reject lapsed
    signatures; here nobody validates), from
    cache-poisoning (application cache entries collide
    across stores; here the poison is in the resolver) and
    from bgp-route-leak (DNS is correct and routing is
    wrong; here routing is fine and the address is a lie).

    The primary acks on time in 4m, mitigates in 28m and
    scores 92, burning 74.1% of the monthly error budget.
    Confirming the resolver matches the authoritative
    answer, a canary payment call sees the real
    certificate and a forged reply is rejected in every
    region costs 23m: 4m in us-east, 7m in us-west and
    12m in eu-west, where the resolver fleet is largest
    — so mitigation lands at 55m and the score drops to
    80, 7 points below the 87 the 3m-default costs scored,
    and the burn reaches 127.3%.
    """

    def test_dns_cache_poisoning_scenario(self):
        scenario = get("dns-cache-poisoning")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service,
                         "checkout-dns-resolver")
        self.assertEqual(scenario.ack_delay_min, (4,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 7,
                          "eu-west": 12})
        self.assertEqual(scenario.verify_delay_min_total(), 23)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_92(self):
        result = simulate(
            get("dns-cache-poisoning"), DEFAULT_POLICY)
        score = result.score
        self.assertEqual(score.time_to_ack_min, 4)
        self.assertEqual(score.time_to_mitigate_min, 32)
        self.assertEqual(score.time_to_resolve_min, 48)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 - 0 (4m ack inside 5m grace) - 8 (32m to
        # mitigate past the 15m grace, halved and rounded)
        # = 92.
        self.assertEqual(score.points, 92)
        self.assertEqual(score.downtime_min, 32)
        self.assertEqual(score.error_budget_burn_pct, 74.1)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("dns-cache-poisoning")
                 .impact_stages[:1]))

    def test_verified_per_region_scores_80(self):
        result = simulate(
            get("dns-cache-poisoning"), DEFAULT_POLICY,
            purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 23)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 7,
                          "eu-west": 12})
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(8, "us-east"), (15, "us-west"),
             (27, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (4m)",
             "fix confirmed in us-west (7m)",
             "fix confirmed in eu-west (12m)"])
        self.assertEqual(score.time_to_mitigate_min, 55)
        self.assertEqual(score.time_to_resolve_min, 71)
        # 100 - 0 - 0 - 20 (55m past 15m grace, halved) = 80.
        self.assertEqual(score.points, 80)
        self.assertEqual(score.downtime_min, 55)
        self.assertEqual(score.error_budget_burn_pct, 127.3)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 4m, us-west 7m, eu-west 12m, +23m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]
            ["verify_delay_min_by_region"],
            {"us-east": 4, "us-west": 7, "eu-west": 12})

    def test_default_cost_run_scores_87(self):
        default = replace(
            get("dns-cache-poisoning"),
            verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(7, "us-east"), (10, "us-west"),
             (13, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 41)
        self.assertEqual(result.score.time_to_resolve_min, 57)
        self.assertEqual(result.score.points, 87)
        self.assertEqual(result.score.error_budget_burn_pct, 94.9)

    def test_what_if_turning_verification_on_costs_12_points(self):
        base = simulate(
            get("dns-cache-poisoning"), DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 80)
        self.assertEqual(outcome.points_delta, -12)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("dns-cache-poisoning"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 28\nresolve 16\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(
            get("dns-cache-poisoning"), DEFAULT_POLICY,
            purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 80)
        plain_drill = run_drill(
            get("dns-cache-poisoning"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 28\nresolve 16\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(
            get("dns-cache-poisoning"), DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(),
                         plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 92)

    def test_template_round_trips_dns_cache_poisoning(self):
        data = scenario_to_dict(
            get("dns-cache-poisoning"))
        self.assertEqual(data["ack_delay_min"], [4])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 4, "us-west": 7,
                          "eu-west": 12})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {
                    "dns-cache-poisoning": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["dns-cache-poisoning"],
                         get("dns-cache-poisoning"))

    def test_shift_runs_dns_cache_poisoning_like_a_run(self):
        # Burns 74.1% and disk-full another 53.2% (127.3%
        # total after rounding), so a shift scheduling it
        # first runs disk-full, skips latency-spike.
        shift = simulate_shift(
            [get("dns-cache-poisoning"),
             get("disk-full"), get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [92, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 127.3)
        self.assertEqual(shift.shift_points, 62.7)
        verified = simulate_shift(
            [get("dns-cache-poisoning")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [80])
        self.assertEqual(verified.total_burn_pct, 127.3)

    def test_cli_runs_dns_cache_poisoning(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "dns-cache-poisoning"]), 0)
        self.assertIn("92/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "dns-cache-poisoning",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     23m "
            "(us-east 4m, us-west 7m, eu-west 12m)", out)
        self.assertIn("80/100", out)


class TestTlsSessionTicketKeyStalenessScenario(unittest.TestCase):
    """tls-session-ticket-key-staleness: STEK rotation
    silently failed ninety days ago, so every checkout
    edge node encrypts resumption tickets with one stale
    shared key a retired image may have exposed, while
    certificates and handshakes stay healthy.

    Distinct from cert-expiry (handshakes fail loudly;
    here none fail), from key-rotation (a key retired
    too early breaks decryption; here it was never
    retired), from mtls-ca-bundle-lag (stale trust fails
    service-to-service handshakes; here stale ticket
    encryption makes resumption succeed too well) and
    from session-store-outage (users logged out; here
    sessions resume seamlessly).

    The primary acks on time in 3m, mitigates in 26m and
    scores 93, burning 67.1% of the monthly error budget.
    Confirming old tickets are rejected, fresh tickets
    resume cross-node and no node reports the old key id
    in every region costs 25m: 4m in us-east, 8m in
    us-west and 13m in eu-west, where the edge fleet is
    largest — so mitigation lands at 54m and the score
    drops to 81, 8 points below the 89 the 3m-default
    costs scored, and the burn reaches 125.0%.
    """

    def test_tls_session_ticket_key_staleness_scenario(self):
        scenario = get("tls-session-ticket-key-staleness")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service,
                         "checkout-edge-tls")
        self.assertEqual(scenario.ack_delay_min, (3,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 8,
                          "eu-west": 13})
        self.assertEqual(scenario.verify_delay_min_total(), 25)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_93(self):
        result = simulate(
            get("tls-session-ticket-key-staleness"),
            DEFAULT_POLICY)
        score = result.score
        self.assertEqual(score.time_to_ack_min, 3)
        self.assertEqual(score.time_to_mitigate_min, 29)
        self.assertEqual(score.time_to_resolve_min, 43)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 - 0 (3m ack inside 5m grace) - 7 (29m to
        # mitigate past the 15m grace, halved) = 93.
        self.assertEqual(score.points, 93)
        self.assertEqual(score.downtime_min, 29)
        self.assertEqual(score.error_budget_burn_pct, 67.1)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("tls-session-ticket-key-staleness")
                 .impact_stages[:1]))

    def test_verified_per_region_scores_81(self):
        result = simulate(
            get("tls-session-ticket-key-staleness"),
            DEFAULT_POLICY,
            purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 25)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 8,
                          "eu-west": 13})
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(7, "us-east"), (15, "us-west"),
             (28, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (4m)",
             "fix confirmed in us-west (8m)",
             "fix confirmed in eu-west (13m)"])
        self.assertEqual(score.time_to_mitigate_min, 54)
        self.assertEqual(score.time_to_resolve_min, 68)
        # 100 - 0 - 0 - 19 (54m past 15m grace, halved) = 81.
        self.assertEqual(score.points, 81)
        self.assertEqual(score.downtime_min, 54)
        self.assertEqual(score.error_budget_burn_pct, 125.0)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 4m, us-west 8m, eu-west 13m, +25m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]
            ["verify_delay_min_by_region"],
            {"us-east": 4, "us-west": 8, "eu-west": 13})

    def test_default_cost_run_scores_89(self):
        default = replace(
            get("tls-session-ticket-key-staleness"),
            verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(6, "us-east"), (9, "us-west"),
             (12, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 38)
        self.assertEqual(result.score.time_to_resolve_min, 52)
        self.assertEqual(result.score.points, 89)
        self.assertEqual(result.score.error_budget_burn_pct, 88.0)

    def test_what_if_turning_verification_on_costs_12_points(self):
        base = simulate(
            get("tls-session-ticket-key-staleness"),
            DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 81)
        self.assertEqual(outcome.points_delta, -12)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("tls-session-ticket-key-staleness"),
            DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 26\nresolve 14\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(
            get("tls-session-ticket-key-staleness"),
            DEFAULT_POLICY,
            purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 81)
        plain_drill = run_drill(
            get("tls-session-ticket-key-staleness"),
            DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 26\nresolve 14\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(
            get("tls-session-ticket-key-staleness"),
            DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(),
                         plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 93)

    def test_template_round_trips_tls_session_ticket_key(self):
        data = scenario_to_dict(
            get("tls-session-ticket-key-staleness"))
        self.assertEqual(data["ack_delay_min"], [3])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 4, "us-west": 8,
                          "eu-west": 13})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {
                    "tls-session-ticket-key-staleness": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(
            loaded["tls-session-ticket-key-staleness"],
            get("tls-session-ticket-key-staleness"))

    def test_shift_runs_tls_session_ticket_key_like_a_run(self):
        # Burns 67.1% and disk-full another 53.2% (120.4%
        # total after rounding), so a shift scheduling it
        # first runs disk-full, skips latency-spike.
        shift = simulate_shift(
            [get("tls-session-ticket-key-staleness"),
             get("disk-full"), get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [93, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 120.4)
        self.assertEqual(shift.shift_points, 63.0)
        verified = simulate_shift(
            [get("tls-session-ticket-key-staleness")],
            DEFAULT_POLICY, slo_percent=99.9,
            purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [81])
        self.assertEqual(verified.total_burn_pct, 125.0)

    def test_cli_runs_tls_session_ticket_key_staleness(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run",
                      "tls-session-ticket-key-staleness"]), 0)
        self.assertIn("93/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "tls-session-ticket-key-staleness",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     25m "
            "(us-east 4m, us-west 8m, eu-west 13m)", out)
        self.assertIn("81/100", out)



class TestTlsClientHelloFingerprintBlockScenario(unittest.TestCase):
    """tls-client-hello-fingerprint-block: a bot-defense
    hard block on one JA3/JA4 ClientHello fingerprint
    collides with the updated checkout app, whose TLS
    library defaults produce the same fingerprint, so
    legitimate app users are reset during the handshake
    before any HTTP request exists, while desktop
    browsers and synthetic checks stay healthy.

    Distinct from waf-rules-block (legitimate HTTP
    requests rejected visibly at the WAF; here no
    request ever exists), from cert-expiry (every
    client fails validation; here the certificate is
    valid and one fingerprint is refused), from
    mtls-ca-bundle-lag (service-to-service handshakes
    fail on stale trust; here public app handshakes
    fail on a deliberate block) and from
    tls-session-ticket-key-staleness (handshakes succeed
    too well; here they are killed too early).

    The primary acks on time in 4m, mitigates in 24m and
    scores 94, burning 64.8% of the monthly error budget.
    Confirming the updated app checks out, an unattested
    bot sample sharing the fingerprint is still
    challenged and desktop is unaffected in every region
    costs 22m: 3m in us-east, 7m in us-west and 12m in
    eu-west, where the app-version mix behind carrier
    NAT takes longest to sample — so mitigation lands
    at 50m and the score drops to 83, 6 points below
    the 89 the 3m-default costs scored, and the burn
    reaches 115.7%.
    """

    def test_tls_client_hello_fingerprint_block_scenario(self):
        scenario = get("tls-client-hello-fingerprint-block")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service,
                         "checkout-edge")
        self.assertEqual(scenario.ack_delay_min, (4,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 7,
                          "eu-west": 12})
        self.assertEqual(scenario.verify_delay_min_total(), 22)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_94(self):
        result = simulate(
            get("tls-client-hello-fingerprint-block"),
            DEFAULT_POLICY)
        score = result.score
        self.assertEqual(score.time_to_ack_min, 4)
        self.assertEqual(score.time_to_mitigate_min, 28)
        self.assertEqual(score.time_to_resolve_min, 40)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 - 0 (4m ack inside 5m grace) - 6 (28m to
        # mitigate past the 15m grace, halved) = 94.
        self.assertEqual(score.points, 94)
        self.assertEqual(score.downtime_min, 28)
        self.assertEqual(score.error_budget_burn_pct, 64.8)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("tls-client-hello-fingerprint-block")
                 .impact_stages[:1]))

    def test_verified_per_region_scores_83(self):
        result = simulate(
            get("tls-client-hello-fingerprint-block"),
            DEFAULT_POLICY,
            purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 22)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 3, "us-west": 7,
                          "eu-west": 12})
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(7, "us-east"), (14, "us-west"),
             (26, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (3m)",
             "fix confirmed in us-west (7m)",
             "fix confirmed in eu-west (12m)"])
        self.assertEqual(score.time_to_mitigate_min, 50)
        self.assertEqual(score.time_to_resolve_min, 62)
        # 100 - 0 - 0 - 17 (50m past 15m grace, halved) = 83.
        self.assertEqual(score.points, 83)
        self.assertEqual(score.downtime_min, 50)
        self.assertEqual(score.error_budget_burn_pct, 115.7)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 3m, us-west 7m, eu-west 12m, +22m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]
            ["verify_delay_min_by_region"],
            {"us-east": 3, "us-west": 7, "eu-west": 12})

    def test_default_cost_run_scores_89(self):
        default = replace(
            get("tls-client-hello-fingerprint-block"),
            verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(7, "us-east"), (10, "us-west"),
             (13, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 37)
        self.assertEqual(result.score.time_to_resolve_min, 49)
        self.assertEqual(result.score.points, 89)
        self.assertEqual(result.score.error_budget_burn_pct, 85.6)

    def test_what_if_turning_verification_on_costs_11_points(self):
        base = simulate(
            get("tls-client-hello-fingerprint-block"),
            DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 83)
        self.assertEqual(outcome.points_delta, -11)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("tls-client-hello-fingerprint-block"),
            DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 24\nresolve 12\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(
            get("tls-client-hello-fingerprint-block"),
            DEFAULT_POLICY,
            purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 83)
        plain_drill = run_drill(
            get("tls-client-hello-fingerprint-block"),
            DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 24\nresolve 12\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(
            get("tls-client-hello-fingerprint-block"),
            DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(),
                         plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 94)

    def test_template_round_trips_tls_client_hello_fingerprint(self):
        data = scenario_to_dict(
            get("tls-client-hello-fingerprint-block"))
        self.assertEqual(data["ack_delay_min"], [4])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 3, "us-west": 7,
                          "eu-west": 12})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {
                    "tls-client-hello-fingerprint-block": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(
            loaded["tls-client-hello-fingerprint-block"],
            get("tls-client-hello-fingerprint-block"))

    def test_shift_runs_tls_client_hello_fingerprint_like_a_run(self):
        # Burns 64.8% and disk-full another 53.3% (118.1%
        # total after rounding), so a shift scheduling it
        # first runs disk-full, skips latency-spike.
        shift = simulate_shift(
            [get("tls-client-hello-fingerprint-block"),
             get("disk-full"), get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [94, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 118.1)
        self.assertEqual(shift.shift_points, 63.3)
        verified = simulate_shift(
            [get("tls-client-hello-fingerprint-block")],
            DEFAULT_POLICY, slo_percent=99.9,
            purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [83])
        self.assertEqual(verified.total_burn_pct, 115.7)

    def test_cli_runs_tls_client_hello_fingerprint_staleness(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run",
                      "tls-client-hello-fingerprint-block"]), 0)
        self.assertIn("94/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "tls-client-hello-fingerprint-block",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     22m "
            "(us-east 3m, us-west 7m, eu-west 12m)", out)
        self.assertIn("83/100", out)


class TestHttp2RapidResetMitigationScenario(unittest.TestCase):
    """http2-rapid-reset-mitigation: attackers open
    HTTP/2 streams and immediately cancel them with
    RST_STREAM, so the checkout edge burns CPU on
    stream churn for requests that never complete
    while legitimate multiplexed checkouts queue and
    the origin stays idle.

    Distinct from retry-storm (our own client retries
    completed requests; here hostile clients cancel
    before completion), from rate-limiter-misfire (a
    request limit set too low; here the missing limit
    is resets per connection), from waf-rules-block
    (a rule rejects visible requests; here only the
    reset ratio condemns a connection) and from
    connection-drain-failure (deploys reset in-flight
    work; here clients reset their own streams).

    The primary acks on time in 3m, mitigates in 22m
    and scores 95, burning 57.9% of the monthly error
    budget. Confirming a rapid-reset generator is
    throttled with GOAWAY, a legitimate multiplexed
    checkout with occasional cancellations completes
    and HTTP/1.1 is unaffected in every region costs
    21m: 4m in us-east, 6m in us-west and 11m in
    eu-west, where the fleet carries the most
    long-lived HTTP/2 connections to sample — so
    mitigation lands at 46m and the score drops to
    85, 6 points below the 91 the 3m-default costs
    scored, and the burn reaches 106.5%.
    """

    def test_http2_rapid_reset_mitigation_scenario(self):
        scenario = get("http2-rapid-reset-mitigation")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service,
                         "checkout-edge")
        self.assertEqual(scenario.ack_delay_min, (3,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 6,
                          "eu-west": 11})
        self.assertEqual(scenario.verify_delay_min_total(), 21)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_95(self):
        result = simulate(
            get("http2-rapid-reset-mitigation"),
            DEFAULT_POLICY)
        score = result.score
        self.assertEqual(score.time_to_ack_min, 3)
        self.assertEqual(score.time_to_mitigate_min, 25)
        self.assertEqual(score.time_to_resolve_min, 36)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 - 0 (3m ack inside 5m grace) - 5 (25m to
        # mitigate past the 15m grace, halved) = 95.
        self.assertEqual(score.points, 95)
        self.assertEqual(score.downtime_min, 25)
        self.assertEqual(score.error_budget_burn_pct, 57.9)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("http2-rapid-reset-mitigation")
                 .impact_stages[:1]))

    def test_verified_per_region_scores_85(self):
        result = simulate(
            get("http2-rapid-reset-mitigation"),
            DEFAULT_POLICY,
            purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 21)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 6,
                          "eu-west": 11})
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(7, "us-east"), (13, "us-west"),
             (24, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (4m)",
             "fix confirmed in us-west (6m)",
             "fix confirmed in eu-west (11m)"])
        self.assertEqual(score.time_to_mitigate_min, 46)
        self.assertEqual(score.time_to_resolve_min, 57)
        # 100 - 0 - 0 - 15 (46m past 15m grace, halved) = 85.
        self.assertEqual(score.points, 85)
        self.assertEqual(score.downtime_min, 46)
        self.assertEqual(score.error_budget_burn_pct, 106.5)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 4m, us-west 6m, eu-west 11m, +21m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]
            ["verify_delay_min_by_region"],
            {"us-east": 4, "us-west": 6, "eu-west": 11})

    def test_default_cost_run_scores_91(self):
        default = replace(
            get("http2-rapid-reset-mitigation"),
            verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(6, "us-east"), (9, "us-west"),
             (12, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 34)
        self.assertEqual(result.score.time_to_resolve_min, 45)
        self.assertEqual(result.score.points, 91)
        self.assertEqual(result.score.error_budget_burn_pct, 78.7)

    def test_what_if_turning_verification_on_costs_10_points(self):
        base = simulate(
            get("http2-rapid-reset-mitigation"),
            DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 85)
        self.assertEqual(outcome.points_delta, -10)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("http2-rapid-reset-mitigation"),
            DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 22\nresolve 11\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(
            get("http2-rapid-reset-mitigation"),
            DEFAULT_POLICY,
            purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 85)
        plain_drill = run_drill(
            get("http2-rapid-reset-mitigation"),
            DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 22\nresolve 11\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(
            get("http2-rapid-reset-mitigation"),
            DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(),
                         plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 95)

    def test_template_round_trips_http2_rapid_reset(self):
        data = scenario_to_dict(
            get("http2-rapid-reset-mitigation"))
        self.assertEqual(data["ack_delay_min"], [3])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 4, "us-west": 6,
                          "eu-west": 11})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {
                    "http2-rapid-reset-mitigation": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(
            loaded["http2-rapid-reset-mitigation"],
            get("http2-rapid-reset-mitigation"))

    def test_shift_runs_http2_rapid_reset_like_a_run(self):
        # Burns 57.9% and disk-full another 53.2% (111.1%
        # total after rounding), so a shift scheduling it
        # first runs disk-full, skips latency-spike.
        shift = simulate_shift(
            [get("http2-rapid-reset-mitigation"),
             get("disk-full"), get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [95, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 111.1)
        self.assertEqual(shift.shift_points, 63.7)
        verified = simulate_shift(
            [get("http2-rapid-reset-mitigation")],
            DEFAULT_POLICY, slo_percent=99.9,
            purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [85])
        self.assertEqual(verified.total_burn_pct, 106.5)

    def test_cli_runs_http2_rapid_reset_mitigation(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run",
                      "http2-rapid-reset-mitigation"]), 0)
        self.assertIn("95/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "http2-rapid-reset-mitigation",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     21m "
            "(us-east 4m, us-west 6m, eu-west 11m)", out)
        self.assertIn("85/100", out)


class TestTlsAlpnNegotiationMismatchScenario(
        unittest.TestCase):
    """tls-alpn-negotiation-mismatch: an edge template
    sets ALPN to h2 only, so http/1.1-only checkout
    clients fail the TLS handshake with
    no_application_protocol before any HTTP request
    while browsers negotiate h2 and stay healthy.

    Distinct from tls-client-hello-fingerprint-block
    (a deliberate rule refuses one fingerprint; here
    no rule fires, the lists share no protocol), from
    cert-expiry (clients reject the leaf; here the
    certificate is valid), from mtls-ca-bundle-lag
    (service-to-service trust fails; here public
    clients fail protocol selection) and from
    http2-rapid-reset-mitigation (negotiated streams
    are cancelled; here clients never connect).

    The primary acks on time in 2m, mitigates in 26m
    and scores 94, burning 64.8% of the monthly error
    budget. Confirming an http/1.1-only client
    negotiates http/1.1 and checks out, an h2 client
    still negotiates h2 and a probe offering neither
    fails cleanly in every region costs 24m: 5m in
    us-east, 7m in us-west and 12m in eu-west, where
    the partner terminal estate is largest — so
    mitigation lands at 52m and the score drops to
    82, 7 points below the 89 the 3m-default costs
    scored, and the burn reaches 120.4%.
    """

    def test_tls_alpn_negotiation_mismatch_scenario(self):
        scenario = get("tls-alpn-negotiation-mismatch")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service,
                         "checkout-edge")
        self.assertEqual(scenario.ack_delay_min, (2,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 5, "us-west": 7,
                          "eu-west": 12})
        self.assertEqual(scenario.verify_delay_min_total(), 24)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_94(self):
        result = simulate(
            get("tls-alpn-negotiation-mismatch"),
            DEFAULT_POLICY)
        score = result.score
        self.assertEqual(score.time_to_ack_min, 2)
        self.assertEqual(score.time_to_mitigate_min, 28)
        self.assertEqual(score.time_to_resolve_min, 41)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 - 0 (2m ack inside 5m grace) - 6 (28m to
        # mitigate past the 15m grace, halved) = 94.
        self.assertEqual(score.points, 94)
        self.assertEqual(score.downtime_min, 28)
        self.assertEqual(score.error_budget_burn_pct, 64.8)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("tls-alpn-negotiation-mismatch")
                 .impact_stages[:1]))

    def test_verified_per_region_scores_82(self):
        result = simulate(
            get("tls-alpn-negotiation-mismatch"),
            DEFAULT_POLICY,
            purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 24)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 5, "us-west": 7,
                          "eu-west": 12})
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(7, "us-east"), (14, "us-west"),
             (26, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (5m)",
             "fix confirmed in us-west (7m)",
             "fix confirmed in eu-west (12m)"])
        self.assertEqual(score.time_to_mitigate_min, 52)
        self.assertEqual(score.time_to_resolve_min, 65)
        # 100 - 0 - 0 - 18 (52m past 15m grace, halved) = 82.
        self.assertEqual(score.points, 82)
        self.assertEqual(score.downtime_min, 52)
        self.assertEqual(score.error_budget_burn_pct, 120.4)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 5m, us-west 7m, eu-west 12m, +24m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]
            ["verify_delay_min_by_region"],
            {"us-east": 5, "us-west": 7, "eu-west": 12})

    def test_default_cost_run_scores_89(self):
        default = replace(
            get("tls-alpn-negotiation-mismatch"),
            verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(5, "us-east"), (8, "us-west"),
             (11, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 37)
        self.assertEqual(result.score.time_to_resolve_min, 50)
        self.assertEqual(result.score.points, 89)
        self.assertEqual(result.score.error_budget_burn_pct, 85.6)

    def test_what_if_turning_verification_on_costs_12_points(self):
        base = simulate(
            get("tls-alpn-negotiation-mismatch"),
            DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 82)
        self.assertEqual(outcome.points_delta, -12)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("tls-alpn-negotiation-mismatch"),
            DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 2\nmitigate 26\nresolve 13\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(
            get("tls-alpn-negotiation-mismatch"),
            DEFAULT_POLICY,
            purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 82)
        plain_drill = run_drill(
            get("tls-alpn-negotiation-mismatch"),
            DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 2\nmitigate 26\nresolve 13\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(
            get("tls-alpn-negotiation-mismatch"),
            DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(),
                         plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 94)

    def test_template_round_trips_tls_alpn(self):
        data = scenario_to_dict(
            get("tls-alpn-negotiation-mismatch"))
        self.assertEqual(data["ack_delay_min"], [2])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 5, "us-west": 7,
                          "eu-west": 12})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {
                    "tls-alpn-negotiation-mismatch": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(
            loaded["tls-alpn-negotiation-mismatch"],
            get("tls-alpn-negotiation-mismatch"))

    def test_shift_runs_tls_alpn_like_a_run(self):
        # Burns 64.8% and disk-full another 53.2% (118.1%
        # total after rounding), so a shift scheduling it
        # first runs disk-full, skips latency-spike.
        shift = simulate_shift(
            [get("tls-alpn-negotiation-mismatch"),
             get("disk-full"), get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [94, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 118.1)
        self.assertEqual(shift.shift_points, 63.3)
        verified = simulate_shift(
            [get("tls-alpn-negotiation-mismatch")],
            DEFAULT_POLICY, slo_percent=99.9,
            purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [82])
        self.assertEqual(verified.total_burn_pct, 120.4)

    def test_cli_runs_tls_alpn_negotiation_mismatch(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run",
                      "tls-alpn-negotiation-mismatch"]), 0)
        self.assertIn("94/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "tls-alpn-negotiation-mismatch",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     24m "
            "(us-east 5m, us-west 7m, eu-west 12m)", out)
        self.assertIn("82/100", out)


class TestHttp3QuicConnectionMigrationFailureScenario(
        unittest.TestCase):
    """http3-quic-connection-migration-failure: the
    checkout edge load-balances HTTP/3 by UDP source
    address instead of QUIC connection ID, so mobile
    clients that switch networks mid-checkout land on
    a node without their connection state and stall
    until timeout while stationary clients stay
    healthy.

    Distinct from load-balancer-ingress-outage
    (ingress fails for everyone; here only clients
    whose address changes are dropped), from
    network-partition (regions lose connectivity;
    here packets reach the wrong node), from
    connection-drain-failure (deploys reset in-flight
    work; here the client's path change does) and
    from tls-alpn-negotiation-mismatch (the handshake
    never finishes; here an established connection
    dies on migration).

    The primary acks on time in 3m, mitigates in 24m
    and scores 94, burning 62.5% of the monthly error
    budget. Confirming a client that changes source
    address mid-connection keeps its connection ID
    and checks out without a new handshake, a
    stationary h3 client is unaffected and an unknown
    connection ID creates no state in every region
    costs 25m: 4m in us-east, 8m in us-west and 13m
    in eu-west, where carrier NAT rebinding is most
    frequent — so mitigation lands at 52m and the
    score drops to 82, 8 points below the 90 the
    3m-default costs scored, and the burn reaches
    120.4%.
    """

    def test_http3_quic_migration_scenario(self):
        scenario = get(
            "http3-quic-connection-migration-failure")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service,
                         "checkout-edge")
        self.assertEqual(scenario.ack_delay_min, (3,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 8,
                          "eu-west": 13})
        self.assertEqual(scenario.verify_delay_min_total(), 25)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_94(self):
        result = simulate(
            get("http3-quic-connection-migration-failure"),
            DEFAULT_POLICY)
        score = result.score
        self.assertEqual(score.time_to_ack_min, 3)
        self.assertEqual(score.time_to_mitigate_min, 27)
        self.assertEqual(score.time_to_resolve_min, 39)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 - 0 (3m ack inside 5m grace) - 6 (27m to
        # mitigate past the 15m grace, halved) = 94.
        self.assertEqual(score.points, 94)
        self.assertEqual(score.downtime_min, 27)
        self.assertEqual(score.error_budget_burn_pct, 62.5)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get(
                "http3-quic-connection-migration-failure")
                .impact_stages[:1]))

    def test_verified_per_region_scores_82(self):
        result = simulate(
            get("http3-quic-connection-migration-failure"),
            DEFAULT_POLICY,
            purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 25)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 8,
                          "eu-west": 13})
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(7, "us-east"), (15, "us-west"),
             (28, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (4m)",
             "fix confirmed in us-west (8m)",
             "fix confirmed in eu-west (13m)"])
        self.assertEqual(score.time_to_mitigate_min, 52)
        self.assertEqual(score.time_to_resolve_min, 64)
        # 100 - 0 - 0 - 18 (52m past 15m grace, halved) = 82.
        self.assertEqual(score.points, 82)
        self.assertEqual(score.downtime_min, 52)
        self.assertEqual(score.error_budget_burn_pct, 120.4)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 4m, us-west 8m, eu-west 13m, +25m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]
            ["verify_delay_min_by_region"],
            {"us-east": 4, "us-west": 8, "eu-west": 13})

    def test_default_cost_run_scores_90(self):
        default = replace(
            get("http3-quic-connection-migration-failure"),
            verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(6, "us-east"), (9, "us-west"),
             (12, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 36)
        self.assertEqual(result.score.time_to_resolve_min, 48)
        self.assertEqual(result.score.points, 90)
        self.assertEqual(result.score.error_budget_burn_pct, 83.3)

    def test_what_if_turning_verification_on_costs_12_points(self):
        base = simulate(
            get("http3-quic-connection-migration-failure"),
            DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 82)
        self.assertEqual(outcome.points_delta, -12)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("http3-quic-connection-migration-failure"),
            DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 24\nresolve 12\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(
            get("http3-quic-connection-migration-failure"),
            DEFAULT_POLICY,
            purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 82)
        plain_drill = run_drill(
            get("http3-quic-connection-migration-failure"),
            DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 24\nresolve 12\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(
            get("http3-quic-connection-migration-failure"),
            DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(),
                         plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 94)

    def test_template_round_trips_http3_quic(self):
        data = scenario_to_dict(
            get("http3-quic-connection-migration-failure"))
        self.assertEqual(data["ack_delay_min"], [3])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 4, "us-west": 8,
                          "eu-west": 13})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {
                    "http3-quic-connection-migration-failure":
                    data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(
            loaded["http3-quic-connection-migration-failure"],
            get("http3-quic-connection-migration-failure"))

    def test_shift_runs_http3_quic_like_a_run(self):
        # Burns 62.5% and disk-full another 53.2% (115.7%
        # total), so a shift scheduling it first runs
        # disk-full, skips latency-spike.
        shift = simulate_shift(
            [get("http3-quic-connection-migration-failure"),
             get("disk-full"), get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [94, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 115.7)
        self.assertEqual(shift.shift_points, 63.3)
        verified = simulate_shift(
            [get("http3-quic-connection-migration-failure")],
            DEFAULT_POLICY, slo_percent=99.9,
            purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [82])
        self.assertEqual(verified.total_burn_pct, 120.4)

    def test_cli_runs_http3_quic_migration_failure(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run",
                      "http3-quic-connection-migration-failure"]),
                0)
        self.assertIn("94/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run",
                "http3-quic-connection-migration-failure",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     25m "
            "(us-east 4m, us-west 8m, eu-west 13m)", out)
        self.assertIn("82/100", out)



class TestReadmeScenariosTable(unittest.TestCase):
    """The README scenarios table is the library's index: every
    registered scenario must have a row, and each row's service,
    severity and SLO must match the scenario definition, so the
    table cannot drift behind the registry the way it did for
    scenarios #54-#56, which shipped in 0.96.0-0.98.0 without
    table rows until 0.99.0 backfilled them.
    """

    def test_table_matches_registered_scenarios(self):
        readme = os.path.join(os.path.dirname(__file__),
                              "..", "README.md")
        with open(readme, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
        start = lines.index("## Scenarios")
        end = lines.index("## Escalation policy", start)
        rows = {}
        for line in lines[start:end]:
            if not line.startswith("| "):
                continue
            cells = [cell.strip() for cell in
                     line.strip().strip("|").split("|")]
            if cells[0] in ("name", "----"):
                continue
            self.assertEqual(len(cells), 5, line)
            rows[cells[0]] = cells
        self.assertEqual(set(rows), set(SCENARIOS),
                         "README scenarios table rows differ "
                         "from the registered scenarios")
        for name, cells in rows.items():
            scenario = SCENARIOS[name]
            self.assertEqual(cells[1], scenario.service, name)
            self.assertEqual(cells[2], scenario.severity, name)
            self.assertEqual(cells[3],
                             f"{scenario.slo_percent:g}%", name)


class TestBgpRouteLeakScenario(unittest.TestCase):
    """bgp-route-leak: a peering change announces a more-specific
    prefix for checkout from a small PoP with no checkout
    capacity, so internet traffic for checkout is pulled to the
    wrong region and dropped while the service itself is healthy.

    The primary acks on time in 3m, mitigates in 40m and scores
    86, burning 199.1% of the monthly error budget. Confirming
    traffic lands on the right PoP in every region costs 22m —
    4m in us-east, 7m in us-west and 11m in eu-west, where the
    withdrawn prefix takes longest to age out of the transit
    providers before a probe confirms the route is back — so
    mitigation lands at 65m and the score drops to 75, 7 points
    below the 82 the 3m-default costs scored, and the burn
    reaches 300.9%.
    """

    def test_bgp_route_leak_scenario(self):
        scenario = get("bgp-route-leak")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "edge-routing")
        self.assertEqual(scenario.ack_delay_min, (3,))
        self.assertEqual(scenario.slo_percent, 99.95)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 7,
                          "eu-west": 11})
        self.assertEqual(scenario.verify_delay_min_total(), 22)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_86(self):
        result = simulate(get("bgp-route-leak"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 3m
        # after being paged, inside its 5m window.
        self.assertEqual(score.time_to_ack_min, 3)
        self.assertEqual(score.time_to_mitigate_min, 43)
        self.assertEqual(score.time_to_resolve_min, 63)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (no escalation) - 0 (3m to ack inside the 5m
        # grace) - 14 (43m to mitigate past the 15m grace,
        # halved) = 86.
        self.assertEqual(score.points, 86)
        # Downtime 43m against a 99.95% budget of 21.6m.
        self.assertEqual(score.downtime_min, 43)
        self.assertEqual(score.error_budget_burn_pct, 199.1)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("bgp-route-leak").impact_stages[:1]))

    def test_verified_per_region_scores_75(self):
        result = simulate(get("bgp-route-leak"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 22)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 4, "us-west": 7,
                          "eu-west": 11})
        # The primary acks at 3m, so the checks land at 7m,
        # 14m and 25m: the 11m eu-west check is what pushes
        # mitigation to 65m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(7, "us-east"), (14, "us-west"),
             (25, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (4m)",
             "fix confirmed in us-west (7m)",
             "fix confirmed in eu-west (11m)"])
        self.assertEqual(score.time_to_mitigate_min, 65)
        self.assertEqual(score.time_to_resolve_min, 85)
        # 100 - 0 - 0 - 25 (65m to mitigate past the 15m grace,
        # halved) = 75 — seven points below the 82 the 3m-default
        # costs scored.
        self.assertEqual(score.points, 75)
        self.assertEqual(score.downtime_min, 65)
        self.assertEqual(score.error_budget_burn_pct, 300.9)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 4m, us-west 7m, eu-west 11m, +22m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 4, "us-west": 7, "eu-west": 11})

    def test_default_cost_run_scores_82(self):
        default = replace(get("bgp-route-leak"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 6m, 9m and
        # 12m for a 9m total, mitigation at 52m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(6, "us-east"), (9, "us-west"),
             (12, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 52)
        self.assertEqual(result.score.time_to_resolve_min, 72)
        self.assertEqual(result.score.points, 82)
        self.assertEqual(result.score.error_budget_burn_pct, 240.7)

    def test_what_if_turning_verification_on_costs_eleven_points(self):
        base = simulate(get("bgp-route-leak"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 75)
        self.assertEqual(outcome.points_delta, -11)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("bgp-route-leak"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 40\nresolve 20\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("bgp-route-leak"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 75)
        plain_drill = run_drill(
            get("bgp-route-leak"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 3\nmitigate 40\nresolve 20\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("bgp-route-leak"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 86)

    def test_template_round_trips_bgp_route_leak(self):
        data = scenario_to_dict(
            get("bgp-route-leak"))
        self.assertEqual(data["ack_delay_min"], [3])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 4, "us-west": 7,
                          "eu-west": 11})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {"bgp-route-leak": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["bgp-route-leak"],
                         get("bgp-route-leak"))

    def test_shift_runs_bgp_route_leak_like_a_run(self):
        # bgp-route-leak burns 99.5% of the budget and disk-full
        # another 53.2%, so a shift that schedules it first runs
        # disk-full too and skips latency-spike.
        shift = simulate_shift(
            [get("bgp-route-leak"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [86, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 152.8)
        # Skipped incidents count as 0 in the shift mean:
        # (86 + 96 + 0) / 3 = 60.7.
        self.assertEqual(shift.shift_points, 60.7)
        verified = simulate_shift(
            [get("bgp-route-leak")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [75])
        self.assertEqual(verified.total_burn_pct, 150.5)

    def test_cli_runs_bgp_route_leak(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "bgp-route-leak"]), 0)
        self.assertIn("86/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "bgp-route-leak",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     22m "
            "(us-east 4m, us-west 7m, eu-west 11m)", out)
        self.assertIn("75/100", out)


class TestObjectStorageLifecyclePurgeScenario(unittest.TestCase):
    """object-storage-lifecycle-purge: a lifecycle rule meant for
    staging objects gets its prefix edited to prod/, so the
    bucket's lifecycle engine deletes live production objects
    while the storage API keeps answering 200.

    The primary acks on time in 4m, mitigates in 35m and scores
    88, burning 90.3% of the monthly error budget. Confirming
    a restored object downloads in every region costs 27m — 5m
    in us-east, 9m in us-west and 13m in eu-west, where the
    versioned restore queue is longest before a HEAD request
    confirms the object is back — so mitigation lands at 66m
    and the score drops to 75, 9 points below the 84 the
    3m-default costs scored, and the burn reaches 152.8%.
    """

    def test_object_storage_lifecycle_purge_scenario(self):
        scenario = get("object-storage-lifecycle-purge")
        self.assertEqual(scenario.severity, "high")
        self.assertEqual(scenario.service, "object-storage")
        self.assertEqual(scenario.ack_delay_min, (4,))
        self.assertEqual(scenario.slo_percent, 99.9)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 5, "us-west": 9,
                          "eu-west": 13})
        self.assertEqual(scenario.verify_delay_min_total(), 27)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_unverified_scores_88(self):
        result = simulate(get("object-storage-lifecycle-purge"),
                          DEFAULT_POLICY)
        score = result.score
        # Standard timeouts 5m, 5m, 10m: the primary acks 4m
        # after being paged, inside its 5m window.
        self.assertEqual(score.time_to_ack_min, 4)
        self.assertEqual(score.time_to_mitigate_min, 39)
        self.assertEqual(score.time_to_resolve_min, 54)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.verify_delay_min, 0)
        # 100 - 0 (no escalation) - 0 (4m to ack inside the 5m
        # grace) - 12 (39m to mitigate past the 15m grace,
        # halved) = 88.
        self.assertEqual(score.points, 88)
        # Downtime 39m against a 99.9% budget of 43.2m.
        self.assertEqual(score.downtime_min, 39)
        self.assertEqual(score.error_budget_burn_pct, 90.3)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual([step.outcome for step in chain],
                         ["acked"])
        self.assertEqual([step.paged_at_min for step in chain],
                         [0])
        self.assertEqual(
            [step.impact for step in chain],
            list(get("object-storage-lifecycle-purge").impact_stages[:1]))

    def test_verified_per_region_scores_75(self):
        result = simulate(get("object-storage-lifecycle-purge"),
                          DEFAULT_POLICY,
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(score.verify_delay_min, 27)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 5, "us-west": 9,
                          "eu-west": 13})
        # The primary acks at 4m, so the checks land at 9m,
        # 18m and 31m: the 13m eu-west check is what pushes
        # mitigation to 66m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(9, "us-east"), (18, "us-west"),
             (31, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (5m)",
             "fix confirmed in us-west (9m)",
             "fix confirmed in eu-west (13m)"])
        self.assertEqual(score.time_to_mitigate_min, 66)
        self.assertEqual(score.time_to_resolve_min, 81)
        # 100 - 0 - 0 - 25 (66m to mitigate past the 15m grace,
        # halved) = 75 — nine points below the 84 the 3m-default
        # costs scored.
        self.assertEqual(score.points, 75)
        self.assertEqual(score.downtime_min, 66)
        self.assertEqual(score.error_budget_burn_pct, 152.8)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 5m, us-west 9m, eu-west 13m, +27m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 5, "us-west": 9, "eu-west": 13})

    def test_default_cost_run_scores_84(self):
        default = replace(get("object-storage-lifecycle-purge"),
                          verify_delay_min_by_region={})
        result = simulate(default, DEFAULT_POLICY,
                          purge_verification="per-region")
        # The 3m default in every region: checks at 7m, 10m and
        # 13m for a 9m total, mitigation at 48m.
        self.assertEqual(result.score.verify_delay_min, 9)
        self.assertEqual(
            [(event.t_min, event.actor) for event in
             result.timeline.events if event.kind == "verified"],
            [(7, "us-east"), (10, "us-west"),
             (13, "eu-west")])
        self.assertEqual(result.score.time_to_mitigate_min, 48)
        self.assertEqual(result.score.time_to_resolve_min, 63)
        self.assertEqual(result.score.points, 84)
        self.assertEqual(result.score.error_budget_burn_pct, 111.1)

    def test_what_if_turning_verification_on_costs_thirteen_points(self):
        base = simulate(get("object-storage-lifecycle-purge"),
                        DEFAULT_POLICY)
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 75)
        self.assertEqual(outcome.points_delta, -13)

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("object-storage-lifecycle-purge"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 35\nresolve 15\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("object-storage-lifecycle-purge"),
                       DEFAULT_POLICY,
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 75)
        plain_drill = run_drill(
            get("object-storage-lifecycle-purge"), DEFAULT_POLICY,
            input_stream=io.StringIO(
                "ack 4\nmitigate 35\nresolve 15\n"),
            prompt_stream=io.StringIO())
        plain_run = simulate(get("object-storage-lifecycle-purge"),
                             DEFAULT_POLICY)
        self.assertEqual(plain_drill.to_dict(), plain_run.to_dict())
        self.assertEqual(plain_drill.score.points, 88)

    def test_template_round_trips_object_storage_lifecycle_purge(self):
        data = scenario_to_dict(
            get("object-storage-lifecycle-purge"))
        self.assertEqual(data["ack_delay_min"], [4])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 5, "us-west": 9,
                          "eu-west": 13})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(
                {"scenarios": {"object-storage-lifecycle-purge": data}},
                handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["object-storage-lifecycle-purge"],
                         get("object-storage-lifecycle-purge"))

    def test_shift_runs_object_storage_lifecycle_purge_like_a_run(self):
        # object-storage-lifecycle-purge burns 90.3% of the
        # budget and disk-full another 53.2%, so a shift that
        # schedules it first runs disk-full too and skips
        # latency-spike.
        shift = simulate_shift(
            [get("object-storage-lifecycle-purge"), get("disk-full"),
             get("latency-spike")],
            DEFAULT_POLICY, slo_percent=99.9)
        self.assertEqual(
            [run.score.points for run in shift.runs], [88, 96])
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual(shift.skipped, ["latency-spike"])
        self.assertEqual(shift.total_burn_pct, 143.5)
        # Skipped incidents count as 0 in the shift mean:
        # (88 + 96 + 0) / 3 = 61.3.
        self.assertEqual(shift.shift_points, 61.3)
        verified = simulate_shift(
            [get("object-storage-lifecycle-purge")], DEFAULT_POLICY,
            slo_percent=99.9, purge_verification="per-region")
        self.assertEqual(
            [run.score.points for run in verified.runs], [75])
        self.assertEqual(verified.total_burn_pct, 152.8)

    def test_cli_runs_object_storage_lifecycle_purge(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "object-storage-lifecycle-purge"]), 0)
        self.assertIn("88/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "object-storage-lifecycle-purge",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     27m "
            "(us-east 5m, us-west 9m, eu-west 13m)", out)
        self.assertIn("75/100", out)


class TestKeyRotationScenario(unittest.TestCase):
    """key-rotation: a KMS key rotation breaks saved-card decryption.

    The on-call acks 2m late against the sev1 policy's 3m window, so
    this is the library's first built-in run designed for the sev1
    policy with a late ack by the first level: no miss, no escalation,
    but the late ack keeps only a third of the score, and the chain
    records the first impact stage while the stages spell out the
    token-decryption failure spreading. Verifying the rollback is
    not the same price everywhere: the new key reaches us-east in
    2m, us-west in 4m and eu-west in 8m, so the verified run costs
    14m of checks and scores 27/100 where the default-cost run
    scored 28.
    """

    def test_key_rotation_scenario(self):
        scenario = get("key-rotation")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "payments-tokens")
        self.assertEqual(scenario.ack_delay_min, (5,))
        self.assertEqual(scenario.slo_percent, 99.95)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 2, "us-west": 4, "eu-west": 8})
        self.assertEqual(scenario.verify_delay_min_total(), 14)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_verified_per_region_costs_key_rotation(self):
        result = simulate(get("key-rotation"), get_policy("sev1"),
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(result.score.verify_delay_min, 14)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 2, "us-west": 4, "eu-west": 8})
        # The on-call acks at 5m, so the checks land at 7m, 11m and
        # 19m: the 8m eu-west check is what pushes mitigation to 54m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(7, "us-east"), (11, "us-west"), (19, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (2m)",
             "fix confirmed in us-west (4m)",
             "fix confirmed in eu-west (8m)"])
        self.assertEqual(score.time_to_mitigate_min, 54)
        self.assertEqual(score.time_to_resolve_min, 74)
        # 100 - 19 (54m to mitigate past the 15m grace, halved)
        # = 81, scaled by the 1/3 ack credit: round(81 / 3) = 27 —
        # one point below the 28 the 3m-default costs scored.
        self.assertEqual(score.points, 27)
        self.assertEqual(score.downtime_min, 54)
        self.assertEqual(score.error_budget_burn_pct, 250.0)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 2m, us-west 4m, eu-west 8m, +14m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 2, "us-west": 4, "eu-west": 8})

    def test_what_if_turning_verification_on_costs_two_points(self):
        base = simulate(get("key-rotation"), get_policy("sev1"))
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 27)
        self.assertEqual(outcome.points_delta, -2)

    def test_drill_matches_run_with_per_region_costs(self):
        drill = run_drill(
            get("key-rotation"), get_policy("sev1"),
            input_stream=io.StringIO(
                "ack 5\nmitigate 35\nresolve 20\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("key-rotation"), get_policy("sev1"),
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 27)

    def test_shift_with_per_region_costs(self):
        shift = simulate_shift(
            [get("key-rotation")], DEFAULT_POLICY,
            slo_percent=99.95, purge_verification="per-region")
        self.assertEqual([run.score.points for run in shift.runs], [81])
        self.assertEqual(shift.total_burn_pct, 250.0)

    def test_cli_run_shows_per_region_breakdown(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "key-rotation", "--policy", "sev1",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     14m "
            "(us-east 2m, us-west 4m, eu-west 8m)", out)
        self.assertIn("27/100", out)

    def test_late_ack_on_sev1_keeps_a_third_of_the_score(self):
        result = simulate(get("key-rotation"), get_policy("sev1"))
        score = result.score
        # Sev1 timeouts 3m, 5m, 10m: the on-call acks at 5m, 2m late
        # against the 3m window, with no escalation.
        self.assertEqual(score.time_to_ack_min, 5)
        self.assertEqual(score.time_to_mitigate_min, 40)
        self.assertEqual(score.time_to_resolve_min, 60)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 2)
        self.assertAlmostEqual(score.ack_credit, 1 / 3)
        # 100 - 0 (no escalations) - 0 (5m to ack inside the 5m
        # grace) - 12 (40m to mitigate past the 15m grace, halved)
        # = 88, scaled by the 1/3 ack credit: round(88 / 3) = 29.
        self.assertEqual(score.points, 29)
        # Downtime 40m against a 99.95% budget of 21.6m.
        self.assertEqual(score.downtime_min, 40)
        self.assertEqual(score.error_budget_burn_pct, 185.2)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual(chain[0].outcome, "acked")
        self.assertEqual(chain[0].paged_at_min, 0)
        self.assertEqual(chain[0].acked_at_min, 5)
        self.assertEqual(chain[0].ack_late_min, 2)
        self.assertEqual(
            chain[0].impact,
            "Saved-card checkouts failing: stored tokens cannot be "
            "decrypted, new cards still work")

    def test_late_ack_is_on_time_on_the_standard_policy(self):
        # The same 5m ack is on time against the standard policy's
        # 5m primary timeout, so the full credit is kept there: the
        # lateness is a property of the sev1 policy, not the incident.
        result = simulate(get("key-rotation"), DEFAULT_POLICY)
        score = result.score
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.points, 88)

    def test_debrief_of_late_ack_names_the_lateness(self):
        result = simulate(get("key-rotation"), get_policy("sev1"))
        text = generate_debrief(result).render()
        self.assertIn("ana", text)
        self.assertIn("2m late", text)
        self.assertIn("33% of the score", text)

    def test_template_round_trips_key_rotation(self):
        data = scenario_to_dict(get("key-rotation"))
        self.assertEqual(data["ack_delay_min"], [5])
        self.assertEqual(data["regions"],
                         ["us-east", "us-west", "eu-west"])
        self.assertEqual(data["verify_delay_min_by_region"],
                         {"us-east": 2, "us-west": 4, "eu-west": 8})
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump({"scenarios": {"key-rotation": data}}, handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["key-rotation"], get("key-rotation"))

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("key-rotation"), get_policy("sev1"),
            input_stream=io.StringIO(
                "ack 5\nmitigate 35\nresolve 20\n"),
            prompt_stream=io.StringIO())
        run = simulate(get("key-rotation"), get_policy("sev1"))
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 29)

    def test_cli_runs_key_rotation_sev1(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "key-rotation", "--policy", "sev1"]),
                0)
        out = buf.getvalue()
        self.assertIn("29/100", out)

    def test_cli_runs_key_rotation_sev1_with_hints(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "key-rotation", "--policy", "sev1",
                      "--hints", "3"]), 0)
        out = buf.getvalue()
        self.assertIn("key rotation", out)
        self.assertIn("14/100", out)


class TestRetryStormScenario(unittest.TestCase):
    """retry-storm: a retry storm rate-limits the push provider.

    The primary acks 1m late against the fast policy's 2m window, so
    this is the library's first built-in run exercising a late ack on
    the fast policy: no miss, no escalation, but the late ack keeps
    only half the score, and the chain records the first impact stage
    while the stages spell out the retry flood spreading to
    notifications fully down. Verifying the fix is not the same
    price everywhere: a test push clears in 2m in us-east, 5m in
    us-west and 8m in eu-west, where the provider's European gateway
    is still draining the retry backlog, so the verified run costs
    15m of checks and scores 43/100 where the default-cost run
    scored 44.
    """

    def test_retry_storm_scenario(self):
        scenario = get("retry-storm")
        self.assertEqual(scenario.severity, "critical")
        self.assertEqual(scenario.service, "notifications-push")
        self.assertEqual(scenario.ack_delay_min, (3,))
        self.assertEqual(scenario.slo_percent, 99.95)
        self.assertEqual(scenario.regions,
                         ("us-east", "us-west", "eu-west"))
        self.assertEqual(scenario.verify_delay_min_by_region,
                         {"us-east": 2, "us-west": 5, "eu-west": 8})
        self.assertEqual(scenario.verify_delay_min_total(), 15)
        self.assertEqual(len(scenario.impact_stages), 3)
        self.assertEqual(len(scenario.hints), 3)

    def test_verified_per_region_costs_retry_storm(self):
        result = simulate(get("retry-storm"), get_policy("fast"),
                          purge_verification="per-region")
        score = result.score
        self.assertEqual(result.score.verify_delay_min, 15)
        self.assertEqual(result.verify_delay_min_by_region,
                         {"us-east": 2, "us-west": 5, "eu-west": 8})
        # The primary acks at 3m, so the checks land at 5m, 10m
        # and 18m: the 8m eu-west check is what pushes mitigation
        # to 43m.
        verified = [event for event in result.timeline.events
                    if event.kind == "verified"]
        self.assertEqual(
            [(event.t_min, event.actor) for event in verified],
            [(5, "us-east"), (10, "us-west"), (18, "eu-west")])
        self.assertEqual(
            [event.detail for event in verified],
            ["fix confirmed in us-east (2m)",
             "fix confirmed in us-west (5m)",
             "fix confirmed in eu-west (8m)"])
        self.assertEqual(score.time_to_mitigate_min, 43)
        self.assertEqual(score.time_to_resolve_min, 58)
        # 100 - 0 (3m to ack inside the 5m grace) - 14 (43m to
        # mitigate past the 15m grace, halved) = 86, scaled by the
        # 0.5 late-ack credit: round(86 * 0.5) = 43 — one point
        # below the 44 the 3m-default costs scored.
        self.assertEqual(score.points, 43)
        self.assertEqual(score.downtime_min, 43)
        self.assertEqual(score.error_budget_burn_pct, 199.1)
        debrief = generate_debrief(result)
        self.assertIn(
            "Purge verification: per-region "
            "(us-east 2m, us-west 5m, eu-west 8m, +15m)",
            debrief.render())
        self.assertEqual(
            debrief.to_dict()["summary"]["verify_delay_min_by_region"],
            {"us-east": 2, "us-west": 5, "eu-west": 8})

    def test_what_if_turning_verification_on_costs_four_points(self):
        base = simulate(get("retry-storm"), get_policy("fast"))
        outcome = what_if(base, purge_verification="per-region")
        self.assertEqual(outcome.replayed.score.points, 43)
        self.assertEqual(outcome.points_delta, -4)

    def test_drill_matches_run_with_per_region_costs(self):
        drill = run_drill(
            get("retry-storm"), get_policy("fast"),
            input_stream=io.StringIO(
                "ack 3\nmitigate 25\nresolve 15\n"),
            prompt_stream=io.StringIO(),
            purge_verification="per-region")
        run = simulate(get("retry-storm"), get_policy("fast"),
                       purge_verification="per-region")
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 43)

    def test_shift_with_per_region_costs(self):
        shift = simulate_shift(
            [get("retry-storm")], DEFAULT_POLICY,
            slo_percent=99.95, purge_verification="per-region")
        self.assertEqual([run.score.points for run in shift.runs], [86])
        self.assertEqual(shift.total_burn_pct, 199.1)

    def test_cli_run_shows_per_region_breakdown(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main([
                "run", "retry-storm", "--policy", "fast",
                "--verify-purge", "per-region"]), 0)
        out = buf.getvalue()
        self.assertIn(
            "verify delay:     15m "
            "(us-east 2m, us-west 5m, eu-west 8m)", out)
        self.assertIn("43/100", out)

    def test_late_ack_on_fast_keeps_half_the_score(self):
        result = simulate(get("retry-storm"), get_policy("fast"))
        score = result.score
        # Fast timeouts 2m, 2m, 5m: the primary acks at 3m, 1m late
        # against the 2m window, with no escalation.
        self.assertEqual(score.time_to_ack_min, 3)
        self.assertEqual(score.time_to_mitigate_min, 28)
        self.assertEqual(score.time_to_resolve_min, 43)
        self.assertTrue(score.resolved)
        self.assertEqual(score.escalations, 0)
        self.assertEqual(score.ack_late_min, 1)
        self.assertAlmostEqual(score.ack_credit, 0.5)
        # 100 - 0 (no escalations) - 0 (3m to ack inside the 5m
        # grace) - 6 (28m to mitigate past the 15m grace, halved)
        # = 94, scaled by the 1/2 ack credit: round(94 / 2) = 47.
        self.assertEqual(score.points, 47)
        # Downtime 28m against a 99.95% budget of 21.6m.
        self.assertEqual(score.downtime_min, 28)
        self.assertEqual(score.error_budget_burn_pct, 129.6)
        chain = result.escalation_chain
        self.assertEqual(len(chain), 1)
        self.assertEqual(chain[0].outcome, "acked")
        self.assertEqual(chain[0].paged_at_min, 0)
        self.assertEqual(chain[0].acked_at_min, 3)
        self.assertEqual(chain[0].ack_late_min, 1)
        self.assertEqual(
            chain[0].impact,
            "Retries flooding the provider: delivery attempts spiking, "
            "push latency climbing")

    def test_late_ack_is_on_time_on_the_standard_policy(self):
        # The same 3m ack is on time against the standard policy's
        # 5m primary timeout, so the full credit is kept there: the
        # lateness is a property of the fast policy, not the incident.
        result = simulate(get("retry-storm"), DEFAULT_POLICY)
        score = result.score
        self.assertEqual(score.ack_late_min, 0)
        self.assertAlmostEqual(score.ack_credit, 1.0)
        self.assertEqual(score.points, 94)

    def test_debrief_of_late_ack_names_the_lateness(self):
        result = simulate(get("retry-storm"), get_policy("fast"))
        text = generate_debrief(result).render()
        self.assertIn("ana", text)
        self.assertIn("1m late", text)
        self.assertIn("50% of the score", text)

    def test_template_round_trips_retry_storm(self):
        data = scenario_to_dict(get("retry-storm"))
        self.assertEqual(data["ack_delay_min"], [3])
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump({"scenarios": {"retry-storm": data}}, handle)
        loaded = load_scenario_file(handle.name)
        self.assertEqual(loaded["retry-storm"], get("retry-storm"))

    def test_drill_matches_run_for_same_decisions(self):
        drill = run_drill(
            get("retry-storm"), get_policy("fast"),
            input_stream=io.StringIO(
                "ack 3\nmitigate 25\nresolve 15\n"),
            prompt_stream=io.StringIO())
        run = simulate(get("retry-storm"), get_policy("fast"))
        self.assertEqual(drill.to_dict(), run.to_dict())
        self.assertEqual(drill.score.points, 47)

    def test_cli_runs_retry_storm_fast(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "retry-storm", "--policy", "fast"]),
                0)
        out = buf.getvalue()
        self.assertIn("47/100", out)

    def test_cli_runs_retry_storm_fast_with_hints(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["run", "retry-storm", "--policy", "fast",
                      "--hints", "3"]), 0)
        out = buf.getvalue()
        self.assertIn("retry loop", out)
        self.assertIn("32/100", out)


class TestErrorBudgetBurn(unittest.TestCase):
    def _write_scenario_file(self, data):
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(data, handle)
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def test_error_budget_minutes(self):
        # A 30-day month has 43,200 minutes; the budget is the allowed
        # share of it: 99.9% allows 43.2m, 99.99% allows 4.32m.
        self.assertAlmostEqual(error_budget_minutes(99.9), 43.2)
        self.assertAlmostEqual(error_budget_minutes(99.99), 4.32)
        self.assertAlmostEqual(error_budget_minutes(99.5), 216.0)

    def test_error_budget_burn_pct(self):
        self.assertEqual(error_budget_burn_pct(99.9, 43.2), 100.0)
        self.assertEqual(error_budget_burn_pct(99.9, 50), 115.7)
        self.assertIsNone(error_budget_burn_pct(None, 50))
        self.assertIsNone(error_budget_burn_pct(99.9, None))

    def test_every_builtin_scenario_has_an_slo(self):
        for name in list_scenarios():
            slo = get(name).slo_percent
            self.assertIsInstance(slo, float, name)
            self.assertTrue(90 <= slo < 100, name)

    def test_disk_full_burn(self):
        # disk-full: ack 3m, mitigate 23m, so 23m of downtime against
        # a 99.9% SLO (43.2m budget) burns 53.2%.
        result = simulate(get("disk-full"), DEFAULT_POLICY)
        self.assertEqual(result.score.slo_percent, 99.9)
        self.assertEqual(result.score.downtime_min, 23)
        self.assertEqual(result.score.error_budget_burn_pct, 53.2)

    def test_payments_outage_burns_over_the_full_budget(self):
        # SEV-1 on the sev1 policy: ack 12m, mitigate 62m, so 62m of
        # downtime against a 99.9% SLO burns 143.5% — one incident
        # spends the whole month's budget.
        result = simulate(get("payments-outage"), get_policy("sev1"))
        self.assertEqual(result.score.downtime_min, 62)
        self.assertEqual(result.score.error_budget_burn_pct, 143.5)

    def test_scenario_without_slo_reports_no_burn(self):
        scenario = Scenario(
            name="ghost", service="svc", title="ghost", severity="high",
            description="", ack_delay_min=(2, None, None),
            mitigate_delay_min=10, resolve_delay_min=10,
        )
        result = simulate(scenario, DEFAULT_POLICY)
        self.assertIsNone(result.score.slo_percent)
        self.assertEqual(result.score.downtime_min, 12)
        self.assertIsNone(result.score.error_budget_burn_pct)

    def test_unacked_run_has_no_downtime_or_burn(self):
        scenario = Scenario(
            name="ghost", service="svc", title="ghost", severity="high",
            description="", ack_delay_min=(None, None, None),
            mitigate_delay_min=10, resolve_delay_min=10,
        )
        result = simulate(scenario, DEFAULT_POLICY)
        self.assertIsNone(result.score.downtime_min)
        self.assertIsNone(result.score.error_budget_burn_pct)

    def test_scenario_file_validates_slo(self):
        base = scenario_to_dict(get("disk-full"))
        for bad in (100, 89.9, "99.9", True, [99.9]):
            data = dict(base, slo_percent=bad)
            with self.assertRaises(ValueError, msg=repr(bad)):
                load_scenario_file(self._write_scenario_file(
                    {"scenarios": {"bad": data}}))
        # A valid SLO loads, and a missing one means no SLO.
        data = dict(base, slo_percent=99.95)
        loaded = load_scenario_file(self._write_scenario_file(
            {"scenarios": {"ok": data}}))
        self.assertEqual(loaded["ok"].slo_percent, 99.95)
        data = dict(base)
        del data["slo_percent"]
        loaded = load_scenario_file(self._write_scenario_file(
            {"scenarios": {"ok": data}}))
        self.assertIsNone(loaded["ok"].slo_percent)

    def test_template_round_trips_slo(self):
        data = scenario_to_dict(get("disk-full"))
        self.assertEqual(data["slo_percent"], 99.9)
        loaded = load_scenario_file(self._write_scenario_file(
            {"scenarios": {"disk-full": data}}))
        self.assertEqual(loaded["disk-full"].slo_percent, 99.9)

    def test_replay_round_trips_burn(self):
        result = simulate(get("disk-full"), DEFAULT_POLICY)
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(result.to_dict(), handle)
        self.addCleanup(os.unlink, handle.name)
        loaded = load_result(handle.name)
        self.assertEqual(loaded.score.slo_percent, 99.9)
        self.assertEqual(loaded.score.downtime_min, 23)
        self.assertEqual(loaded.score.error_budget_burn_pct, 53.2)

    def test_replay_of_old_run_has_no_burn_fields(self):
        data = simulate(get("disk-full"), DEFAULT_POLICY).to_dict()
        for key in ("slo_percent", "downtime_min",
                    "error_budget_burn_pct"):
            del data["score"][key]
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump(data, handle)
        self.addCleanup(os.unlink, handle.name)
        loaded = load_result(handle.name)
        self.assertIsNone(loaded.score.slo_percent)
        self.assertIsNone(loaded.score.downtime_min)
        self.assertIsNone(loaded.score.error_budget_burn_pct)

    def test_run_prints_downtime_and_burn(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["run", "disk-full"]), 0)
        out = buf.getvalue()
        self.assertIn("downtime:         23m", out)
        self.assertIn("error budget:     burned 53.2% of the monthly "
                      "budget (SLO 99.9%)", out)

    def test_debrief_flags_burn_over_100_only(self):
        over = generate_debrief(
            simulate(get("payments-outage"), get_policy("sev1")))
        self.assertTrue(any("error budget" in item
                            for item in over.went_badly))
        self.assertTrue(any("error budget" in item["action"]
                            for item in over.action_items))
        self.assertIn("143.5%", over.render())
        # disk-full burns 53.2%: the budget held, so no finding.
        under = generate_debrief(simulate(get("disk-full"),
                                          DEFAULT_POLICY))
        self.assertFalse(any("error budget" in item
                             for item in under.went_badly))
        self.assertIn("53.2%", under.render())

    def test_compare_shows_burn_delta(self):
        a = simulate(get("disk-full"), DEFAULT_POLICY)
        b = simulate(get("latency-spike"), DEFAULT_POLICY)
        comparison = compare_results(a, b)
        rows = {row["metric"]: row for row in comparison.score_rows}
        self.assertEqual(rows["error_budget_burn_pct"]["a"], 53.2)
        self.assertEqual(rows["error_budget_burn_pct"]["b"], 203.7)
        self.assertAlmostEqual(
            rows["error_budget_burn_pct"]["delta"], 150.5)
        self.assertIn("error budget burn", comparison.render())
        self.assertIn("203.7%", comparison.render())

    def test_stats_mean_burn(self):
        runs = [simulate(get("disk-full"), DEFAULT_POLICY),
                simulate(get("latency-spike"), DEFAULT_POLICY)]
        stats = aggregate_stats(runs)
        self.assertAlmostEqual(
            stats.mean_error_budget_burn_pct, (53.2 + 203.7) / 2)
        self.assertEqual(stats.to_dict()["mean_error_budget_burn_pct"],
                         stats.mean_error_budget_burn_pct)
        self.assertIn("error budget burn",
                      stats.render())

    def test_drill_records_burn(self):
        drill = run_drill(
            get("disk-full"), DEFAULT_POLICY,
            input_stream=io.StringIO("ack 3\nmitigate 20\nresolve 12\n"),
            prompt_stream=io.StringIO())
        self.assertEqual(drill.score.downtime_min, 23)
        self.assertEqual(drill.score.error_budget_burn_pct, 53.2)

    def test_drill_abandoned_after_mitigate_still_reports_burn(self):
        drill = run_drill(
            get("disk-full"), DEFAULT_POLICY,
            input_stream=io.StringIO("ack 3\nmitigate 20\nquit\n"),
            prompt_stream=io.StringIO())
        self.assertFalse(drill.score.resolved)
        self.assertEqual(drill.score.downtime_min, 23)
        self.assertEqual(drill.score.error_budget_burn_pct, 53.2)

    def test_what_if_keeps_slo_and_recomputes_burn(self):
        # latency-spike: ack 9m, downtime 44m, burn 203.7% on a 99.95%
        # SLO. A 10m ack timeout waits out the primary's miss longer,
        # so the ack lands at 14m and the burn grows.
        original = simulate(get("latency-spike"), DEFAULT_POLICY)
        outcome = what_if(original, ack_timeout=10)
        self.assertEqual(outcome.replayed.score.slo_percent, 99.95)
        self.assertEqual(outcome.replayed.score.downtime_min, 49)
        self.assertEqual(outcome.replayed.score.error_budget_burn_pct,
                         226.9)
        self.assertIn("226.9%", outcome.render())

    def test_batch_runs_carry_burn(self):
        batch = simulate_batch(get("disk-full"), DEFAULT_POLICY,
                               seeds=[1, 2])
        for run in batch.runs:
            self.assertEqual(run.score.slo_percent, 99.9)
            self.assertIsNotNone(run.score.error_budget_burn_pct)


class TestHtmlPostmortem(unittest.TestCase):
    def _save_run(self, result):
        path = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with path:
            json.dump(result.to_dict(), path)
        self.addCleanup(os.unlink, path.name)
        return path.name

    def _postmortem_html(self, path, *extra_args):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["postmortem", path, *extra_args]), 0)
        return buf.getvalue()

    def test_html_contains_key_facts(self):
        result = simulate(get("disk-full"), DEFAULT_POLICY)
        html_text = render_postmortem_html(result)
        self.assertIn("<!DOCTYPE html>", html_text)
        self.assertIn("Disk 97% full on payments-db", html_text)
        self.assertIn("payments-db", html_text)
        self.assertIn("96/100 (grade A)", html_text)
        self.assertIn("ana", html_text)
        self.assertIn("acked", html_text)
        self.assertIn("Time-to-ack", html_text)
        self.assertIn("3m", html_text)
        self.assertIn("Error budget", html_text)
        self.assertIn("53.2%", html_text)
        # Self-contained: inline CSS, no scripts, no external resources.
        self.assertIn("<style>", html_text)
        self.assertNotIn("<script", html_text)
        self.assertNotIn("http://", html_text)
        self.assertNotIn("https://", html_text)

    def test_html_lists_hints_used_with_cost(self):
        result = simulate(get("disk-full"), DEFAULT_POLICY, hints=1)
        html_text = render_postmortem_html(result)
        self.assertIn("Check WAL archiving", html_text)
        self.assertIn("Total hint cost: 5 points", html_text)

    def test_html_without_hints_says_none_used(self):
        result = simulate(get("disk-full"), DEFAULT_POLICY)
        self.assertIn("No hints used.",
                      render_postmortem_html(result))

    def test_html_shows_responder_timings_from_chain(self):
        result = simulate(get("payments-outage"), get_policy("sev1"))
        html_text = render_postmortem_html(result)
        self.assertIn("Responder timings", html_text)
        self.assertIn("on-call", html_text)
        self.assertIn("incident commander", html_text)
        self.assertIn("missed", html_text)
        self.assertIn("Checkout down: all payments failing", html_text)
        self.assertIn("no ack within 3m", html_text)

    def test_html_marks_unacked_run(self):
        scenario = Scenario(
            name="ghost", service="svc", title="ghost", severity="high",
            description="", ack_delay_min=(None, None, None),
            mitigate_delay_min=10, resolve_delay_min=10,
        )
        html_text = render_postmortem_html(simulate(scenario,
                                                    DEFAULT_POLICY))
        self.assertIn("nobody acked", html_text)
        self.assertIn("0/100 (grade D)", html_text)

    def test_html_escapes_scenario_markup(self):
        scenario = Scenario(
            name="xss", service="svc",
            title="Title with <b>bold</b> markup", severity="low",
            description="Detail with <script>alert(1)</script> inside.",
            ack_delay_min=(2, None, None),
            mitigate_delay_min=1, resolve_delay_min=1,
            hints=("Hint with <img src=x onerror=alert(1)> in it.",),
        )
        html_text = render_postmortem_html(
            simulate(scenario, DEFAULT_POLICY, hints=1))
        self.assertIn("&lt;b&gt;bold&lt;/b&gt;", html_text)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_text)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", html_text)
        self.assertNotIn("<b>bold</b>", html_text)
        self.assertNotIn("<script>alert(1)</script>", html_text)
        self.assertNotIn("<img src=x", html_text)

    def test_cli_prints_html_and_out_writes_file(self):
        path = self._save_run(simulate(get("disk-full"), DEFAULT_POLICY))
        html_text = self._postmortem_html(path)
        self.assertIn("Disk 97% full on payments-db", html_text)
        out_path = tempfile.NamedTemporaryFile(
            suffix=".html", delete=False)
        out_path.close()
        self.addCleanup(os.unlink, out_path.name)
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["postmortem", path, "--out", out_path.name]), 0)
        self.assertIn("wrote postmortem", buf.getvalue())
        with open(out_path.name, encoding="utf-8") as handle:
            # print() adds one trailing newline to the stdout version.
            self.assertEqual(handle.read(), html_text.rstrip("\n") + "\n")

    def test_cli_what_if_file_carries_provenance(self):
        run_path = self._save_run(
            simulate(get("disk-full"), get_policy("fast")))
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["what-if", run_path, "--ack-timeout", "5",
                      "--json"]), 0)
        whatif_path = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with whatif_path:
            whatif_path.write(buf.getvalue())
        self.addCleanup(os.unlink, whatif_path.name)
        html_text = self._postmortem_html(whatif_path.name)
        self.assertIn("What-if replay", html_text)
        self.assertIn("ack timeout: every level 5m", html_text)
        self.assertIn("+48 points", html_text)
        self.assertIn("base run scored 48/100", html_text)

    def test_cli_missing_or_bad_file_fails(self):
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(main(["postmortem", "/no/such/run.json"]), 2)
        bad = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with bad:
            bad.write("{not json")
        self.addCleanup(os.unlink, bad.name)
        with redirect_stderr(err):
            self.assertEqual(main(["postmortem", bad.name]), 2)


class TestPdfPostmortem(unittest.TestCase):
    def _save_run(self, result):
        path = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with path:
            json.dump(result.to_dict(), path)
        self.addCleanup(os.unlink, path.name)
        return path.name

    def _pdf_text(self, data: bytes) -> str:
        """The readable text of a PDF: the literal strings of its
        uncompressed content streams, with PDF escapes undone,
        joined in order. This is how the tests read the PDF back."""
        raw = data.decode("latin-1")
        parts = []
        for match in re.finditer(r"\((?:\\.|[^\\()])*\)", raw):
            literal = match.group(0)[1:-1]
            parts.append(literal.replace("\\\\", "\\")
                                .replace("\\(", "(")
                                .replace("\\)", ")"))
        return "\n".join(parts)

    def _pdf_page_count(self, data: bytes) -> int:
        """Count page objects: \"/Type /Page\" that is not \"/Pages\"."""
        return len(re.findall(rb"/Type /Page(?![a-zA-Z])", data))

    def test_pdf_contains_key_facts(self):
        result = simulate(get("disk-full"), DEFAULT_POLICY)
        data = render_postmortem_pdf(result)
        self.assertTrue(data.startswith(b"%PDF-1.4\n"))
        self.assertTrue(data.rstrip().endswith(b"%%EOF"))
        # Two pages now: disk-full carries regions, so the
        # postmortem adds the per-region verification finding and
        # action item.
        self.assertEqual(self._pdf_page_count(data), 2)
        text = self._pdf_text(data)
        self.assertIn("Postmortem: Disk 97% full on payments-db", text)
        self.assertIn("payments-db", text)
        self.assertIn("96/100 (grade A)", text)
        self.assertIn("ana", text)
        self.assertIn("acked", text)
        self.assertIn("Time-to-ack", text)
        self.assertIn("3m", text)
        self.assertIn("Error budget", text)
        self.assertIn("53.2%", text)
        self.assertIn("Generated by incident-lab 0.121.0", text)
        self.assertIn("Page 1 of 2", text)

    def test_pdf_lists_hints_used_with_cost(self):
        result = simulate(get("disk-full"), DEFAULT_POLICY, hints=1)
        text = self._pdf_text(render_postmortem_pdf(result))
        self.assertIn("Check WAL archiving", text)
        self.assertIn("Total hint cost: 5 points", text)

    def test_pdf_without_hints_says_none_used(self):
        result = simulate(get("disk-full"), DEFAULT_POLICY)
        self.assertIn("No hints used.",
                      self._pdf_text(render_postmortem_pdf(result)))

    def test_pdf_shows_responder_timings_from_chain(self):
        result = simulate(get("payments-outage"), get_policy("sev1"))
        text = self._pdf_text(render_postmortem_pdf(result))
        self.assertIn("Responder timings", text)
        self.assertIn("on-call", text)
        self.assertIn("incident commander", text)
        self.assertIn("missed", text)
        self.assertIn("Checkout down", text)
        self.assertIn("missed after 3m", text)

    def test_pdf_marks_unacked_run(self):
        scenario = Scenario(
            name="ghost", service="svc", title="ghost", severity="high",
            description="", ack_delay_min=(None, None, None),
            mitigate_delay_min=10, resolve_delay_min=10,
        )
        text = self._pdf_text(render_postmortem_pdf(
            simulate(scenario, DEFAULT_POLICY)))
        self.assertIn("nobody acked", text)
        self.assertIn("0/100 (grade D)", text)

    def test_pdf_escapes_parens_backslash_and_non_ascii(self):
        scenario = Scenario(
            name="pdf-esc", service="svc",
            title="Title (with parens) and a \\ backslash",
            severity="low",
            description="Detail \u2014 with an em dash \u2014 and "
                        "a caf\u00e9 note.",
            ack_delay_min=(2, None, None),
            mitigate_delay_min=1, resolve_delay_min=1,
            hints=("Hint (with parens) in it.",),
        )
        data = render_postmortem_pdf(
            simulate(scenario, DEFAULT_POLICY, hints=1))
        # The raw bytes carry the parens escaped, so the string never
        # breaks the PDF syntax.
        self.assertIn(b"\\(with parens\\)", data)
        self.assertIn(b"\\\\ backslash", data)
        text = self._pdf_text(data)
        self.assertIn("Title (with parens) and a \\ backslash", text)
        self.assertIn("Hint (with parens) in it.", text)
        # The em dash folds to a plain hyphen; latin-1 text survives.
        self.assertIn("Detail - with an em dash - and a caf\u00e9 note.",
                      text)

    def test_pdf_spans_multiple_pages(self):
        scenario = Scenario(
            name="long", service="svc", title="long incident",
            severity="low",
            description="Detail. " * 800,
            ack_delay_min=(2, None, None),
            mitigate_delay_min=1, resolve_delay_min=1,
        )
        data = render_postmortem_pdf(
            simulate(scenario, DEFAULT_POLICY))
        pages = self._pdf_page_count(data)
        self.assertGreaterEqual(pages, 2)
        text = self._pdf_text(data)
        self.assertIn("Postmortem: long incident", text)
        self.assertIn(f"Page 2 of {pages}", text)
        self.assertIn(f"Page {pages} of {pages}", text)
        self.assertIn("100/100 (grade A)", text)

    def test_pdf_what_if_carries_provenance(self):
        run_path = self._save_run(
            simulate(get("disk-full"), get_policy("fast")))
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["what-if", run_path, "--ack-timeout", "5",
                      "--json"]), 0)
        whatif_path = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with whatif_path:
            whatif_path.write(buf.getvalue())
        self.addCleanup(os.unlink, whatif_path.name)
        loaded = load_saved(whatif_path.name)
        text = self._pdf_text(render_postmortem_pdf(
            loaded.result, what_if=loaded.what_if))
        self.assertIn("What-if replay", text)
        self.assertIn("ack timeout: every level 5m", text)
        self.assertIn("+48 points", text)
        self.assertIn("base run scored 48/100", text)

    def test_cli_pdf_writes_file_and_requires_out(self):
        path = self._save_run(simulate(get("disk-full"), DEFAULT_POLICY))
        out_path = tempfile.NamedTemporaryFile(
            suffix=".pdf", delete=False)
        out_path.close()
        self.addCleanup(os.unlink, out_path.name)
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["postmortem", path, "--format", "pdf",
                      "--out", out_path.name]), 0)
        self.assertIn("wrote PDF postmortem", buf.getvalue())
        with open(out_path.name, "rb") as handle:
            data = handle.read()
        self.assertTrue(data.startswith(b"%PDF-"))
        # Two pages now: disk-full carries regions, so the
        # postmortem adds the per-region verification finding and
        # action item.
        self.assertEqual(self._pdf_page_count(data), 2)
        self.assertIn("Disk 97% full on payments-db",
                      self._pdf_text(data))

    def test_cli_pdf_without_out_fails(self):
        path = self._save_run(simulate(get("disk-full"), DEFAULT_POLICY))
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(
                main(["postmortem", path, "--format", "pdf"]), 2)
        self.assertIn("needs --out", err.getvalue())

    def test_cli_pdf_unknown_format_fails(self):
        path = self._save_run(simulate(get("disk-full"), DEFAULT_POLICY))
        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit):
            main(["postmortem", path, "--format", "docx"])

    def test_cli_pdf_missing_or_bad_file_fails(self):
        err = io.StringIO()
        out_path = tempfile.NamedTemporaryFile(
            suffix=".pdf", delete=False)
        out_path.close()
        self.addCleanup(os.unlink, out_path.name)
        with redirect_stderr(err):
            self.assertEqual(
                main(["postmortem", "/no/such/run.json", "--format",
                      "pdf", "--out", out_path.name]), 2)
        # Nothing was written to the output path.
        self.assertEqual(os.path.getsize(out_path.name), 0)


class TestBundle(unittest.TestCase):
    def _save_run(self, result):
        path = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with path:
            json.dump(result.to_dict(), path)
        self.addCleanup(os.unlink, path.name)
        return path.name

    def _save_whatif(self, run_path):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["what-if", run_path, "--ack-timeout", "5",
                      "--json"]), 0)
        path = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with path:
            path.write(buf.getvalue())
        self.addCleanup(os.unlink, path.name)
        return path.name

    def _bundle_path(self):
        path = tempfile.NamedTemporaryFile(
            suffix=".zip", delete=False)
        path.close()
        os.unlink(path.name)
        self.addCleanup(
            lambda: os.path.exists(path.name) and os.unlink(path.name))
        return path.name

    def _tamper(self, bundle_path, member, new_data):
        """Rewrite a bundle with one member's bytes replaced."""
        with zipfile.ZipFile(bundle_path) as bundle:
            members = {name: bundle.read(name)
                       for name in bundle.namelist()}
        members[member] = new_data
        tampered = tempfile.NamedTemporaryFile(
            suffix=".zip", delete=False)
        tampered.close()
        self.addCleanup(os.unlink, tampered.name)
        with zipfile.ZipFile(tampered.name, "w",
                             compression=zipfile.ZIP_DEFLATED) as bundle:
            for name, data in members.items():
                bundle.writestr(name, data)
        return tampered.name

    def test_bundle_contains_run_html_and_manifest(self):
        run_path = self._save_run(
            simulate(get("disk-full"), DEFAULT_POLICY))
        out = self._bundle_path()
        manifest = create_bundle(run_path, out)
        self.assertEqual(manifest["format"], "incident-lab-bundle")
        self.assertEqual(manifest["format_version"], 1)
        self.assertEqual(manifest["generator"],
                         "incident-lab 0.121.0")
        self.assertEqual(manifest["incident"]["id"], "disk-full")
        self.assertEqual(manifest["score"]["points"], 96)
        self.assertEqual(manifest["score"]["grade"], "A")
        self.assertIsNone(manifest["what_if"])
        with zipfile.ZipFile(out) as bundle:
            self.assertEqual(sorted(bundle.namelist()),
                             ["manifest.json", "postmortem.html",
                              "run.json"])
            # The stored run is the saved file verbatim.
            with open(run_path, "rb") as handle:
                self.assertEqual(bundle.read("run.json"),
                                 handle.read())
            html_text = bundle.read("postmortem.html").decode("utf-8")
            self.assertIn("<!DOCTYPE html>", html_text)
            self.assertIn("Disk 97% full on payments-db", html_text)
            self.assertIn("96/100 (grade A)", html_text)
            stored_manifest = json.loads(
                bundle.read("manifest.json").decode("utf-8"))
            self.assertEqual(stored_manifest, manifest)

    def test_bundled_run_reimports(self):
        run_path = self._save_run(
            simulate(get("disk-full"), DEFAULT_POLICY))
        out = self._bundle_path()
        create_bundle(run_path, out)
        with zipfile.ZipFile(out) as bundle:
            data = bundle.read("run.json")
        extracted = tempfile.NamedTemporaryFile(
            mode="wb", suffix=".json", delete=False)
        with extracted:
            extracted.write(data)
        self.addCleanup(os.unlink, extracted.name)
        self.assertEqual(load_result(extracted.name).score.points, 96)

    def test_bundle_what_if_carries_base_run_and_provenance(self):
        run_path = self._save_run(
            simulate(get("disk-full"), get_policy("fast")))
        whatif_path = self._save_whatif(run_path)
        out = self._bundle_path()
        manifest = create_bundle(whatif_path, out)
        self.assertIsNotNone(manifest["what_if"])
        self.assertEqual(manifest["what_if"]["points_delta"], 48)
        self.assertEqual(manifest["what_if"]["base_points"], 48)
        self.assertIn("ack timeout: every level 5m",
                      manifest["what_if"]["overrides"])
        with zipfile.ZipFile(out) as bundle:
            self.assertEqual(sorted(bundle.namelist()),
                             ["base-run.json", "manifest.json",
                              "postmortem.html", "run.json"])
            replayed = json.loads(
                bundle.read("run.json").decode("utf-8"))
            base = json.loads(
                bundle.read("base-run.json").decode("utf-8"))
            self.assertEqual(replayed["score"]["points"], 96)
            self.assertEqual(base["score"]["points"], 48)
            html_text = bundle.read("postmortem.html").decode("utf-8")
            self.assertIn("What-if replay", html_text)

    def test_validation_catches_tampered_run(self):
        run_path = self._save_run(
            simulate(get("disk-full"), DEFAULT_POLICY))
        out = self._bundle_path()
        create_bundle(run_path, out)
        with zipfile.ZipFile(out) as bundle:
            run_data = json.loads(bundle.read("run.json").decode("utf-8"))
        run_data["score"]["points"] = 100
        tampered = self._tamper(
            out, "run.json",
            (json.dumps(run_data, indent=2) + "\n").encode("utf-8"))
        with self.assertRaises(ValueError):
            validate_bundle(tampered)

    def test_validation_catches_missing_member(self):
        run_path = self._save_run(
            simulate(get("disk-full"), DEFAULT_POLICY))
        out = self._bundle_path()
        create_bundle(run_path, out)
        with zipfile.ZipFile(out) as bundle:
            members = {name: bundle.read(name)
                       for name in bundle.namelist()
                       if name != "postmortem.html"}
        trimmed = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
        trimmed.close()
        self.addCleanup(os.unlink, trimmed.name)
        with zipfile.ZipFile(trimmed.name, "w",
                             compression=zipfile.ZIP_DEFLATED) as bundle:
            for name, data in members.items():
                bundle.writestr(name, data)
        with self.assertRaises(ValueError):
            validate_bundle(trimmed)

    def test_validation_rejects_non_bundle_zip(self):
        path = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
        path.close()
        self.addCleanup(os.unlink, path.name)
        with zipfile.ZipFile(path.name, "w") as bundle:
            bundle.writestr("hello.txt", "hello")
        with self.assertRaises(ValueError):
            validate_bundle(path.name)

    def test_create_bundle_rejects_invalid_run_and_leaves_no_file(self):
        bad = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with bad:
            bad.write('{"not": "a run"}')
        self.addCleanup(os.unlink, bad.name)
        out = self._bundle_path()
        with self.assertRaises(ValueError):
            create_bundle(bad.name, out)
        self.assertFalse(os.path.exists(out))

    def test_default_bundle_path(self):
        self.assertEqual(default_bundle_path("/tmp/latency-spike.json"),
                         "latency-spike-bundle.zip")
        self.assertEqual(default_bundle_path("disk-full.json"),
                         "disk-full-bundle.zip")

    def test_cli_bundle_and_check(self):
        run_path = self._save_run(
            simulate(get("disk-full"), DEFAULT_POLICY))
        out = self._bundle_path()
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["bundle", run_path, "--out", out]), 0)
        self.assertIn("wrote bundle", buf.getvalue())
        self.assertIn("Disk 97% full on payments-db", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["bundle", "--check", out]), 0)
        self.assertIn("bundle OK", buf.getvalue())
        self.assertIn("96/100 (grade A)", buf.getvalue())

    def test_cli_bundle_missing_or_bad_file_fails(self):
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(main(["bundle", "/no/such/run.json"]), 2)
        bad = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with bad:
            bad.write("{not json")
        self.addCleanup(os.unlink, bad.name)
        with redirect_stderr(err):
            self.assertEqual(main(["bundle", bad.name]), 2)

    def test_cli_check_tampered_bundle_fails(self):
        run_path = self._save_run(
            simulate(get("disk-full"), DEFAULT_POLICY))
        out = self._bundle_path()
        create_bundle(run_path, out)
        with zipfile.ZipFile(out) as bundle:
            run_data = json.loads(bundle.read("run.json").decode("utf-8"))
        run_data["score"]["points"] = 100
        tampered = self._tamper(
            out, "run.json",
            (json.dumps(run_data, indent=2) + "\n").encode("utf-8"))
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(main(["bundle", "--check", tampered]), 2)
        self.assertIn("invalid bundle", err.getvalue())
class TestShift(unittest.TestCase):
    def _save_shift(self, shift):
        path = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with path:
            json.dump(shift.to_dict(), path)
        self.addCleanup(os.unlink, path.name)
        return path.name

    def _save_run(self, result):
        path = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with path:
            json.dump(result.to_dict(), path)
        self.addCleanup(os.unlink, path.name)
        return path.name

    def test_burn_accumulates_across_incidents(self):
        # disk-full: 23m downtime, latency-spike: 44m. Against a
        # 99.5% SLO (216m monthly budget) that is 10.6% then 20.4%,
        # 31.0% in total, and the budget holds.
        shift = simulate_shift(
            [get("disk-full"), get("latency-spike")], DEFAULT_POLICY,
            slo_percent=99.5)
        self.assertEqual(shift.slo_percent, 99.5)
        self.assertEqual(shift.budget_minutes, 216.0)
        self.assertFalse(shift.budget_exhausted)
        self.assertEqual(shift.skipped, [])
        self.assertEqual(shift.total_burn_pct, 31.0)
        self.assertEqual(shift.shift_points, 81.5)
        self.assertEqual(
            [(entry["scenario"], entry["points"],
              entry["downtime_min"], entry["burn_pct"],
              entry["cumulative_burn_pct"])
             for entry in shift.incidents],
            [("disk-full", 96, 23, 10.6, 10.6),
             ("latency-spike", 67, 44, 20.4, 31.0)])
        # Each incident is still an ordinary run: same points as
        # `run` would give it on its own.
        self.assertEqual(
            [run.score.points for run in shift.runs], [96, 67])
        self.assertEqual(
            [run.incident.id for run in shift.runs],
            ["disk-full", "latency-spike"])

    def test_default_slo_comes_from_first_scenario(self):
        # disk-full carries 99.9%: 43.2m monthly budget.
        shift = simulate_shift(
            [get("disk-full"), get("cert-expiry")], DEFAULT_POLICY)
        self.assertEqual(shift.slo_percent, 99.9)
        self.assertEqual(shift.budget_minutes, 43.2)
        # 23m burns 53.2%, cert-expiry's 10m burns 23.1%: 76.4%.
        self.assertEqual(shift.total_burn_pct, 76.4)
        self.assertFalse(shift.budget_exhausted)

    def test_shift_ends_early_when_budget_exhausted(self):
        # Against the default 99.9% SLO, disk-full burns 53.2% and
        # latency-spike burns 101.9%: 155.1% in total, so the budget
        # is spent after the second incident and cert-expiry never
        # runs — it scores 0 in the shift mean.
        shift = simulate_shift(
            [get("disk-full"), get("latency-spike"),
             get("cert-expiry")],
            DEFAULT_POLICY)
        self.assertTrue(shift.budget_exhausted)
        self.assertEqual([run.incident.id for run in shift.runs],
                         ["disk-full", "latency-spike"])
        self.assertEqual(shift.skipped, ["cert-expiry"])
        self.assertEqual(shift.total_burn_pct, 155.1)
        self.assertEqual(shift.shift_points, 54.3)
        self.assertEqual(shift.scheduled,
                         ["disk-full", "latency-spike", "cert-expiry"])

    def test_unacked_incident_burns_nothing(self):
        ghost = Scenario(
            name="ghost", service="svc", title="ghost", severity="high",
            description="", ack_delay_min=(None, None, None),
            mitigate_delay_min=10, resolve_delay_min=10,
            slo_percent=99.9)
        shift = simulate_shift(
            [ghost, get("disk-full")], DEFAULT_POLICY,
            slo_percent=99.9)
        self.assertEqual(
            [(entry["scenario"], entry["burn_pct"],
              entry["downtime_min"]) for entry in shift.incidents],
            [("ghost", 0.0, None), ("disk-full", 53.2, 23)])
        self.assertEqual(shift.total_burn_pct, 53.2)
        self.assertFalse(shift.budget_exhausted)
        # The ghost scores 0 and drags the shift mean down.
        self.assertEqual(shift.shift_points, 48.0)

    def test_shift_needs_at_least_one_scenario(self):
        with self.assertRaises(ValueError):
            simulate_shift([], DEFAULT_POLICY, slo_percent=99.9)

    def test_shift_needs_an_slo(self):
        ghost = Scenario(
            name="ghost", service="svc", title="ghost", severity="high",
            description="", ack_delay_min=(2, None, None),
            mitigate_delay_min=10, resolve_delay_min=10)
        with self.assertRaises(ValueError):
            simulate_shift([ghost], DEFAULT_POLICY)

    def test_shift_rejects_bad_slo(self):
        with self.assertRaises(ValueError):
            simulate_shift([get("disk-full")], DEFAULT_POLICY,
                           slo_percent=50)
        with self.assertRaises(ValueError):
            simulate_shift([get("disk-full")], DEFAULT_POLICY,
                           slo_percent=100)

    def test_shift_seeded_reproducible_with_per_incident_seeds(self):
        first = simulate_shift(
            [get("disk-full"), get("latency-spike")], DEFAULT_POLICY,
            slo_percent=99.5, seed=7)
        second = simulate_shift(
            [get("disk-full"), get("latency-spike")], DEFAULT_POLICY,
            slo_percent=99.5, seed=7)
        self.assertEqual(first.to_dict(), second.to_dict())
        # Incident i uses seed + i, so the runs are reproducible
        # and still vary between incidents.
        self.assertEqual([run.seed for run in first.runs], [7, 8])

    def test_shift_json_round_trips(self):
        shift = simulate_shift(
            [get("disk-full"), get("latency-spike"),
             get("cert-expiry")],
            DEFAULT_POLICY)
        path = self._save_shift(shift)
        loaded = load_shift(path)
        self.assertEqual(loaded.to_dict(), shift.to_dict())
        self.assertTrue(loaded.budget_exhausted)
        self.assertEqual(loaded.skipped, ["cert-expiry"])
        kind, loaded_any = load_shift_or_result(path)
        self.assertEqual(kind, "shift")
        self.assertEqual(loaded_any.to_dict(), shift.to_dict())

    def test_shift_json_tampered_total_rejected(self):
        shift = simulate_shift(
            [get("disk-full"), get("latency-spike")], DEFAULT_POLICY,
            slo_percent=99.5)
        data = shift.to_dict()
        data["shift"]["total_burn_pct"] = 1.0
        path = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with path:
            json.dump(data, path)
        self.addCleanup(os.unlink, path.name)
        with self.assertRaises(ValueError):
            load_shift(path.name)

    def test_load_shift_or_result_distinguishes_run_and_shift(self):
        run_path = self._save_run(
            simulate(get("disk-full"), DEFAULT_POLICY))
        kind, result = load_shift_or_result(run_path)
        self.assertEqual(kind, "run")
        self.assertEqual(result.incident.id, "disk-full")
        shift_path = self._save_shift(simulate_shift(
            [get("disk-full")], DEFAULT_POLICY, slo_percent=99.5))
        kind, shift = load_shift_or_result(shift_path)
        self.assertEqual(kind, "shift")
        self.assertEqual(shift.shift_points, 96.0)

    def test_shift_debrief_flags_exhausted_budget(self):
        shift = simulate_shift(
            [get("disk-full"), get("latency-spike"),
             get("cert-expiry")],
            DEFAULT_POLICY)
        debrief = generate_shift_debrief(shift)
        self.assertEqual(debrief.shift_points, 54.3)
        self.assertEqual(debrief.grade, "C")
        self.assertTrue(debrief.budget_exhausted)
        self.assertEqual(debrief.skipped, ["cert-expiry"])
        self.assertEqual(
            [(entry["scenario"], entry["points"], entry["grade"])
             for entry in debrief.incidents],
            [("disk-full", 96, "A"), ("latency-spike", 67, "C")])
        text = debrief.render()
        self.assertIn("# Shift debrief", text)
        self.assertIn("budget ran out", text)
        self.assertIn("cert-expiry never ran", text)
        data = debrief.to_dict()
        self.assertEqual(data["shift"]["total_burn_pct"], 155.1)
        self.assertEqual(data["incidents"][1]["burn_pct"], 101.9)

    def test_shift_debrief_when_budget_holds(self):
        shift = simulate_shift(
            [get("disk-full"), get("latency-spike")], DEFAULT_POLICY,
            slo_percent=99.5)
        debrief = generate_shift_debrief(shift)
        self.assertFalse(debrief.budget_exhausted)
        self.assertIn("budget held", debrief.render())
        self.assertEqual(debrief.action_items, [])

    def test_compare_shifts(self):
        held = simulate_shift(
            [get("disk-full"), get("latency-spike")], DEFAULT_POLICY,
            slo_percent=99.5)
        spent = simulate_shift(
            [get("disk-full"), get("latency-spike")], DEFAULT_POLICY,
            slo_percent=99.9)
        comparison = compare_shifts(held, spent, label_a="A",
                                    label_b="B")
        self.assertEqual(comparison.shift_points_a, 81.5)
        self.assertEqual(comparison.shift_points_b, 81.5)
        self.assertEqual(comparison.total_burn_a, 31.0)
        self.assertEqual(comparison.total_burn_b, 155.1)
        self.assertTrue(comparison.exhausted_b)
        self.assertFalse(comparison.exhausted_a)
        self.assertEqual(
            comparison.per_incident,
            [{"scenario": "disk-full", "a": 96, "b": 96, "delta": 0},
             {"scenario": "latency-spike", "a": 67, "b": 67,
              "delta": 0}])
        data = comparison.to_dict()
        self.assertEqual(data["shift_points_delta"], 0.0)
        self.assertEqual(data["total_burn_delta"], 124.1)
        self.assertFalse(data["same_slo"])
        self.assertIn("different shift SLOs", comparison.render())

    def test_cli_shift_prints_summary(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["shift", "disk-full", "latency-spike",
                      "--slo", "99.5"]), 0)
        out = buf.getvalue()
        self.assertIn("shift: 2 incident(s) ran, 0 skipped", out)
        self.assertIn("shift points: 81.5/100", out)
        self.assertIn("burned 31.0% of the monthly budget", out)

    def test_cli_shift_exhausted_skips_rest(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["shift", "disk-full", "latency-spike",
                      "cert-expiry"]), 0)
        out = buf.getvalue()
        self.assertIn("shift: 2 incident(s) ran, 1 skipped", out)
        self.assertIn("skipped (error budget exhausted): cert-expiry",
                      out)
        self.assertIn("error budget: EXHAUSTED", out)
        self.assertIn("shift points: 54.3/100", out)

    def test_cli_shift_json_records_shift_and_burn(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["shift", "disk-full", "latency-spike",
                      "--slo", "99.5", "--json"]), 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["shift"]["slo_percent"], 99.5)
        self.assertEqual(data["shift"]["budget_minutes"], 216.0)
        self.assertEqual(data["shift"]["total_burn_pct"], 31.0)
        self.assertEqual(data["shift"]["shift_points"], 81.5)
        self.assertEqual(data["shift"]["skipped"], [])
        self.assertEqual(
            [entry["cumulative_burn_pct"]
             for entry in data["shift"]["incidents"]],
            [10.6, 31.0])
        self.assertEqual(len(data["runs"]), 2)
        self.assertEqual(data["runs"][0]["incident"]["id"], "disk-full")

    def test_cli_shift_unknown_scenario_and_bad_slo_fail(self):
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(main(["shift", "no-such-scenario"]), 2)
        self.assertIn("unknown scenario", err.getvalue())
        with redirect_stderr(err):
            self.assertEqual(
                main(["shift", "disk-full", "--slo", "50"]), 2)
        self.assertIn("--slo", err.getvalue())

    def test_cli_shift_seed_reproducible(self):
        first = io.StringIO()
        with redirect_stdout(first):
            self.assertEqual(
                main(["shift", "disk-full", "latency-spike",
                      "--slo", "99.5", "--seed", "7", "--json"]), 0)
        second = io.StringIO()
        with redirect_stdout(second):
            self.assertEqual(
                main(["shift", "disk-full", "latency-spike",
                      "--slo", "99.5", "--seed", "7", "--json"]), 0)
        self.assertEqual(first.getvalue(), second.getvalue())
        data = json.loads(first.getvalue())
        self.assertEqual(
            [run["seed"] for run in data["runs"]], [7, 8])

    def test_cli_replay_and_debrief_shift(self):
        shift_path = self._save_shift(simulate_shift(
            [get("disk-full"), get("latency-spike")], DEFAULT_POLICY,
            slo_percent=99.5))
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["replay", shift_path]), 0)
        self.assertIn("shift points: 81.5/100", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["debrief", shift_path]), 0)
        self.assertIn("# Shift debrief", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["debrief", shift_path, "--json"]), 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["shift"]["shift_points"], 81.5)
        self.assertEqual(data["incidents"][0]["scenario"], "disk-full")

    def test_cli_compare_shifts(self):
        held_path = self._save_shift(simulate_shift(
            [get("disk-full"), get("latency-spike")], DEFAULT_POLICY,
            slo_percent=99.5))
        spent_path = self._save_shift(simulate_shift(
            [get("disk-full"), get("latency-spike")], DEFAULT_POLICY,
            slo_percent=99.9))
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["compare", held_path, spent_path]), 0)
        out = buf.getvalue()
        self.assertIn("shift points", out)
        self.assertIn("total burn", out)
        self.assertIn("budget exhausted", out)
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["compare", held_path, spent_path, "--json"]), 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["total_burn_delta"], 124.1)
        self.assertEqual(len(data["per_incident"]), 2)

    def test_cli_compare_shift_with_run_fails(self):
        shift_path = self._save_shift(simulate_shift(
            [get("disk-full")], DEFAULT_POLICY, slo_percent=99.5))
        run_path = self._save_run(
            simulate(get("disk-full"), DEFAULT_POLICY))
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(
                main(["compare", shift_path, run_path]), 2)
        self.assertIn("cannot compare a shift with a single run",
                      err.getvalue())

    def test_cli_stats_shift_counts_each_incident(self):
        shift_path = self._save_shift(simulate_shift(
            [get("disk-full"), get("latency-spike")], DEFAULT_POLICY,
            slo_percent=99.5))
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["stats", shift_path]), 0)
        out = buf.getvalue()
        self.assertIn("runs: 2", out)
        self.assertIn("shift files: 1", out)
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["stats", shift_path, "--json"]), 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["count"], 2)
        self.assertEqual(data["shift_files"], 1)
        self.assertEqual(
            [row["scenario"] for row in data["runs"]],
            ["disk-full", "latency-spike"])


class TestShiftPostmortem(unittest.TestCase):
    def _save_shift(self, shift):
        path = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with path:
            json.dump(shift.to_dict(), path)
        self.addCleanup(os.unlink, path.name)
        return path.name

    def _shift(self, exhausted=False):
        if exhausted:
            return simulate_shift(
                [get("disk-full"), get("latency-spike"),
                 get("cert-expiry")],
                DEFAULT_POLICY)
        return simulate_shift(
            [get("disk-full"), get("latency-spike")], DEFAULT_POLICY,
            slo_percent=99.5)

    def test_shift_html_contains_key_facts(self):
        html_text = render_shift_postmortem_html(self._shift())
        self.assertIn("<!DOCTYPE html>", html_text)
        self.assertIn("Shift postmortem", html_text)
        self.assertIn("81.5/100 (grade B)", html_text)
        self.assertIn("disk-full", html_text)
        self.assertIn("latency-spike", html_text)
        self.assertIn("31.0%", html_text)
        self.assertIn("SLO 99.5%", html_text)
        # Per-incident sections carry each incident's own write-up.
        self.assertIn("Disk 97% full on payments-db", html_text)
        self.assertIn("p99 latency over 2s on checkout-api", html_text)
        # Self-contained: inline CSS, no scripts, no external resources.
        self.assertIn("<style>", html_text)
        self.assertNotIn("<script", html_text)
        self.assertNotIn("http://", html_text)
        self.assertNotIn("https://", html_text)

    def test_shift_html_marks_skipped_incidents(self):
        html_text = render_shift_postmortem_html(
            self._shift(exhausted=True))
        self.assertIn("54.3/100", html_text)
        self.assertIn("155.1%", html_text)
        self.assertIn("cert-expiry", html_text)
        self.assertIn("skipped (0/100)", html_text)
        self.assertIn("never ran", html_text)

    def test_shift_html_escapes_scenario_markup(self):
        ghost = Scenario(
            name="xss", service="svc",
            title="Title with <b>bold</b> markup", severity="low",
            description="", ack_delay_min=(2, None, None),
            mitigate_delay_min=1, resolve_delay_min=1,
            slo_percent=99.9)
        shift = simulate_shift([ghost], DEFAULT_POLICY,
                               slo_percent=99.9)
        html_text = render_shift_postmortem_html(shift)
        self.assertIn("&lt;b&gt;bold&lt;/b&gt;", html_text)
        self.assertNotIn("<b>bold</b>", html_text)

    def test_shift_pdf_is_readable_and_names_incidents(self):
        data = render_shift_postmortem_pdf(self._shift())
        self.assertTrue(data.startswith(b"%PDF-1.4"))
        text = data.decode("latin-1")
        self.assertIn("Shift postmortem", text)
        self.assertIn("disk-full", text)
        self.assertIn("latency-spike", text)
        self.assertIn("81.5/100", text)
        self.assertIn("Page 1 of ", text)

    def test_cli_postmortem_shift_prints_html_and_writes_files(self):
        path = self._save_shift(self._shift())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["postmortem", path]), 0)
        self.assertIn("Shift postmortem", buf.getvalue())
        self.assertIn("81.5/100 (grade B)", buf.getvalue())
        out_path = tempfile.NamedTemporaryFile(
            suffix=".html", delete=False)
        out_path.close()
        self.addCleanup(os.unlink, out_path.name)
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["postmortem", path, "--out", out_path.name]), 0)
        self.assertIn("wrote postmortem for shift postmortem",
                      buf.getvalue())
        with open(out_path.name, encoding="utf-8") as handle:
            self.assertIn("Shift postmortem", handle.read())
        pdf_path = tempfile.NamedTemporaryFile(
            suffix=".pdf", delete=False)
        pdf_path.close()
        self.addCleanup(os.unlink, pdf_path.name)
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["postmortem", path, "--format", "pdf",
                      "--out", pdf_path.name]), 0)
        self.assertIn("wrote PDF postmortem for shift postmortem",
                      buf.getvalue())
        with open(pdf_path.name, "rb") as handle:
            self.assertTrue(handle.read().startswith(b"%PDF-1.4"))

    def test_cli_shift_pdf_without_out_fails(self):
        path = self._save_shift(self._shift())
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(
                main(["postmortem", path, "--format", "pdf"]), 2)
        self.assertIn("--format pdf needs --out", err.getvalue())


class TestShiftBundle(unittest.TestCase):
    def _save_shift(self, shift):
        path = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False)
        with path:
            json.dump(shift.to_dict(), path)
        self.addCleanup(os.unlink, path.name)
        return path.name

    def _bundle_path(self):
        path = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
        path.close()
        self.addCleanup(os.unlink, path.name)
        return path.name

    def _shift(self):
        return simulate_shift(
            [get("disk-full"), get("latency-spike")], DEFAULT_POLICY,
            slo_percent=99.5)

    def test_shift_bundle_contains_shift_html_and_manifest(self):
        shift_path = self._save_shift(self._shift())
        out = self._bundle_path()
        manifest = create_bundle(shift_path, out)
        self.assertEqual(manifest["format"], "incident-lab-bundle")
        self.assertEqual(manifest["generator"], "incident-lab 0.121.0")
        self.assertEqual(manifest["shift"]["shift_points"], 81.5)
        self.assertEqual(manifest["shift"]["grade"], "B")
        self.assertEqual(manifest["shift"]["total_burn_pct"], 31.0)
        self.assertFalse(manifest["shift"]["budget_exhausted"])
        self.assertEqual(manifest["shift"]["incidents"],
                         ["disk-full", "latency-spike"])
        self.assertEqual(manifest["shift"]["skipped"], [])
        self.assertIsNone(manifest["what_if"])
        with zipfile.ZipFile(out) as bundle:
            self.assertEqual(sorted(bundle.namelist()),
                             ["manifest.json", "postmortem.html",
                              "run.json"])
            # The stored shift is the saved file verbatim.
            with open(shift_path, "rb") as handle:
                self.assertEqual(bundle.read("run.json"),
                                 handle.read())
            html_text = bundle.read("postmortem.html").decode("utf-8")
            self.assertIn("<!DOCTYPE html>", html_text)
            self.assertIn("Shift postmortem", html_text)
            self.assertIn("81.5/100 (grade B)", html_text)

    def test_bundled_shift_reimports(self):
        shift_path = self._save_shift(self._shift())
        out = self._bundle_path()
        create_bundle(shift_path, out)
        with zipfile.ZipFile(out) as bundle:
            data = bundle.read("run.json")
        extracted = tempfile.NamedTemporaryFile(
            mode="wb", suffix=".json", delete=False)
        with extracted:
            extracted.write(data)
        self.addCleanup(os.unlink, extracted.name)
        loaded = load_shift(extracted.name)
        self.assertEqual(loaded.shift_points, 81.5)
        self.assertEqual(loaded.total_burn_pct, 31.0)

    def test_shift_bundle_validation_catches_tampered_shift(self):
        shift_path = self._save_shift(self._shift())
        out = self._bundle_path()
        create_bundle(shift_path, out)
        with zipfile.ZipFile(out) as bundle:
            shift_data = json.loads(
                bundle.read("run.json").decode("utf-8"))
        shift_data["shift"]["total_burn_pct"] = 1.0
        tampered = tempfile.NamedTemporaryFile(
            suffix=".zip", delete=False)
        tampered.close()
        self.addCleanup(os.unlink, tampered.name)
        with zipfile.ZipFile(out) as bundle:
            members = {name: bundle.read(name)
                       for name in bundle.namelist()}
        members["run.json"] = (
            json.dumps(shift_data, indent=2) + "\n").encode("utf-8")
        with zipfile.ZipFile(tampered.name, "w",
                             compression=zipfile.ZIP_DEFLATED) as bundle:
            for name, data in members.items():
                bundle.writestr(name, data)
        with self.assertRaises(ValueError):
            validate_bundle(tampered.name)

    def test_cli_bundle_and_check_shift(self):
        shift_path = self._save_shift(self._shift())
        out = self._bundle_path()
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(
                main(["bundle", shift_path, "--out", out]), 0)
        self.assertIn("wrote bundle for shift of 2 incident(s)",
                      buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["bundle", "--check", out]), 0)
        self.assertIn("shift: 2 incident(s) ran", buf.getvalue())
        self.assertIn("81.5/100 (grade B)", buf.getvalue())
        self.assertIn(f"bundle OK: {out}", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
