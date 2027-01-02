"""Read-only maintenance server. No polling or game writes."""
import os
from contextlib import closing

import psycopg2
from aiohttp import web

import economy_migration as migration


def preflight():
    with closing(psycopg2.connect(os.environ["DATABASE_URL"], connect_timeout=10)) as db:
        db.set_session(readonly=True)
        with db, db.cursor() as c:
            migration.authorized_owner()
            migration.require_paused(c)
            info = migration.plan(c)
            if info['pending_holds'] or not info['players'] or not info['nft']:
                raise RuntimeError("Check game data or pending holds")
            info['snapshot'] = bool(info['snapshot'])
            print("Maintenance preflight passed", info, flush=True)


async def pause(request):
    if request.path == "/healthz":
        return web.Response(text="maintenance")
    return web.Response(status=503, text="Идёт обновление игры. Зайдите чуть позже.",
                        headers={"Cache-Control": "no-store", "Retry-After": "90"})


if __name__ == "__main__":
    preflight()
    app = web.Application()
    app.router.add_route("*", "/{path:.*}", pause)
    web.run_app(app, host="0.0.0.0", port=int(os.getenv("PORT", "8080")), access_log=None)
