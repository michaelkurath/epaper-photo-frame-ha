#!/usr/bin/env bash
set -euo pipefail

project_root="$(cd "$(dirname "$0")/.." && pwd)"
primary_image="epaper-photo-frame-ha:ci"
companion_image="epaper-photo-frame-ha-13-3:ci"
primary_container="epaper-photo-frame-ha-ci"
companion_container="epaper-photo-frame-ha-13-3-ci"

cleanup() {
  local status="$?"
  if (( status != 0 )); then
    docker logs "${primary_container}" 2>/dev/null || true
    docker logs "${companion_container}" 2>/dev/null || true
  fi
  docker rm -f "${primary_container}" "${companion_container}" >/dev/null 2>&1 || true
}
trap cleanup EXIT

docker build --build-arg BUILD_ARCH=amd64 --tag "${primary_image}" "${project_root}/epaper_photo_frame"
docker build --build-arg BUILD_ARCH=amd64 --tag "${companion_image}" "${project_root}/epaper_photo_frame_13_3"

docker run --detach --name "${primary_container}" --publish "127.0.0.1:18080:8080" \
  --env EPAPER_API_TOKEN="synthetic-ee04-token-for-ci" \
  --env EPAPER_DISPLAY_MODEL="spectra_7_3_ee04" --env EPAPER_ORIENTATION="landscape" \
  --env EPAPER_FRAME_INTERVAL_HOURS=4 --env EPAPER_DITHER=false --env EPAPER_FIT_MODE=contain \
  "${primary_image}" >/dev/null
docker run --detach --name "${companion_container}" --publish "127.0.0.1:18081:8080" \
  --env EPAPER_API_TOKEN="synthetic-ee02-token-for-ci" \
  --env EPAPER_FRAME_INTERVAL_HOURS=7 --env EPAPER_DITHER=false --env EPAPER_FIT_MODE=contain \
  "${companion_image}" >/dev/null

wait_for_app() {
  local port="$1"
  for _ in $(seq 1 45); do
    if curl --fail --silent "http://127.0.0.1:${port}/health" | grep --quiet '"status":"ok"'; then
      return 0
    fi
    sleep 1
  done
  return 1
}
wait_for_app 18080
wait_for_app 18081

docker exec -i --env PYTHONPATH=/opt/epaper-photo-frame "${primary_container}" \
  /opt/venv/bin/python - /data ee04 red black < "${project_root}/scripts/seed_frame_fixture.py"
docker exec -i --env PYTHONPATH=/opt/epaper-photo-frame "${companion_container}" \
  /opt/venv/bin/python - /data ee02 blue white < "${project_root}/scripts/seed_frame_fixture.py"

python "${project_root}/scripts/check_two_frames.py"

python "${project_root}/scripts/check_family_upload.py" 7
python "${project_root}/scripts/check_family_upload.py" 13
