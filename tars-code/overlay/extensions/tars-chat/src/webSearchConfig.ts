import { host } from "./host";

export interface WebSearchConfig {
	provider: string;
	endpoint: string;
	apiKey: string;
	source: string;
}

// User settings, then the environment the editor was launched with. Workspace
// files are not read: they must not choose where queries and keys are sent.
export function readWebSearchConfig(): WebSearchConfig {
	const { settings } = host();
	const settingsEndpoint = String(settings.get("webSearch.endpoint") || "").trim();
	if (settingsEndpoint) {
		return {
			provider: String(settings.get("webSearch.provider") || "").trim(),
			endpoint: settingsEndpoint,
			apiKey: String(settings.get("webSearch.apiKey") || "").trim(),
			source: "TARS settings (tars.webSearch.*)",
		};
	}
	const envEndpoint = (process.env.TARS_WEB_SEARCH_ENDPOINT || "").trim();
	if (envEndpoint) {
		return {
			provider: (process.env.TARS_WEB_SEARCH_PROVIDER || "").trim(),
			endpoint: envEndpoint,
			apiKey: (process.env.TARS_WEB_SEARCH_API_KEY || "").trim(),
			source: "process.env (TARS_WEB_SEARCH_*)",
		};
	}
	return { provider: "", endpoint: "", apiKey: "", source: "" };
}
