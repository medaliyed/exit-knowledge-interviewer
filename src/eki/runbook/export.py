"""F12: export complete approved entries, using the same live ACL gate as retrieval."""

import hashlib
import html
import re
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from eki import pool
from eki.access import VISIBLE_RUN, approved_entry, visible_params
from eki.auth import Principal
from eki.errors import NotFoundError
from eki.ingest.redaction import redact
from eki.runbook.maintenance import info
from eki.runbook.models import (
    ARTIFACT_LABELS,
    SECTION_NAMES,
    ArtifactCitation,
    EntryStatus,
    RunbookEntry,
    validate_citations,
)


def render_markdown(
    entry: RunbookEntry,
    *,
    version: int,
    domains: frozenset[str] = frozenset(),
    level: int = 1,
    maintenance: dict[str, Any] | None = None,
) -> str:
    entry = RunbookEntry.model_validate(entry.model_dump())
    if entry.status != EntryStatus.APPROVED or entry.missing_sections():
        raise ValueError("only complete approved entries can be exported")
    validate_citations(entry)

    def escape(text: str) -> str:
        clean = str(redact(text, work_email_domains=domains).text)
        clean = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", clean)
        clean = html.escape(clean, quote=False)
        return re.sub(r"([\\`*_{}\[\]()#+.!|\-])", r"\\\1", clean).replace("\n", "\n  ")

    prefix = hashlib.sha256(entry.id.encode()).hexdigest()[:12]
    sources: dict[str, tuple[str, str]] = {}
    lines = [
        f"{'#' * level} {escape(entry.title.replace(chr(10), ' '))}",
        "",
        f"Entry: {escape(entry.id)}  ",
        f"Version: {version}  ",
        f"Approved by: {escape(entry.approved_by or '')}  ",
        f"Approved at: {escape(entry.approved_at.isoformat() if entry.approved_at else '')}",
        "",
    ]
    if maintenance:
        reviewer = escape(str(maintenance.get("last_reviewed_by_name") or "Unknown"))
        lines += [
            f"Maintained by: {escape(str(maintenance.get('owner_name') or 'Unassigned'))}",
            f"Last reviewed by: {reviewer}",
            f"Last reviewed at: {escape(str(maintenance.get('last_reviewed_at') or 'Unknown'))}",
            f"Review by: {escape(str(maintenance.get('review_by') or 'Unknown'))}",
            "**Review overdue**"
            if maintenance.get("freshness") == "overdue"
            else f"Review status: {maintenance.get('freshness')}",
            "Reader feedback pending" if maintenance.get("open_flag_count") else "",
            "",
        ]
    if entry.prompted_by:
        lines += [f"{'#' * (level + 1)} Prompted by", ""]
        lines += [
            f"- {ARTIFACT_LABELS[artifact.kind]} {escape(artifact.artifact_id)}"
            for artifact in entry.prompted_by
        ]
        lines.append("")
    for name in SECTION_NAMES:
        lines += [f"{'#' * (level + 1)} {name.title()}", ""]
        section = entry.section(name)
        for index, claim in enumerate(section.claims):
            references = []
            for citation in claim.citations:
                key = citation.model_dump_json()
                if key not in sources:
                    label = f"source-{prefix}-{len(sources) + 1}"
                    if isinstance(citation, ArtifactCitation):
                        description = f"Artifact {escape(citation.artifact_id)}"
                        if citation.quote:
                            description += ": " + escape(citation.quote)
                    else:
                        description = (
                            f"Maintainer {escape(citation.author_name)}; "
                            if citation.author_name
                            else ""
                        ) + f"Interview {escape(citation.session_id)}, turn {citation.turn_index}"
                    sources[key] = label, description
                references.append(f"[^{sources[key][0]}]")
            marker = f"{index + 1}." if name == "steps" else "-"
            lines.append(f"{marker} {escape(claim.text)} {''.join(references)}")
        if section.open_question is not None:
            lines.append("**Open question:** " + escape(section.open_question))
        lines.append("")
    lines += [f"[^{label}]: {description}" for label, description in sources.values()]
    return "\n".join(lines).rstrip() + "\n"


@dataclass
class ExportService:
    dsn: str = field(repr=False)
    work_email_domains: frozenset[str] = field(default_factory=frozenset)

    def entry(self, principal: Principal, entry_id: UUID) -> str:
        with pool.connection(self.dsn) as conn:
            stored = approved_entry(conn, entry_id, principal)
            return render_markdown(
                stored.entry,
                version=stored.version,
                domains=self.work_email_domains,
                maintenance=info(conn, entry_id),
            )

    def run(self, principal: Principal, run_id: UUID) -> str:
        with pool.connection(self.dsn) as conn:
            allowed = conn.execute(
                "SELECT 1 FROM ingest_runs r WHERE r.id = %s AND " + VISIBLE_RUN,  # noqa: S608
                (run_id, *visible_params(principal)),
            ).fetchone()
            if allowed is None:
                raise NotFoundError("run not found")
            ids = conn.execute(
                "SELECT e.id FROM runbook_entries e JOIN sessions s ON s.id = e.session_id "
                "JOIN interview_plans p ON p.id = s.plan_id WHERE p.run_id = %s "
                "AND e.status = 'approved' ORDER BY e.title, e.id",
                (run_id,),
            ).fetchall()
            documents = []
            for (entry_id,) in ids:
                stored = approved_entry(conn, entry_id, principal)
                documents.append(
                    render_markdown(
                        stored.entry,
                        version=stored.version,
                        domains=self.work_email_domains,
                        level=2,
                        maintenance=info(conn, entry_id),
                    )
                )
        return "# Approved runbook\n\n" + (
            "\n".join(documents) if documents else "No approved entries.\n"
        )
