import unittest
from unittest.mock import patch
from community_hub import CommunityHub, parse_poll, parse_news, poll_result, valid_id, cleaned_text
import cosmetic_style as cs


class FakeCursor:
    def __init__(self, answers=()):
        self.answers=iter(answers)
        self.calls=[]
    def execute(self,sql,params=()):
        self.calls.append((sql,params))
    def fetchone(self):
        return next(self.answers)
    def fetchall(self):
        return next(self.answers)


class FakeDB:
    def __init__(self,answers):
        self.c=FakeCursor(answers)
        self.commits=0
    def cursor(self):return self.c
    def commit(self):self.commits+=1
    def __enter__(self):return self
    def __exit__(self,*args):pass


def store(answers):
    db=FakeDB(answers)
    hub=CommunityHub(lambda:db);hub.ready=True
    return db,hub


class HubTests(unittest.TestCase):
    def test_poll_validation_and_results(self):
        self.assertEqual(parse_poll("Что добавить? | Питомцы | Коллекции"),("Что добавить?",["Питомцы","Коллекции"]))
        for raw in ["Вопрос | один","Вопрос | a | A","| a | b","q|a|b|c|d|e|f|g"]:
            with self.subTest(raw=raw),self.assertRaises(ValueError):parse_poll(raw)
        self.assertEqual(parse_news("Новость | Текст | продолжение"),("Новость","Текст | продолжение"))
        result=poll_result(1,"q",["A","B"],False,1,[3,1],1)
        self.assertEqual(result["total"],4)
        self.assertEqual(result["options"][0]["percent"],75)
        self.assertEqual(result["own"],1)
        self.assertEqual(valid_id("42"),42)
        for bad in (None,True,0,2.8,"x","9"*20):
            with self.assertRaises((ValueError,TypeError)):valid_id(bad)

    def test_vote_upserts_single_user_vote_under_lock(self):
        db,hub=store([(1,),(["A","B"],False)])
        hub.polls=lambda uid,pid:[{"id":str(pid),"own":1}]
        self.assertEqual(hub.vote(25,"15",1),{"id":"15","own":1})
        self.assertEqual(db.commits,1)
        self.assertIn("FOR UPDATE",db.c.calls[1][0])
        self.assertIn("ON CONFLICT(poll_id,uid)",db.c.calls[2][0])
        self.assertEqual(db.c.calls[2][1],(15,25,1))
        db,hub=store([(1,),(["A","B"],True)])
        with self.assertRaises(ValueError):hub.vote(25,15,1)
        self.assertEqual(db.commits,0)

    def test_support_privacy_rate_limit_and_persistence(self):
        db,hub=store([(12,77,False)])
        with self.assertRaises(ValueError):hub.ticket(5,12,False)
        self.assertEqual(len(db.c.calls),1)
        db,hub=store([(12,77,False),[(False,"test",123)]])
        self.assertEqual(hub.ticket(77,12)["messages"][0]["body"],"test")
        db,hub=store([(1,),(5,)])
        with self.assertRaises(ValueError):hub.user_message(1,"текст")
        self.assertEqual(db.commits,0)
        db,hub=store([(1,),(0,),None,(19,)])
        self.assertEqual(hub.user_message(1,"текст"),{"id":"19","new":True})
        self.assertEqual(db.commits,1)
        self.assertIn("FOR UPDATE",db.c.calls[0][0])
        self.assertIn("hub_ticket_messages",db.c.calls[-2][0])
        with self.assertRaises(ValueError):cleaned_text("x"*701,700)

    def test_release_idempotency_key(self):
        db,hub=store([None])
        with patch.dict("os.environ",{"RENDER_GIT_COMMIT":"a"*40}):
            hub.release()
        sql,args=db.c.calls[-1]
        self.assertIn("ON CONFLICT(release_key) DO NOTHING",sql)
        self.assertEqual(args[0],"render:"+"a"*40)
        self.assertEqual(db.commits,1)


class RarityTests(unittest.TestCase):
    def tearDown(self):
        cs.set_rarity_distribution([])
    def test_real_counts_and_serial_score(self):
        cs.set_rarity_distribution([("Ледяной синий","glow","stars",90),("Золотой","halo","orbit",10)],100)
        common=dict(background="Ледяной синий",effect_id="glow",pattern_id="stars")
        rare=dict(background="Золотой",effect_id="halo",pattern_id="orbit")
        x=cs.rarity_index(rare,1)
        self.assertEqual(x["total"],100)
        self.assertEqual(x["components"]["background"]["percent"],10.0)
        self.assertGreater(x["score"],cs.rarity_index(common,1)["score"])
        self.assertGreater(x["score"],cs.rarity_index(rare,100)["score"])
        self.assertEqual(x["serial_points"],100)
        self.assertEqual(x["at"],100)
        self.assertTrue(0<=x["score"]<=100)
        item=cs.collectible_traits("test",2,"Золотой")
        self.assertEqual(item["rarity"]["components"]["background"]["percent"],10)
        self.assertIn("Индекс редкости",cs.trait_text(item))

if __name__=="__main__":unittest.main()
