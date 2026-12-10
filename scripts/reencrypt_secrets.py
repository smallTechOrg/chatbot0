"""
Re-encrypt every stored credential with the current CHATBOT0_SECRET_KEY (see core/key_rotation.py).

The app does this at startup while CHATBOT0_SECRET_KEY_PREVIOUS is set; this runs the same pass by hand, with the
same environment the app has (CHATBOT0_APP_ENV, CHATBOT0_DB_NAME, CHATBOT0_DATABASE_URL, CHATBOT0_DASHBOARD_URL, CHATBOT0_SECRET_KEY and
CHATBOT0_SECRET_KEY_PREVIOUS):

    python scripts/reencrypt_secrets.py

Without CHATBOT0_SECRET_KEY_PREVIOUS it changes nothing and only reports how many values the current key opens.
Logs counts only, never a value. Exits 1 when any value could not be decrypted with either key.
"""

from __future__ import annotations

import logging
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core import config, crypto, db_pool
from core.key_rotation import log_counts, reencrypt_all
from core.logging import configure_logging

logger = logging.getLogger("reencrypt_secrets")


def main() -> int:
    configure_logging()
    if not config.CHATBOT0_SECRET_KEY:
        logger.error("CHATBOT0_SECRET_KEY is not set")
        return 2
    if not crypto.rotation_in_progress():
        logger.info("CHATBOT0_SECRET_KEY_PREVIOUS is not set: nothing to re-encrypt, counting only")
    with db_pool.get_connection() as conn:
        results = reencrypt_all(conn)
        conn.commit()
    log_counts(results)
    return 1 if any(c.undecryptable for c in results.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
