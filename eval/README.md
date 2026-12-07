This folder is dedicated to the evaluation and benchmarking of the AEGIS system. It contains scripts for running automated benchmarks and Jupyter notebooks for detailed evaluation analysis. Additionally, it holds documentation related to the datasets used for testing and training. It also serves as the centralized location for tracking results and performance metrics over time.

## Tampered-stream fixtures (live-feed integrity)

`security/attacks/generate_attack_streams.py` builds the labelled attack streams used by the surveillance benchmarks and tests (SR-03 in `shared/threat_model/THREAT_MODEL_full.md`). Since Month 4 (Cyber Task 6, M2-L13) they are cut from **real recordings only**: there is no synthetic fallback, and nothing downstream may read integrity results from the scenario name.

```bash
python security/attacks/generate_attack_streams.py --clean            # default sources, 150 frames, source fps
python security/attacks/generate_attack_streams.py --fps 30           # what CI runs
python security/attacks/generate_attack_streams.py --install-baseline # also rewrite the enrolled camera-001 PRNU baseline
```

Sources (committed): camera A `web/public/sample_videos/authentic_feed.mp4`, other camera B `manipulated_feed.mp4`, foreign sensor C `deepfake_feed.mp4`. Output goes to `security/fixtures/tampered_streams/` (gitignored, about 96 MB, so regenerate rather than commit):

| Scenario | What the attacker did | Metadata | Chain field |
| :--- | :--- | :--- | :--- |
| `clean` | Nothing (reference stream) | continuous | camera's own links |
| `splice_carried` / `splice_forged` | Replaced a segment with camera B footage | kept / rewritten | B's links / genuine live links kept |
| `replay_carried` / `replay_forged` | Replaced a segment with earlier camera A footage | kept / rewritten | original links / genuine live links kept |
| `reorder_carried` / `reorder_forged` | Swapped two adjacent blocks of frames | kept / rewritten | original links / genuine live links kept |
| `prnu_splice` | Segment from sensor C; attacker controls the capture path | rewritten | **re-linked**, so it verifies; only PRNU can catch it |
| `auth_bypass` | Genuine bytes presented with bad device credentials | continuous | camera's own links; mTLS must refuse it |

Each `<scenario>/` holds `stream.mkv` (FFV1, lossless) and `manifest.csv`, one row per delivered frame:

| Column | Meaning |
| :--- | :--- |
| `position` | Frame index in decode order |
| `sequence_number` / `timestamp_ms` | Metadata the frame carries, as a stream header would |
| `chain_hash` | The hash-chain link the frame carries: `SHA-256(prev_link_hex || raw BGR bytes)`, genesis `SHA-256(b"AEGIS_GENESIS")`. Whether it verifies is for the verifier to find out |
| `frame_sha256` | SHA-256 of the decoded BGR frame |
| `is_tampered`, `tamper_type`, `source_ref` | Ground truth for scoring only (`A:<i>`, `B:<i>`, `C:<i>`) |

`index.csv` has one row per scenario (paths, `fps`, `chain_mode`, `num_tampered`, `first_tampered_position`, segment). `provenance.json` records the generator SHA-256, git commit, tool versions, source SHA-256s and per-scenario stream/manifest/frame digests, plus the enrolled PRNU baseline (`baselines/camera-001.npy`, built from camera frames 300-329, which are never streamed).

Get integrity results from the bytes with `security/stream_integrity/byte_integrity.py` (`analyze_fixture`, `iter_stream_integrity`); `security/tests/test_fixture_provenance.py` pins all of the above.

Hash **decoded frames**, not the `.mkv` file: decoded frames are byte-identical across runs, but the container embeds a random segment ID, so file hashes change on every run (`provenance.json` records the hashes of the files written in that run).
