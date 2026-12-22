# AEGIS Container & Secret Hygiene Audit Table

- **Generated At (UTC):** `2026-12-22T23:18:40+00:00`
- **Overall Status:** **PASS (100% Compliant)**
- **Compose Services Compliant:** `21/21`
- **Dockerfiles Compliant:** `13/13`
- **Repo Secret Hygiene Compliant:** `True`

## 1. Docker Compose Production Service Compliance (`docker-compose.yml`)

| Service | Image / Build | Effective User | Non-Root | `read_only` | `cap_drop: ALL` | `cap_add` | `no-new-privileges` | No Default Secrets | Status |
| :--- | :--- | :--- | :---: | :---: | :---: | :--- | :---: | :---: | :---: |
| `mediamtx` | `bluenviron/mediamtx:1.21.4` | `compose:65534:65534` | PASS | PASS | PASS | `None` | PASS | PASS | **COMPLIANT** |
| `wazuh_agent` | `alpine:3.23.8` | `compose:65534:65534` | PASS | PASS | PASS | `None` | PASS | PASS | **COMPLIANT** |
| `api_gateway` | `nginx/nginx-unprivileged:1.31.8-alpine` | `compose:101:101` | PASS | PASS | PASS | `None` | PASS | PASS | **COMPLIANT** |
| `gateway_validator` | `build:security/gateway/validator/Dockerfile` | `dockerfile:appuser` | PASS | PASS | PASS | `None` | PASS | PASS | **COMPLIANT** |
| `orchestrator` | `build:orchestrator/Dockerfile` | `dockerfile:appuser` | PASS | PASS | PASS | `None` | PASS | PASS | **COMPLIANT** |
| `web` | `build:web/Dockerfile` | `dockerfile:node` | PASS | PASS | PASS | `None` | PASS | PASS | **COMPLIANT** |
| `engine` | `alpine:3.23.8` | `compose:65534:65534` | PASS | PASS | PASS | `None` | PASS | PASS | **COMPLIANT** |
| `debate` | `alpine:3.23.8` | `compose:65534:65534` | PASS | PASS | PASS | `None` | PASS | PASS | **COMPLIANT** |
| `eval` | `alpine:3.23.8` | `compose:65534:65534` | PASS | PASS | PASS | `None` | PASS | PASS | **COMPLIANT** |
| `mcp` | `alpine:3.23.8` | `compose:65534:65534` | PASS | PASS | PASS | `None` | PASS | PASS | **COMPLIANT** |
| `detector_aasist` | `build:detectors/aasist/Dockerfile` | `dockerfile:appuser` | PASS | PASS | PASS | `None` | PASS | PASS | **COMPLIANT** |
| `detector_rppg` | `build:detectors/rppg/Dockerfile` | `dockerfile:appuser` | PASS | PASS | PASS | `None` | PASS | PASS | **COMPLIANT** |
| `detector_syncnet` | `build:detectors/syncnet/Dockerfile` | `dockerfile:appuser` | PASS | PASS | PASS | `None` | PASS | PASS | **COMPLIANT** |
| `detector_image` | `build:detectors/image/Dockerfile` | `dockerfile:appuser` | PASS | PASS | PASS | `None` | PASS | PASS | **COMPLIANT** |
| `detector_text` | `build:detectors/text-detector/Dockerfile` | `dockerfile:appuser` | PASS | PASS | PASS | `None` | PASS | PASS | **COMPLIANT** |
| `detector_video_classifier` | `build:detectors/video-classifier/Dockerfile` | `dockerfile:appuser` | PASS | PASS | PASS | `None` | PASS | PASS | **COMPLIANT** |
| `prometheus` | `prom/prometheus:v3.16.0` | `compose:65534:65534` | PASS | PASS | PASS | `None` | PASS | PASS | **COMPLIANT** |
| `grafana` | `grafana/grafana:13.2.6` | `compose:472:472` | PASS | PASS | PASS | `None` | PASS | PASS | **COMPLIANT** |
| `ingestion` | `build:security/gateway/ingestion/Dockerfile` | `dockerfile:appuser` | PASS | PASS | PASS | `None` | PASS | PASS | **COMPLIANT** |
| `rtsp_camera_sim` | `jrottenberg/ffmpeg:4.4-alpine` | `compose:65534:65534` | PASS | PASS | PASS | `None` | PASS | PASS | **COMPLIANT** |
| `rtsp_bridge` | `build:security/gateway/rtsp_bridge/Dockerfile` | `dockerfile:appuser` | PASS | PASS | PASS | `None` | PASS | PASS | **COMPLIANT** |

## 2. Dockerfile & Build-Context Secret Isolation Audit

| Dockerfile | Final `USER` | `HEALTHCHECK` | Pinned `FROM` | Context `.dockerignore` Blocks `.env*/.key/.pem` | Status |
| :--- | :--- | :---: | :---: | :---: | :---: |
| `detectors/aasist/Dockerfile` | `appuser` | PASS | PASS | PASS | **COMPLIANT** |
| `detectors/detector_image/Dockerfile` | `appuser` | PASS | PASS | PASS | **COMPLIANT** |
| `detectors/image/Dockerfile` | `appuser` | PASS | PASS | PASS | **COMPLIANT** |
| `detectors/rppg/Dockerfile` | `appuser` | PASS | PASS | PASS | **COMPLIANT** |
| `detectors/syncnet/Dockerfile` | `appuser` | PASS | PASS | PASS | **COMPLIANT** |
| `detectors/text-detector/Dockerfile` | `appuser` | PASS | PASS | PASS | **COMPLIANT** |
| `detectors/video-classifier/Dockerfile` | `appuser` | PASS | PASS | PASS | **COMPLIANT** |
| `engine/docker/Dockerfile.edge_profile` | `edgeuser` | PASS | PASS | PASS | **COMPLIANT** |
| `orchestrator/Dockerfile` | `appuser` | PASS | PASS | PASS | **COMPLIANT** |
| `security/gateway/ingestion/Dockerfile` | `appuser` | PASS | PASS | PASS | **COMPLIANT** |
| `security/gateway/rtsp_bridge/Dockerfile` | `appuser` | PASS | PASS | PASS | **COMPLIANT** |
| `security/gateway/validator/Dockerfile` | `appuser` | PASS | PASS | PASS | **COMPLIANT** |
| `web/Dockerfile` | `node` | PASS | PASS | PASS | **COMPLIANT** |

## 3. Repository Secret Hygiene & Gitleaks Config Check

- `.gitleaks.toml` valid & extends default rules: `True`
- Tracked `.env` / private key (`.key`, `.pem`, `.p12`, `.pfx`) files in git index: `0`
- `docker-compose.dev.yml` writable overrides strictly dev-scoped: `True`
