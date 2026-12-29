"""Standalone cron script to run all threshold alert rules across all datasets.

Usage (Render Cron / GitHub Actions / Windows Task Scheduler):
    python scripts/run_alerts_cron.py
"""

import logging
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.api.business_routes import _evaluate_rule
from app.db.connection import create_write_session
from app.db.models import AlertRule, Dataset, init_db

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
logger = logging.getLogger("alerts_cron")


def main() -> int:
    init_db()
    db = create_write_session()
    triggered_count = 0
    total_checked = 0

    try:
        datasets = {ds.id: ds for ds in db.query(Dataset).all()}
        rules = db.query(AlertRule).all()
        for rule in rules:
            ds = datasets.get(rule.dataset_id)
            if not ds:
                continue
            _evaluate_rule(rule, ds.table_name)
            total_checked += 1
            if rule.last_status == "triggered":
                triggered_count += 1
                logger.warning("TRIGGERED [%s] (%s): %s", rule.name, ds.original_filename, rule.last_message)
            else:
                logger.info("%s [%s] (%s): %s", rule.last_status.upper(), rule.name, ds.original_filename, rule.last_message)
        db.commit()
    finally:
        db.close()

    logger.info("Checked %d alert rule(s); %d triggered.", total_checked, triggered_count)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
