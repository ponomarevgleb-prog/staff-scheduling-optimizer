"""Сайт на демо-данных, без Telegram и Google: python demo/run_site.py -> http://127.0.0.1:8093/login?t=demo

Только для локального просмотра: вход по заранее известной демо-ссылке, слушает 127.0.0.1.
"""
import asyncio
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

import webapp  # noqa: E402
from core.db import DB  # noqa: E402
from demo.generate_demo_data import DB_PATH  # noqa: E402
from demo.run_demo import week_plan  # noqa: E402

PORT, OWNER = 8093, 1


class DemoLogins(dict):
    """В боте ссылка для входа одноразовая; в демо её можно открывать сколько угодно раз."""

    def pop(self, key, default=None):
        return self.get(key, default)


async def main():
    if not DB_PATH.exists():
        sys.exit("Сначала: python demo/run_demo.py")
    db = DB(DB_PATH)

    async def make_plan(monday):
        return week_plan(db, monday)

    def log(user, action, day=None, details=""):
        db.add_event(action, getattr(user, "id", None), getattr(user, "full_name", ""), day, details)

    ctx = webapp.Ctx(db=db, allowed={OWNER}, log=log, on_approved=lambda: None, secure=False, owner_id=OWNER,
                     allowed_list=[OWNER], managers_tg={"менеджер": OWNER}, make_plan=make_plan,
                     base_url=f"http://127.0.0.1:{PORT}")
    webapp._logins = DemoLogins(demo=(OWNER, "Менеджер", time.time() + 10 * 365 * 86400))
    await webapp.start(ctx, "127.0.0.1", PORT)
    print(f"Откройте: http://127.0.0.1:{PORT}/login?t=demo  (остановить — Ctrl+C)", flush=True)
    await asyncio.Event().wait()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
