"""The exact release image must pass native checks before waiver/signing."""
import json
import os
from pathlib import Path
import subprocess

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/ci/promote_image.sh"


@pytest.mark.parametrize(("failure", "image"), [
    *((stage, "drone-dashboard-api") for stage in ("", "runtime", "scan", "reconcile", "waiver", "fixable")),
    ("", "drone-ia"),
])
def test_api_native_check_precedes_waivers_and_signing(tmp_path, failure, image):
    binary = tmp_path / "bin"
    binary.mkdir()
    stub = binary / "stub"
    stub.write_text(
        "#!/usr/bin/python3\n"
        "import json, os, sys\n"
        "with open(os.environ['CALL_LOG'], 'a') as log:\n"
        "    log.write(json.dumps([os.path.basename(sys.argv[0]), *sys.argv[1:]]) + '\\n')\n"
        "stages = {'runtime':'--entrypoint', 'scan':'--vex', 'reconcile':'scripts.ci.verify_api_vex',\n"
        "          'waiver':'scripts.ci.verify_unfixed_cves', 'fixable':'--ignore-unfixed'}\n"
        "if stages.get(os.environ['FAILURE']) in sys.argv:\n"
        "    sys.exit(42)\n"
    )
    stub.chmod(0o755)
    for name in ("docker", "python3", "cosign"):
        (binary / name).symlink_to(stub)
    call_log = tmp_path / "calls.jsonl"
    digest = "sha256:" + "a" * 64
    target = "registry.example/api@" + digest
    result = subprocess.run(
        ["bash", str(SCRIPT), "--name", image, "--image",
         "registry.example/api", "--digest", digest, "--source-commit", "b" * 40],
        cwd=tmp_path, capture_output=True, text=True,
        env={**os.environ, "PATH": str(binary) + os.pathsep + os.environ["PATH"],
             "CALL_LOG": str(call_log), "FAILURE": failure,
             "HOME": str(tmp_path), "PROMOTION_EVIDENCE_DIR": "evidence",
             "PROMOTION_TRIVY_CACHE_DIR": "cache",
             "GITHUB_REPOSITORY": "olivelb/DroneAI", "GITHUB_REF": "refs/tags/v0.0.0"},
    )
    calls = [json.loads(line) for line in call_log.read_text().splitlines()]
    if image != "drone-dashboard-api":
        assert result.returncode == 0, result.stderr
        assert not any("--vex" in args or "--entrypoint" in args for args in calls)
        assert any("scripts.ci.verify_unfixed_cves" in args and "evidence/drone-ia.trivy.json" in args
                   for args in calls)
        return
    runtime_index = next(i for i, args in enumerate(calls) if "--entrypoint" in args)
    runtime = calls[runtime_index]
    assert target in runtime
    assert "--read-only" in runtime and "no-new-privileges" in runtime
    assert runtime[runtime.index("--user") + 1] == "10001:10001"
    assert runtime[runtime.index("--network") + 1] == "none"
    assert any(arg.endswith("verify_api_runtime.py:/opt/verify-api-runtime.py:ro") for arg in runtime)
    if failure:
        assert result.returncode == 42
        assert not any(args[0] == "cosign" for args in calls)
    else:
        assert result.returncode == 0, result.stderr
        waiver_index = next(i for i, args in enumerate(calls) if "scripts.ci.verify_unfixed_cves" in args)
        sign_index = next(i for i, args in enumerate(calls) if args[:2] == ["cosign", "sign"])
        raw, vex, fixable = [args for args in calls if "--scanners" in args]
        assert all(target in args for args in (raw, vex, fixable))
        assert "--vex" not in raw and "--ignore-unfixed" not in raw
        assert "--vex" in vex and "--show-suppressed" in vex and "--skip-db-update" in vex
        assert any(arg.endswith("api.openvex.json:/policy/api.openvex.json:ro") for arg in vex)
        assert "--vex" not in fixable and "--ignore-unfixed" in fixable
        reconcile = next(i for i, args in enumerate(calls) if "scripts.ci.verify_api_vex" in args)
        assert calls.index(raw) < runtime_index < calls.index(vex) < reconcile
        assert reconcile < waiver_index < calls.index(fixable) < sign_index
        assert "evidence/drone-dashboard-api.vex.trivy.json" in calls[waiver_index]
        assert "evidence/drone-dashboard-api.trivy.json" in calls[-1]
