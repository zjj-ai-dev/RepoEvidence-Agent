"""Classify file content type via identify and repository role via conventions."""

from pathlib import Path

from identify import identify

from repoevidence.domain.models import FileKind

# The library owns detection. This only normalizes external tags for our APIs.
LANGUAGE_BY_TAG = {
    "python": "python",
    "ts": "typescript",
    "tsx": "typescript",
    "javascript": "javascript",
    "jsx": "javascript",
    "java": "java",
    "go": "go",
    "rust": "rust",
    "c++": "cpp",
    "c": "c",
    "c#": "csharp",
    "kotlin": "kotlin",
    "shell": "shell",
    "ruby": "ruby",
    "swift": "swift",
    "scala": "scala",
    "sql": "sql",
    "vue": "vue",
}

TEST_DIRS = {"test", "tests", "__tests__", "spec", "specs"}
DOC_DIRS = {"doc", "docs", "documentation"}
DOC_SUFFIXES = {".md", ".rst", ".adoc", ".asciidoc"}
DOC_STEMS = {"readme", "changelog", "contributing", "license", "copying", "authors"}
CONFIG_DIRS = {".github", ".circleci", "config", "configs"}
CONFIG_FILES = {
    "pyproject.toml", "setup.py", "setup.cfg", "tox.ini", "pytest.ini",
    "package.json", "tsconfig.json", "dockerfile", "containerfile",
    "compose.yml", "compose.yaml", "docker-compose.yml", "docker-compose.yaml",
    "cargo.toml", "go.mod", "makefile", ".gitignore", ".dockerignore",
    ".editorconfig", "cmakelists.txt",
}
CONFIG_SUFFIXES = {".toml", ".ini", ".cfg", ".yaml", ".yml"}


class FileClassifier:
    """Keep file type detection separate from Issue-investigation roles."""

    def identify_tags(self, absolute_path: Path) -> set[str]:
        return identify.tags_from_path(str(absolute_path))

    def detect_language(self, tags: set[str]) -> str | None:
        for tag, language in LANGUAGE_BY_TAG.items():
            if tag in tags:
                return language
        return None

    def classify_kind(self, relative_path: Path, language: str | None) -> FileKind:
        directories = {part.lower() for part in relative_path.parts[:-1]}
        name = relative_path.name.lower()
        stem = relative_path.stem.lower()
        suffix = relative_path.suffix.lower()

        if directories & DOC_DIRS or suffix in DOC_SUFFIXES or stem in DOC_STEMS:
            return FileKind.DOCUMENTATION

        if (
            name in CONFIG_FILES
            or name.startswith(("dockerfile.", "containerfile."))
            or (name.startswith("requirements") and suffix == ".txt")
            or directories & CONFIG_DIRS
        ):
            return FileKind.CONFIG

        if (
            directories & TEST_DIRS
            or name.startswith("test_")
            or name.endswith(("_test.py", "_test.go", "_test.rs"))
            or ".test." in name
            or ".spec." in name
        ):
            return FileKind.TEST

        if suffix in CONFIG_SUFFIXES:
            return FileKind.CONFIG

        if language is not None:
            return FileKind.SOURCE

        return FileKind.OTHER
