# SAM3 without runtime Hugging Face access

The optional `SAM3_MODEL_DIRECTORY` points to a complete local Transformers
snapshot containing `model.safetensors`, model configuration and processor files.
It requires an absolute path and an independently verified `SAM3_MODEL_SHA256`,
including in development. The weight hash is checked before deserialization;
model and processor load with `local_files_only=True`. Missing files and hash
mismatches fail locally without a download fallback.

Package the licensed snapshot into the detection runtime image during controlled
image preparation, then promote and deploy that image by immutable OCI digest.
Keep the snapshot read-only. Verify its model ID, immutable revision and weight
hash against the acquisition record; the hash is not a substitute for recording
the model/configuration origin. Image provenance and promotion controls still
apply to the complete image, including configuration and processor files.

Configure the chart consistently with that image:

```yaml
stageJobs:
  sam3:
    modelDirectory: /opt/models/sam3
    artifactSha256: <independently-verified-64-character-weight-sha256>
```

The shared control environment forwards the directory to the standalone control
worker, or to the legacy embedded controller in development. The standalone HTTP
API keeps scheduling configuration out of its environment.
Generated detection Jobs use `SAM3_MODEL_DIRECTORY`, `HF_HUB_OFFLINE=1` and
`TRANSFORMERS_OFFLINE=1`; their Hugging Face token Secret is omitted. Direct worker
execution can set those same environment variables. Empty `modelDirectory`
preserves the existing pinned remote-loading configuration.

Unit tests verify no download call, pre-deserialization hash rejection, missing
weights, both local-only loader options and removal of the runtime HF secret.
Real Helm renders verify both controller modes and reject incomplete
local settings. No licensed model snapshot was supplied for this audit: model
packaging and real inference with network egress disabled remain deployment
qualification requirements. This change does not claim new inference accuracy,
performance or a completed production offline rollout.

## Offline worker compatibility check

The worker build runs [a CPU smoke test](../app2-ia/verify_sam3_runtime.py)
as the service user with networking disabled. It creates a tiny SAM3 model,
a CLIP tokenizer and an image processor locally, saves a temporary snapshot
and passes it through the production `Sam3Backend`. It checks that a wrong
SHA-256 is rejected and that a successful inference records the verified
digest. The synthetic checkpoint and tile are deleted with the temporary
directory. No model token or production weights are required.

To repeat the check in the worker environment, run
`PYTHONPATH=. CUDA_VISIBLE_DEVICES="" python3 app2-ia/verify_sam3_runtime.py`
from the repository root. This tests library compatibility and loading.
Actual segmentation quality, GPU capacity and licensed snapshot provenance
require separate qualification.

The IA lock uses Transformers 5.25.0 for
[CVE-2026-145808](https://github.com/advisories/GHSA-p9cj-vqc4-6qf6).
The worker uses the model and processor APIs directly. It does not start
the Transformers serving CLI. The compatible Hub 2.4.0 and Tokenizers
0.23.3 pins keep the existing PyTorch, torchvision and CUDA versions.
