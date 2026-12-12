from pathlib import Path

from tars.project.context import ProjectContext

LANGUAGE_MARKERS = {
    "python": ["pyproject.toml", "setup.py", "requirements.txt", "Pipfile"],
    "javascript": ["package.json"],
    "typescript": ["tsconfig.json"],
    "go": ["go.mod"],
    "rust": ["Cargo.toml"],
    "java": ["pom.xml", "build.gradle"],
    "ruby": ["Gemfile"],
    "php": ["composer.json"],
    "swift": ["Package.swift"],
    "csharp": ["*.csproj", "*.sln"],
}

FRAMEWORK_MARKERS = {
    "nextjs": ["next.config.js", "next.config.mjs", "next.config.ts"],
    "react": ["package.json"],
    "vue": ["vue.config.js", "nuxt.config.js"],
    "django": ["manage.py", "settings.py"],
    "flask": ["app.py"],
    "fastapi": ["main.py"],
    "express": ["app.js", "server.js"],
    "rails": ["config/routes.rb"],
    "spring": ["pom.xml"],
}

KEY_FILE_PATTERNS = [
    "README.md",
    "README.rst",
    "main.py",
    "app.py",
    "index.ts",
    "index.js",
    "main.go",
    "main.rs",
    "lib.rs",
    "src/index.*",
    "src/main.*",
    "src/app.*",
]


def discover_project(path: str) -> ProjectContext:
    p = Path(path).resolve()
    context = ProjectContext(name=p.name, path=str(p))

    context.language = _detect_language(p)
    context.framework = _detect_framework(p, context.language)
    context.key_files = _find_key_files(p)

    return context


def _detect_language(path: Path) -> str | None:
    for lang, markers in LANGUAGE_MARKERS.items():
        for marker in markers:
            if "*" in marker:
                if list(path.glob(marker)):
                    return lang
            elif (path / marker).exists():
                return lang
    return None


def _detect_framework(path: Path, language: str | None) -> str | None:
    for framework, markers in FRAMEWORK_MARKERS.items():
        for marker in markers:
            if (path / marker).exists():
                if framework == "react" and language == "javascript":
                    pkg = path / "package.json"
                    if pkg.exists():
                        content = pkg.read_text()
                        if '"react"' in content:
                            if '"next"' in content:
                                return "nextjs"
                            return "react"
                        if '"vue"' in content:
                            return "vue"
                else:
                    return framework
    return None


def _find_key_files(path: Path) -> list[str]:
    key_files = []

    for pattern in KEY_FILE_PATTERNS:
        matches = list(path.glob(pattern))
        for m in matches:
            if m.is_file():
                key_files.append(str(m.relative_to(path)))

    src_dir = path / "src"
    if src_dir.exists():
        for f in src_dir.iterdir():
            if f.is_file() and f.suffix in (".py", ".ts", ".js", ".go", ".rs"):
                key_files.append(str(f.relative_to(path)))
                if len(key_files) >= 10:
                    break

    return key_files[:15]
