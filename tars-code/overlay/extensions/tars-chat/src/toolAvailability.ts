export interface ToolAvailabilityNotice {
	type: "tars.tool_availability.v1";
	tool: string;
	status: "unavailable";
	reason: string;
	user_message: string;
}

export function toolAvailabilityNotice(content: string, tool: string): ToolAvailabilityNotice | undefined {
	if (!content.startsWith("ERROR: {")) { return undefined; }
	let receipt: unknown;
	try { receipt = JSON.parse(content.slice("ERROR: ".length)); }
	catch { return undefined; }
	if (!receipt || typeof receipt !== "object") { return undefined; }
	const value = receipt as Record<string, unknown>;
	if (value.type !== "tars.tool_availability.v1" || value.tool !== tool
		|| value.status !== "unavailable" || typeof value.reason !== "string" || !value.reason
		|| typeof value.message !== "string" || !value.message) { return undefined; }
	const label = tool === "WebSearch" ? "Web search" : tool;
	const diagnostics = value.diagnostics as { causes?: unknown } | undefined;
	const codes = Array.isArray(diagnostics?.causes)
		? [...new Set(diagnostics.causes.flatMap(cause =>
			cause && typeof cause === "object" && typeof cause.code === "string" && cause.code
				? [cause.code] : []))] : [];
	const detail = ({
		connection_failed: codes.length
			? `The configured service could not be reached. Connection error: ${codes.join(", ")}.`
			: "The configured service could not be reached; the network cause is unknown.",
		not_configured: "Its required configuration is missing.",
		startup_failed: "Its local search service could not start.",
		startup_pending: "Its local search service is still starting.",
		incomplete_search: "Search coverage is incomplete because upstream providers reported failures.",
		invalid_configuration: "Its configuration is invalid.",
		http_error: "Its service returned an unsuccessful HTTP response.",
		invalid_response: "Its service did not return a usable response.",
	} as Record<string, string>)[value.reason] || "This tool returned no usable evidence.";
	return {
		type: "tars.tool_availability.v1", tool, status: "unavailable", reason: value.reason,
		user_message: `${label} was unavailable for this call. ${detail} This failure is not evidence that no matching information exists.`,
	};
}
