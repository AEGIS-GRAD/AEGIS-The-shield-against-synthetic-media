# Court-Admissible Demo Bundles

Eight signed evidence bundles made from **real detections** on media in this repository: three genuine, five tampered.
You can check them on any computer with Python 3.10 or newer. You do not need AEGIS, Docker, internet access or `pip install`.

| Bundle | Must | What it shows |
|---|---|---|
| `genuine_video.zip` | PASS | Video detection with 3 Grad-CAM overlays. Verdict `UNCERTAIN` (0.4646) |
| `genuine_image.zip` | PASS | Image detection. Verdict `AUTHENTIC` (0.0003) |
| `genuine_text.zip` | PASS | Text detection. Verdict `SYNTHETIC` (0.7395) |
| `tampered_text_edited_narrative.zip` | FAIL | Judge narrative rewritten to say the media is authentic |
| `tampered_video_swapped_overlay.zip` | FAIL | One Grad-CAM overlay replaced with another frame's overlay |
| `tampered_image_altered_timestamp.zip` | FAIL | Trusted timestamp moved back one year |
| `tampered_text_edited_narrative_resigned.zip` | FAIL | Narrative rewritten everywhere, then every hash and HMAC recomputed |
| `tampered_image_backdated_resigned.zip` | FAIL | Record creation time moved back one year, then every hash and HMAC recomputed |

"PASS" means the bundle is unmodified and was signed by the demo node. It does not mean the media is real:
the video bundle passes, and its verdict is `UNCERTAIN`.

## Verify (about one minute)

1. Copy this folder (`court_demo/`) and [`aegis_verify.py`](../aegis_verify.py) into an empty folder, with `aegis_verify.py` inside `court_demo/`.
2. Get `court_demo_checksums.sha256` **separately**: from [`security/docs/week15/`](../../../security/docs/week15/court_demo_checksums.sha256) on GitHub, or from the person who gave you the bundles, over another channel. Do not accept a copy packed with the bundles, because whoever changed a bundle could have changed that copy too.
3. In `court_demo/`, run:

   ```bash
   python verify_demo.py --checksums path/to/court_demo_checksums.sha256 --confirm "Your Name"
   ```

It must end with `Result: ALL AS EXPECTED (8 bundles)`. Send the `confirmation_<name>.json` it writes to the demo owner.

## Verify one bundle by hand, using only `aegis_verify.py`

```bash
python aegis_verify.py bundles/genuine_video.zip --trusted-keys trust/trusted_keys.json --tsa-cert trust/tsa.crt --require-authenticity --require-court-bundle --require-timestamp --verbose
```

Exit code `0` is PASS and `1` is FAIL. Change the file name to try the others; a failure names the tampered file.
If your shell has `AEGIS_VAULT_SIGNING_KEY` set, unset it first, or the tool uses that key and reports a key ID mismatch.

## What to know before a demo

- **Always pass `--trusted-keys` and `--tsa-cert`.** The HMAC key in these bundles is the published development key, so nobody has to share a secret to verify them. That also means anyone can redo the HMACs, which is what the two `_resigned` bundles do. They are caught by the timestamp and the Ed25519 seal, whose private keys were deleted after staging.
- **The timestamp is from a demo authority** created for this set, not a public one. For a real case, use an accredited RFC 3161 authority.
- **How the detections were made:** the real detector services ran on localhost with the frozen model weights, followed by the Judge in its deterministic (non-LLM) mode. Scores, model versions and weight hashes are in each `evidence.json`, and the settings are in [`stage_demo_bundles.py`](stage_demo_bundles.py).
- **Restaging** creates new keys, so every bundle and checksum changes and earlier confirmations no longer apply.
