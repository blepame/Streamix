import os
from dataclasses import dataclass
from pathlib import Path

from streamix.core.constants import APP_DIR_NAME


@dataclass(frozen=True)
class AppPaths:
    config_dir: Path
    data_dir: Path

    @classmethod
    def default(cls) -> "AppPaths":
        override = os.environ.get("STREAMIX_DATA_DIR")
        if override:
            return cls(Path(override), Path(override))
        home = Path.home()
        roaming = Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming")
        local = Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local")
        return cls(roaming / APP_DIR_NAME, local / APP_DIR_NAME)

    @property
    def settings_file(self) -> Path:
        return self.config_dir / "settings.json"

    @property
    def database_file(self) -> Path:
        return self.data_dir / "library.db"

    @property
    def log_file(self) -> Path:
        return self.data_dir / "logs" / "app.log"

    def ensure(self) -> None:
        for folder in (self.config_dir, self.data_dir, self.log_file.parent):
            folder.mkdir(parents=True, exist_ok=True)
