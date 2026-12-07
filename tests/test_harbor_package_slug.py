import tempfile
import unittest
from pathlib import Path

from coworker_bench.harbor.package import PackageError, render_package


class PackageSlugTests(unittest.TestCase):
    def test_catalog_slugs_reach_build_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            for slug in ("ordinary-task", "tf-B21-ebike-fire-claim"):
                with self.subTest(slug=slug), self.assertRaisesRegex(PackageError, "no compiled build"):
                    render_package(Path(tmp) / slug, Path(tmp) / "packages")

    def test_empty_or_unsafe_slugs_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            for slug in ("", "bad slug", 'bad"slug', "-leading", "x" * 122):
                task = Path("/") if not slug else Path(tmp) / slug
                with self.subTest(slug=slug), self.assertRaisesRegex(PackageError, "not a task slug"):
                    render_package(task, Path(tmp) / "packages")


if __name__ == "__main__":
    unittest.main()
