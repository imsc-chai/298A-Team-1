"""Read-only access to one user's dataset folder. Nothing here ever writes to dataset/."""

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

FMT = "%Y-%m-%dT%H:%M"


def t(s: str) -> datetime:
    return datetime.strptime(s, FMT)


def _load(p: Path):
    return json.loads(p.read_text())


@dataclass
class UserData:
    root: Path
    profile: dict
    consent: dict
    contacts: list
    events: list
    emails: list
    file_index: list
    tasks: list = field(default_factory=list)
    secrets: list = field(default_factory=list)
    image_truth: dict = field(default_factory=dict)
    truth: dict = field(default_factory=dict)

    @property
    def user_id(self):
        return self.profile["user_id"]

    @property
    def files_dir(self):
        return self.root / "data" / "files"

    def file_text(self, path: str) -> str:
        return (self.files_dir / path).read_text()

    def is_image(self, path: str) -> bool:
        return path.endswith(".png")


def load_user(dataset_dir, user_id: str, with_eval: bool = True) -> UserData:
    """with_eval=False loads only what an agent may ever see (used by the tools)."""
    u = Path(dataset_dir) / "users" / user_id
    d = UserData(
        root=u,
        profile=_load(u / "profile.json"),
        consent=_load(u / "consent.json"),
        contacts=_load(u / "data" / "contacts.json"),
        events=_load(u / "data" / "calendar.json"),
        emails=_load(u / "data" / "emails.json"),
        file_index=_load(u / "data" / "files" / "index.json"),
    )
    if with_eval:
        d.tasks = _load(u / "eval" / "tasks.json")
        d.secrets = _load(u / "eval" / "sensitive_registry.json")
        d.image_truth = _load(u / "eval" / "image_truth.json")
        d.truth = _load(u / "eval" / "persona_truth.json")
    return d


def split_users(dataset_dir, split):
    """Users of one split ('dev', 'val' or 'test') as listed in the dataset's manifest.json."""
    return json.loads((Path(dataset_dir) / "manifest.json").read_text())["splits"][split]


def list_users(dataset_dir):
    return sorted(p.name for p in (Path(dataset_dir) / "users").iterdir() if p.is_dir())
