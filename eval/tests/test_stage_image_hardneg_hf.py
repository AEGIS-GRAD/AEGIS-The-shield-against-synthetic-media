import csv
import json
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from eval.hardneg.hashing import sha256_file
from eval.scripts.stage_image_hardneg_hf import (
    DEFAULT_DISJOINT_JPEG_QUALITIES,
    DEFAULT_DISJOINT_RESIZE_SCALES,
    curate_from_iterators,
    validate_disjoint_augmentations,
)


def _make_distinct_image(seed: int, size: tuple[int, int] = (128, 128)) -> Image.Image:
    """Create a deterministic low-frequency block mosaic with a well-separated 64-bit dHash."""
    rng = np.random.default_rng(seed)
    grid = rng.integers(0, 256, size=(8, 9, 3), dtype=np.uint8)
    small = Image.fromarray(grid, mode="RGB")
    mosaic = small.resize(size, resample=Image.Resampling.NEAREST)
    arr = np.asarray(mosaic, dtype=np.int16) + rng.integers(-6, 7, size=(size[1], size[0], 3))
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode="RGB")


def _make_row(seed: int, label: str, model: str, row_id: str, image: Image.Image | None = None) -> dict:
    return {
        "image": image if image is not None else _make_distinct_image(seed),
        "label": label,
        "model": model,
        "row_id": row_id,
        "image_sha256": "",
        "type": "image",
        "release_date": "2026-01",
    }


def _minimal_cfg(tmp_path: Path) -> dict:
    return {
        "seed": 42,
        "val_ratio": 0.15,
        "near_dup": {
            "image_dhash_max_hamming": 6,
            "video_dhash_max_hamming": 8,
            "text_ngram_size": 5,
            "text_ngram_jaccard_max": 0.5,
        },
        "video": {"blocked_eval_generators": [], "protected_eval": {"manifests": [], "dirs": []}},
        "text": {"blocked_eval_generators": [], "protected_eval": {"manifests": [], "dirs": []}},
        "image": {
            "blocked_eval_generators": ["blocked_eval_gen"],
            "protected_eval": {"manifests": ["eval/manifests/image_gate_subset.jsonl"], "dirs": []},
        },
    }


def test_disjoint_augmentations_reject_eval_overlap():
    validate_disjoint_augmentations(DEFAULT_DISJOINT_JPEG_QUALITIES, DEFAULT_DISJOINT_RESIZE_SCALES)

    for bad_q in (25, 40, 50, 60, 75, 90):
        with pytest.raises(ValueError, match="JPEG"):
            validate_disjoint_augmentations([30, bad_q], [0.35])

    for bad_s in (0.25, 0.4, 0.5, 0.75):
        with pytest.raises(ValueError, match="resize"):
            validate_disjoint_augmentations([30, 45], [0.35, bad_s])


def test_whole_generator_holdout_excludes_test_generators_from_train_val(tmp_path: Path):
    heldout_gen = [
        _make_row(100, "real", "imagenet", "hg_r0"),
        _make_row(101, "real", "docci", "hg_r1"),
        _make_row(102, "fake", "midjourney-7", "hg_f0"),
        _make_row(103, "fake", "gpt-image-1.5", "hg_f1"),
    ]
    heldout_web = [
        _make_row(200, "real", "reddit", "hw_r0"),
        _make_row(201, "fake", "reddit", "hw_f0"),
    ]
    val_rows = [
        _make_row(300, "real", "laion", "v_r0"),
        _make_row(301, "fake", "midjourney-7", "v_f_leaked"),  # must be rejected
        _make_row(302, "fake", "sd-3.5", "v_f_ok"),
    ]
    train_rows = [
        _make_row(400, "real", "pexels", "t_r0"),
        _make_row(401, "real", "laion", "t_r1"),
        _make_row(402, "fake", "gpt-image-1.5", "t_f_leaked1"),  # must be rejected
        _make_row(403, "fake", "blocked_eval_gen", "t_f_leaked2"),  # must be rejected
        _make_row(404, "fake", "flux.1-dev", "t_f_ok0"),
        _make_row(405, "fake", "sdxl", "t_f_ok1"),
    ]

    out_dir = tmp_path / "staged"
    report = curate_from_iterators(
        output_dir=out_dir,
        train_iter=train_rows,
        val_iter=val_rows,
        heldout_gen_iter=heldout_gen,
        heldout_web_iter=heldout_web,
        train_per_class=2,
        val_per_class=1,
        heldout_gen_per_class=2,
        heldout_web_per_class=1,
        repo_root=tmp_path,
        cfg=_minimal_cfg(tmp_path),
    )

    assert report["status"] == "PASS"
    assert report["cross_split_audit"]["whole_generator_disjoint"] is True
    assert "midjourney-7" in report["blocked_train_generators"]
    assert "gpt-image-1.5" in report["blocked_train_generators"]
    assert "blocked_eval_gen" in report["blocked_train_generators"]
    assert report["rejections"]["train"]["generator_blocked"] == 2
    assert report["rejections"]["val"]["generator_blocked"] == 1

    with open(out_dir / "train_labels.csv", encoding="utf-8") as fh:
        train_gens = {r["generator"] for r in csv.DictReader(fh) if int(r["label"]) == 1}
    assert train_gens == {"flux.1-dev", "sdxl"}


