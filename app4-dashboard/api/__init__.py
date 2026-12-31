"""DroneAI dashboard API package."""

from pathlib import Path

# Both Uvicorn and the control worker import this package, even when Kubernetes
# overrides the image command. In the image a missing verifier must fail startup.
if Path(__file__).resolve().parent == Path("/app/app4-dashboard/api"):
    from scripts.ci.verify_api_runtime import verify_locale

    verify_locale()
