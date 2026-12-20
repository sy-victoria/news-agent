"""Exercise real draft preparation across a process interruption.

Run twice with the same root and capture directory. An external ``timeout``
can interrupt the first invocation during model work; the second invocation
must reuse the reserved episode and revision IDs.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from news_agent.episode import EpisodeStore
from news_agent.research import prepare_with_receipt


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("captures", type=Path)
    parser.add_argument("topic")
    args = parser.parse_args()
    store = EpisodeStore(args.root)
    try:
        episode_id, revision_id = prepare_with_receipt(
            args.topic, args.captures, store, args.root / "initial_prepare.json",
            config_sha256="prepare-recovery-probe-v1", style="flash", duration=90,
            episode_id=None)
        counts = {table: store.connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                  for table in ("episode", "revision", "source", "claim", "sentence")}
        print(json.dumps({"episode_id": episode_id, "revision_id": revision_id,
                          "counts": counts, "receipt_exists": (args.root / "initial_prepare.json").is_file()}))
    finally:
        store.close()


if __name__ == "__main__":
    main()