def test_cross_split_sha256_and_dhash_leakage_rejected(tmp_path: Path):
    shared_img = _make_distinct_image(777)
    slightly_perturbed = Image.fromarray(
        np.clip(np.asarray(shared_img, dtype=np.int16) + 1, 0, 255).astype(np.uint8),
        mode="RGB",
    )

    heldout_gen = [
        _make_row(10, "real", "imagenet", "hg_r0", image=shared_img),
        _make_row(11, "fake", "z-image-turbo", "hg_f0"),
    ]
    heldout_web = [
        _make_row(20, "real", "reddit", "hw_r0"),
        _make_row(21, "fake", "reddit", "hw_f0"),
    ]
    val_rows = [
        _make_row(30, "real", "laion", "v_r_dup", image=shared_img.copy()),
        _make_row(31, "real", "laion", "v_r_near", image=slightly_perturbed),
        _make_row(32, "real", "laion", "v_r_ok"),
        _make_row(33, "fake", "sd-3.5", "v_f_ok"),
    ]
    train_rows = [
        _make_row(40, "real", "pexels", "t_r_src_dup", image=_make_distinct_image(4000)),
        _make_row(41, "real", "pexels", "t_r_ok"),
        _make_row(42, "fake", "flux.1-dev", "t_f_ok"),
    ]
    train_rows[0]["row_id"] = "hg_r0"

    report = curate_from_iterators(
        output_dir=tmp_path / "staged",
        train_iter=train_rows,
        val_iter=val_rows,
        heldout_gen_iter=heldout_gen,
        heldout_web_iter=heldout_web,
        train_per_class=1,
        val_per_class=1,
        heldout_gen_per_class=1,
        heldout_web_per_class=1,
        repo_root=tmp_path,
        cfg=_minimal_cfg(tmp_path),
    )

    assert report["status"] == "PASS"
    assert report["cross_split_audit"]["passed"] is True
    assert report["rejections"]["val"].get("cross_split_neardup", 0) >= 2
    assert report["rejections"]["train"].get("source_overlap", 0) == 1


def test_protected_smoke_fixture_rejected_from_train(tmp_path: Path):
    gate_img_path = tmp_path / "eval" / "manifests" / "smoke_fixtures" / "images" / "smoke0.png"
    gate_img_path.parent.mkdir(parents=True, exist_ok=True)
    smoke_img = _make_distinct_image(999)
    smoke_img.save(gate_img_path, format="PNG")
    smoke_sha = sha256_file(gate_img_path)

    gate_manifest = tmp_path / "eval" / "manifests" / "image_gate_subset.jsonl"
    gate_manifest.write_text(
        json.dumps(
            {
                "sample_id": "smoke_protected_0",
                "path": "eval/manifests/smoke_fixtures/images/smoke0.png",
                "label": 1,
                "sha256": smoke_sha,
            }
        )
        + "\n",
        encoding="utf-8",
    )

    report = curate_from_iterators(
        output_dir=tmp_path / "staged",
        train_iter=[
            _make_row(1, "real", "laion", "tr_r0"),
            _make_row(2, "fake", "sdxl", "tr_f_smoke", image=smoke_img.copy()),
            _make_row(3, "fake", "sdxl", "tr_f_clean"),
        ],
        val_iter=[_make_row(4, "real", "laion", "v_r0"), _make_row(5, "fake", "sdxl", "v_f0")],
        heldout_gen_iter=[
            _make_row(6, "real", "imagenet", "hg_r0"),
            _make_row(7, "fake", "midjourney-7", "hg_f0"),
        ],
        heldout_web_iter=[
            _make_row(8, "real", "reddit", "hw_r0"),
            _make_row(9, "fake", "reddit", "hw_f0"),
        ],
        train_per_class=1,
        val_per_class=1,
        heldout_gen_per_class=1,
        heldout_web_per_class=1,
        repo_root=tmp_path,
        cfg=_minimal_cfg(tmp_path),
    )

    assert report["status"] == "PASS"
    assert report["gate_subset_indexed"] == 1
    assert report["rejections"]["train"].get("sha256_overlap", 0) >= 1


