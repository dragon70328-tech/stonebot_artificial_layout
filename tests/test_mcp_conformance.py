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
    assert result["host_adapters"]["codex_launcher_minimal"]["ok"] is True
    assert result["host_adapters"]["dsh_adapter_compact"]["ok"] is True
    assert (
        result["host_adapters"]["dsh_adapter_compact"][
            "automatic_system_prompt"
        ]
        is True
    )
    assert (
        result["host_adapters"]["dsh_adapter_compact"][
            "natural_language_prompt"
        ]
        is True
    )
    assert result["host_adapters"]["claude_code_config_compact"]["ok"] is True
    assert result["host_adapters"]["kimi_code_config_compact"]["ok"] is True
    assert (
        result["host_adapters"]["claude_code_config_compact"][
            "host_ui_verified"
        ]
        is False
    )
    assert (
        result["host_adapters"]["kimi_code_config_compact"][
            "host_ui_verified"
        ]
        is False
    )
