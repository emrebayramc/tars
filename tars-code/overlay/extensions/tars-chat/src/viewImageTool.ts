import * as crypto from "crypto";
import * as path from "path";

import { readLocalImage } from "./localImage";
import { resolveRepositoryFilePath } from "./repositoryFileAccess";

export async function toolViewImage(args: Record<string, unknown>, cwd: string): Promise<{ content: string; image_data_url: string }> {
	const file = resolveRepositoryFilePath(String(args.path || ""), cwd);
	if (![".png", ".jpg", ".jpeg", ".webp"].includes(path.extname(file).toLowerCase())) {
		throw new Error("ViewImage accepts PNG, JPEG, or WebP files");
	}
	const { bytes, mime, dataUrl } = await readLocalImage(file);
	const digest = crypto.createHash("sha256").update(bytes).digest("hex");
	return {
		content: `Image inspected: ${file} (${mime}, ${bytes.length} bytes, sha256 ${digest}).`,
		image_data_url: dataUrl,
	};
}
