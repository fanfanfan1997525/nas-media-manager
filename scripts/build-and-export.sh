#!/usr/bin/env bash
set -euo pipefail

IMAGE_NAME="${1:-nas-media-manager}"
TAG="${2:-latest}"
PLATFORM="${3:-linux/amd64}"
ARCH_SUFFIX="${PLATFORM#*/}"
OUTPUT_DIR="dist"
TAR_FILE="${OUTPUT_DIR}/${IMAGE_NAME}-${TAG}-${ARCH_SUFFIX}.tar"

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

mkdir -p "$OUTPUT_DIR"

echo "[1/2] Building ${IMAGE_NAME}:${TAG} for ${PLATFORM}..."
docker build --platform "$PLATFORM" -t "${IMAGE_NAME}:${TAG}" .

echo "[2/2] Exporting image tarball to ${TAR_FILE}..."
docker save -o "$TAR_FILE" "${IMAGE_NAME}:${TAG}"

echo "Done! Import ${TAR_FILE} in ZSpace Docker -> 镜像 -> 导入."
