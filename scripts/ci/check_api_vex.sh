#!/usr/bin/env bash
# Only the dashboard API may use this policy. The caller retains its raw scan.
set -euo pipefail

target=$1
source_kind=$2
evidence=$3
cache=$4
scanner=$5
case "$source_kind" in
    docker)
        [[ "$target" == droneai-api:ci ]]
        access=(--volume /var/run/docker.sock:/var/run/docker.sock)
        pull=never
        name=dashboard-api
        ;;
    remote)
        [[ "$target" =~ @sha256:[a-f0-9]{64}$ ]]
        access=(--volume "${HOME}/.docker:/root/.docker:ro")
        pull=always
        name=drone-dashboard-api
        ;;
    *) exit 2 ;;
esac

# Use the reviewed checker from the checkout on the same image as both scans.
docker run --rm --pull "$pull" --network none --read-only \
    --cap-drop ALL --security-opt no-new-privileges \
    --user 10001:10001 --tmpfs /tmp:rw,nosuid,nodev,size=64m \
    --volume "${PWD}/scripts/ci/verify_api_runtime.py:/opt/verify-api-runtime.py:ro" \
    --entrypoint python "$target" /opt/verify-api-runtime.py \
    > "${evidence}/${name}.native-runtime.json"

# Reuse the raw scan's DB. A missing cache, failed scan or mismatched result
# must fail before any exceptions or signatures are considered.
docker run --rm "${access[@]}" \
    --volume "${PWD}/${cache}:/root/.cache" \
    --volume "${PWD}/${evidence}:/output" \
    --volume "${PWD}/security/api.openvex.json:/policy/api.openvex.json:ro" \
    "$scanner" image --image-src "$source_kind" --scanners vuln \
    --severity HIGH,CRITICAL --format json --skip-db-update \
    --vex /policy/api.openvex.json --show-suppressed \
    --output "/output/${name}.vex.trivy.json" "$target"
python3 -m scripts.ci.verify_api_vex --target "$target" \
    --raw "${evidence}/${name}.trivy.json" \
    --filtered "${evidence}/${name}.vex.trivy.json" \
    --runtime "${evidence}/${name}.native-runtime.json"
