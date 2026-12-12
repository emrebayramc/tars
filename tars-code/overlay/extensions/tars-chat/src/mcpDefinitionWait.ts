export interface McpDefinitionExpectation {
  label: string;
  version: string;
}

export interface McpDefinitionSnapshot {
  label: string;
  version?: string;
}

export interface McpDefinitionChangeSource {
  definitions(): readonly McpDefinitionSnapshot[];
  onDidChange(listener: () => void): { dispose(): void };
}

function containsExpectedDefinitions(
  definitions: readonly McpDefinitionSnapshot[],
  expected: readonly McpDefinitionExpectation[],
): boolean {
  return expected.every(expectation => definitions.some(definition =>
    definition.label === expectation.label && definition.version === expectation.version,
  ));
}

export async function waitForMcpDefinitions(
  source: McpDefinitionChangeSource,
  expected: readonly McpDefinitionExpectation[],
  timeoutMs = 5_000,
): Promise<void> {
  if (!expected.length || containsExpectedDefinitions(source.definitions(), expected)) {
    return;
  }

  await new Promise<void>((resolve, reject) => {
    let subscription: { dispose(): void } | undefined;
    const timeout = setTimeout(() => {
      subscription?.dispose();
      reject(new Error(`Timed out waiting for repository MCP definitions: ${expected.map(({ label }) => label).join(", ")}`));
    }, timeoutMs);
    const checkDefinitions = (): void => {
      if (!containsExpectedDefinitions(source.definitions(), expected)) {
        return;
      }
      clearTimeout(timeout);
      subscription?.dispose();
      resolve();
    };
    subscription = source.onDidChange(checkDefinitions);
    checkDefinitions();
  });
}
