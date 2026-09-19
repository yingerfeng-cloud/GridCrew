"""Read-only verification for the GridCrew M-1C pre-development baseline."""

from __future__ import annotations

import argparse
import csv
import hashlib
import re
import subprocess
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIPPED_PARTS = {
    ".git",
    ".tools",
    "artifacts",
    "node_modules",
    ".venv",
    "venv",
    "dist",
    "build",
    "coverage",
    "__pycache__",
}
CSV_FIELDS = [
    "requirement_id",
    "requirement_name",
    "prd_section",
    "prototype_page",
    "release",
    "priority",
    "milestone",
    "domain_object",
    "workflow_or_service",
    "api_or_event",
    "test_type",
    "acceptance_criteria",
    "implementation_status",
    "verification_evidence",
    "notes",
]


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def task_file(prefix: str) -> Path | None:
    matches = sorted((ROOT / "docs/tasks").glob(prefix))
    return matches[0] if len(matches) == 1 else None


def formal_m0_task() -> Path:
    return ROOT / "docs/tasks/GridCrew_M0_终局架构冻结与工程骨架正式任务书.md"


def add(errors: list[str], condition: bool, message: str) -> None:
    if not condition:
        errors.append(message)


def check_required(errors: list[str]) -> None:
    required_dirs = [
        ROOT / "docs",
        ROOT / "docs/product",
        ROOT / "docs/architecture",
        ROOT / "docs/architecture/adr",
        ROOT / "docs/tasks",
        ROOT / "docs/tasks/archive",
        ROOT / "docs/baseline",
        ROOT / "scripts",
    ]
    required_files = [
        ROOT / "AGENTS.md",
        ROOT / "README.md",
        ROOT / "PROJECT_STATUS.md",
        ROOT / "docs/index.md",
        ROOT / "docs/tasks/index.md",
        ROOT / "docs/tasks/GridCrew_M-1_执行与验收报告.md",
        ROOT / "docs/baseline/SOURCE_MANIFEST.md",
        ROOT / "docs/baseline/requirements_traceability.csv",
        ROOT / "docs/baseline/PORTABLE_ARCHIVE_VERIFICATION.md",
        ROOT / "docs/architecture/DOMAIN_MODEL.md",
        ROOT / "docs/architecture/EVENT_CATALOG.md",
        ROOT / "docs/architecture/SECURITY_BASELINE.md",
        ROOT / "docs/architecture/GLOSSARY.md",
        ROOT / "scripts/package_project_baseline.py",
        ROOT / "scripts/verify_portable_archive.py",
    ]
    for path in required_dirs:
        add(errors, path.is_dir(), f"missing directory: {rel(path)}")
    for path in required_files:
        add(errors, path.is_file(), f"missing file: {rel(path)}")
    m1_books = [
        path
        for path in (ROOT / "docs/tasks").glob("GridCrew_M-1_*.md")
        if path.read_text(encoding="utf-8").startswith("# GridCrew M-1：")
    ]
    add(errors, len(m1_books) == 1, "M-1 task book is not archived")
    add(errors, task_file("GridCrew_M-1C_*.md") is not None, "M-1C task book is not archived")
    add(errors, formal_m0_task().is_file(), "formal M0 task book is not archived")


def manifest_pairs(errors: list[str]) -> list[tuple[Path, str]]:
    path = ROOT / "docs/baseline/SOURCE_MANIFEST.md"
    pairs: list[tuple[Path, str]] = []
    if not path.is_file():
        return pairs
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.startswith("|") or "SHA-256" in line or "---" in line:
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) < 6:
            continue
        pairs.append((ROOT / cells[1], cells[5].upper()))
    add(errors, bool(pairs), "SOURCE_MANIFEST.md contains no hash entries")
    return pairs


def check_manifest(errors: list[str]) -> None:
    for path, expected in manifest_pairs(errors):
        if not path.is_file():
            errors.append(f"manifest path missing: {rel(path)}")
        elif sha256(path) != expected:
            errors.append(f"hash mismatch: {rel(path)}")


