"""Versioned evidence and production records for one news episode."""

from __future__ import annotations

import json
import hashlib
import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from difflib import SequenceMatcher
from urllib.parse import urlparse
from uuid import NAMESPACE_URL, uuid4, uuid5


SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS episode (
    id TEXT PRIMARY KEY, topic TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS revision (
    id TEXT PRIMARY KEY, episode_id TEXT NOT NULL REFERENCES episode(id),
    created_at TEXT NOT NULL, checked_at TEXT, status TEXT NOT NULL DEFAULT 'draft',
    approved_at TEXT, approved_by TEXT, video_sha256 TEXT, subtitles_sha256 TEXT,
    narration_sha256 TEXT
);
CREATE TABLE IF NOT EXISTS source (
    id TEXT PRIMARY KEY, episode_id TEXT NOT NULL REFERENCES episode(id),
    url TEXT NOT NULL, snapshot_path TEXT NOT NULL, snapshot_hash TEXT NOT NULL,
    publisher TEXT, published_at TEXT, captured_at TEXT NOT NULL,
    capture_review TEXT NOT NULL DEFAULT 'pending', review_note TEXT,
    screenshot_sha256 TEXT, preparation_key TEXT
);
CREATE TABLE IF NOT EXISTS passage (
    source_id TEXT NOT NULL REFERENCES source(id), id TEXT NOT NULL,
    text TEXT NOT NULL, PRIMARY KEY (source_id, id)
);
CREATE TABLE IF NOT EXISTS claim (
    id TEXT PRIMARY KEY, revision_id TEXT NOT NULL REFERENCES revision(id),
    statement TEXT NOT NULL, status TEXT NOT NULL,
    confidence TEXT NOT NULL, reasoning TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS evidence (
    claim_id TEXT NOT NULL REFERENCES claim(id),
    source_id TEXT NOT NULL, passage_id TEXT NOT NULL,
    quote TEXT NOT NULL, stance TEXT NOT NULL, origin TEXT NOT NULL,
    origin_review TEXT NOT NULL DEFAULT 'pending',
    PRIMARY KEY (claim_id, source_id, passage_id, stance),
    FOREIGN KEY (source_id, passage_id) REFERENCES passage(source_id, id)
);
CREATE TABLE IF NOT EXISTS sentence (
    id TEXT PRIMARY KEY, revision_id TEXT NOT NULL REFERENCES revision(id),
    position INTEGER NOT NULL, text TEXT NOT NULL,
    review_status TEXT NOT NULL DEFAULT 'pending', reviewed_at TEXT, reviewed_by TEXT,
    UNIQUE (revision_id, position)
);
CREATE TABLE IF NOT EXISTS sentence_claim (
    sentence_id TEXT NOT NULL REFERENCES sentence(id),
    claim_id TEXT NOT NULL REFERENCES claim(id),
    PRIMARY KEY (sentence_id, claim_id)
);
CREATE TABLE IF NOT EXISTS asset (
    id TEXT PRIMARY KEY, episode_id TEXT NOT NULL REFERENCES episode(id),
    path TEXT NOT NULL, origin_url TEXT, license_text TEXT,
    attribution TEXT, review_status TEXT NOT NULL DEFAULT 'pending'
);
CREATE TABLE IF NOT EXISTS shot (
    id TEXT PRIMARY KEY, revision_id TEXT NOT NULL REFERENCES revision(id),
    sentence_id TEXT NOT NULL REFERENCES sentence(id),
    asset_id TEXT REFERENCES asset(id), start_ms INTEGER NOT NULL,
    end_ms INTEGER NOT NULL, source_label TEXT NOT NULL,
    review_status TEXT NOT NULL DEFAULT 'pending', reviewed_at TEXT, reviewed_by TEXT,
    CHECK (end_ms > start_ms)
);
"""


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


MINIMUM_SHARED_PASSAGE = 60


def normalized_passage(text: str) -> str:
    return re.sub(r"\W+", "", text).casefold()


def same_passage_text(left: str, right: str) -> bool:
    """Reprints of one wire text are a single origin, even after light editing."""
    if min(len(left), len(right)) < MINIMUM_SHARED_PASSAGE:
        return False
    if left in right or right in left:
        return True
    return SequenceMatcher(None, left, right, autojunk=False).ratio() >= 0.8


def forecast_quote_supports_claim(statement: str, quote: str) -> bool:
    """A prediction that an agency will report a result is not that report."""
    if re.search(r"预计|预测|预期|可能|概率|有望|或将|\b(?:expected|forecast|projected|predicted|likely|may|might)\b",
                 statement, re.I):
        return True
    return not re.search(
        r"\b(?:is|are|was|were)(?:\s+\w+){0,2}\s+(?:expected|projected|forecast|predicted)\s+to\b"
        r"|\b(?:will|would)\s+(?:report|rank|reach|become|find|show)\b",
        quote, re.I)


def explicit_transition_supported(statement: str, quote: str) -> bool:
    """A stated change between two named states needs both states in a quote."""
    if "拉尼娜" in statement and "厄尔尼诺" in statement:
        return bool(re.search(r"La Ni[ñn]a|拉尼娜", quote, re.I)
                    and re.search(r"El Ni[ñn]o|厄尔尼诺", quote, re.I))
    return True


def previous_year_supported(statement: str, quote: str) -> bool:
    """A record versus 2016 does not establish a rise versus 2022."""
    if "前一年" not in statement:
        return True
    year = re.search(r"(?<!\d)(20\d{2})年", statement)
    return bool(re.search(r"\b(?:previous|prior|preceding)\s+year\b|\byear.to.year\b", quote, re.I)
                or year and str(int(year[1]) - 1) in quote)


def observation_span_supported(statement: str, quote: str) -> bool:
    """Do not infer a precise observation count from an unqualified record."""
    span = re.search(r"(?<!\d)(\d{2,4})年(?:的)?观测记录", statement)
    if span and not re.search(rf"(?<!\d){re.escape(span[1])}(?!\d)", quote):
        return False
    start = re.search(r"自((?:18|19|20)\d{2})年以来", statement)
    if start and not re.search(rf"(?<!\d){re.escape(start[1])}(?!\d)", quote):
        return False
    return True


def annual_temperature_threshold_supported(statement: str, quote: str) -> bool:
    """Daily threshold crossings cannot prove an annual mean threshold."""
    if not (re.search(r"20\d{2}年", statement) and "全球气温" in statement
            and "1.5" in statement and re.search(r"1850.?1900|工业化前", statement)
            and re.search(r"高出|超过", statement)):
        return True
    for sentence in re.split(r"(?<=[.!?])\s+", quote):
        temperatures = [float(value) for value in re.findall(
            r"(?<!\d)(1\.\d+)\s*°?\s*C\b", sentence, re.I)]
        if not any(value >= 1.5 for value in temperatures):
            continue
        if re.search(r"\b(?:days?|daily)\b", sentence, re.I) and not re.search(
                r"annual\s+(?:mean|average)|calendar\s+year", sentence, re.I):
            continue
        if re.search(r"\b(?:annual|year|2023)\b", sentence, re.I):
            return True
    return False


def stated_celsius_value_supported(statement: str, quote: str) -> bool:
    """A nearby but different Celsius estimate is not a second confirmation."""
    from decimal import Decimal

    value_pattern = r"(?<!\d)(\d+(?:\.\d+)?)\s*(?:°\s*C\b|degrees?\s+Celsius\b|摄氏度)"
    stated = {Decimal(value) for value in re.findall(value_pattern, statement, re.I)}
    if not stated:
        return True
    quoted = {Decimal(value) for value in re.findall(value_pattern, quote, re.I)}
    return stated <= quoted


def surface_metric_scope_supported(statement: str, quote: str) -> bool:
    """A whole-Earth surface result cannot establish a land or ocean result."""
    dimension = None
    if re.search(r"(?:全球|地球)?陆地(?:表面)?", statement):
        dimension = r"\bland\b|陆地"
    elif re.search(r"(?:全球|地球)?海洋(?:表面)?", statement):
        dimension = r"\bocean\b|\bsea\s+surface\b|海洋|海面"
    if dimension:
        if not re.search(dimension, quote, re.I):
            return False
        if re.search(r"最热|最高|纪录|记录", statement):
            return any(re.search(dimension, sentence, re.I)
                       and re.search(r"warmest|hottest|highest|record|最热|最高|纪录|记录",
                                     sentence, re.I)
                       for sentence in re.split(r"(?<=[.!?。！？])\s+", quote))
    return True


def explicit_quote_scope_supported(statement: str, quote: str) -> bool:
    return (forecast_quote_supports_claim(statement, quote)
            and explicit_transition_supported(statement, quote)
            and previous_year_supported(statement, quote)
            and observation_span_supported(statement, quote)
            and annual_temperature_threshold_supported(statement, quote)
            and stated_celsius_value_supported(statement, quote)
            and surface_metric_scope_supported(statement, quote))


def independently_supported(evidence: list[dict], urls: dict[str, str],
                            statement: str = "") -> bool:
    # Magnitude, depth and seismic intensity are agency measurements. A wire
    # report quoting JMA does not become a second measuring organization.
    seismic_measurement = bool(re.search(r"震级|震源深度|震度|地震动阶级|magnitude|seismic intensity|hypocent(?:er|re) depth",
                                         statement, re.I))
    measuring_hosts = ("usgs.gov", "jma.go.jp", "cwa.gov.tw", "emsc-csem.org", "gfz.de")
    pairs = set()
    for item in evidence:
        origin = (item.get("origin") or "").strip().casefold()
        origin = {"ap": "associated press", "the associated press": "associated press",
                  "afp": "agence france-presse"}.get(origin, origin)
        if re.search(r"\bntsb\b|national transportation safety board", origin):
            origin = "ntsb"
        elif re.search(r"\buscg\b|u\.?s\.? coast guard|united states coast guard", origin):
            origin = "us coast guard"
        url = urls.get(item["source_id"])
        host = urlparse(url).hostname or url if url else ""
        if seismic_measurement and not any(host == domain or host.endswith("." + domain)
                                           for domain in measuring_hosts):
            continue
        source_group = ("noaa" if host in {"noaa.gov", "weather.gov"}
                        or host.endswith((".noaa.gov", ".weather.gov")) else
                         "nasa" if host == "nasa.gov" or host.endswith(".nasa.gov") else
                         "ntsb" if host == "ntsb.gov" or host.endswith(".ntsb.gov") else
                         "us coast guard" if host == "uscg.mil" or host.endswith(".uscg.mil") else url)
        if (item["stance"] != "supports" or not url or not origin
                or not explicit_quote_scope_supported(statement, item.get("quote", ""))
                or re.fullmatch(r"(?:source\s*|s)\d+|unknown|n/a|未知|不明", origin)):
            continue
        passage = normalized_passage(item.get("passage_text") or item.get("quote", ""))
        if any(other_origin != origin and other_url != url and other_group != source_group
               and not same_passage_text(passage, other_text)
               for other_origin, other_url, other_group, other_text in pairs):
            return True
        pairs.add((origin, url, source_group, passage))
    return False


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def actionable_asset_license(text: str | None) -> bool:
    """Reject the old auto-image placeholder and unreviewed rights labels."""
    value = (text or "").strip().casefold()
    return bool(value) and not any(marker in value for marker in (
        "采用前须人工核实授权", "待核实授权", "授权待确认",
        "license pending", "rights pending", "unknown license"))


def validate_source_artifacts(html_path: Path, digest: str,
                              screenshot_digest: str | None = None) -> None:
    """Recheck saved source files at review and final approval."""
    if not html_path.is_file() or file_sha256(html_path) != digest:
        raise ValueError("Source HTML is missing or changed")
    screenshot = html_path.with_suffix(".png")
    if not screenshot.is_file() or screenshot.stat().st_size == 0:
        raise ValueError("Source screenshot is missing")
    if screenshot_digest is not None and file_sha256(screenshot) != screenshot_digest:
        raise ValueError("Source screenshot changed after review")
    from PIL import Image
    try:
        with Image.open(screenshot) as image:
            preview = image.convert("RGB")
            preview.thumbnail((128, 128))
            if all(high - low < 3 for low, high in preview.getextrema()):
                raise ValueError("Source screenshot is blank")
    except OSError as exc:
        raise ValueError("Source screenshot is not a valid image") from exc
    snapshot_path = html_path.with_suffix(".json")
    html_text = html_path.read_text(encoding="utf-8")
    if 'name="source-pdf-sha256"' in html_text and not snapshot_path.is_file():
        raise ValueError("PDF capture metadata is missing")
    if snapshot_path.is_file():
        from .research_tools import validate_pdf_capture
        validate_pdf_capture(json.loads(snapshot_path.read_text(encoding="utf-8")), html_path)


def validate_narration(path: Path, texts: list[str]) -> dict:
    """Verify that saved model audio and timed tracks match the approved script."""
    if not path.is_file():
        raise ValueError("Neural narration provenance is required before approval")
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("provider") != "edge-neural" or not data.get("voice"):
        raise ValueError("Formal video requires a recorded neural TTS provider")
    segments = data.get("segments")
    if not isinstance(segments, list) or len(segments) != len(texts):
        raise ValueError("Narration segments must match every script sentence")
    for index, (text, segment) in enumerate(zip(texts, segments, strict=True), 1):
        if (segment.get("index") != index or
                segment.get("text_sha256") != hashlib.sha256(text.encode("utf-8")).hexdigest()):
            raise ValueError("Narration text differs from the script")
        for field, digest_field in (("generated_audio", "generated_sha256"),
                                    ("rendered_audio", "rendered_sha256")):
            relative = Path(segment.get(field, ""))
            if relative.is_absolute() or len(relative.parts) != 2 or relative.parts[0] != "render_work":
                raise ValueError("Narration audio path is invalid")
            audio = path.parent / relative
            if not audio.is_file() or file_sha256(audio) != segment.get(digest_field):
                raise ValueError("Narration audio differs from its recorded hash")
    return data


def validate_subtitles(path: Path, texts: list[str]) -> None:
    """Require every timed subtitle to reproduce its script sentence exactly."""
    blocks = [block.strip().splitlines() for block in re.split(
        r"\r?\n\s*\r?\n", path.read_text(encoding="utf-8-sig")) if block.strip()]
    if len(blocks) != len(texts):
        raise ValueError("Timed subtitles must match every script sentence")
    for index, (lines, text) in enumerate(zip(blocks, texts, strict=True), 1):
        if len(lines) < 3 or lines[0] != str(index) or " --> " not in lines[1] or "".join(lines[2:]) != text:
            raise ValueError("Timed subtitle text differs from the script")


class EpisodeStore:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.root / "episodes.sqlite3")
        self.connection.row_factory = sqlite3.Row
        self.connection.executescript(SCHEMA)
        source_columns = {row["name"] for row in self.connection.execute("PRAGMA table_info(source)")}
        if "screenshot_sha256" not in source_columns:
            with self.connection:
                self.connection.execute("ALTER TABLE source ADD COLUMN screenshot_sha256 TEXT")
        if "preparation_key" not in source_columns:
            with self.connection:
                self.connection.execute("ALTER TABLE source ADD COLUMN preparation_key TEXT")
        self.connection.execute("""CREATE TABLE IF NOT EXISTS generated_visual (
            shot_id TEXT PRIMARY KEY REFERENCES shot(id), path TEXT NOT NULL,
            sha256 TEXT NOT NULL, kind TEXT NOT NULL, chart_json TEXT NOT NULL)""")
        columns = {row["name"] for row in self.connection.execute("PRAGMA table_info(evidence)")}
        if "origin_review" not in columns:
            with self.connection:
                self.connection.execute("ALTER TABLE evidence ADD COLUMN origin_review TEXT NOT NULL DEFAULT 'pending'")
        sentence_columns = {row["name"] for row in self.connection.execute("PRAGMA table_info(sentence)")}
        with self.connection:
            if "review_status" not in sentence_columns:
                self.connection.execute("ALTER TABLE sentence ADD COLUMN review_status TEXT NOT NULL DEFAULT 'pending'")
            if "reviewed_at" not in sentence_columns:
                self.connection.execute("ALTER TABLE sentence ADD COLUMN reviewed_at TEXT")
            if "reviewed_by" not in sentence_columns:
                self.connection.execute("ALTER TABLE sentence ADD COLUMN reviewed_by TEXT")
            if "validation_json" not in sentence_columns:
                self.connection.execute("ALTER TABLE sentence ADD COLUMN validation_json TEXT")
            shot_columns = {row["name"] for row in self.connection.execute("PRAGMA table_info(shot)")}
            if "review_status" not in shot_columns:
                self.connection.execute("ALTER TABLE shot ADD COLUMN review_status TEXT NOT NULL DEFAULT 'pending'")
            if "reviewed_at" not in shot_columns:
                self.connection.execute("ALTER TABLE shot ADD COLUMN reviewed_at TEXT")
            if "reviewed_by" not in shot_columns:
                self.connection.execute("ALTER TABLE shot ADD COLUMN reviewed_by TEXT")
            revision_columns = {row["name"] for row in self.connection.execute("PRAGMA table_info(revision)")}
            if "video_sha256" not in revision_columns:
                self.connection.execute("ALTER TABLE revision ADD COLUMN video_sha256 TEXT")
                self.connection.execute("ALTER TABLE revision ADD COLUMN subtitles_sha256 TEXT")
                self.connection.execute("""UPDATE revision SET status='draft', approved_at=NULL, approved_by=NULL
                    WHERE status='approved'""")
            if "narration_sha256" not in revision_columns:
                self.connection.execute("ALTER TABLE revision ADD COLUMN narration_sha256 TEXT")
            asset_columns = {row["name"] for row in self.connection.execute("PRAGMA table_info(asset)")}
            if "sha256" not in asset_columns:
                self.connection.execute("ALTER TABLE asset ADD COLUMN sha256 TEXT")

    def close(self) -> None:
        self.connection.close()

    def new_episode(self, topic: str) -> tuple[str, str]:
        episode_id, revision_id = uuid4().hex, uuid4().hex
        with self.connection:
            self.connection.execute("INSERT INTO episode VALUES (?, ?, ?)", (episode_id, topic, timestamp()))
            self.connection.execute("INSERT INTO revision (id, episode_id, created_at) VALUES (?, ?, ?)",
                                    (revision_id, episode_id, timestamp()))
        (self.root / episode_id / "revisions" / revision_id).mkdir(parents=True)
        return episode_id, revision_id

    def new_revision(self, episode_id: str) -> str:
        if self.connection.execute("SELECT 1 FROM episode WHERE id=?", (episode_id,)).fetchone() is None:
            raise ValueError("Unknown episode")
        revision_id = uuid4().hex
        with self.connection:
            self.connection.execute("INSERT INTO revision (id, episode_id, created_at) VALUES (?, ?, ?)",
                                    (revision_id, episode_id, timestamp()))
        (self.root / episode_id / "revisions" / revision_id).mkdir(parents=True)
        return revision_id

    def reserve_preparation(self, topic: str, key: str,
                            requested_episode_id: str | None) -> tuple[str, str, bool]:
        """Allocate stable ledger IDs before calling a model in this attempt phase."""
        episode_id = requested_episode_id or uuid5(NAMESPACE_URL, "news-agent:episode:" + key).hex
        revision_id = uuid5(NAMESPACE_URL, "news-agent:revision:" + key).hex
        with self.connection:
            episode = self.connection.execute("SELECT topic FROM episode WHERE id=?", (episode_id,)).fetchone()
            if episode is None:
                if requested_episode_id is not None:
                    raise ValueError("Unknown episode")
                self.connection.execute("INSERT INTO episode VALUES (?, ?, ?)",
                                        (episode_id, topic, timestamp()))
            elif episode["topic"] != topic:
                raise ValueError("Preparation episode topic differs")
            revision = self.connection.execute(
                "SELECT episode_id, status, checked_at FROM revision WHERE id=?", (revision_id,)).fetchone()
            existed = revision is not None
            if revision is None:
                self.connection.execute("INSERT INTO revision (id, episode_id, created_at) VALUES (?, ?, ?)",
                                        (revision_id, episode_id, timestamp()))
            elif (revision["episode_id"] != episode_id or revision["status"] != "draft"
                  or revision["checked_at"] is not None):
                raise ValueError("Prepared revision is no longer an unreviewed draft")
        (self.root / episode_id / "revisions" / revision_id).mkdir(parents=True, exist_ok=True)
        return episode_id, revision_id, existed

    def reset_incomplete_preparation(self, revision_id: str, key: str) -> None:
        """Discard only unfinished rows owned by one attempt phase."""
        with self.connection:
            if self.connection.execute("SELECT 1 FROM shot WHERE revision_id=?", (revision_id,)).fetchone():
                raise ValueError("Cannot reset a revision with recorded shots")
            self.connection.execute("DELETE FROM sentence_claim WHERE sentence_id IN "
                                    "(SELECT id FROM sentence WHERE revision_id=?)", (revision_id,))
            self.connection.execute("DELETE FROM sentence WHERE revision_id=?", (revision_id,))
            self.connection.execute("DELETE FROM evidence WHERE claim_id IN "
                                    "(SELECT id FROM claim WHERE revision_id=?)", (revision_id,))
            self.connection.execute("DELETE FROM claim WHERE revision_id=?", (revision_id,))
            self.connection.execute("DELETE FROM passage WHERE source_id IN "
                                    "(SELECT id FROM source WHERE preparation_key=?)", (key,))
            self.connection.execute("DELETE FROM source WHERE preparation_key=?", (key,))

    def fork_revision(self, base_revision_id: str, source_ids: dict[str, str] | None = None) -> str:
        """Create a fresh reviewable version with the same script and evidence links."""
        base = self.connection.execute("SELECT episode_id FROM revision WHERE id=?", (base_revision_id,)).fetchone()
        if base is None:
            raise ValueError("Unknown base revision")
        revision_id = self.new_revision(base["episode_id"])
        claim_ids = {}
        for row in self.connection.execute(
                "SELECT id, statement, reasoning FROM claim WHERE revision_id=? ORDER BY rowid",
                (base_revision_id,)).fetchall():
            evidence = [dict(item) for item in self.connection.execute(
                "SELECT source_id, passage_id, quote, stance, origin FROM evidence WHERE claim_id=? ORDER BY rowid",
                (row["id"],)).fetchall()]
            if source_ids is not None:
                for item in evidence:
                    item["source_id"] = source_ids[item["source_id"]]
            claim_ids[row["id"]] = self.add_claim(revision_id, row["statement"], evidence, row["reasoning"])
        for row in self.connection.execute(
                 "SELECT id, position, text, validation_json FROM sentence WHERE revision_id=? ORDER BY position",
                (base_revision_id,)).fetchall():
            links = [item[0] for item in self.connection.execute(
                "SELECT claim_id FROM sentence_claim WHERE sentence_id=? ORDER BY rowid", (row["id"],)).fetchall()]
            validation = json.loads(row["validation_json"]) if row["validation_json"] else None
            self.add_sentence(revision_id, row["position"], row["text"],
                              [claim_ids[item] for item in links], validation=validation)
        return revision_id

    def refresh_revision(self, base_revision_id: str, capture_dir: Path) -> str:
        """Rebase a script only when every cited passage is unchanged in fresh captures."""
        base = self.connection.execute("SELECT episode_id FROM revision WHERE id=?", (base_revision_id,)).fetchone()
        if base is None:
            raise ValueError("Unknown base revision")
        fresh = {}
        for path in capture_dir.glob("*.json"):
            snapshot = json.loads(path.read_text(encoding="utf-8"))
            html_path = path.with_suffix(".html")
            screenshot = path.with_suffix(".png")
            if not html_path.is_file() or not screenshot.is_file() or not screenshot.stat().st_size:
                raise ValueError("Fresh capture is missing HTML or screenshot")
            html = html_path.read_bytes()
            expected = hashlib.sha256((snapshot["url"] + html.decode("utf-8")).encode("utf-8")).hexdigest()[:16]
            if snapshot["id"] != expected:
                raise ValueError("Fresh capture hash mismatch")
            from .research_tools import validate_pdf_capture
            validate_pdf_capture(snapshot, html_path)
            if snapshot["url"] in fresh:
                raise ValueError("Fresh captures contain a duplicate URL")
            fresh[snapshot["url"]] = (snapshot, html_path, hashlib.sha256(html).hexdigest())
        cited = self.connection.execute("""SELECT DISTINCT e.source_id, s.url, e.passage_id, p.text
            FROM evidence e JOIN claim c ON c.id=e.claim_id JOIN source s ON s.id=e.source_id
            JOIN passage p ON p.source_id=e.source_id AND p.id=e.passage_id
            WHERE c.revision_id=?""", (base_revision_id,)).fetchall()
        if not cited:
            raise ValueError("Base revision has no cited evidence")
        for row in cited:
            snapshot = fresh.get(row["url"])
            if snapshot is None or not any(p["id"] == row["passage_id"] and p["text"] == row["text"]
                                           for p in snapshot[0]["paragraphs"]):
                raise ValueError("A cited passage changed or was not recaptured")
        source_ids = {}
        for row in cited:
            if row["source_id"] not in source_ids:
                snapshot, path, digest = fresh[row["url"]]
                source_ids[row["source_id"]] = self.add_source(base["episode_id"], snapshot, path, digest)
        return self.fork_revision(base_revision_id, source_ids)

    def prior_source_leads(self, episode_id: str, limit: int = 10) -> list[dict]:
        """Return historical URLs as leads only; callers must recapture before citing."""
        rows = self.connection.execute("""SELECT url, publisher, MAX(captured_at) AS captured_at
            FROM source WHERE episode_id=? AND url LIKE 'http%' GROUP BY url, publisher
            ORDER BY captured_at DESC LIMIT ?""", (episode_id, limit)).fetchall()
        return [dict(row) for row in rows]

    def mark_checked(self, revision_id: str) -> None:
        with self.connection:
            changed = self.connection.execute(
                "UPDATE revision SET checked_at=? WHERE id=? AND status='draft'",
                (datetime.now(timezone.utc).isoformat(timespec="microseconds"), revision_id)).rowcount
        if changed != 1:
            raise ValueError("Only a draft revision can be marked checked")

    def add_source(self, episode_id: str, snapshot: dict, snapshot_path: Path, digest: str,
                   preparation_key: str | None = None) -> str:
        source_id = uuid4().hex
        with self.connection:
            self.connection.execute(
                "INSERT INTO source (id, episode_id, url, snapshot_path, snapshot_hash, publisher, published_at, captured_at, preparation_key) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (source_id, episode_id, snapshot["url"], str(snapshot_path), digest,
                 snapshot.get("publisher"), snapshot.get("published"),
                 snapshot.get("retrieved", timestamp()), preparation_key))
            self.connection.executemany(
                "INSERT INTO passage (source_id, id, text) VALUES (?, ?, ?)",
                [(source_id, paragraph["id"], paragraph["text"]) for paragraph in snapshot["paragraphs"]])
        return source_id

    def review_capture(self, source_id: str, approved: bool, note: str) -> None:
        source = self.connection.execute(
            "SELECT snapshot_path, snapshot_hash FROM source WHERE id=?", (source_id,)).fetchone()
        if source is None:
            raise ValueError("Unknown source")
        if approved:
            validate_source_artifacts(Path(source["snapshot_path"]), source["snapshot_hash"])
        with self.connection:
            screenshot_digest = (file_sha256(Path(source["snapshot_path"]).with_suffix(".png"))
                                 if approved else None)
            self.connection.execute("""UPDATE source SET capture_review=?, review_note=?,
                screenshot_sha256=? WHERE id=?""",
                ("approved" if approved else "rejected", note, screenshot_digest, source_id))
            if not approved:
                self.connection.execute("""UPDATE revision SET status='needs_review', approved_at=NULL, approved_by=NULL
                    WHERE status='approved' AND id IN (
                        SELECT claim.revision_id FROM claim JOIN evidence ON claim.id=evidence.claim_id
                        WHERE evidence.source_id=?)""", (source_id,))

    def add_claim(self, revision_id: str, statement: str, evidence: list[dict], reasoning: str) -> str:
        revision = self.connection.execute("SELECT episode_id, status FROM revision WHERE id=?", (revision_id,)).fetchone()
        if revision is None or revision["status"] != "draft":
            raise ValueError("Claims can only be added to a draft revision")
        claim_id = uuid4().hex
        support_urls = {}
        checked = []
        for item in evidence:
            passage = self.connection.execute(
                """SELECT passage.text, source.url FROM passage JOIN source ON source.id=passage.source_id
                   WHERE passage.source_id=? AND passage.id=? AND source.episode_id=?""",
                (item["source_id"], item["passage_id"], revision["episode_id"])).fetchone()
            if passage is None or not item["quote"].strip() or item["quote"] not in passage["text"]:
                raise ValueError("Evidence quote does not occur in its saved passage")
            support_urls[item["source_id"]] = passage["url"]
            checked.append({**item, "passage_text": passage["text"]})
        conflicted = any(item["stance"] == "contradicts" for item in evidence)
        status = "conflict" if conflicted else "verified" if independently_supported(
            checked, support_urls, statement) else "unverified"
        with self.connection:
            self.connection.execute("INSERT INTO claim VALUES (?, ?, ?, ?, ?, ?)",
                                    (claim_id, revision_id, statement, status,
                                     "high" if status == "verified" else "low", reasoning))
            for item in evidence:
                self.connection.execute("""INSERT INTO evidence
                    (claim_id, source_id, passage_id, quote, stance, origin) VALUES (?, ?, ?, ?, ?, ?)""",
                                        (claim_id, item["source_id"], item["passage_id"],
                                         item["quote"], item["stance"], item["origin"]))
            self.connection.execute("UPDATE revision SET checked_at=NULL WHERE id=?", (revision_id,))
        return claim_id

    def review_evidence_origin(self, claim_id: str, source_id: str, passage_id: str,
                               approved: bool) -> None:
        with self.connection:
            changed = self.connection.execute("""UPDATE evidence SET origin_review=?
                WHERE claim_id=? AND source_id=? AND passage_id=?""",
                ("approved" if approved else "rejected", claim_id, source_id, passage_id)).rowcount
            if changed != 1:
                raise ValueError("Unknown evidence relationship")
            if not approved:
                self.connection.execute("""UPDATE revision SET status='needs_review', approved_at=NULL, approved_by=NULL
                    WHERE status='approved' AND id=(SELECT revision_id FROM claim WHERE id=?)""", (claim_id,))

    def add_sentence(self, revision_id: str, position: int, text: str, claim_ids: list[str],
                     validation: dict | None = None) -> str:
        revision = self.connection.execute("SELECT status FROM revision WHERE id=?", (revision_id,)).fetchone()
        if revision is None or revision["status"] != "draft":
            raise ValueError("Sentences can only be added to a draft revision")
        sentence_id = uuid4().hex
        with self.connection:
            statements = []
            for claim_id in claim_ids:
                claim = self.connection.execute("SELECT revision_id, status, statement FROM claim WHERE id=?", (claim_id,)).fetchone()
                if claim is None or claim["revision_id"] != revision_id or claim["status"] != "verified":
                    raise ValueError("A script sentence requires verified claims in the same revision")
                statements.append(claim["statement"])
            if not claim_ids:
                raise ValueError("A script sentence requires at least one verified claim")
            from .app import rewrite_supported_by_fact

            basis = "；".join(statements)
            if not rewrite_supported_by_fact(text, basis):
                from .editorial import semantic_surface_guard
                if (not isinstance(validation, dict) or validation.get("mode") != "model_entailment"
                        or validation.get("supported") is not True
                        or validation.get("text_sha256") != hashlib.sha256(text.encode("utf-8")).hexdigest()
                        or validation.get("facts_sha256") != hashlib.sha256(basis.encode("utf-8")).hexdigest()
                        or not semantic_surface_guard(text, basis)):
                    raise ValueError("A script sentence must be supported by its verified fact wording")
            self.connection.execute("""INSERT INTO sentence (id, revision_id, position, text, validation_json)
                VALUES (?, ?, ?, ?, ?)""",
                (sentence_id, revision_id, position, text,
                 json.dumps(validation, ensure_ascii=False) if validation else None))
            self.connection.executemany("INSERT INTO sentence_claim VALUES (?, ?)",
                                        [(sentence_id, claim_id) for claim_id in claim_ids])
            self.connection.execute("UPDATE revision SET checked_at=NULL WHERE id=?", (revision_id,))
        return sentence_id

    def edit_sentence(self, revision_id: str, sentence_id: str, text: str,
                      validation: dict | None = None) -> None:
        """Edit a draft sentence; invalidate its review and all timed media."""
        row = self.connection.execute("""SELECT sentence.id, revision.status, revision.episode_id
            FROM sentence JOIN revision ON revision.id=sentence.revision_id
            WHERE sentence.id=? AND sentence.revision_id=?""", (sentence_id, revision_id)).fetchone()
        if row is None or row["status"] != "draft":
            raise ValueError("Only a draft sentence can be edited")
        media = self.root / row["episode_id"] / "revisions" / revision_id / "news.mp4"
        if media.exists():
            raise ValueError("Fork the revision before editing rendered media")
        text = text.strip()
        if not 1 <= len(text) <= 100:
            raise ValueError("Edited sentence must have 1 to 100 characters")
        statements = [item["statement"] for item in self.connection.execute("""SELECT claim.statement
            FROM sentence_claim JOIN claim ON claim.id=sentence_claim.claim_id
            WHERE sentence_claim.sentence_id=? ORDER BY sentence_claim.rowid""", (sentence_id,))]
        basis = "；".join(statements)
        from .app import rewrite_supported_by_fact
        from .editorial import semantic_surface_guard
        if not rewrite_supported_by_fact(text, basis):
            if (not isinstance(validation, dict) or validation.get("mode") != "model_entailment"
                    or validation.get("supported") is not True
                    or validation.get("text_sha256") != hashlib.sha256(text.encode("utf-8")).hexdigest()
                    or validation.get("facts_sha256") != hashlib.sha256(basis.encode("utf-8")).hexdigest()
                    or not semantic_surface_guard(text, basis)):
                raise ValueError("Edited sentence must be supported by its linked facts")
        with self.connection:
            self.connection.execute("DELETE FROM generated_visual WHERE shot_id IN "
                                    "(SELECT id FROM shot WHERE revision_id=?)", (revision_id,))
            self.connection.execute("DELETE FROM shot WHERE revision_id=?", (revision_id,))
            self.connection.execute("""UPDATE sentence SET text=?, validation_json=?,
                review_status='pending', reviewed_at=NULL, reviewed_by=NULL WHERE id=?""",
                (text, json.dumps(validation, ensure_ascii=False) if validation else None, sentence_id))
            self.connection.execute("UPDATE revision SET checked_at=NULL WHERE id=?", (revision_id,))

    def review_sentence(self, sentence_id: str, approved: bool, reviewer: str) -> None:
        with self.connection:
            changed = self.connection.execute("""UPDATE sentence
                SET review_status=?, reviewed_at=?, reviewed_by=? WHERE id=?""",
                ("approved" if approved else "rejected", timestamp(), reviewer, sentence_id)).rowcount
            if changed != 1:
                raise ValueError("Unknown sentence")
            if not approved:
                self.connection.execute("""UPDATE revision SET status='needs_review', approved_at=NULL, approved_by=NULL
                    WHERE status='approved' AND id=(SELECT revision_id FROM sentence WHERE id=?)""", (sentence_id,))

    def add_asset(self, episode_id: str, path: Path, origin_url: str | None = None,
                  license_text: str | None = None, attribution: str | None = None) -> str:
        if self.connection.execute("SELECT 1 FROM episode WHERE id=?", (episode_id,)).fetchone() is None:
            raise ValueError("Unknown episode")
        asset_id = uuid4().hex
        with self.connection:
            self.connection.execute("""INSERT INTO asset
                (id, episode_id, path, origin_url, license_text, attribution, review_status)
                VALUES (?, ?, ?, ?, ?, ?, 'pending')""",
                                    (asset_id, episode_id, str(path), origin_url, license_text, attribution))
        return asset_id

    def review_asset(self, asset_id: str, approved: bool) -> None:
        asset = self.connection.execute("SELECT path, origin_url, license_text, attribution FROM asset WHERE id=?",
                                        (asset_id,)).fetchone()
        if asset is None:
            raise ValueError("Unknown asset")
        digest = None
        if approved:
            path = Path(asset["path"])
            if (not path.is_file() or path.suffix.lower() not in {".png", ".jpg", ".jpeg"}
                    or not asset["origin_url"] or not actionable_asset_license(asset["license_text"])
                    or not asset["attribution"]):
                raise ValueError("Approved visual requires an image, license and attribution")
            digest = file_sha256(path)
        with self.connection:
            self.connection.execute("UPDATE asset SET review_status=?, sha256=? WHERE id=?",
                                    ("approved" if approved else "rejected", digest, asset_id))
            if not approved:
                self.connection.execute("""UPDATE revision SET status='needs_review', approved_at=NULL, approved_by=NULL
                    WHERE status='approved' AND id IN (SELECT revision_id FROM shot WHERE asset_id=?)""", (asset_id,))

    def review_shot(self, shot_id: str, approved: bool, reviewer: str) -> None:
        shot = self.connection.execute("SELECT revision_id FROM shot WHERE id=?", (shot_id,)).fetchone()
        if shot is None:
            raise ValueError("Unknown shot")
        with self.connection:
            self.connection.execute("UPDATE shot SET review_status=?, reviewed_at=?, reviewed_by=? WHERE id=?",
                                    ("approved" if approved else "rejected", timestamp(), reviewer, shot_id))
            if not approved:
                self.connection.execute("""UPDATE revision SET status='needs_review', approved_at=NULL,
                    approved_by=NULL WHERE id=? AND status='approved'""", (shot["revision_id"],))

    def add_shot(self, revision_id: str, sentence_id: str, start_ms: int, end_ms: int,
                 source_label: str, asset_id: str | None = None) -> str:
        revision = self.connection.execute("SELECT episode_id, status FROM revision WHERE id=?", (revision_id,)).fetchone()
        if revision is None or revision["status"] != "draft":
            raise ValueError("Shots can only be added to a draft revision")
        sentence = self.connection.execute("SELECT revision_id FROM sentence WHERE id=?", (sentence_id,)).fetchone()
        if sentence is None or sentence["revision_id"] != revision_id:
            raise ValueError("Shot and sentence must share a revision")
        existing = self.connection.execute("""SELECT id, source_label, asset_id FROM shot
            WHERE revision_id=? AND sentence_id=? AND start_ms=? AND end_ms=?""",
            (revision_id, sentence_id, start_ms, end_ms)).fetchone()
        if existing:
            if existing["source_label"] != source_label or existing["asset_id"] != asset_id:
                raise ValueError("Existing shot has different source or asset")
            return existing["id"]
        if asset_id:
            asset = self.connection.execute("SELECT episode_id, review_status, path, sha256, license_text FROM asset WHERE id=?",
                                            (asset_id,)).fetchone()
            if (asset is None or asset["episode_id"] != revision["episode_id"]
                    or asset["review_status"] != "approved" or not asset["sha256"]
                    or not actionable_asset_license(asset["license_text"])
                    or not Path(asset["path"]).is_file()
                    or file_sha256(Path(asset["path"])) != asset["sha256"]):
                raise ValueError("External visual asset must be approved for this episode")
        shot_id = uuid4().hex
        with self.connection:
            self.connection.execute("""INSERT INTO shot
                (id, revision_id, sentence_id, asset_id, start_ms, end_ms, source_label)
                VALUES (?, ?, ?, ?, ?, ?, ?)""",
                                    (shot_id, revision_id, sentence_id, asset_id, start_ms, end_ms, source_label))
        return shot_id

    def approve_revision(self, revision_id: str, reviewer: str) -> None:
        revision = self.connection.execute("SELECT status, checked_at, episode_id FROM revision WHERE id=?", (revision_id,)).fetchone()
        if revision is None or revision["status"] != "draft" or not revision["checked_at"]:
            raise ValueError("Only a checked draft revision can be approved")
        video = self.root / revision["episode_id"] / "revisions" / revision_id / "news.mp4"
        if not video.is_file() or video.stat().st_size == 0:
            raise ValueError("A rendered video is required before approval")
        subtitles = video.with_name("subtitles.srt")
        if not subtitles.is_file() or subtitles.stat().st_size == 0:
            raise ValueError("Timed subtitles are required before approval")
        rows = self.connection.execute("SELECT id, review_status FROM sentence WHERE revision_id=?", (revision_id,)).fetchall()
        if not rows:
            raise ValueError("Cannot approve an empty script")
        narration = video.with_name("narration.json")
        script_texts = [row["text"] for row in self.connection.execute(
            "SELECT text FROM sentence WHERE revision_id=? ORDER BY position", (revision_id,))]
        validate_subtitles(subtitles, script_texts)
        validate_narration(narration, script_texts)
        from .video import validate_video_audio
        validate_video_audio(video)
        for row in rows:
            if row["review_status"] != "approved":
                raise ValueError("Every script sentence must pass editorial review")
            shots = self.connection.execute("""SELECT shot.id, shot.review_status AS shot_review,
                shot.asset_id, asset.review_status AS asset_review, asset.path AS asset_path,
                asset.sha256 AS asset_sha256, asset.license_text AS asset_license,
                generated_visual.path, generated_visual.sha256,
                generated_visual.kind, generated_visual.chart_json
                FROM shot LEFT JOIN asset ON asset.id=shot.asset_id
                LEFT JOIN generated_visual ON generated_visual.shot_id=shot.id
                WHERE shot.sentence_id=?""", (row["id"],)).fetchall()
            if not shots:
                raise ValueError("Every sentence needs a reviewed shot")
            for shot in shots:
                if shot["shot_review"] != "approved":
                    raise ValueError("Every shot must pass editorial review")
                if shot["asset_id"] and shot["asset_review"] != "approved":
                    raise ValueError("External visual asset must remain approved")
                if shot["asset_id"] and not actionable_asset_license(shot["asset_license"]):
                    raise ValueError("External visual asset has no verified license")
                if shot["asset_id"] and (not shot["asset_sha256"]
                        or not Path(shot["asset_path"]).is_file()
                        or file_sha256(Path(shot["asset_path"])) != shot["asset_sha256"]):
                    raise ValueError("External visual asset changed after approval")
                if shot["path"]:
                    visual = video.parent / shot["path"]
                    if not visual.is_file() or file_sha256(visual) != shot["sha256"]:
                        raise ValueError("Generated visual differs from its reviewed version")
                    if shot["kind"] == "ai_illustration":
                        from .antigravity_visual import load_candidate
                        provenance = json.loads(shot["chart_json"])
                        current = next(item for item in self.manifest(revision_id)["sentences"]
                                       if item["id"] == row["id"])
                        candidate, _ = load_candidate(self, revision_id, current,
                                                      provenance["candidate_id"])
                        if (shot["asset_id"] or provenance.get("candidate_sha256") != candidate["image_sha256"]
                                or provenance.get("source_ids") != candidate["source_ids"]):
                            raise ValueError("AI illustration provenance differs from reviewed candidate")
                elif not shot["asset_id"]:
                    raise ValueError("A shot has no recorded visual or approved asset")
        unreviewed = self.connection.execute("""SELECT 1 FROM source JOIN evidence ON source.id=evidence.source_id
            JOIN sentence_claim ON evidence.claim_id=sentence_claim.claim_id
            JOIN sentence ON sentence.id=sentence_claim.sentence_id
            WHERE sentence.revision_id=? AND source.capture_review!='approved' LIMIT 1""", (revision_id,)).fetchone()
        if unreviewed:
            raise ValueError("Every cited source must pass capture review")
        cited_sources = self.connection.execute("""SELECT DISTINCT source.snapshot_path, source.snapshot_hash,
            source.screenshot_sha256
            FROM source JOIN evidence ON evidence.source_id=source.id
            JOIN sentence_claim ON sentence_claim.claim_id=evidence.claim_id
            JOIN sentence ON sentence.id=sentence_claim.sentence_id
            WHERE sentence.revision_id=?""", (revision_id,)).fetchall()
        for source in cited_sources:
            if not source["screenshot_sha256"]:
                raise ValueError("Every cited screenshot must be reviewed again to record its hash")
            validate_source_artifacts(Path(source["snapshot_path"]), source["snapshot_hash"],
                                      source["screenshot_sha256"])
        pending_origin = self.connection.execute("""SELECT 1 FROM evidence
            JOIN sentence_claim ON evidence.claim_id=sentence_claim.claim_id
            JOIN sentence ON sentence.id=sentence_claim.sentence_id
            WHERE sentence.revision_id=? AND evidence.origin_review!='approved' LIMIT 1""", (revision_id,)).fetchone()
        if pending_origin:
            raise ValueError("Every cited source origin must be reviewed")
        for claim in self.connection.execute("""SELECT DISTINCT sc.claim_id, c.statement FROM sentence_claim sc
                JOIN sentence s ON s.id=sc.sentence_id
                JOIN claim c ON c.id=sc.claim_id WHERE s.revision_id=?""", (revision_id,)):
            refs = [dict(row) for row in self.connection.execute("""SELECT e.*, s.url, p.text AS passage_text
                FROM evidence e JOIN source s ON s.id=e.source_id
                JOIN passage p ON p.source_id=e.source_id AND p.id=e.passage_id WHERE e.claim_id=?""", (claim[0],))]
            if not independently_supported(refs, {r["source_id"]: r["url"] for r in refs}, claim[1]):
                raise ValueError("A cited claim lacks two independent supporting sources")
        maximum_age = timedelta(hours=int(os.environ.get("NEWS_AGENT_MAX_CAPTURE_AGE_HOURS", "24")))
        if maximum_age <= timedelta(0):
            raise ValueError("NEWS_AGENT_MAX_CAPTURE_AGE_HOURS must be positive")
        captured = self.connection.execute("""SELECT DISTINCT source.captured_at FROM source
            JOIN evidence ON evidence.source_id=source.id
            JOIN sentence_claim ON sentence_claim.claim_id=evidence.claim_id
            JOIN sentence ON sentence.id=sentence_claim.sentence_id
            WHERE sentence.revision_id=?""", (revision_id,)).fetchall()
        now = datetime.now(timezone.utc)
        for row in captured:
            try:
                captured_at = datetime.fromisoformat(row["captured_at"])
            except ValueError as exc:
                raise ValueError("A cited source has an invalid capture time") from exc
            if captured_at.tzinfo is None or captured_at > now + timedelta(minutes=5):
                raise ValueError("A cited source has an invalid capture time")
            if now - captured_at > maximum_age:
                raise ValueError("A cited source is stale and must be recaptured")
        with self.connection:
            self.connection.execute("""UPDATE revision SET status='approved', approved_at=?, approved_by=?,
                video_sha256=?, subtitles_sha256=?, narration_sha256=? WHERE id=?""",
                (timestamp(), reviewer, file_sha256(video), file_sha256(subtitles),
                 file_sha256(narration), revision_id))

    def manifest(self, revision_id: str) -> dict:
        revision = self.connection.execute("SELECT * FROM revision WHERE id=?", (revision_id,)).fetchone()
        if revision is None:
            raise ValueError("Unknown revision")
        sentences = self.connection.execute("SELECT * FROM sentence WHERE revision_id=? ORDER BY position", (revision_id,)).fetchall()
        result = {"revision": dict(revision), "sentences": [], "claims": []}
        all_claims = self.connection.execute("SELECT * FROM claim WHERE revision_id=? ORDER BY rowid", (revision_id,)).fetchall()
        pdf_sources = {}
        for claim in all_claims:
            evidence = self.connection.execute("""SELECT evidence.*, source.url, source.publisher,
                source.published_at, source.captured_at, source.snapshot_path,
                source.snapshot_hash, source.screenshot_sha256, source.capture_review FROM evidence JOIN source
                ON source.id=evidence.source_id WHERE evidence.claim_id=?""", (claim["id"],)).fetchall()
            records = []
            for item in evidence:
                record = dict(item)
                source_id = record["source_id"]
                if source_id not in pdf_sources:
                    saved = Path(record["snapshot_path"]).with_suffix(".json")
                    snapshot = json.loads(saved.read_text(encoding="utf-8")) if saved.is_file() else {}
                    pdf_sources[source_id] = snapshot if snapshot.get("method") == "pdf" else None
                snapshot = pdf_sources[source_id]
                if snapshot:
                    paragraph = next((part for part in snapshot["paragraphs"]
                                      if part["id"] == record["passage_id"]), None)
                    if paragraph:
                        page = paragraph["page"]
                        record.update(pdf_page=page,
                                      pdf_path=str(Path(record["snapshot_path"]).with_suffix(".pdf")),
                                      pdf_sha256=snapshot["pdf_sha256"],
                                      pdf_page_image=str(Path(record["snapshot_path"]).parent /
                                                         snapshot["page_images"][page - 1]))
                records.append(record)
            result["claims"].append({**dict(claim), "evidence": records})
        claims_by_id = {claim["id"]: claim for claim in result["claims"]}
        for sentence in sentences:
            claim_ids = self.connection.execute("SELECT claim_id FROM sentence_claim WHERE sentence_id=?",
                                                (sentence["id"],)).fetchall()
            shots = self.connection.execute("""SELECT shot.*, asset.path AS asset_path,
                asset.origin_url, asset.license_text, asset.attribution,
                asset.review_status AS asset_review_status
                FROM shot LEFT JOIN asset ON asset.id=shot.asset_id
                WHERE shot.sentence_id=? ORDER BY shot.start_ms""", (sentence["id"],)).fetchall()
            shot_records = []
            for shot in shots:
                record = dict(shot)
                visual = self.connection.execute("SELECT * FROM generated_visual WHERE shot_id=?", (shot["id"],)).fetchone()
                if visual:
                    record["generated_visual"] = {"path": visual["path"], "sha256": visual["sha256"],
                        "kind": visual["kind"], "chart": json.loads(visual["chart_json"]),
                        "rights_basis": "本期程序自制图形", "attribution": "news-agent"}
                shot_records.append(record)
            result["sentences"].append({**dict(sentence), "claims": [claims_by_id[item["claim_id"]] for item in claim_ids],
                                        "shots": shot_records})
        return json.loads(json.dumps(result))
