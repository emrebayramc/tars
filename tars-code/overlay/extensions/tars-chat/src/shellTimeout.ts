const TIMEOUT_CLASS_SECONDS: Record<string, number> = {
	quick: 30,
	normal: 60,
	validation: 300,
	long: 900,
};

const DEFAULT_SHELL_TIMEOUT_SECONDS = 300;
const DEFAULT_MAX_TOOL_TIMEOUT_SECONDS = 3600;

function maxToolTimeoutSeconds(): number {
	const raw = (process.env.TARS_MAX_TOOL_TIMEOUT_SECONDS || '').trim();
	if (!/^\d+$/.test(raw)) {
		return DEFAULT_MAX_TOOL_TIMEOUT_SECONDS;
	}
	const parsed = parseInt(raw, 10);
	return parsed > 0 ? parsed : DEFAULT_MAX_TOOL_TIMEOUT_SECONDS;
}

function explicitTimeoutSeconds(value: unknown): number | undefined {
	if (typeof value === 'boolean') {
		return undefined;
	}
	if (typeof value === 'number' && Number.isInteger(value) && Number.isFinite(value) && value > 0) {
		return value;
	}
	if (typeof value === 'string') {
		const raw = value.trim();
		if (raw.length <= 18 && /^\d+$/.test(raw)) {
			const parsed = parseInt(raw, 10);
			return parsed > 0 ? parsed : undefined;
		}
	}
	return undefined;
}

export function shellTimeoutMsFromArgs(args: Record<string, any>): number {
	const timeoutClass = typeof args.timeout_class === 'string' ? args.timeout_class.trim().toLowerCase() : '';
	const baselineSeconds = TIMEOUT_CLASS_SECONDS[timeoutClass] ?? DEFAULT_SHELL_TIMEOUT_SECONDS;
	const requestedSeconds = explicitTimeoutSeconds(args.timeout_seconds);
	if (requestedSeconds === undefined) {
		return baselineSeconds * 1000;
	}
	const cappedRequestedSeconds = Math.min(requestedSeconds, maxToolTimeoutSeconds());
	return cappedRequestedSeconds * 1000;
}
