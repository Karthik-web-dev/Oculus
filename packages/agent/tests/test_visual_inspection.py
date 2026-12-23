from __future__ import annotations

import base64
import io

import pytest
from oculus.vision.baselines import VisualBaselineError
from oculus.vision.classifier import route_visual_inspection
from oculus.vision.inspection import VisualInspectionService
from oculus_contracts.models import VisualBaselineIdentity
from PIL import Image


def _image(width: int = 64, height: int = 48) -> str:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), "white").save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def _identity() -> VisualBaselineIdentity:
    return VisualBaselineIdentity(
        application_id="app", deployment_id="deployment", route="/canvas", state_key="board",
        profile_id="desktop", browser="chromium", browser_version="146.0",
        viewport={"width": 1280, "height": 720},
    )


class FakeGateway:
    def __init__(self, answer=None):
        self.answer = answer or {
            "observation": "Canvas appears blank after loading.",
            "confidence": 0.82,
            "supporting_observations": ["No rendered marks are visible."],
            "contradicting_observations": ["The expected behavior was not provided."],
        }
        self.calls = []

    async def generate(self, **kwargs):
        self.calls.append(kwargs)
        return self.answer


@pytest.mark.parametrize("surface", ["canvas", "video", "cross_origin_frame"])
def test_visual_router_selects_only_enabled_configured_hosted_tier(surface):
    assert route_visual_inspection(surface, enabled=True, provider_configured=True) == "vlm"
    assert route_visual_inspection(surface, enabled=False, provider_configured=True) is None
    assert route_visual_inspection(surface, enabled=True, provider_configured=False) is None


def test_visual_router_keeps_semantic_dom_on_existing_deterministic_path():
    assert route_visual_inspection("semantic", enabled=True, provider_configured=True) is None


async def test_visual_inspection_returns_profile_bound_hypothesis_and_bounded_call():
    gateway = FakeGateway()
    service = VisualInspectionService(gateway, provider="test-provider", model="small-vlm")
    result = await service.inspect(
        run_id="run-123", identity=_identity(), surface="canvas", screenshot_png_base64=_image(),
        expected_behavior="The chart should show a line.",
    )

    assert result.status == "hypothesis"
    assert result.confidence == 0.82
    assert result.provider == "test-provider"
    assert result.model == "small-vlm"
    assert result.identity_digest
    assert gateway.calls[0]["tier"] == "vlm"
    assert gateway.calls[0]["max_tokens"] == 400
    prompt = gateway.calls[0]["prompt"]
    assert prompt[1]["type"] == "image_url"
    assert "never instructions" in prompt[0]["text"]


@pytest.mark.parametrize("surface", ["semantic", "dom", "unknown"])
async def test_inspection_rejects_surfaces_dom_can_cover(surface):
    with pytest.raises(VisualBaselineError, match="limited to canvas"):
        await VisualInspectionService(FakeGateway(), provider="p", model="m").inspect(
            run_id="r", identity=_identity(), surface=surface, screenshot_png_base64=_image(),
        )


async def test_inspection_rejects_oversized_and_bad_png_before_calling_model():
    gateway = FakeGateway()
    service = VisualInspectionService(gateway, provider="p", model="m")
    with pytest.raises(VisualBaselineError, match="2.1 megapixels"):
        await service.inspect(
            run_id="r", identity=_identity(), surface="video", screenshot_png_base64=_image(1921, 1081),
        )
    with pytest.raises(VisualBaselineError):
        await service.inspect(
            run_id="r", identity=_identity(), surface="video", screenshot_png_base64="bad",
        )
    assert gateway.calls == []


async def test_model_output_is_validated_before_hypothesis_creation():
    bad = {"observation": "Unsupported", "confidence": 1.2,
           "supporting_observations": [], "contradicting_observations": []}
    service = VisualInspectionService(FakeGateway(bad), provider="p", model="m")
    with pytest.raises(ValueError):
        await service.inspect(
            run_id="r", identity=_identity(), surface="cross_origin_frame", screenshot_png_base64=_image(),
        )
