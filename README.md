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

1. Clone the repository:
   ```bash
   git clone https://github.com/user/AEGIS.git
   cd AEGIS
   ```
2. Verify / download detector model weights:
   ```bash
   python scripts/setup_models.py
   ```
3. Start the entire system (all detector microservices, orchestrator, and web interface):
   ```bash
   docker compose up --build -d
   ```
4. Access the services:
   - **Web Interface**: `http://localhost:3000`
   - **Orchestrator API**: `http://localhost:8000`
   - **API Gateway**: `http://localhost:8081`
   - **Grafana Observability Dashboard**: `http://localhost:3001` (admin / admin)

