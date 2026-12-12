export type ResourceReference =
  | { kind: "anchor"; href: string }
  | { kind: "external"; href: string }
  | { kind: "file"; href: string; line?: number; column?: number }
  | { kind: "local"; path: string; line?: number; column?: number };

export function parseResourceReference(input: string, literal?: boolean): ResourceReference;
