# 🛡️ AEGIS

**AEGIS** (Agentic, Edge-optimized, explainable deepfake verIfication System) is a comprehensive framework designed to detect, analyze, and explain synthetic media.

## 🏗️ System Architecture

The system consists of three main operational layers:
1. **Orchestration Agent (`orchestrator/`)**: The intelligent planning layer that determines which detectors to invoke based on the input modality, risk profile, and compute budget.
2. **Hardware-aware Inference Engine (`engine/`)**: Handles model quantization, pruning, and ONNX/TensorRT export for lightning-fast edge deployment.
3. **Multi-Agent Debate & Explainability (`debate/`)**: Arbitrates conflicting detector outputs and produces human-readable chain-of-evidence reports.

## 📂 Project Structure

This repository is organized as a monorepo, where each main component resides in its own dedicated folder. This structure allows for independent development, testing, and deployment of the microservices while maintaining a cohesive overall architecture.

- **`orchestrator/`** - Planning agent for detector invocation.
- **`engine/`** - Hardware-aware inference and deployment optimizations.
- **`detectors/`** - Independent microservices for specific deepfake detection models (e.g., Video Classifier, rPPG, AASIST, SyncNet).
- **`debate/`** - Multi-agent arbitration and reporting layer.
- **`eval/`** - Benchmarking, evaluation, and dataset tools.
- **`web/`** - Frontend user interface for uploading and viewing reports.
- **`mcp/`** - Model Context Protocol server exposing hardened AEGIS tools (`mcp_security.py`) for external agents.
- **`security/`** - Zero-trust mTLS mesh, Gateway Upload Validator, stream integrity & PRNU forensics, Evidence Vault, Wazuh SIEM routing, supply-chain hardening, and adversarial attack harness (see [`security/README.md`](security/README.md) & [`security/docs/README.md`](security/docs/README.md)).
- **`shared/`** - Shared utilities, global configurations, API contracts, and system threat models ([`shared/threat_model/THREAT_MODEL_full.md`](shared/threat_model/THREAT_MODEL_full.md)).
- **`.github/workflows/`** - CI/CD pipelines including required security gates ([`ci-security-gates.yml`](.github/workflows/ci-security-gates.yml)), supply-chain/container scanning ([`ci-security-supply-chain.yml`](.github/workflows/ci-security-supply-chain.yml)), core tests, Web UI CI, and Docker Compose checks.

## 🛡️ Security & DevSecOps Overview

AEGIS implements defense-in-depth across file verification, live surveillance streams, AI reasoning, forensic custody, and CI/CD:

- **SecDevOps Hub & Documentation Index:** [`security/README.md`](security/README.md) and [`security/docs/README.md`](security/docs/README.md)
- **Threat Model & §7.6 Acceptance Criteria:** [`shared/threat_model/THREAT_MODEL_full.md`](shared/threat_model/THREAT_MODEL_full.md)
- **Strict Inter-Service mTLS Overlay:** [`docker-compose.mtls.yml`](docker-compose.mtls.yml)
- **Required Security CI Gates:** [`ci-security-gates.yml`](.github/workflows/ci-security-gates.yml) & [`ci_branch_protection_guide.md`](security/docs/week12/task02_ci_branch_protection_guide.md)

## 🎯 Model Scope

For details on the 6 finalized detector models (covering video frame-level, video physiological, audio-visual sync, audio voice spoofing, text, and image), see [Model Scope Document](shared/docs/model_scope.md).

## 📝 Failure Notes

See [docs/failure_notes.md](docs/failure_notes.md) for per-detector failure tracking.

## 🚀 Getting Started

You need Git, Docker with Compose v2, and an internet connection for the first build. Nothing else has to be
installed: the setup commands below run Python inside a container. They work in bash and PowerShell; run them from the repository root.

### 1. Clone and create the secrets

```bash
git clone https://github.com/AEGIS-GRAD/AEGIS-The-shield-against-synthetic-media.git AEGIS
cd AEGIS
cp .env.example .env
docker run --rm -v "${PWD}:/repo" -w /repo python:3.11.18-slim python -m security.forensics.secret_policy init --env-file .env
```

Do not skip this step: the default `prod` profile refuses to start with missing or placeholder secrets. Never commit `.env`.

### 2. Download the model weights

The image and text detector weights (about 1.8 GB) are not in Git:

```bash
docker run --rm -v "${PWD}:/repo" -w /repo python:3.11.18-slim sh -c "pip install -q huggingface_hub==0.36.2 && python scripts/setup_models.py"
```

Every model must be listed as `READY` or `DOWNLOADED`.

### 3. Start the prod stack

```bash
docker compose up --build -d
docker compose ps
```

| Service | Address |
|---|---|
| Web interface | `http://localhost:3000` |
| API gateway (needs the `X-Internal-Token` header) | `http://localhost:8081` |
| Grafana (user `admin`, password `GF_SECURITY_ADMIN_PASSWORD` from `.env`) | `http://localhost:3001` |
| Prometheus | `http://localhost:9090` |

The orchestrator and the detectors are not reachable from the host in this profile. For local development, publish their
ports (`8000` to `8006`) with `docker compose -f docker-compose.yml -f docker-compose.dev.yml up --build -d`.

### 4. Start the live camera profile

The live gateway and the camera bridge share mTLS certificates. Create them **once**, before the first start; running this
again replaces the certificate authority, and every camera then needs new certificates.

```bash
docker run --rm -v "${PWD}:/repo" -w /repo python:3.11.18-slim sh -c "pip install -q cryptography==50.0.2 && python security/transport/generate_certs.py"
docker compose --profile live up --build -d
```

Check `http://localhost:8444/telemetry/health`, then open `http://localhost:3000/live`. The attack buttons on that page use
the injection token created in step 1.

### 5. Analyze a sample and verify its evidence offline

1. In the web interface, analyze `web/public/sample_videos/deepfake_feed.mp4` and download the signed evidence bundle from its report.
2. Save it in the repository root as `bundle.zip` and verify it with networking disabled:

   ```bash
   docker run --rm --network none --env-file .env -v "${PWD}:/repo:ro" -w /repo python:3.11.18-slim python tools/evidence_verifier/aegis_verify.py bundle.zip --verbose
   ```

To stop everything, run `docker compose --profile live down`. Evidence is kept in Docker volumes.
