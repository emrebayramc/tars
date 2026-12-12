---
name: brand_marketing
trigger: brand,branding,marketing,logo,ad,ads,campaign,creative,brand kit,brand identity,social post
description: Plan and produce brand identity, logos, marketing images, videos, and social/ad creative.
---
# Brand And Marketing

Use this skill when the user asks for a brand, logo, brand kit, campaign creative, ads, social posts, or other marketing assets.

Generated images, video and speech need the media tools (`GenerateImage`, `GenerateVideo`, `GenerateNarration`/`GenerateSpeech`), which TARS offers only when their services are configured. If a tool you need is not available, say so, point the user to the media settings in `.env.example`, and continue with local tools (vector graphics, image libraries, `ffmpeg`) where that still meets the request.

## Intake

Ask concise questions before generating assets unless the user already answered them:

1. Brand/product name, audience, category, offer, and desired feeling.
2. Whether they want a logo, and which type: wordmark, lettermark, symbol, mascot, emblem, app icon, or full lockup.
3. Visual direction: for example realistic, professional, playful, illustrated, cinematic, minimal, technical, or bold.
4. Required materials and sizes: logo exports, platform-specific post or story sizes, ad banners, store images, thumbnails, transparent PNGs, dark/light variants, or exact pixel dimensions.
5. Whether they want a video, and its destination and format; whether it needs speech, captions, music, screen recordings, or only visuals.
6. Existing materials: current logo, colors, screenshots, footage, references, copy, claims that must be accurate, and legal or disclaimer text.
7. Priorities when the request is broad: direction first, logo first, static assets first, or video first.

## Production

1. Turn the answers into a compact creative brief with deliverables, sizes, style, source materials, and acceptance criteria.
2. For still assets, follow the `image_generation` skill.
3. Use local image tools or scripts to resize, crop, composite, add text, export transparent variants, and produce exact sizes. Do not rely on an image model for precise text.
4. Use generated video only for atmosphere, b-roll, or transitions, never for exact screenshots, UI text, numbers, prices, or legal copy.
5. For video, follow the `video_production` skill.
6. Keep assets consistent: colors, logo treatment, type scale, composition, and message.
7. Verify files exist and have the expected dimensions, duration, and formats before saying the work is done.

## Quality Bar

- The first visible artifact communicates the brand or product, not generic marketing language.
- Deliver exact requested sizes or explain any unavoidable substitution.
- Do not invent testimonials, awards, integrations, prices, compliance statements, or performance metrics.
- For ads and social posts, make the hook, audience, placement, and call to action explicit in the plan.
