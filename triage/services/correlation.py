"""
Duplicate & Outage Detection + Past Fix Matching.

Uses cosine similarity when Gemini embeddings are present, and falls back to
fast token + service similarity when embeddings are unavailable (e.g., before
GEMINI_API_KEY is added). Works identically on SQLite and Neon PostgreSQL.
"""
import math
import re
from triage.models import RelatedTicket, Ticket

STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "have", "has", "been",
    "are", "was", "were", "can", "please", "help", "not", "into", "our", "all",
    "when", "after", "since", "today", "some", "someone", "check", "fix", "issue",
}


def cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return max(0.0, min(1.0, dot / (norm_a * norm_b)))


def _tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{3,}", text.lower()) if w not in STOPWORDS}


def lexical_similarity(t1: Ticket, t2: Ticket) -> float:
    s1 = _tokens(f"{t1.title} {t1.description}")
    s2 = _tokens(f"{t2.title} {t2.description}")
    if not s1 or not s2:
        return 0.0
    inter = len(s1 & s2)
    union = len(s1 | s2)
    score = inter / union

    # Boost if both map to the same affected service
    a1 = getattr(t1, "analysis", None)
    a2 = getattr(t2, "analysis", None)
    if a1 and a2 and a1.affected_service_id and a1.affected_service_id == a2.affected_service_id:
        score = min(0.96, score + 0.35)
    return round(score, 3)


def ticket_similarity(t1: Ticket, t2: Ticket) -> float:
    if t1.embedding and t2.embedding:
        return round(cosine_similarity(t1.embedding, t2.embedding), 3)
    return lexical_similarity(t1, t2)


def correlate_ticket(ticket: Ticket, threshold: float = 0.30, max_links: int = 3) -> dict:
    """Find related open tickets and matching resolved past fixes for `ticket`."""
    # Clear stale links for this ticket
    RelatedTicket.objects.filter(source_ticket=ticket).delete()

    candidates = Ticket.objects.exclude(pk=ticket.pk).select_related("analysis__affected_service")
    open_matches = []
    past_matches = []

    for other in candidates:
        sim = ticket_similarity(ticket, other)
        if sim < threshold:
            continue
        if other.is_historical or other.status == "Resolved":
            past_matches.append((other, sim))
        else:
            open_matches.append((other, sim))

    open_matches.sort(key=lambda x: x[1], reverse=True)
    past_matches.sort(key=lambda x: x[1], reverse=True)

    created_open = []
    for other, sim in open_matches[:max_links]:
        link, _ = RelatedTicket.objects.update_or_create(
            source_ticket=ticket,
            target_ticket=other,
            relation_type="related_open",
            defaults={"similarity_score": sim},
        )
        created_open.append(link)
        # Keep reciprocal link so Grouped Outages updates immediately
        RelatedTicket.objects.update_or_create(
            source_ticket=other,
            target_ticket=ticket,
            relation_type="related_open",
            defaults={"similarity_score": sim},
        )

    created_past = []
    for other, sim in past_matches[:max_links]:
        link, _ = RelatedTicket.objects.update_or_create(
            source_ticket=ticket,
            target_ticket=other,
            relation_type="past_fix",
            defaults={"similarity_score": sim},
        )
        created_past.append(link)

    return {"related_open": created_open, "past_fixes": created_past}