def check_docx(errors: list[str]) -> None:
    for path in (ROOT / "docs/product").glob("*.docx"):
        if path.name.startswith("~$"):
            continue
        try:
            with zipfile.ZipFile(path) as archive:
                add(
                    errors,
                    "[Content_Types].xml" in archive.namelist(),
                    f"invalid DOCX package: {rel(path)}",
                )
        except zipfile.BadZipFile:
            errors.append(f"invalid DOCX package: {rel(path)}")


def check_prototype(errors: list[str]) -> None:
    prototypes = [
        ROOT / "docs/product/prototype/01_GridCrew_高保真原型_V2.2/prototype",
        ROOT / "docs/product/prototype/GridCrew_高保真原型_V3.1_交付包",
    ]
    for prototype in prototypes:
        add(errors, prototype.is_dir(), f"prototype root missing: {rel(prototype)}")
        index = prototype / "index.html"
        add(errors, index.is_file(), f"prototype entry index.html missing: {rel(index)}")
        if not index.is_file():
            continue
        text = index.read_text(encoding="utf-8")
        for value in re.findall(r"(?:src|href)=[\"']([^\"']+)[\"']", text, flags=re.I):
            if value.startswith(("http:", "https:", "data:", "#", "/")):
                continue
            target = prototype / value.split("?", 1)[0].split("#", 1)[0]
            add(
                errors,
                target.exists(),
                f"prototype relative asset missing in {rel(prototype)}: {value}",
            )


def check_names(errors: list[str]) -> None:
    for path in ROOT.rglob("*"):
        if any(part in SKIPPED_PARTS for part in path.relative_to(ROOT).parts):
            continue
        name = path.name
        if re.search(r"#U[0-9A-Fa-f]{4}", name):
            errors.append(f"encoded filename marker: {rel(path)}")
        if "\ufffd" in name:
            errors.append(f"unicode replacement character in filename: {rel(path)}")


def check_markdown_links(errors: list[str]) -> None:
    pattern = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
    for path in ROOT.rglob("*.md"):
        if any(part in SKIPPED_PARTS for part in path.relative_to(ROOT).parts):
            continue
        for target in pattern.findall(path.read_text(encoding="utf-8")):
            if "://" in target or target.startswith("#"):
                continue
            clean = target.split("#", 1)[0]
            if clean and not (path.parent / clean).exists():
                errors.append(f"broken markdown link: {rel(path)} -> {target}")


def check_task_authority(errors: list[str]) -> None:
    formal = formal_m0_task()
    archived = list((ROOT / "docs/tasks/archive").glob("GridCrew_M0_*"))
    add(errors, formal.is_file(), "formal M0 task book missing")
    add(errors, len(archived) == 1, "superseded M0 summary missing or ambiguous")
    if formal.is_file():
        add(
            errors,
            sha256(formal) == "32F426E13782DD17CA407B82C2DC1B4689F2AF2686C7BAA6F7ADE638A2DAB955",
            "formal M0 task book was modified",
        )
        add(
            errors,
            formal.read_text(encoding="utf-8").startswith(
                "# GridCrew M0：终局架构冻结与工程骨架正式任务书"
            ),
            "formal M0 task book title changed",
        )
    if len(archived) == 1:
        header = archived[0].read_text(encoding="utf-8").splitlines()[:3]
        add(
            errors,
            header
            == [
                "状态：Superseded",
                "替代文件：../GridCrew_M0_终局架构冻结与工程骨架正式任务书.md",
                "说明：本文件仅保留历史，不得作为 Codex 执行依据。",
            ],
            "superseded M0 summary header invalid",
        )


