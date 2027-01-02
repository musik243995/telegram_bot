"""The Web App must ship a valid transparent preview for every catalog item."""
import ast
import asyncio
import io
import logging
import re
from types import SimpleNamespace
import unittest
from pathlib import Path
from zipfile import ZipFile
from PIL import Image
from aiohttp import web
from nft_art import ART_VERSION, CATALOG, CATALOG_SLUGS, PACK_DIR, VALID_SLUGS, LEGACY_DAILY_REPLACEMENTS, load_previews, preview_for

class PreviewTest(unittest.TestCase):
    def test_case_covers(self):
        from season import COSTS
        slugs = {"chest-" + tier for tier in (*COSTS, "dailyfree")}
        self.assertEqual(len(slugs), 12)
        self.assertEqual(len({preview_for(slug) for slug in slugs}), len(slugs))
        for slug in slugs:
            with self.subTest(slug=slug), Image.open(io.BytesIO(preview_for(slug))) as im:
                self.assertEqual(im.format, "WEBP")
                self.assertEqual(im.getchannel("A").getextrema(), (0, 255))
        self.assertIsNone(preview_for("chest-../dailyfree"))
        self.assertIsNone(preview_for("chest-missing"))

    def test_every_catalog_entry_has_local_webp(self):
        previews=load_previews()
        self.assertEqual(set(previews),VALID_SLUGS)
        self.assertEqual(sum(map(len,CATALOG.values())),70)
        self.assertEqual(len(CATALOG_SLUGS),70)
        self.assertEqual(len({i["name"].casefold() for group in CATALOG.values() for i in group}),70)
        self.assertTrue(all(len(items)==10 for items in CATALOG.values()))
        self.assertEqual(len({previews[s] for s in CATALOG_SLUGS}),70)
        self.assertEqual(len(previews),89)
        self.assertEqual(len(LEGACY_DAILY_REPLACEMENTS),18)
        self.assertTrue(all(slug in previews and slug not in CATALOG_SLUGS for slug in LEGACY_DAILY_REPLACEMENTS))
        self.assertNotIn("diamondcrown",CATALOG_SLUGS)
        self.assertIsNotNone(preview_for("diamondcrown"))  # Historical inventories.
        self.assertNotIn("plushpepe",{i["slug"] for i in CATALOG["winter"]})
        for tier,items in CATALOG.items():
            for item in items:
                with self.subTest(tier=tier,slug=item["slug"]):
                    data=preview_for(item["slug"])
                    with Image.open(io.BytesIO(data)) as im:
                        im.load()
                        self.assertEqual(im.format,"WEBP")
                        self.assertEqual(im.mode,"RGBA")
                        self.assertGreaterEqual(min(im.size),100)
                        self.assertLessEqual(max(im.size),320)
                        lo,hi=im.getchannel("A").getextrema()
                        self.assertEqual(lo,0)
                        self.assertGreater(hi,200)
                        self.assertGreater(len(data),1000)

    def test_packs_are_valid_and_unknown_slug_is_rejected(self):
        for tier in (*CATALOG,"legacy"):
            with ZipFile(PACK_DIR/(tier+".zip")) as pack:
                self.assertIsNone(pack.testzip())
        for slug in ("../secret","unknown",""):
            self.assertIsNone(preview_for(slug))

    def test_web_route_serves_all_images_without_network(self):
        # Compile exactly the actual handler without importing/starting the Telegram bot.
        tree=ast.parse(Path("bot.py").read_text())
        node=next(n for n in tree.body if isinstance(n,ast.AsyncFunctionDef) and n.name=="winter_image")
        test_slug="n"+"a"*20
        async def run(call,*args):return call(*args)
        router=SimpleNamespace(winter_run_db=run,case_art=lambda slug:preview_for("instantramen") if slug==test_slug else None)
        env={"web":web,"preview_for":preview_for,"ART_VERSION":ART_VERSION,"logging":logging,"re":re,"winter_router":router}
        exec(compile(ast.Module(body=[node],type_ignores=[]),"bot.py","exec"),env)
        class Request:
            query={"v":ART_VERSION}
            def __init__(self,slug):self.match_info={"slug":slug}
        async def check():
            route=env["winter_image"]
            for slug in VALID_SLUGS:
                response=await route(Request(slug))
                self.assertEqual(response.status,200)
                self.assertEqual(response.content_type,"image/webp")
                self.assertIn("immutable",response.headers["Cache-Control"])
                self.assertEqual(response.body,preview_for(slug))
            response=await route(Request(test_slug))
            self.assertEqual(response.body,preview_for("instantramen"))
            self.assertEqual(response.content_type,"image/webp")
            for slug in ("unknown","n"+"b"*20):
                with self.assertRaises(web.HTTPNotFound):await route(Request(slug))
        asyncio.run(check())

if __name__=="__main__":
    unittest.main()
