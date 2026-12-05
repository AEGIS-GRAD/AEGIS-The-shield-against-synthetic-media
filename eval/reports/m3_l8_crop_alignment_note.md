# M3-L8: 1.3x Video Face-Crop Alignment — Held-Out Slice Note

- **Checkpoint**: `detectors/video-classifier/models/efficientnet_b0_df40_finetuned.pth`
- **Shared Module**: `shared/video_preprocessing.py` (`margin=1.3`, `cv2.INTER_AREA`, `256->224` center crop, ImageNet normalization)
- **Held-Out Slice**: 286 frames sampled every 5th frame from `web/public/sample_videos/` (`authentic_feed.mp4` [label=0], `deepfake_feed.mp4` [label=1], `manipulated_feed.mp4` [label=1]), evaluated with MTCNN face detection (`facenet_pytorch`).

| Pipeline | Margin / Resize | ROC-AUC | Recall @ 0.5 |
| :--- | :--- | :---: | :---: |
| **Before** (legacy inference) | `1.0x`, `INTER_LINEAR` (`224x224`) | `0.7243` | `0.4709` |
| **After** (shared 1.3x) | `1.3x`, `INTER_AREA` (`256->224`) | `0.5798` | `0.1693` |
| **Delta** | — | `-0.1445` | `-0.3016` |

## Observation
- On this 3-video sample slice (without DF40's 5-point landmark rotation alignment), expanding the MTCNN crop to `1.3x` with `cv2.INTER_AREA` (`256->224`) reduced AUC by `0.1445` and Recall @ 0.5 by `0.3016` relative to the tight `1.0x` crop.
- Both training-eval, live inference, edge pipeline, and Grad-CAM now execute the exact same `shared/video_preprocessing.py` codepath (verified by `detectors/video-classifier/tests/test_preprocessing_parity.py`). When your full DF40/FF++ held-out video dataset is mounted, re-run `eval/scripts/measure_crop_alignment_impact.py` on that manifest to measure the effect on full-scale uncropped held-out videos.