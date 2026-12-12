---
name: image_generation
trigger: image,images,png,logo,brand visual,ad creative,thumbnail,banner,poster
description: Generate and adapt still images, logos, thumbnails, banners, and social/ad visuals.
---
# Image Generation

Use this skill when the user asks for generated still images, logo concepts, campaign images, thumbnails, banners, social graphics, ad creative, or image variants.

`GenerateImage` uses an Azure OpenAI image deployment and is offered only when an image endpoint and key are configured (`AZURE_IMAGE_*` or `AZURE_OPENAI_*`; see `.env.example`). If it is not available, say so and offer local alternatives such as SVG or an image library.

## Workflow

1. Confirm the intended use, audience, style, exact sizes, file formats, background needs, and whether any text must be exact.
2. Ask for reference materials when they matter: existing logo, colors, screenshots, product photos, examples, brand guidelines, and copy.
3. Use `GenerateImage` for original concepts and backgrounds. Its sizes are `1024x1024` (square), `1536x1024` (landscape), and `1024x1536` (portrait).
4. For other sizes, generate a high-quality source image, then crop, pad, resize, add text, and export locally.
5. Do not rely on the image model for precise text, UI, metrics, prices, legal lines, or small labels. Add those locally.
6. Keep outputs in a clear project-local directory such as `.tars/generated-images`, `media/`, or the path the user asked for.
7. Verify final files exist and check their dimensions before reporting done.

## Quality Bar

- Final assets match the requested dimensions and formats.
- Logos work on light and dark backgrounds when requested.
- Images stay visually consistent across sizes and placements.
- Do not invent claims, awards, customer logos, regulatory labels, or performance numbers.
