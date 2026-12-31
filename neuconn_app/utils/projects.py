"""Multi-project registry for NeuConn."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import yaml

from .paths import ensure_within


APP_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = APP_DIR.parent
DEFAULT_REGISTRY_PATH = APP_DIR / "config" / "projects.yaml"


def _expand(value: str, context: Dict[str, str]) -> str:
    expanded = os.path.expanduser(str(value))
    for key, replacement in context.items():
        expanded = expanded.replace("${" + key + "}", replacement)
    expanded = os.path.expandvars(expanded)
    return expanded


@dataclass(frozen=True)
class Project:
    id: str
    label: str
    root: Path
    config_path: Path
    bids_dir: Path
    dicom_dir: Path
    ingest_dir: Path
    archive_dir: Path
    rules_path: Path
    roles: tuple[str, ...] = field(default_factory=tuple)
    description: str = ""
    expected_sessions: tuple[str, ...] = field(default_factory=tuple)

    def ensure_layout(self) -> None:
        """Create only the ingest-side directories, never BIDS content."""

        for path in (
            self.bids_dir,
            self.dicom_dir,
            self.ingest_dir,
            self.archive_dir,
            self.ingest_dir / "jobs",
            self.ingest_dir / "locks",
            self.ingest_dir / "workers",
            self.root / ".neuconn" / "backups",
            self.root / ".neuconn" / "identity",
            self.root / ".neuconn" / "audit",
        ):
            path.mkdir(parents=True, exist_ok=True)
        for path in (self.root / ".neuconn", self.root / ".neuconn" / "identity", self.audit_dir):
            try:
                os.chmod(path, 0o700)
            except OSError:
                pass

    @property
    def auth_root(self) -> Path:
        return self.root / ".neuconn" / "auth"

    @property
    def identity_dir(self) -> Path:
        return self.root / ".neuconn" / "identity"

    @property
    def audit_dir(self) -> Path:
        return self.root / ".neuconn" / "audit"

    @property
    def backup_dir(self) -> Path:
        return self.root / ".neuconn" / "backups"

    def job_dir(self, job_id: str) -> Path:
        return ensure_within(self.ingest_dir / "jobs", self.ingest_dir / "jobs" / job_id)

    def assert_bids_path(self, path: Path) -> Path:
        return ensure_within(self.bids_dir, path)


def _project_from_dict(project_id: str, data: Dict[str, Any], registry_dir: Path) -> Project:
    root_value = data.get("root")
    if not root_value:
        raise ValueError(f"projects.{project_id}.root is required")
    root = Path(os.path.expanduser(str(root_value))).resolve()
    context = {"root": str(root), "project_root": str(root), "app": str(APP_DIR)}

    def resolve(value: str, default: Optional[Path] = None) -> Path:
        if not value:
            if default is None:
                raise ValueError(f"Missing path for project {project_id}")
            return default.resolve()
        expanded = _expand(value, context)
        path = Path(expanded)
        if not path.is_absolute():
            # Registry config/rules paths are repository-relative.
            path = (REPO_ROOT / path).resolve()
        return path

    config_path = resolve(
        data.get("config", ""), APP_DIR / "config" / f"{project_id}_config.yaml"
    )
    bids_dir = resolve(data.get("bids_dir", ""), root / "bids")
    dicom_dir = resolve(data.get("dicom_dir", ""), root / "dicom")
    ingest_dir = resolve(data.get("ingest_dir", ""), root / ".neuconn" / "ingest")
    archive_dir = resolve(data.get("archive_dir", ""), root / ".neuconn" / "dicom_archive")
    rules_path = resolve(
        data.get("rules", ""), APP_DIR / "config" / f"ingest_rules_{project_id}.yaml"
    )

    return Project(
        id=project_id,
        label=str(data.get("label", project_id.title())),
        root=root,
        config_path=config_path,
        bids_dir=bids_dir,
        dicom_dir=dicom_dir,
        ingest_dir=ingest_dir,
        archive_dir=archive_dir,
        rules_path=rules_path,
        roles=tuple(data.get("roles", ["admin"])),
        description=str(data.get("description", "")),
        expected_sessions=tuple(str(v) for v in data.get("expected_sessions", [])),
    )


def load_registry(path: Optional[Path] = None) -> Dict[str, Any]:
    registry_path = Path(
        os.environ.get("NEUCONN_PROJECTS_CONFIG")
        or path
        or DEFAULT_REGISTRY_PATH
    ).expanduser()
    if not registry_path.exists():
        raise FileNotFoundError(f"Project registry not found: {registry_path}")
    with open(registry_path, "r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    if "projects" not in data or not isinstance(data["projects"], dict):
        raise ValueError(f"Invalid project registry: {registry_path}")
    data["_registry_path"] = str(registry_path)
    return data


def load_projects(path: Optional[Path] = None) -> Dict[str, Project]:
    data = load_registry(path)
    projects = {
        pid: _project_from_dict(pid, pdata, Path(data["_registry_path"]).parent)
        for pid, pdata in data["projects"].items()
    }
    return projects


def get_project(project_id: str, path: Optional[Path] = None) -> Project:
    projects = load_projects(path)
    if project_id not in projects:
        raise KeyError(f"Unknown project: {project_id}")
    return projects[project_id]


def auth_settings(registry: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    data = registry or load_registry()
    auth = dict(data.get("auth", {}))
    auth.setdefault("session_hours", 8)
    auth.setdefault("remember_days", 14)
    auth.setdefault("remember_by_default", False)
    auth.setdefault("max_failed_attempts", 5)
    auth.setdefault("lockout_minutes", 15)
    auth.setdefault("min_password_length", 10)
    users_file = os.environ.get("NEUCONN_AUTH_FILE") or auth.get("users_file")
    if users_file:
        auth["users_file"] = str(Path(os.path.expanduser(str(users_file))).resolve())
    else:
        auth["users_file"] = str(
            (APP_DIR.parent / ".neuconn" / "auth" / "users.yaml").resolve()
        )
    return auth


def available_projects(
    projects: Dict[str, Project], user: Optional[Dict[str, Any]]
) -> List[Project]:
    """Return the projects a currently valid account may open.

    A missing or disabled account and an unknown role get nothing. A valid
    ``admin`` keeps every project; ``ra`` and ``analyst`` need an explicit
    assignment.
    """

    from .auth import user_role  # local import keeps this module cycle-free

    if not user or user.get("disabled"):
        return []
    role = user_role(user)
    if not role:
        return []
    if role == "admin":
        return list(projects.values())
    raw = user.get("projects")
    if not isinstance(raw, (list, tuple, set)):
        return []
    allowed = {str(item) for item in raw}
    return [p for p in projects.values() if p.id in allowed]


def project_for_path(projects: Iterable[Project], path: Path) -> Optional[Project]:
    """Return the most specific project containing *path*."""

    resolved = Path(path).expanduser().resolve()
    matches = []
    for project in projects:
        try:
            resolved.relative_to(project.root.resolve())
        except ValueError:
            continue
        matches.append(project)
    if not matches:
        return None
    return max(matches, key=lambda p: len(str(p.root.resolve())))


def ensure_project_bids_skeleton(project: Project) -> None:
    """Create a minimal BIDS skeleton for a brand-new project.

    Existing files are never overwritten.
    """

    project.bids_dir.mkdir(parents=True, exist_ok=True)
    dataset_description = project.bids_dir / "dataset_description.json"
    if not dataset_description.exists():
        import json

        dataset_description.write_text(
            json.dumps(
                {
                    "Name": project.label,
                    "BIDSVersion": "1.9.0",
                    "DatasetType": "raw",
                    "GeneratedBy": [
                        {
                            "Name": "neuconn-ingest",
                            "Description": "Created by the NeuConn DICOM ingest module",
                        }
                    ],
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    participants = project.bids_dir / "participants.tsv"
    if not participants.exists():
        participants.write_text("participant_id\n", encoding="utf-8")
