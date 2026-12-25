import * as path from "path";

export interface RawChunk {
  filePath: string;
  relPath: string;
  startLine: number;
  endLine: number;
  kind: string;
  name: string;
  content: string;
}

export interface IndexedChunk extends RawChunk {
  vector: number[];
}

export interface FileMeta {
  hash: string;
  mtime: number;
  size: number;
  chunkIds: string[];
}

export interface IndexFile {
  version: 2;
  embeddingModel: string;
  embeddingDim: number;
  chunks: { [chunkId: string]: IndexedChunk };
  files: { [relPath: string]: FileMeta };
}

export interface DiscoveredFile {
  abs: string;
  rel: string;
  mtime: number;
  size: number;
}

export interface IndexStats {
  filesScanned: number;
  filesIndexed: number;
  filesUnchanged: number;
  filesDeleted: number;
  chunksAdded: number;
}

export interface SemanticResult {
  relPath: string;
  startLine: number;
  endLine: number;
  kind: string;
  name: string;
  content: string;
  score: number;
}

export interface EmbedResponse {
  embeddings: number[][];
  model?: string;
  dim?: number;
}

export interface EmbedFn {
  (texts: string[]): Promise<EmbedResponse>;
}

export const INDEX_VERSION = 2 as const;
export const EMBED_BATCH = 64;
export const MAX_FILE_BYTES = 512 * 1024;
export const MAX_CHUNK_LINES = 200;
export const MIN_CHUNK_LINES = 8;

export const EXCLUDE_DIRS = new Set<string>([
  ".git",
  "node_modules",
  ".venv",
  "venv",
  "env",
  "__pycache__",
  ".tars",
  ".tars_memory",
  "dist",
  "build",
  ".next",
  ".nuxt",
  "target",
  "vendor",
  ".mypy_cache",
  ".ruff_cache",
  ".pytest_cache",
  "coverage",
  ".coverage",
  "htmlcov",
  ".tox",
  ".eggs",
  "out",
  ".cache",
  "tars-code",
  "third_party",
  "bower_components",
]);

export const MAX_TOTAL_FILE_BYTES_PER_PASS = 256 * 1024 * 1024;
export const MAX_FILES_PER_PASS = 5000;

const CODE_EXTENSIONS = new Set<string>([
  ".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs",
  ".java", ".kt", ".kts", ".go", ".rs", ".rb", ".php", ".swift",
  ".scala", ".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh",
  ".cs", ".fs", ".fsi", ".fsx", ".sh", ".bash", ".zsh", ".fish", ".ps1",
  ".sql", ".proto", ".graphql", ".gql", ".html", ".htm", ".css", ".scss", ".less",
  ".vue", ".svelte", ".xml", ".xsd", ".xsl", ".yaml", ".yml", ".toml", ".ini",
  ".cfg", ".conf", ".json", ".jsonc",
]);

const CODE_FILENAMES = new Set<string>([
  "Dockerfile",
  "Makefile",
  "CMakeLists.txt",
  "BUILD",
  "WORKSPACE",
  "BUCK",
  "Jenkinsfile",
  "Vagrantfile",
]);

export function isCodeLikePath(relPath: string): boolean {
  const base = path.basename(relPath);
  if (CODE_FILENAMES.has(base)) {
    return true;
  }
  const ext = path.extname(base).toLowerCase();
  return CODE_EXTENSIONS.has(ext);
}

export function isExcludedByDirectorySegment(relPath: string): boolean {
  const parts = relPath.split(/[\\/]/).filter(Boolean);
  return parts.some((segment) => EXCLUDE_DIRS.has(segment));
}
