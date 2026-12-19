from ai import safety_factor_resolution as policy


def test_normalizes_percentages_and_rejects_invalid_values():
    assert policy.normalize_factor(10, "percentage") == 1.1
    assert policy.normalize_factor(1.1) == 1.1
    for value in (0, 0.9, -1, float("nan")):
        try:
            policy.normalize_factor(value)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid safety factor was accepted")


def test_draft_fallback_adds_no_allowance():
    artifact = policy.resolve({})
    for mode in policy.MODES:
        row = policy.policy_for(artifact, mode, preliminary=True)
        assert row["factor"] == 1.0
        assert row["origin"] == "controlled_preliminary_fallback"
    row = policy.policy_for(artifact, "cooling", preliminary=True)
    report = {"status": "draft", "scope_summary": {"complete_scope": True}, "included_scope_peak": {"subtotal_kw": 100.0}, "scenario_results": []}
    result = policy.apply_final_policy(report, row, mode="cooling", preliminary=True)
    assert result["raw_coincident_total_kw"] == 100.0
    assert result["safety_allowance_kw"] == 0.0
    assert result["final_design_total_kw"] == 100.0


def test_project_override_still_applies_once():
    artifact = policy.apply_override(policy.resolve({}), "cooling", 10, "percentage", reviewer="Operator")
    row = policy.policy_for(artifact, "cooling", preliminary=True)
    report = {"status": "draft", "scope_summary": {"complete_scope": True}, "included_scope_peak": {"subtotal_kw": 100.0}, "scenario_results": []}
    result = policy.apply_final_policy(report, row, mode="cooling", preliminary=True)
    assert result["safety_allowance_kw"] == 10.0
    assert result["final_design_total_kw"] == 110.0


def test_old_saved_ten_percent_fallback_is_refreshed_but_cited_policies_are_kept():
    old = policy.resolve({})
    for mode in policy.MODES:
        old["policies"][mode].update({"factor": 1.1, "allowance_percent": 10.0, "source": "au-preliminary-v3 controlled safety-factor assumption"})
    refreshed, changed = policy.refresh_fallback(old)
    assert changed and all(refreshed["policies"][mode]["factor"] == 1.0 for mode in policy.MODES)
    assert refreshed["fingerprint"] != policy.validate(old)["fingerprint"]
    assert policy.refresh_fallback(refreshed) == (policy.validate(refreshed), False)
    overridden = policy.apply_override(old, "cooling", 1.15, reviewer="Operator")
    kept, _changed = policy.refresh_fallback(overridden)
    assert kept["policies"]["cooling"]["factor"] == 1.15
    assert kept["policies"]["heating"]["factor"] == 1.0


def test_reviewed_policy_requires_approval_and_citation():
    artifact = policy.resolve({"cooling_safety_factor": {"factor": 1.15, "source": "brief", "citations": [{"reference": "brief p. 4"}]}})
    assert policy.policy_for(artifact, "cooling")["blocked"] is True
    artifact = policy.approve(artifact, "cooling", "Engineer", "2026-09-24", "final cooling total")
    row = policy.policy_for(artifact, "cooling")
    assert row["blocked"] is False


def test_approved_project_policy_uses_neutralized_room_factor_evidence_once():
    report = {
        "status": "review_ready",
        "scope_summary": {"complete_scope": True},
        "included_scope_peak": {"subtotal_kw": 100.0},
        "legacy_room_safety_factors": [{"room_id": "in-scope", "factor": 1.1}],
        "scenario_results": [{"rooms": [
            {"room_id": "in-scope", "status": "review_ready", "hours": [{"safety_factor": 1.0}]},
            {"room_id": "out-of-scope", "status": "blocked", "hours": []},
        ]}],
    }
    result = policy.apply_final_policy(report, {"factor": 1.1, "blocked": False})
    assert result["safety_policy_applied"] is True
    assert result["project_peak"]["final_design_total_kw"] == 110.0
    assert result["legacy_room_safety_factors"] == report["legacy_room_safety_factors"]


def test_policy_blocks_only_when_room_factor_survives_in_calculated_hours():
    report = {
        "status": "review_ready",
        "scope_summary": {"complete_scope": True},
        "included_scope_peak": {"subtotal_kw": 100.0},
        "scenario_results": [{"rooms": [{"room_id": "room-1", "hours": [{"safety_factor": 1.1}]}]}],
    }
    result = policy.apply_final_policy(report, {"factor": 1.1, "blocked": False})
    assert result["safety_policy_applied"] is False
    assert result["status"] == "blocked"
    assert any("compounded" in reason for reason in result["blocked_reasons"])


def test_preliminary_policy_also_blocks_actual_room_hour_compounding():
    report = {
        "status": "draft",
        "scope_summary": {"complete_scope": True},
        "included_scope_peak": {"subtotal_kw": 100.0},
        "scenario_results": [{"rooms": [{"room_id": "room-1", "hours": [{"safety_factor": 1.1}]}]}],
    }
    result = policy.apply_final_policy(
        report,
        {"factor": 1.1, "blocked": False, "origin": "controlled_preliminary_fallback"},
        preliminary=True,
    )
    assert result["safety_policy_applied"] is False
    assert result["status"] == "blocked"
    assert result["project_peak"] == {}
    assert any("compounded" in reason for reason in result["blocked_reasons"])


def main():
    tests = [
        test_normalizes_percentages_and_rejects_invalid_values,
        test_draft_fallback_adds_no_allowance,
        test_project_override_still_applies_once,
        test_old_saved_ten_percent_fallback_is_refreshed_but_cited_policies_are_kept,
        test_reviewed_policy_requires_approval_and_citation,
        test_approved_project_policy_uses_neutralized_room_factor_evidence_once,
        test_policy_blocks_only_when_room_factor_survives_in_calculated_hours,
        test_preliminary_policy_also_blocks_actual_room_hour_compounding,
    ]
    for test in tests:
        test()
        print(f"PASS - {test.__name__}")


if __name__ == "__main__":
    main()


def test_the_report_given_is_left_unchanged_in_every_branch():
    # 19 Dec 2026: the whole hourly report (tens of MB) is no longer deep-copied; only what the policy sets is new.
    import copy
    reports = [
        ({"status": "draft", "scope_summary": {"complete_scope": True}, "included_scope_peak": {"subtotal_kw": 100.0},
          "scenario_results": [{"rooms": [{"hours": [{"safety_factor": 1.0}]}]}], "blocked_reasons": ["kept"]},
         {"factor": 1.1, "blocked": False}, True),
        ({"status": "draft", "scenario_results": [], "blocked_reasons": ["kept"]}, {"factor": None}, False),
        ({"status": "draft", "scope_summary": {}, "scenario_results": [], "blocked_reasons": ["kept"]}, {"factor": 1.1}, False),
        ({"status": "draft", "scope_summary": {"complete_scope": True}, "scenario_results": [], "blocked_reasons": ["kept"]},
         {"factor": 1.1}, True),
        ({"status": "draft", "scope_summary": {"complete_scope": True}, "included_scope_peak": {"subtotal_kw": 10.0},
          "scenario_results": [{"rooms": [{"room_id": "a", "hours": [{"safety_factor": 1.2}]}]}]}, {"factor": 1.1}, True),
    ]
    for report, row, preliminary in reports:
        before = copy.deepcopy(report)
        result = policy.apply_final_policy(report, row, mode="cooling", preliminary=preliminary)
        assert report == before
        result.setdefault("blocked_reasons", []).append("later")
        assert report == before
        if result.get("project_peak"):
            assert result["project_peak"] is not report.get("included_scope_peak")
