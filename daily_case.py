"""Daily free case quota and issuance-time NFT appraisal (virtual game currency)."""
import random
from economy_limits import MAX_PAYOUT, MIN_NFT_PRICE
from cosmetic_style import BACKGROUNDS, collectible_traits

TIER = "dailyfree"
LIMIT = 10
JACKPOT_SLUG = "dailyblackhorse"
JACKPOT_PRICE = 5_000_000
NORMAL_MAX = 1_920_000
MAX_PRICE = MAX_PAYOUT
# Only one row per player; UTC day is determined by the DB, not user/device.
SCHEMA = """CREATE TABLE IF NOT EXISTS fp_free_case_quota(
    uid BIGINT PRIMARY KEY, day DATE NOT NULL,
    used INTEGER NOT NULL CHECK(used BETWEEN 1 AND 10)
);"""

def state(c, uid):
    c.execute("""SELECT COALESCE((SELECT used FROM fp_free_case_quota
        WHERE uid=%s AND day=(NOW() AT TIME ZONE 'UTC')::date),0),
        EXTRACT(EPOCH FROM (date_trunc('day',NOW() AT TIME ZONE 'UTC')+
            INTERVAL '1 day') AT TIME ZONE 'UTC')::bigint""",(uid,))
    used,reset_at=c.fetchone()
    return dict(limit=LIMIT,used=used,remaining=LIMIT-used,reset_at=int(reset_at))

def consume(c, uid):
    """Atomic conditional upsert; reservation and minted item commit together."""
    c.execute("""INSERT INTO fp_free_case_quota(uid,day,used)
        VALUES(%s,(NOW() AT TIME ZONE 'UTC')::date,1)
        ON CONFLICT(uid) DO UPDATE SET
            used=CASE WHEN fp_free_case_quota.day<EXCLUDED.day THEN 1
                ELSE fp_free_case_quota.used+1 END,
            day=EXCLUDED.day
        WHERE fp_free_case_quota.day<EXCLUDED.day OR
            (fp_free_case_quota.day=EXCLUDED.day AND fp_free_case_quota.used<%s)
        RETURNING used""",(uid,LIMIT))
    row=c.fetchone()
    return LIMIT-row[0] if row else None

# Rare backgrounds earn larger bonuses; black has a 1.2% roll.
BG_WEIGHTS={"Чёрный":12,"Золотой":40,"Полярная ночь":50,"Рубиновый":65}
BG_BONUS={"Чёрный":65,"Золотой":35,"Полярная ночь":25,"Рубиновый":15}

def choose_background():
    other=[b for b in BACKGROUNDS if b not in BG_WEIGHTS]
    weights=[*BG_WEIGHTS.values(),*[(1000-sum(BG_WEIGHTS.values()))/len(other)]*len(other)]
    return random.choices([*BG_WEIGHTS,*other],weights=weights,k=1)[0]

def mint_price(item,tier,serial,background):
    """Price fixed on mint, so today's rarity changes never rewrite balances or old NFTs."""
    base=max(MIN_NFT_PRICE,int(item["price"]))
    if tier==TIER and item["slug"]==JACKPOT_SLUG:
        return JACKPOT_PRICE
    traits=collectible_traits(item["slug"],serial,background)
    # The official index includes frequency and serial. Before the first rarity
    # snapshot, use a conservative serial-based score rather than granting a windfall.
    import math
    score=traits.get("rarity",{}).get("score",round(25/math.sqrt(max(1,serial))))
    number_bonus=30 if serial==1 else 20 if serial<=10 else 10 if serial<=100 else 0
    percent=100+BG_BONUS.get(background,0)+score//2+number_bonus
    if tier==TIER:
        # Fill only this model's bonus range. A rare background cannot
        # collapse several different models onto the same global ceiling.
        ceiling = min(NORMAL_MAX, int(item["max_price"]))
        bonus = max(0, min(100, percent-100))
        return base + (ceiling-base)*bonus//100
    return min(MAX_PRICE,base*percent//100)
