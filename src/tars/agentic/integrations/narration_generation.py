from __future__ import annotations

import json
import os
import re
from pathlib import Path
from xml.sax.saxutils import escape

DEFAULT_NARRATION_VOICE = "en-US-JennyNeural"

_RATE_RE = re.compile(r"^(x-slow|slow|medium|fast|x-fast|[+-]?\d+(\.\d+)?%?)$")
# Azure neural voice names start with their locale, for example en-US-JennyNeural.
_VOICE_LOCALE_RE = re.compile(r"^([a-z]{2,3}-[A-Z]{2})-")


def narration_configured() -> bool:
    return bool(os.environ.get("AZURE_SPEECH_KEY") and os.environ.get("AZURE_SPEECH_REGION"))


def _voice_for(requested_voice: str | None) -> str:
    if requested_voice and requested_voice.strip():
        return requested_voice.strip()
    return (os.environ.get("TARS_NARRATION_VOICE") or "").strip() or DEFAULT_NARRATION_VOICE


def _xml_lang(voice: str) -> str:
    match = _VOICE_LOCALE_RE.match(voice)
    return match.group(1) if match else "en-US"


def _prosody_rate(rate: str | None) -> str | None:
    value = (rate or "").strip()
    if not value:
        return None
    if not _RATE_RE.fullmatch(value):
        raise RuntimeError(
            "GenerateNarration rate must be x-slow|slow|medium|fast|x-fast, "
            "a multiplier/number, or a percent like -8%."
        )
    if re.fullmatch(r"[+-]?\d+(\.\d+)?", value):
        return f"{value}%"
    return value


def _resolve_output_path(cwd: str, output_path: str | None) -> Path:
    if output_path:
        out = Path(output_path).expanduser()
        if not out.is_absolute():
            out = Path(cwd) / out
    else:
        out = Path(cwd) / ".tars" / "generated-audio" / "narration.wav"
    out.parent.mkdir(parents=True, exist_ok=True)
    return out


def generate_azure_narration(
    *,
    text: str,
    cwd: str,
    output_path: str | None = None,
    voice: str | None = None,
    speaker_profile_id: str | None = None,
    rate: str | None = "-6%",
) -> str:
    if not text.strip():
        raise RuntimeError("GenerateNarration requires non-empty text.")

    key = os.environ.get("AZURE_SPEECH_KEY")
    region = os.environ.get("AZURE_SPEECH_REGION")
    if not key or not region:
        raise RuntimeError("AZURE_SPEECH_KEY and AZURE_SPEECH_REGION must be set.")

    try:
        import azure.cognitiveservices.speech as speechsdk
    except ImportError as exc:
        raise RuntimeError(
            "GenerateNarration needs the Azure Speech SDK; install the optional "
            "extra with `pip install 'tars[voice]'`."
        ) from exc

    out = _resolve_output_path(cwd, output_path)
    selected_speaker_profile_id = (speaker_profile_id or "").strip() or None
    selected_voice = _voice_for(voice)
    speech_config = speechsdk.SpeechConfig(subscription=key, region=region)
    speech_config.speech_synthesis_voice_name = selected_voice
    speech_config.set_speech_synthesis_output_format(
        speechsdk.SpeechSynthesisOutputFormat.Riff24Khz16BitMonoPcm
    )

    body = escape(text.strip())
    rate_value = _prosody_rate(rate)
    if rate_value:
        body = f'<prosody rate="{escape(rate_value)}">{body}</prosody>'
    if selected_speaker_profile_id:
        body = (
            f'<mstts:ttsembedding speakerProfileId="{escape(selected_speaker_profile_id)}">'
            f"{body}</mstts:ttsembedding>"
        )
    ssml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        f'<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" '
        f'xmlns:mstts="http://www.w3.org/2001/mstts" '
        f'xml:lang="{_xml_lang(selected_voice)}">'
        f'<voice name="{escape(selected_voice)}">{body}</voice>'
        "</speak>"
    )

    audio_config = speechsdk.audio.AudioOutputConfig(filename=str(out))
    synthesizer = speechsdk.SpeechSynthesizer(
        speech_config=speech_config,
        audio_config=audio_config,
    )
    result = synthesizer.speak_ssml_async(ssml).get()
    if result.reason != speechsdk.ResultReason.SynthesizingAudioCompleted:
        if result.reason == speechsdk.ResultReason.Canceled:
            details = getattr(result, "cancellation_details", None)
            message = getattr(details, "error_details", "") if details else ""
            raise RuntimeError(f"Azure Speech synthesis canceled: {message}".strip())
        raise RuntimeError(f"Azure Speech synthesis failed: {result.reason}")

    metadata = {
        "provider": "azure_speech",
        "voice": selected_voice,
        "speaker_profile_id": selected_speaker_profile_id or "",
        "language": _xml_lang(selected_voice),
        "rate": rate_value or "",
        "path": str(out),
        "bytes": out.stat().st_size if out.exists() else None,
        "format": "wav",
        "sample_rate_hz": 24000,
    }
    return json.dumps(metadata, indent=2, sort_keys=True)
