"""Visual Interpreter Generator Native Skill — tools for image analysis and mockup generation."""

from __future__ import annotations

import asyncio
import logging

from kazma_core.agent.tool_refusal import RefusedBeforeEffect, effect_unknown
from kazma_core.errors import described_error

from kazma_core.tools.vision_analyze import analyze_image
from kazma_core.tools.image_gen import generate_image
from kazma_core.agent.tool_scope import resolve_in_scope

logger = logging.getLogger(__name__)


async def analyze_local_image(path: str, query: str = "Describe this image in detail.") -> str:
    """Analyze a local screenshot, diagram, or chart and answer visual/structural questions.

    Args:
        path: Path to the image file (or URL).
        query: Specific question or description request about the image.

    Returns:
        Structured textual description of the image content.
    """
    from kazma_core.documents.image_inputs import in_kazma_folder

    if not path.startswith(("http://", "https://")) and not await asyncio.to_thread(
            in_kazma_folder, path, ("images",)):
        p, scope_err = await resolve_in_scope(path, "reads")
        if scope_err:
            return scope_err

        if not await asyncio.to_thread(p.exists):
            return f"Error: Image file not found: {path}"
        # analyze_image resolves again; hand it the path this check approved.
        path = str(p)

    try:
        return await analyze_image(path, question=query)
    except RefusedBeforeEffect:
        raise
    except Exception as e:
        return described_error("Error: analyzing image", e)


async def generate_ui_mockup(prompt: str, aspect_ratio: str = "1:1") -> str:
    """Generate a beautiful wireframe UI design or illustration based on text description prompts.

    Args:
        prompt: Rich textual description of what the design/image should contain.
        aspect_ratio: Image aspect ratio ('1:1', '16:9', '4:3', '9:16').

    Returns:
        Local path to the saved generated image.
    """
    if not prompt or not prompt.strip():
        raise RefusedBeforeEffect("Error: No prompt provided.")

    # Map aspect ratio to width/height dimensions
    ratio_map = {
        "1:1": (1024, 1024),
        "16:9": (1280, 720),
        "4:3": (1024, 768),
        "9:16": (720, 1280),
    }

    width, height = ratio_map.get(aspect_ratio, (1024, 1024))

    try:
        img_path = await generate_image(prompt, width=width, height=height)
        # The delegate also returns failures as text. Only these checks
        # are known to run before the provider is asked.
        if img_path.startswith(("Error: Prompt too long", "Error: Could not initialise image backend",
                                "Error: This space's files have reached their limit")):
            raise RefusedBeforeEffect(img_path)
        if img_path.startswith("Error:"):
            return effect_unknown(img_path)
        return f"Successfully generated design/image.\nSaved path: {img_path}"
    except RefusedBeforeEffect:
        raise
    except Exception as e:
        return effect_unknown(described_error("Error: generating UI mockup", e))