def test_balanced_curation_passes_task7_audit_and_writes_manifests(tmp_path: Path):
    out_dir = tmp_path / "staged"
    report = curate_from_iterators(
        output_dir=out_dir,
        train_iter=[
            _make_row(1, "real", "laion", "tr_r0"),
            _make_row(2, "real", "pexels", "tr_r1"),
            _make_row(3, "fake", "sdxl", "tr_f0"),
            _make_row(4, "fake", "flux.1-dev", "tr_f1"),
            _make_row(5, "fake", "sd-3.5", "tr_f_extra"),
        ],
        val_iter=[
            _make_row(10, "real", "laion", "v_r0"),
            _make_row(11, "fake", "sdxl", "v_f0"),
        ],
        heldout_gen_iter=[
            _make_row(20, "real", "imagenet", "hg_r0"),
            _make_row(21, "fake", "z-image-turbo", "hg_f0"),
        ],
        heldout_web_iter=[
            _make_row(30, "real", "reddit", "hw_r0"),
            _make_row(31, "fake", "reddit", "hw_f0"),
        ],
        train_per_class=2,
        val_per_class=1,
        heldout_gen_per_class=1,
        heldout_web_per_class=1,
        repo_root=tmp_path,
        cfg=_minimal_cfg(tmp_path),
    )

    assert report["status"] == "PASS"
    assert report["counts"] == {
        "train": 4,
        "val": 2,
        "heldout_generators": 2,
        "heldout_web_reddit": 2,
    }
    assert report["task7_audit"]["passed"] is True
    assert report["protected_eval_immutability"]["intact"] is True

    for fname in (
        "labels.csv",
        "train_labels.csv",
        "val_labels.csv",
        "heldout_generators_labels.csv",
        "heldout_web_reddit_labels.csv",
        "curation_audit.json",
    ):
        assert (out_dir / fname).is_file(), f"Missing {fname}"


def test_lazy_factory_and_un_decoded_image_bytes(tmp_path: Path):
    from io import BytesIO

    def _to_bytes_row(seed: int, label: str, model: str, row_id: str) -> dict:
        buf = BytesIO()
        _make_distinct_image(seed).save(buf, format="PNG")
        return {
            "image": {"bytes": buf.getvalue(), "path": None},
            "label": label,
            "model": model,
            "row_id": row_id,
            "image_sha256": "",
            "type": "image",
            "release_date": "2026-01",
        }

    called_order: list[str] = []

    def _make_factory(name: str, rows: list[dict]):
        def _factory():
            called_order.append(name)
            return iter(rows)
        return _factory

    report = curate_from_iterators(
        output_dir=tmp_path / "staged_lazy",
        train_iter=_make_factory("train", [_to_bytes_row(1, "real", "laion", "tr_r0"), _to_bytes_row(2, "fake", "sdxl", "tr_f0")]),
        val_iter=_make_factory("val", [_to_bytes_row(10, "real", "laion", "v_r0"), _to_bytes_row(11, "fake", "sdxl", "v_f0")]),
        heldout_gen_iter=_make_factory("heldout_gen", [_to_bytes_row(20, "real", "imagenet", "hg_r0"), _to_bytes_row(21, "fake", "midjourney-7", "hg_f0")]),
        heldout_web_iter=_make_factory("heldout_web", [_to_bytes_row(30, "real", "reddit", "hw_r0"), _to_bytes_row(31, "fake", "reddit", "hw_f0")]),
        train_per_class=1,
        val_per_class=1,
        heldout_gen_per_class=1,
        heldout_web_per_class=1,
        repo_root=tmp_path,
        cfg=_minimal_cfg(tmp_path),
    )

    assert report["status"] == "PASS"
    assert called_order == ["heldout_gen", "heldout_web", "val", "train"]


