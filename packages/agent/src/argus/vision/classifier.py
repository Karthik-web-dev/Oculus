"""Route only visual surfaces that semantic DOM inspection cannot cover."""


def route_visual_inspection(surface: str, *, enabled: bool, provider_configured: bool) -> str | None:
    """Select the hosted tier only after explicit opt-in and route configuration."""
    if not enabled or not provider_configured:
        return None
    if surface in {"canvas", "video", "cross_origin_frame"}:
        return "vlm"
    return None


def classify_surface(tag_name: str, cross_origin: bool = False) -> str:
    if cross_origin:
        return "cross_origin_frame"
    return {"canvas": "canvas", "video": "video"}.get(tag_name.lower(), "semantic")
