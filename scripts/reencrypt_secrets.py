"""
Re-encrypt every stored credential with the current CHATBOT0_SECRET_KEY (see core/key_rotation.py).

The app does this at startup while CHATBOT0_SECRET_KEY_PREVIOUS is set; this runs the same pass by hand, with the
same environment the app has (APP_ENV, DB_NAME, DATABASE_URL, DASHBOARD_URL, CHATBOT0_SECRET_KEY and
CHATBOT0_SECRET_KEY_PREVIOUS):

    python scripts/reencrypt_secrets.py

Without CHATBOT0_SECRET_KEY_PREVIOUS it changes nothing and only reports how many values the current key opens.
Prints counts only, never a value. Exits 1 when any value could not be decrypted with either key.
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core import config, crypto, db_pool
from core.key_rotation import reencrypt_all


def main() -> int:
    if not config.CHATBOT0_SECRET_KEY:
        print("CHATBOT0_SECRET_KEY is not set", file=sys.stderr)
        return 2
    if not crypto.rotation_in_progress():
        print("CHATBOT0_SECRET_KEY_PREVIOUS is not set: nothing to re-encrypt, counting only")
    with db_pool.get_connection() as conn:
        results = reencrypt_all(conn)
        conn.commit()
    undecryptable = 0
    for name, c in results.items():
        print(f"{name}: re-encrypted={c.reencrypted} already-current={c.current} undecryptable={c.undecryptable}")
        undecryptable += c.undecryptable
    return 1 if undecryptable else 0


if __name__ == "__main__":
    sys.exit(main())
