export interface FetchFailureDiagnostics {
  destination: Record<string, string>;
  causes: Record<string, string | number>[];
}

export function fetchFailureDiagnostics(url: string, error: unknown): FetchFailureDiagnostics {
  let destination: Record<string, string> = {};
  try {
    const target = new URL(url);
    destination = {
      endpoint: `${target.origin}${target.pathname}`,
      protocol: target.protocol,
      hostname: target.hostname,
    };
    if (target.port) {
      destination.port = target.port;
    }
  } catch {
    destination = { endpoint: "unparseable" };
  }

  const causes: Record<string, string | number>[] = [];
  const seen = new Set<unknown>();
  const pending: unknown[] = [error];
  while (pending.length && causes.length < 8) {
    const current = pending.shift();
    if (!current || typeof current !== "object" || seen.has(current)) {
      continue;
    }
    seen.add(current);
    const candidate = current as Record<string, unknown>;
    const details: Record<string, string | number> = {};
    for (const field of ["name", "message", "code", "syscall", "address", "port"]) {
      const value = candidate[field];
      if (typeof value === "string" || typeof value === "number") {
        details[field] = value;
      }
    }
    causes.push(details);
    pending.push(candidate.cause);
    if (Array.isArray(candidate.errors)) {
      pending.push(...candidate.errors.slice(0, 8));
    }
  }
  if (causes.length === 0) {
    causes.push({ message: String(error) });
  }

  return { destination, causes };
}
