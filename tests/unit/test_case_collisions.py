"""Regression cases for the cross-platform tracked-path guard."""
import unittest
from scripts.check_case_collisions import find_collisions


class CaseCollisionTests(unittest.TestCase):
    def test_exact_case_insensitive_file_collision(self):
        self.assertIn(("path", ("data/Result.json", "data/result.json")),
                      find_collisions(["data/Result.json", "data/result.json"]))

    def test_directory_component_collision(self):
        self.assertIn(("path", ("Folder", "folder")),
                      find_collisions(["Folder/a.txt", "folder/b.txt"]))

    def test_file_directory_collision(self):
        self.assertTrue(find_collisions(["Data", "data/example.txt"]))

    def test_studio_extensionless_import_collision(self):
        paths = ["frontend/voice-studio/src/Knowledge.tsx",
                 "frontend/voice-studio/src/knowledge.ts"]
        self.assertIn(("module", tuple(sorted(paths))), find_collisions(paths))

    def test_renamed_helper_and_distinct_directories(self):
        self.assertEqual([], find_collisions([
            "frontend/voice-studio/src/Knowledge.tsx",
            "frontend/voice-studio/src/knowledgeTypes.ts",
            "frontend/voice-studio/e2e/knowledge.spec.ts",
            "different/knowledge.ts",
            "data/Result.json",
        ]))

    def test_casefold_unicode(self):
        self.assertTrue(find_collisions(["data/\u00c4.json", "data/\u00e4.json"]))


if __name__ == "__main__":
    unittest.main()