def check_semantics(errors: list[str]) -> None:
    domain = (ROOT / "docs/architecture/DOMAIN_MODEL.md").read_text(encoding="utf-8")
    events = (ROOT / "docs/architecture/EVENT_CATALOG.md").read_text(encoding="utf-8")
    required_domain = [
        "PositionTemplate",
        "Position",
        "AccessRole",
        "PermissionPolicy",
        "EmployeeRelease",
        "WorkflowExecutionReference",
    ]
    envelope = [
        "event_id",
        "event_type",
        "schema_version",
        "tenant_id",
        "organization_id",
        "workspace_id",
        "actor_id",
        "actor_type",
        "occurred_at",
        "correlation_id",
        "causation_id",
        "trace_id",
        "idempotency_key",
        "payload",
    ]
    for term in required_domain:
        add(errors, term in domain, f"domain term missing: {term}")
    for field in envelope:
        add(errors, field in events, f"event envelope field missing: {field}")
    add(
        errors,
        not re.search(r"^\|\s*Role\s*\|", domain, flags=re.M),
        "mixed Role domain object remains",
    )
    for risky in ("tenant_id:task_id:step:status", "tenant_id:approval_id:decision"):
        add(
            errors,
            f"不得以 `{risky}`" in events,
            f"unsafe idempotency key not explicitly rejected: {risky}",
        )
    add(
        errors,
        "Workflow 代码不得直接访问数据库、HTTP 或消息总线" in events,
        "Workflow I/O boundary missing",
    )


def check_traceability(errors: list[str]) -> None:
    path = ROOT / "docs/baseline/requirements_traceability.csv"
    with path.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        add(
            errors, reader.fieldnames == CSV_FIELDS, "requirements traceability CSV schema mismatch"
        )
        rows = list(reader)
    ids = [row.get("requirement_id", "") for row in rows]
    add(errors, len(rows) >= 19, "requirements traceability CSV has too few rows")
    add(
        errors,
        len(ids) == len(set(ids)) and all(ids),
        "requirements traceability IDs are not unique",
    )


def check_sensitive(errors: list[str]) -> None:
    forbidden_suffixes = {".pem", ".key", ".p12", ".pfx"}
    for path in ROOT.rglob("*"):
        if (
            any(part in SKIPPED_PARTS for part in path.relative_to(ROOT).parts)
            or not path.is_file()
        ):
            continue
        ignored = False
        if (ROOT / ".git").exists():
            ignored = (
                subprocess.run(
                    ["git", "check-ignore", "-q", str(path)],
                    cwd=ROOT,
                    check=False,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                ).returncode
                == 0
            )
        name = path.name.lower()
        if path.name == ".env" or path.suffix.lower() in forbidden_suffixes:
            errors.append(f"forbidden sensitive file: {rel(path)}")
        if path.name.startswith("~$") and not ignored:
            errors.append(f"Office temporary file present: {rel(path)}")
        if path.name != ".env.example" and ("secret" in name or "token" in name):
            errors.append(f"suspicious secret/token filename: {rel(path)}")


def check_git(errors: list[str], required: bool) -> None:
    if not (ROOT / ".git").exists():
        add(errors, not required, "Git repository missing")
        return
    branch = subprocess.run(
        ["git", "branch", "--show-current"],
        cwd=ROOT,
        text=True,
        stdout=subprocess.PIPE,
        check=False,
    ).stdout.strip()
    add(errors, branch == "main", f"Git branch must be main, got {branch or 'detached'}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--check-git", action="store_true")
    parser.add_argument("--check-prototype", action="store_true")
    parser.add_argument("--check-docx", action="store_true")
    parser.add_argument("--check-archive", action="store_true")
    args = parser.parse_args()
    errors: list[str] = []
    check_required(errors)
    check_manifest(errors)
    check_markdown_links(errors)
    check_names(errors)
    check_sensitive(errors)
    check_semantics(errors)
    check_traceability(errors)
    if args.strict or args.check_docx:
        check_docx(errors)
    if args.strict or args.check_prototype:
        check_prototype(errors)
    if args.strict or args.check_archive:
        check_task_authority(errors)
    if args.check_git:
        check_git(errors, required=True)
    if errors:
        print("GridCrew M-1C baseline verification: FAILED")
        print("\n".join(f"- {item}" for item in errors))
        return 1
    print("GridCrew M-1C baseline verification: PASSED")
    print(
        "Source manifest hashes, task authority, semantics, links, names, "
        "security files and traceability: OK"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
