"""Regression tests for the separate casino and admin-grant ceilings."""
from unittest import TestCase

import economy_limits
import mines
import tg_admin
import tg_core as tg
from collectibles import MAX_BALANCE, parse_amount


class EconomyLimitsTest(TestCase):
    def test_admin_balance_grant_ceiling(self):
        self.assertEqual(tg_admin.MAX_GRANT, 100_000_000_000_000)
        self.assertEqual(tg_admin.MAX_COINS_GRANT, 1_000_000_000)
        self.assertEqual(parse_amount("100т", tg_admin.MAX_GRANT), 100_000_000_000_000)
        self.assertIsNone(parse_amount("100т", tg_admin.MAX_GRANT - 1))

    def test_casino_ceiling_is_separate_from_other_limits(self):
        cap = tg.MAX_CASINO_PAYOUT
        self.assertEqual(cap, 100_000_000_000_000)
        self.assertEqual(economy_limits.MAX_PAYOUT, 1_000_000_000)
        balance = MAX_BALANCE // 2
        for multiplier in (2, 3, 36):
            self.assertIsNone(tg.wager_error(balance, cap // multiplier, multiplier))
            self.assertIn("100 трлн", tg.wager_error(balance, cap // multiplier + 1, multiplier))
        self.assertIsNone(tg.wager_error(balance, 1_000_000_000, 2))

    def test_mines_ceiling_matches_casino_limit(self):
        cap = tg.MAX_CASINO_PAYOUT
        for n in range(3, 25):
            self.assertLessEqual(mines.limit(n) * mines.factor(n, 25 - n) // 100, cap)
        self.assertGreater(mines.limit(4), 1_000_000_000)
