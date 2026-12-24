import unittest
import pandas as pd
from minute_rebound_matrix import entry_variants, MIN
from minute_replay import DOWN

class EntryTimeTests(unittest.TestCase):
    def test_later_bar_changes_cannot_change_emitted_signals(self):
        idx = pd.date_range("2026-12-22 09:30", periods=40, freq="min", tz="America/New_York")
        bars = pd.DataFrame({"Open": 100., "High": 100.2, "Low": 100., "Close": 100.1, "Volume": 100}, index=idx)
        bars.loc[idx[25]:idx[27], "Close"] = 100.8
        bars.loc[idx[25]:idx[27], "High"] = 100.8
        bars.loc[idx[26], ["Close", "High", "Volume"]] = [101.1, 101.1, 200]
        relative = pd.Series(0., index=idx)
        for kr in (True, False):
            result = entry_variants(bars, idx[25], (DOWN, 100, 110, 0), relative, kr)
            self.assertIn(0, result)
            end = idx[26]
            cutoff = entry_variants(bars.loc[:end], idx[25], (DOWN, 100, 110, 0), relative, kr)
            self.assertEqual(cutoff, {k: t for k, t in result.items() if t <= end})

    def test_missing_minute_blocks_later_confirmation(self):
        idx = pd.date_range("2026-12-22 09:30", periods=25, freq="min", tz="America/New_York")
        bars = pd.DataFrame({"Open": 100., "High": 100.2, "Low": 100., "Close": 100.1, "Volume": 100}, index=idx)
        stamp = idx[20]
        bars.loc[stamp + 2 * MIN:, "Close"] = 101.
        bars = bars.drop(stamp + MIN)
        result = entry_variants(bars, stamp, (DOWN, 100, 110, 0), pd.Series(0., index=idx), False)
        self.assertNotIn(0, result)

if __name__ == "__main__":
    unittest.main()
