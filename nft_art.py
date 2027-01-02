"""Offline Web App previews. Images are packaged with the application, not fetched on demand."""
from functools import lru_cache
from pathlib import Path
from zipfile import ZipFile
import json

ART_VERSION = "20261219c"
ROOT = Path(__file__).resolve().parent
PACK_DIR = ROOT / "nft_previews"
CATALOG = json.loads((ROOT / "flippy_catalog.json").read_text(encoding="utf-8"))
CATALOG_SLUGS = frozenset(item["slug"] for items in CATALOG.values() for item in items)
# Preserve earlier daily-case NFT IDs and pictures for existing inventories.
LEGACY_DAILY_REPLACEMENTS = {
    "dailyobsidiankey":"dailyhorsegzhel",
    "dailyamethystchalice":"dailyhorsechromium",
    "dailygoldencompass":"dailyhorseamethyst",
    "dailymusicbox":"dailyhorseemerald",
    "dailybutterfly":"dailyhorsecrystal",
    "dailypearlshell":"dailyhorsegoldrush",
    "dailydragonegg":"dailyhorseprismatic",
    "dailyhourglass":"dailyhorseborealis",
    "dailyphoenix":"dailyhorsedarksteed",
    "dailyinputkey":"dailyhorsegzhel",
    "dailymoonpendant":"dailyhorsechromium",
    "dailylovepotion":"dailyhorseamethyst",
    "dailyrecordplayer":"dailyhorseemerald",
    "dailyrocket":"dailyhorsecrystal",
    "dailytrappedheart":"dailyhorsegoldrush",
    "dailylightsword":"dailyhorseprismatic",
    "dailyliberty":"dailyhorseborealis",
    "dailysnoop":"dailyhorsedarksteed",
}
LEGACY_SLUGS = frozenset({"diamondcrown", *LEGACY_DAILY_REPLACEMENTS})
VALID_SLUGS = CATALOG_SLUGS | LEGACY_SLUGS


@lru_cache(maxsize=1)
def load_previews():
    """Read the small immutable image packs once per process."""
    previews = {}
    groups = {tier: {item["slug"] for item in items} for tier, items in CATALOG.items()}
    groups["legacy"] = LEGACY_SLUGS
    for tier, slugs in groups.items():
        with ZipFile(PACK_DIR / f"{tier}.zip") as pack:
            for slug in slugs:
                if slug in previews:
                    raise ValueError(f"Duplicate NFT preview: {slug}")
                data = pack.read(slug + ".webp")
                if len(data) < 16 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
                    raise ValueError(f"Invalid NFT preview: {slug}")
                previews[slug] = data
    if frozenset(previews) != VALID_SLUGS:
        raise ValueError("Incomplete NFT preview archives")
    return previews


@lru_cache(maxsize=64)
def preview_for(slug):
    if slug.startswith("chest-") and slug[6:].isascii() and slug[6:].isalnum():
        with ZipFile(PACK_DIR / "chests.zip") as pack:
            name = slug + ".webp"
            return pack.read(name) if name in pack.namelist() else None
    if slug.startswith("series") and slug.isascii() and slug.isalnum():
        from season import SERIES
        if slug[6:-1] in SERIES and slug[-1].isdigit():
            with ZipFile(PACK_DIR/"series"/(slug[6:-1]+".zip")) as pack:
                return pack.read(slug+".webp")
        return None
    if slug.startswith("phantom") and slug.isascii() and slug.isalnum() and len(slug)<64:
        path = PACK_DIR / "phantom" / (slug + ".webp")
        return path.read_bytes() if path.is_file() else None
    if slug.startswith("durovblack") and slug.isascii() and slug.isalnum():
        with ZipFile(PACK_DIR/"durovblack.zip") as pack:
            if slug+".webp" in pack.namelist():return pack.read(slug+".webp")
        return None
    if slug.startswith("ui29-") and slug.isascii() and slug.replace("-","").isalnum():
        with ZipFile(PACK_DIR/"interface.zip") as pack:
            if slug+".webp" in pack.namelist():return pack.read(slug+".webp")
        return None
    if slug.startswith(("winter","cats","dogs","peaches")) and slug not in VALID_SLUGS:
        with ZipFile(PACK_DIR/"season.zip") as pack:
            if slug+".webp" in pack.namelist():return pack.read(slug+".webp")
    if slug not in VALID_SLUGS:
        return None
    return load_previews()[slug]
