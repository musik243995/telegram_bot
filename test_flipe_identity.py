import unittest
from unittest.mock import Mock, patch
import flipe_identity as ids


class IdentityTest(unittest.TestCase):
    def test_prices_and_digits(self):
        for tier, digits, cost in [('rare',7,5),('epic',6,50),('legendary',5,500)]:
            c=Mock(rowcount=1)
            c.fetchone.side_effect=[(500*10**9,), (12345678,), (1,)]
            result=ids.roll(c,123,tier,12345678)
            self.assertEqual(len(result.split()[-1]),digits)
            self.assertEqual(c.execute.call_args.args[1],(cost*10**9,123,cost*10**9))

    @patch('flipe_identity.randbelow',side_effect=[0,1])
    def test_collision(self,_):
        c=Mock(rowcount=1)
        c.fetchone.side_effect=[(500*10**9,), (12345678,), None,(10001,)]
        self.assertEqual(ids.roll(c,123,'legendary',12345678),'Flipe ID: 10001')
        self.assertEqual(sum('UPDATE users' in m.args[0] for m in c.execute.call_args_list),1)

    def test_repeat_or_insufficient(self):
        for values in [[(0,)],[(10**12,),(12345,)]]:
            c=Mock()
            c.fetchone.side_effect=values
            ids.roll(c,123,'epic',12345678)
            self.assertFalse(any('UPDATE users' in m.args[0] for m in c.execute.call_args_list))

    def test_default(self):
        c=Mock()
        c.fetchone.side_effect=[None,(10000002,)]
        self.assertEqual(ids.current(c,123),10000002)
