"""v14 openpilot 1.0 archive, sharing v13's interface and SQLite state."""
import importlib.util
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
V13 = HERE.parent / "v13"
sys.path.insert(0, str(V13))
spec = importlib.util.spec_from_file_location("comma_archive_v13", V13 / "server.py")
v13 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(v13)

from catalog_compat import CompatibleCatalog
import pipeline


class Archive(v13.Archive):
    catalog_class = CompatibleCatalog

    def snapshot(self):
        result = super().snapshot()
        result["archive_version"] = "v14"
        return result


def main():
    if not (v13.BUILD / "index.html").is_file():
        sys.exit("Build the archive frontend with npm run build first.")
    pipeline.EXTRACT_SCRIPT = HERE / "extract.py"
    v13.backend.main(frontend_handler=v13.handler_for, version="v14", archive_factory=Archive, default_bind="0.0.0.0")


if __name__ == "__main__":
    main()
