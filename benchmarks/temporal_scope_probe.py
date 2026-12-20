"""Read-only replay of the historical-record policy on saved episode ledgers."""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

from news_agent.agent_policy import assess_gaps


def inspect(path: Path, as_of_year: int) -> dict:
    connection = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        revision = connection.execute("""SELECT revision.id, episode.topic FROM revision
            JOIN episode ON episode.id=revision.episode_id
            WHERE EXISTS (SELECT 1 FROM sentence WHERE sentence.revision_id=revision.id)
            ORDER BY revision.rowid DESC LIMIT 1""").fetchone()
        if revision is None:
            return {"database": str(path), "status": "no_script"}
        claims = [dict(row) for row in connection.execute(
            "SELECT id, statement, status FROM claim WHERE revision_id=?", (revision["id"],))]
        by_id = {claim["id"]: claim for claim in claims}
        for claim in claims:
            claim["evidence"] = [dict(row) for row in connection.execute("""SELECT evidence.stance,
                source.published_at FROM evidence JOIN source ON source.id=evidence.source_id
                WHERE evidence.claim_id=?""", (claim["id"],))]
        sentences = []
        for row in connection.execute("SELECT id, text FROM sentence WHERE revision_id=? ORDER BY position",
                                      (revision["id"],)):
            ids = [item[0] for item in connection.execute(
                "SELECT claim_id FROM sentence_claim WHERE sentence_id=?", (row["id"],))]
            sentences.append({"text": row["text"], "claims": [by_id[id] for id in ids]})
        gaps = assess_gaps(revision["topic"], {"claims": claims, "sentences": sentences},
                           target_chars=0, as_of_year=as_of_year)
        return {"database": str(path), "revision_id": revision["id"],
                "topic": revision["topic"], "sentence_count": len(sentences),
                "sentences": [sentence["text"] for sentence in sentences],
                "verified_claims": [claim["statement"] for claim in claims if claim["status"] == "verified"],
                "historical_record_gaps": gaps["historical_record_gaps"],
                "temporal_scope_valid": gaps["temporal_scope_valid"],
                "needs_followup": gaps["needs_followup"]}
    finally:
        connection.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--as-of-year", type=int, required=True)
    parser.add_argument("database", type=Path, nargs="+")
    args = parser.parse_args()
    print(json.dumps([inspect(path, args.as_of_year) for path in args.database],
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
