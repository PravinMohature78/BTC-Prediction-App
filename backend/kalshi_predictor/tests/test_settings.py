from pathlib import Path
import unittest

from backend.kalshi_predictor.settings import resolve_path


class ResolvePathTests(unittest.TestCase):
    def test_relative_paths_are_resolved_against_base_directory(self) -> None:
        base_dir = Path("/tmp/example-repo")
        self.assertEqual(resolve_path("data/cache/out.db", base_dir), Path("/tmp/example-repo/data/cache/out.db"))

    def test_absolute_paths_are_left_unchanged(self) -> None:
        base_dir = Path("/tmp/example-repo")
        self.assertEqual(resolve_path("/var/lib/app.db", base_dir), Path("/var/lib/app.db"))


if __name__ == "__main__":
    unittest.main()
