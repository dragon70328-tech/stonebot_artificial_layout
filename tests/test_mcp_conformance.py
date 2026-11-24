from scripts.check_mcp_conformance import run_conformance


def test_mcp_business_results_match_across_profiles_and_remote_transport():
    result = run_conformance()

    assert result["ok"] is True
    assert result["mismatches"] == {}
    assert set(result["cases"]) == {
        "codex_full",
        "dsh_compact",
        "remote_minimal",
    }
