export const githubTools = new Set(["GetPullRequestSnapshot", "GetPullRequestFile", "GetPullRequestReviewHistory"]);
export const githubEnvProfile = "tars-github-v1";
export const githubEnvPolicy = {
	base_profile: "tars-minimal-v1",
	executable_source: "executor-startup-path",
	startup_keys: [
		"HOME", "XDG_CONFIG_HOME", "GH_CONFIG_DIR", "GH_TOKEN", "GITHUB_TOKEN",
		"HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR",
	],
	overrides: { GH_HOST: "github.com", GH_PROMPT_DISABLED: "1", GH_PAGER: "cat" },
};
const startupEnv: NodeJS.ProcessEnv = {};
for (const key of githubEnvPolicy.startup_keys) {
	if (process.env[key] !== undefined) startupEnv[key] = process.env[key];
}
Object.freeze(startupEnv);

export function githubEnvironment(base: NodeJS.ProcessEnv): NodeJS.ProcessEnv {
	return { ...base, ...startupEnv, ...githubEnvPolicy.overrides };
}