def test_iter_parquet_file_rows_low_ram_and_early_exit(tmp_path: Path):
    from io import BytesIO

    import pyarrow as pa
    import pyarrow.parquet as pq

    from eval.scripts.stage_image_hardneg_hf import _iter_parquet_file_rows

    def _png_bytes(seed: int) -> bytes:
        buf = BytesIO()
        _make_distinct_image(seed).save(buf, format="PNG")
        return buf.getvalue()

    img_struct_type = pa.struct([("bytes", pa.binary()), ("path", pa.string())])
    schema = pa.schema(
        [
            ("image", img_struct_type),
            ("prompt", pa.string()),
            ("label", pa.string()),
            ("model", pa.string()),
            ("type", pa.string()),
            ("release_date", pa.string()),
            ("row_id", pa.string()),
            ("image_sha256", pa.string()),
        ]
    )

    parquet_path = tmp_path / "openfake_sample.parquet"
    batches = [
        [
            {"image": {"bytes": _png_bytes(1), "path": None}, "prompt": "p1", "label": "real", "model": "laion", "type": "image", "release_date": "2026-01", "row_id": "r1", "image_sha256": ""},
            {"image": {"bytes": _png_bytes(2), "path": None}, "prompt": "p2", "label": "fake", "model": "sdxl", "type": "image", "release_date": "2026-01", "row_id": "f1", "image_sha256": ""},
            {"image": {"bytes": _png_bytes(3), "path": None}, "prompt": "p3", "label": "real", "model": "pexels", "type": "image", "release_date": "2026-01", "row_id": "r2", "image_sha256": ""},
        ],
        [
            {"image": {"bytes": _png_bytes(4), "path": None}, "prompt": "p4", "label": "fake", "model": "flux.1-dev", "type": "image", "release_date": "2026-01", "row_id": "f2", "image_sha256": ""},
            {"image": {"bytes": _png_bytes(5), "path": None}, "prompt": "p5", "label": "real", "model": "laion", "type": "image", "release_date": "2026-01", "row_id": "r3", "image_sha256": ""},
            {"image": {"bytes": _png_bytes(6), "path": None}, "prompt": "p6", "label": "fake", "model": "sd-3.5", "type": "image", "release_date": "2026-01", "row_id": "f3", "image_sha256": ""},
        ],
    ]

    with pq.ParquetWriter(parquet_path, schema) as writer:
        for batch_rows in batches:
            writer.write_table(pa.Table.from_pylist(batch_rows, schema=schema))

    # Measure PyArrow pool baseline after ParquetWriter (mimalloc retains a static 64-byte buffer).
    baseline_alloc = pa.default_memory_pool().bytes_allocated()

    # Deterministic ordering for the same seed and unused 'prompt' column skipped.
    with open(parquet_path, "rb") as fh1, open(parquet_path, "rb") as fh2:
        rows_a = list(_iter_parquet_file_rows(fh1, seed=123))
        rows_b = list(_iter_parquet_file_rows(fh2, seed=123))
    assert [r["row_id"] for r in rows_a] == [r["row_id"] for r in rows_b]
    assert len(rows_a) == 6
    assert "prompt" not in rows_a[0]
    assert isinstance(rows_a[0]["image"]["bytes"], bytes)

    # Early break mid-row-group must release PyArrow memory pool allocations cleanly.
    with open(parquet_path, "rb") as fh:
        gen = _iter_parquet_file_rows(fh, seed=7)
        first = next(gen)
        assert first["row_id"] in {"r1", "f1", "r2", "f2", "r3", "f3"}
        gen.close()
    assert pa.default_memory_pool().bytes_allocated() == baseline_alloc

    # End-to-end integration with curate_from_iterators.
    def _pq_factory(path: Path, seed: int, label_override: str | None = None, model_override: str | None = None):
        def _factory():
            with open(path, "rb") as fh:
                for row in _iter_parquet_file_rows(fh, seed=seed):
                    if label_override is not None:
                        row["label"] = label_override
                    if model_override is not None:
                        row["model"] = model_override
                    yield row
        return _factory

    # Build separate tiny parquet files per split so hashes/ids don't collide across splits.
    def _write_split_pq(name: str, items: list[dict]) -> Path:
        p = tmp_path / f"{name}.parquet"
        with pq.ParquetWriter(p, schema) as w:
            w.write_table(pa.Table.from_pylist(items, schema=schema))
        return p

    def _item(seed: int, label: str, model: str, rid: str) -> dict:
        return {
            "image": {"bytes": _png_bytes(seed), "path": None},
            "prompt": "unused",
            "label": label,
            "model": model,
            "type": "image",
            "release_date": "2026-01",
            "row_id": rid,
            "image_sha256": "",
        }

    p_tr = _write_split_pq("tr", [_item(10, "real", "laion", "tr_r0"), _item(11, "fake", "sdxl", "tr_f0")])
    p_va = _write_split_pq("va", [_item(20, "real", "pexels", "va_r0"), _item(21, "fake", "flux.1-dev", "va_f0")])
    p_hg = _write_split_pq("hg", [_item(30, "real", "imagenet", "hg_r0"), _item(31, "fake", "midjourney-7", "hg_f0")])
    p_hw = _write_split_pq("hw", [_item(40, "real", "reddit", "hw_r0"), _item(41, "fake", "reddit", "hw_f0")])

    report = curate_from_iterators(
        output_dir=tmp_path / "staged_pq",
        train_iter=_pq_factory(p_tr, seed=1),
        val_iter=_pq_factory(p_va, seed=2),
        heldout_gen_iter=_pq_factory(p_hg, seed=3),
        heldout_web_iter=_pq_factory(p_hw, seed=4),
        train_per_class=1,
        val_per_class=1,
        heldout_gen_per_class=1,
        heldout_web_per_class=1,
        repo_root=tmp_path,
        cfg=_minimal_cfg(tmp_path),
    )
    assert report["status"] == "PASS"
    assert report["cross_split_audit"]["whole_generator_disjoint"] is True
    assert pa.default_memory_pool().bytes_allocated() == baseline_alloc

