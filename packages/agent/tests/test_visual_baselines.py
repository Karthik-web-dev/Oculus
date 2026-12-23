from __future__ import annotations

import base64
import io
import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from oculus.vision.baselines import VisualBaselineError, VisualBaselineStore
from oculus_contracts.models import VisualBaselineIdentity
from PIL import Image, PngImagePlugin
from pydantic import ValidationError


def _png(color: tuple[int, int, int] = (255, 255, 255), *, size: tuple[int, int] = (16, 12)) -> str:
    image = Image.new("RGB", size, color)
    output = io.BytesIO()
    image.save(output, format="PNG")
    return base64.b64encode(output.getvalue()).decode("ascii")


def _identity(**changes) -> VisualBaselineIdentity:
    values = {
        "application_id": "app-private-label",
        "deployment_id": "deploy-private-label",
        "route": "/catalog",
        "state_key": "catalog-empty-state",
        "profile_id": "desktop-chromium",
        "browser": "chromium",
        "browser_version": "146.0.0",
        "viewport": {"width": 1280, "height": 720},
        "locale": "en-US",
        "timezone": "UTC",
        "color_scheme": "light",
        "animations": "disabled",
        "full_page": False,
    }
    values.update(changes)
    return VisualBaselineIdentity(**values)


def test_same_environment_identical_image_matches(tmp_path):
    store = VisualBaselineStore(tmp_path)
    identity = _identity()
    created = store.create(identity, _png())
    result = store.compare(identity, _png())

    assert created["created"] is True
    assert result["status"] == "MATCH"
    assert result["changed_pixel_ratio"] == 0
    assert result["changed_bounds"] is None
    assert result["diff_artifact"] is None


def test_controlled_pixel_change_has_stable_ratio_bounds_and_diff(tmp_path):
    store = VisualBaselineStore(tmp_path)
    identity = _identity()
    store.create(identity, _png())
    candidate = Image.new("RGB", (16, 12), "white")
    for x in range(4, 8):
        for y in range(3, 6):
            candidate.putpixel((x, y), (0, 0, 0))
    output = io.BytesIO()
    candidate.save(output, format="PNG")
    encoded = base64.b64encode(output.getvalue()).decode("ascii")

    result = store.compare(identity, encoded)

    assert result["status"] == "DIFF"
    assert result["changed_pixel_ratio"] == 0.0625
    assert result["changed_pixels"] == 12
    assert result["changed_bounds"] == [4, 3, 8, 6]
    assert store.diff_path(result["candidate_id"]).is_file()


@pytest.mark.parametrize("changes", [
    {"browser_version": "147.0.0"},
    {"viewport": {"width": 1365, "height": 768}},
    {"deployment_id": "deploy-next"},
    {"color_scheme": "dark"},
    {"locale": "fr-FR"},
    {"route": "/catalog/item"},
])
def test_identity_drift_has_no_baseline(tmp_path, changes):
    store = VisualBaselineStore(tmp_path)
    store.create(_identity(), _png())
    result = store.compare(_identity(**changes), _png())
    assert result == {"status": "INELIGIBLE", "reason": "no baseline exists for this exact execution identity"}


def test_immutable_baseline_cannot_be_replaced_and_metadata_omits_raw_identity(tmp_path):
    store = VisualBaselineStore(tmp_path)
    identity = _identity()
    created = store.create(identity, _png())
    with pytest.raises(FileExistsError):
        store.create(identity, _png((0, 0, 0)))
    manifest = json.loads((store.root / created["baseline_id"] / "manifest.json").read_text())
    assert "app-private-label" not in json.dumps(manifest)
    assert "deploy-private-label" not in json.dumps(manifest)
    assert "/catalog" not in json.dumps(manifest)


def test_baseline_reencoding_removes_png_text_metadata(tmp_path):
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("Private-Comment", "sensitive operator note")
    image = Image.new("RGB", (16, 12), "white")
    output = io.BytesIO()
    image.save(output, format="PNG", pnginfo=metadata)
    encoded = base64.b64encode(output.getvalue()).decode("ascii")
    store = VisualBaselineStore(tmp_path)
    created = store.create(_identity(), encoded)
    with Image.open(store.root / created["baseline_id"] / "baseline.png") as saved:
        assert "Private-Comment" not in saved.info


def test_concurrent_creation_reserves_identity_once(tmp_path):
    identity = _identity()
    store = VisualBaselineStore(tmp_path)

    def create():
        try:
            return store.create(identity, _png())["created"]
        except FileExistsError:
            return False

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: create(), range(8)))
    assert results.count(True) == 1
    assert results.count(False) == 7


def test_corrupt_and_dimension_mismatched_baselines_are_ineligible(tmp_path):
    store = VisualBaselineStore(tmp_path)
    identity = _identity()
    baseline = store.create(identity, _png())
    (store.root / baseline["baseline_id"] / "baseline.png").write_bytes(b"not a png")
    assert store.compare(identity, _png())["status"] == "INELIGIBLE"

    identity_two = _identity(state_key="different")
    store.create(identity_two, _png())
    result = store.compare(identity_two, _png(size=(15, 12)))
    assert result == {"status": "INELIGIBLE", "reason": "screenshot dimensions differ from the baseline"}


def test_invalid_png_and_oversized_dimensions_are_rejected(tmp_path):
    store = VisualBaselineStore(tmp_path)
    with pytest.raises(VisualBaselineError):
        store.create(_identity(), base64.b64encode(b"not an image").decode())
    with pytest.raises(VisualBaselineError, match="dimensions exceed"):
        store.create(_identity(), _png(size=(3841, 1)))


@pytest.mark.parametrize("route", ["catalog", "/catalog?token=secret", "/catalog#anchor"])
def test_identity_rejects_route_without_safe_absolute_path(route):
    with pytest.raises(ValidationError):
        _identity(route=route)
