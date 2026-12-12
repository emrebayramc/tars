from __future__ import annotations

from typing import Any

MEDIA_TIMEOUT_SECONDS_PROPERTY = {
    "type": "integer",
    "description": "Maximum generation time in seconds.",
}


def _speech_tool_definition(name: str, description_prefix: str) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": f"{description_prefix} as WAV through Azure Speech.",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {
                        "type": "string",
                        "description": "Narration text to synthesize.",
                    },
                    "output_path": {
                        "type": "string",
                        "description": "Optional output WAV path.",
                    },
                    "voice": {
                        "type": "string",
                        "description": "Optional Azure neural voice name such as en-US-JennyNeural; "
                        "its locale sets the narration language.",
                    },
                    "speaker_profile_id": {
                        "type": "string",
                        "description": "Optional Azure Personal Voice profile id; pass the base "
                        "voice it was created for as voice.",
                    },
                    "rate": {
                        "type": "string",
                        "description": "Optional prosody rate such as -6%, slow, medium, or fast.",
                    },
                    "timeout_seconds": MEDIA_TIMEOUT_SECONDS_PROPERTY,
                },
                "required": ["text"],
            },
        },
    }


VIDEO_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "ViewImage",
            "description": "Inspect an existing workspace PNG, JPEG, or WebP image visually. "
            "Returns a compact receipt and a model-visible image, not binary text.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Workspace image path."},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "GenerateImage",
            "description": (
                "Generate an original still image as PNG through Azure OpenAI gpt-image-2."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {
                        "type": "string",
                        "description": "Concrete visual prompt for the generated image.",
                    },
                    "output_path": {
                        "type": "string",
                        "description": "Optional output PNG path.",
                    },
                    "size": {
                        "type": "string",
                        "enum": ["1024x1024", "1536x1024", "1024x1536"],
                        "description": "Output dimensions. Default 1024x1024.",
                    },
                    "quality": {
                        "type": "string",
                        "enum": ["low", "medium", "high"],
                        "description": "Output quality. Default medium.",
                    },
                    "timeout_seconds": MEDIA_TIMEOUT_SECONDS_PROPERTY,
                },
                "required": ["prompt"],
            },
        },
    },
    _speech_tool_definition("GenerateNarration", "Generate natural narration audio"),
    _speech_tool_definition("GenerateSpeech", "Generate natural speech audio"),
    {
        "type": "function",
        "function": {
            "name": "GenerateVideo",
            "description": "Generate a short Sora video as MP4.",
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {
                        "type": "string",
                        "description": "Concrete visual prompt for the generated clip.",
                    },
                    "output_path": {
                        "type": "string",
                        "description": "Optional output MP4 path.",
                    },
                    "size": {
                        "type": "string",
                        "enum": ["720x1280", "1280x720"],
                        "description": "Output size. Use 720x1280 for vertical/social clips.",
                    },
                    "seconds": {
                        "type": "integer",
                        "enum": [4, 8, 12],
                        "description": (
                            "Clip duration in seconds. Azure Sora supports only 4, 8, "
                            "or 12; use 4 for quick b-roll, 8 for a normal scene, "
                            "and 12 only when the motion needs room."
                        ),
                    },
                    "reference_path": {
                        "type": "string",
                        "description": (
                            "Optional local image/video reference path for image/video-to-video. "
                            "Use only for non-critical visuals because Sora can alter screenshots."
                        ),
                    },
                    "poll_interval_seconds": {
                        "type": "integer",
                        "description": "Polling interval while waiting for completion. Default 20.",
                    },
                    "poll_timeout_seconds": {
                        "type": "integer",
                        "description": "Max seconds to wait for completion. Default 900.",
                    },
                    "timeout_seconds": MEDIA_TIMEOUT_SECONDS_PROPERTY,
                },
                "required": ["prompt"],
            },
        },
    }
]


def media_tool_configured(name: str) -> bool:
    """Generation tools are offered only when their service is configured."""
    if name == "GenerateImage":
        from tars.agentic.integrations.image_generation import image_generation_configured

        return image_generation_configured()
    if name == "GenerateVideo":
        from tars.agentic.integrations.video_generation import video_generation_configured

        return video_generation_configured()
    if name in {"GenerateNarration", "GenerateSpeech"}:
        from tars.agentic.integrations.narration_generation import narration_configured

        return narration_configured()
    return True
