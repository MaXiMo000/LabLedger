"""Check the audit trail's hash chain end to end.

    python scripts/verify_audit.py

Exits 0 when every chained entry still matches its hash and follows on from
the one before, and 1 naming the first entry that does not. Needs the same
FIELD_ENCRYPTION_KEY the entries were written with: the chain is keyed by it.
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.audit import verify_chain
from app.db import close_db, init_db
from app.models.audit import AuditEntry


async def main() -> int:
    await init_db()
    try:
        broken = await verify_chain()
        chained = await AuditEntry.find({"seq": {"$type": "number"}}).count()
    finally:
        await close_db()
    if broken is None:
        print(f"audit chain intact: {chained} entries")
        return 0
    print(f"audit chain broken at entry {broken}: altered, or one before it removed")
    return 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
