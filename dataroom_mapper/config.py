"""Settings for the local Dataroom Mapper app (stored as JSON in the user's profile)."""
from __future__ import annotations

import json
import os
import secrets
from pathlib import Path

VERSION = "0.2.10"


def config_dir() -> Path:
    override = os.environ.get("DATAROOM_MAPPER_CONFIG_DIR")
    if override:
        return Path(override)
    if os.name == "nt":
        return Path(os.environ.get("APPDATA", Path.home())) / "DataroomMapper"
    return Path.home() / ".config" / "dataroom-mapper"


def default_runs_dir() -> Path:
    if os.name == "nt":
        return Path("C:/Temp/Dataroom Mapper")
    return Path.home() / "Dataroom Mapper"


OLD_DEFAULT_RUNS_DIR = str(Path.home() / "Dropbox" / "Claude downloads" / "Dataroom Mapper")


DEFAULTS = {
    "port": 8765,
    "token": "",
    "runs_dir": "",
    "anthropic_api_key": "",
    "doc_model": "claude-haiku-5-5",
    "report_model": "claude-sonnet-5-5",
    "language": "English",
    "keep_page_views": False,
    "transcribe": True,
    "transcribe_model": "",
    "transcribe_batch": 4,
    "max_images_per_doc": 20,
    "google_client_secret": "",
}


class Config(dict):
    path: Path

    @classmethod
    def load(cls) -> "Config":
        d = config_dir()
        d.mkdir(parents=True, exist_ok=True)
        p = d / "config.json"
        data = dict(DEFAULTS)
        if p.exists():
            data.update(json.loads(p.read_text(encoding="utf-8")))
        cfg = cls(data)
        cfg.path = p
        changed = not p.exists()
        if not cfg["token"]:
            cfg["token"] = secrets.token_urlsafe(18)
            changed = True
        if not cfg["runs_dir"] or cfg["runs_dir"] == OLD_DEFAULT_RUNS_DIR:  # v0.1 default -> new default
            cfg["runs_dir"] = str(default_runs_dir())
            changed = True
        if changed:
            cfg.save()
        return cfg

    def save(self) -> None:
        self.path.write_text(json.dumps(self, indent=2, ensure_ascii=False), encoding="utf-8")

    @property
    def api_key(self) -> str:
        return os.environ.get("ANTHROPIC_API_KEY") or self.get("anthropic_api_key") or ""

    @property
    def runs_path(self) -> Path:
        p = Path(os.path.expanduser(self["runs_dir"]))
        p.mkdir(parents=True, exist_ok=True)
        return p
