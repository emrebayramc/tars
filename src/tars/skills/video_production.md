---
name: video_production
trigger: video,mp4,narration,screenshot,screen recording,voiceover,product demo
description: Create short videos from screenshots, screen recordings, charts, generated clips, and narration.
---
# Video Production

Use this skill when the user asks for a video, product-update clip, narrated walkthrough, MP4, voiceover, or a video assembled from screenshots or screen recordings.

For brand and marketing work, pair this skill with `brand_marketing` and `image_generation` so the brief, still assets, narration, and final edit stay consistent.

`GenerateVideo` and `GenerateNarration`/`GenerateSpeech` are offered only when their services are configured (see `.env.example`). Without them, build the video from local material with tools such as `ffmpeg`, and tell the user which generated parts were not possible.

## Workflow

1. Inventory the sources first: screenshots, recordings, logos, copy, output constraints, and existing artifacts. Do not use weak or irrelevant frames just because they exist.
2. Write a short storyboard before rendering. Confirm the destination, aspect ratio, resolution, and length; if the user has no preference, propose sensible values for that destination (for example H.264 MP4 with AAC audio at 24-30 fps).
3. Lead with the specific value, not generic category language.
4. Prefer project-local, rerunnable generation scripts and manifests over one-off scripts. Keep working files in a clear media or output directory.
5. Build scenes with safe margins. Wrap text and check layouts so text cannot overlap, clip, or become unreadably small.
6. Use screenshots and recordings selectively: crop to the important UI and add charts or metrics only when they clarify the story.
7. Use `GenerateVideo` only for optional b-roll, abstract visuals, transitions, or atmosphere. Never use it for screenshots, tables, numbers, labels, or product UI that must stay accurate; generated video can alter them. Its `seconds` argument accepts only the values its schema lists.
8. Use `GenerateNarration` for voiceover. It writes a local WAV; pick a voice that matches the requested language, style, and tone, or use the configured default. If you fall back to another speech tool, state the difference.
9. Validate the result with `ffprobe` (resolution, frame rate, codecs, duration, file size) and inspect representative frames before reporting done.

## Quality Bar

- No text overlaps, cropped labels, tiny captions, or awkward line breaks.
- No silent video when the user asked for speech.
- The final response names the output path and the validation results.
