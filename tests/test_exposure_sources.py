"""Pin the empirical fields to the version from which they were transcribed."""
import unittest

from ledgerline.empirical_benchmarks import EXTERNAL_EMPIRICAL_BENCHMARKS


class ExposureSources(unittest.TestCase):
    def test_training_exposure_has_an_unambiguous_source(self):
        row = next(x for x in EXTERNAL_EMPIRICAL_BENCHMARKS
                   if x.benchmark_id == "meta_llama3_405b_2024")
        self.assertIn("2407.21783v3", row.source_citation)
        self.assertEqual(row.publication_date, "2024-11-23")
        self.assertIn("Table 4", row.reported_mfu.source_locator)
        self.assertIn("§3.3.4", row.observation_window.source_locator)
        self.assertIn("Table 5", row.unexpected_interruptions.source_locator)
        self.assertIn("148", row.key_failure_driver.value)
        self.assertNotIn("GPU/NVLink", row.key_failure_driver.value)
        self.assertIsNone(row.mtbf_hours.value)
        self.assertEqual(row.unexpected_interruptions.value, 419)
