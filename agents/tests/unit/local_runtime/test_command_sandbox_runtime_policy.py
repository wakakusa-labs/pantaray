from __future__ import annotations

import pytest

from pantaray_agents.local_runtime.tooling.sandbox import runtime_policy


@pytest.mark.parametrize(
    ("sandbox_profile", "cap_bytes"),
    [
        ("agent_generated_python", 128 * 1024**2),
        ("workspace_process_exec", 1024**3),
    ],
)
@pytest.mark.parametrize("free_disk_bytes", [20 * 1024**2, 40 * 1024**3])
def test_temp_budget_respects_available_disk_and_profile_cap(
    monkeypatch: pytest.MonkeyPatch,
    sandbox_profile: runtime_policy.SandboxProfile,
    cap_bytes: int,
    free_disk_bytes: int,
) -> None:
    monkeypatch.setattr(
        runtime_policy, "_read_free_disk_bytes", lambda _root: free_disk_bytes
    )

    resolution = runtime_policy.resolve_runtime_budget(sandbox_profile=sandbox_profile)

    assert resolution.sandbox_launch.temp_storage_limit_bytes == min(
        free_disk_bytes // 20, cap_bytes
    )
