#!/bin/sh
# Scan image archives without exposing Docker's socket or credentials to Trivy.
set -eu
web_image=${1:-host-scheduler:ci}
helper_image=${2:-host-scheduler-helper:ci}
scanner='aquasec/trivy@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36'
scan_dir=$(mktemp -d)
trap 'rm -rf "$scan_dir"' EXIT HUP INT TERM
mkdir "$scan_dir/cache"
docker save -o "$scan_dir/web.tar" "$web_image"
docker save -o "$scan_dir/helper.tar" "$helper_image"
chmod 644 "$scan_dir/web.tar" "$scan_dir/helper.tar"
docker pull "$scanner"
# Only this isolated download step needs network access.
docker run --rm --user "$(id -u):$(id -g)" --cap-drop ALL --security-opt no-new-privileges --read-only --tmpfs /tmp \
  -v "$scan_dir/cache:/cache" "$scanner" image --cache-dir /cache --no-progress --download-db-only
for image in web helper; do
  docker run --rm --network none --user "$(id -u):$(id -g)" --cap-drop ALL --security-opt no-new-privileges --read-only --tmpfs /tmp \
    -v "$scan_dir:/images:ro" -v "$scan_dir/cache:/cache" "$scanner" image --cache-dir /cache --skip-db-update --no-progress \
    --scanners vuln --severity HIGH,CRITICAL --exit-code 1 --input "/images/$image.tar"
done
