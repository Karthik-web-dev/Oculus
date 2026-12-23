"""Immutable, environment-keyed PNG baselines and deterministic comparisons."""
from __future__ import annotations

import base64
import binascii
import hashlib
import io
import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Literal
from uuid import uuid4

from oculus_contracts.models import VisualBaselineIdentity
from PIL import Image, ImageChops, UnidentifiedImageError

MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_IMAGE_PIXELS = 8_294_400
MAX_IMAGE_WIDTH = 3840
MAX_IMAGE_HEIGHT = 2160


class VisualBaselineError(ValueError):
    """A client image or immutable baseline is invalid."""


def _image_bytes(encoded: str) -> bytes:
    if len(encoded) > (MAX_IMAGE_BYTES * 4 // 3 + 8):
        raise VisualBaselineError("PNG image exceeds the 10 MiB limit")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise VisualBaselineError("screenshot must be valid base64") from exc
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise VisualBaselineError("PNG image must be between 1 byte and 10 MiB")
    return data


def _validate_png(data: bytes) -> tuple[int, int]:
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format != "PNG":
                raise VisualBaselineError("screenshot must be a PNG image")
            width, height = image.size
            if (width < 1 or height < 1 or width > MAX_IMAGE_WIDTH or height > MAX_IMAGE_HEIGHT
                    or width * height > MAX_IMAGE_PIXELS):
                raise VisualBaselineError("PNG dimensions exceed the supported 3840x2160 / 8.3 MP limit")
            image.verify()
        return width, height
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise VisualBaselineError("screenshot is not a valid PNG") from exc


def _normalize_png(data: bytes) -> bytes:
    """Re-encode pixels only, removing input PNG text/profile/EXIF metadata."""
    try:
        with Image.open(io.BytesIO(data)) as image:
            normalized = image.convert("RGBA")
            output = io.BytesIO()
            normalized.save(output, format="PNG", optimize=False)
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise VisualBaselineError("screenshot is not a valid PNG") from exc
    result = output.getvalue()
    if len(result) > MAX_IMAGE_BYTES:
        raise VisualBaselineError("normalized PNG exceeds the 10 MiB limit")
    return result


def _identity_key(identity: VisualBaselineIdentity) -> str:
    payload = json.dumps(identity.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class VisualBaselineStore:
    """Filesystem-backed baselines. Creation is exclusive and never overwrites."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve() / "visual-baselines"
        self.candidates = root.resolve() / "visual-candidates"

    def create(self, identity: VisualBaselineIdentity, encoded: str) -> dict:
        data = _image_bytes(encoded)
        width, height = _validate_png(data)
        data = _normalize_png(data)
        baseline_id = _identity_key(identity)
        directory = self.root / baseline_id
        self.root.mkdir(parents=True, exist_ok=True)
        manifest = {
            "schema_version": 1,
            "baseline_id": baseline_id,
            "identity_digest": baseline_id,
            "browser": identity.browser,
            "browser_version": identity.browser_version,
            "profile_id": identity.profile_id,
            "viewport": identity.viewport,
            "width": width,
            "height": height,
            "sha256": hashlib.sha256(data).hexdigest(),
        }
        # Publish the complete directory with one same-volume rename. Concurrent
        # creators may stage at once, but exactly one can publish this identity.
        with tempfile.TemporaryDirectory(dir=self.root, prefix=f".{baseline_id}.") as staging_name:
            staging = Path(staging_name)
            (staging / "baseline.png").write_bytes(data)
            (staging / "manifest.json").write_text(
                json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8",
            )
            try:
                os.rename(staging, directory)
            except OSError as exc:
                # POSIX reports ENOTEMPTY when a concurrent publisher wins this
                # directory rename. Windows generally reports FileExistsError.
                if not directory.is_dir():
                    raise
                raise FileExistsError(
                    "a baseline already exists for this exact execution identity"
                ) from exc
        return {"baseline_id": baseline_id, "width": width, "height": height, "created": True}

    def compare(self, identity: VisualBaselineIdentity, encoded: str, *, threshold: float = 0.001) -> dict:
        candidate = _image_bytes(encoded)
        width, height = _validate_png(candidate)
        candidate = _normalize_png(candidate)
        baseline_id = _identity_key(identity)
        directory = self.root / baseline_id
        manifest_path, image_path = directory / "manifest.json", directory / "baseline.png"
        if not manifest_path.is_file() or not image_path.is_file():
            return {"status": "INELIGIBLE", "reason": "no baseline exists for this exact execution identity"}
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            baseline = image_path.read_bytes()
            if (manifest.get("schema_version") != 1 or manifest.get("baseline_id") != baseline_id
                    or manifest.get("identity_digest") != baseline_id
                    or manifest.get("browser") != identity.browser
                    or manifest.get("browser_version") != identity.browser_version
                    or len(baseline) > MAX_IMAGE_BYTES
                    or hashlib.sha256(baseline).hexdigest() != manifest.get("sha256")):
                raise VisualBaselineError("baseline manifest or image integrity check failed")
            base_width, base_height = _validate_png(baseline)
        except (OSError, ValueError, TypeError, json.JSONDecodeError, VisualBaselineError):
            return {"status": "INELIGIBLE", "reason": "stored baseline is missing, corrupt, or incompatible"}
        if (width, height) != (base_width, base_height):
            return {"status": "INELIGIBLE", "reason": "screenshot dimensions differ from the baseline"}

        with Image.open(io.BytesIO(baseline)) as image:
            reference = image.convert("RGBA")
        with Image.open(io.BytesIO(candidate)) as image:
            current = image.convert("RGBA")
        difference = ImageChops.difference(reference, current)
        mask = difference.convert("RGB").point(lambda channel: 255 if channel > 16 else 0).convert("L")
        changed_pixels = mask.histogram()[255]
        total_pixels = width * height
        ratio = changed_pixels / total_pixels
        bbox = mask.getbbox()
        status: Literal["MATCH", "DIFF"] = "DIFF" if ratio > threshold else "MATCH"
        candidate_id = uuid4().hex
        diff_relative: str | None = None
        if status == "DIFF":
            self.candidates.mkdir(parents=True, exist_ok=True)
            diff = Image.new("RGBA", (width, height), (255, 255, 255, 255))
            diff.paste((220, 35, 35, 170), (0, 0, width, height), mask)
            diff_path = self.candidates / f"{candidate_id}.png"
            diff.save(diff_path, format="PNG", optimize=True)
            diff_relative = f"visual-candidates/{candidate_id}.png"
        return {
            "status": status,
            "baseline_id": baseline_id,
            "changed_pixel_ratio": round(ratio, 8),
            "changed_pixels": changed_pixels,
            "total_pixels": total_pixels,
            "changed_bounds": list(bbox) if bbox else None,
            "threshold": threshold,
            "diff_artifact": diff_relative,
            "candidate_id": candidate_id,
        }

    def diff_path(self, candidate_id: str) -> Path | None:
        if not re.fullmatch(r"[a-f0-9]{32}", candidate_id):
            return None
        path = self.candidates / f"{candidate_id}.png"
        return path if path.is_file() else None

    def delete_baseline(self, baseline_id: str) -> bool:
        if not re.fullmatch(r"[a-f0-9]{64}", baseline_id):
            return False
        directory = self.root / baseline_id
        if not directory.is_dir() or directory.is_symlink():
            return False
        shutil.rmtree(directory)
        return True

    def delete_diff(self, candidate_id: str) -> bool:
        path = self.diff_path(candidate_id)
        if path is None:
            return False
        path.unlink()
        return True
