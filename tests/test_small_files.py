import unittest

from backup_planning import load_profile, make_archive_plan


class SmallFilePlanningTests(unittest.TestCase):
    def test_larger_path_budget_reduces_overhead_without_dropping_checkpoints(self):
        names = [f"Data/Android filename with a long descriptive label {i:04d} {'x' * 66}" for i in range(1200)]
        entries = {"": ("d", 0), "Data": ("d", 0), "Data/keep-out": ("-", 1)}
        entries.update((name, ("-", 1024)) for name in names)
        default = load_profile({"exclude": ["Data/keep-out"]})
        larger = load_profile({"exclude": ["Data/keep-out"], "archive_command_budget": 20000})
        jobs = make_archive_plan("MOCK-USB", default, entries)["jobs"]
        optimized = make_archive_plan("MOCK-USB", larger, entries)["jobs"]
        self.assertLess(len(optimized), len(jobs))
        self.assertGreater(len(optimized), 1)
        self.assertEqual(set(names), {path for job in optimized for path in job["expected"]})

    def test_rejects_out_of_range_path_budgets(self):
        for invalid in (False, 1024, 60000):
            with self.subTest(invalid=invalid):
                with self.assertRaises(RuntimeError):
                    load_profile({"archive_command_budget": invalid})
