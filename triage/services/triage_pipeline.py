"""
End-to-end ticket processing pipeline:
  1. Create Ticket
  2. AI structured analysis (Gemini or local fallback)
  3. Routing & SLA Rules evaluation (pure Python)
  4. Save TicketAnalysis + update status
  5. Generate embedding & correlate with open tickets + past fixes
  6. Record ActivityEntry
"""
from django.utils import timezone

from triage.models import ActivityEntry, ServiceCatalog, Ticket, TicketAnalysis
from triage.services.ai_analyzer import analyze_ticket_with_ai, generate_embedding
from triage.services.correlation import correlate_ticket
from triage.services.routing_rules import evaluate_routing_and_sla


def process_new_ticket(title: str, description: str, reporter: str = "Support Portal User") -> Ticket:
    services = list(ServiceCatalog.objects.all())
    service_names = [s.name for s in services]
    svc_by_name = {s.name.lower(): s for s in services}

    ticket = Ticket.objects.create(
        title=title.strip(),
        description=description.strip(),
        reporter=(reporter or "Support Portal User").strip(),
        status="Pending Review",
        is_historical=False,
    )

    ai_data = analyze_ticket_with_ai(ticket.title, ticket.description, service_names)
    raw_svc = (ai_data.get("affected_service") or "").strip().lower()
    matched_svc = svc_by_name.get(raw_svc)

    missing_info = ai_data.get("missing_info") or []
    followups = ai_data.get("followup_questions") or []
    confidence = int(ai_data.get("confidence_score", 75))
    needs_clarification = confidence < 70 or len(missing_info) > 0

    policy = evaluate_routing_and_sla(
        service_name=matched_svc.name if matched_svc else "Unidentified",
        service_criticality=matched_svc.criticality if matched_svc else "Standard",
        owning_team=matched_svc.owning_team if matched_svc else "Service Desk L1",
        impact=ai_data.get("impact", "Single User"),
        urgency=ai_data.get("urgency", "Medium"),
        needs_clarification=needs_clarification,
        now=timezone.now(),
    )

    if needs_clarification:
        ticket.status = "Needs Clarification"

    embedding = generate_embedding(f"{ticket.title}. {ticket.description}")
    if embedding:
        ticket.embedding = embedding
    ticket.save(update_fields=["status", "embedding", "updated_at"])

    TicketAnalysis.objects.create(
        ticket=ticket,
        category=ai_data.get("category", "General IT"),
        affected_service=matched_svc,
        ai_urgency=ai_data.get("urgency", "Medium"),
        ai_impact=ai_data.get("impact", "Single User"),
        confidence_score=confidence,
        evidence_quotes=ai_data.get("evidence_quotes") or [],
        missing_info=missing_info,
        followup_questions=followups,
        needs_clarification=needs_clarification,
        ai_summary=ai_data.get("summary") or ticket.title,
        ai_source=ai_data.get("ai_source", "local-fallback"),
        computed_priority=policy["priority"],
        assigned_team=policy["assigned_team"],
        rule_id=policy["rule_id"],
        rule_explanation=policy["rule_explanation"],
        response_sla_due=policy["response_sla_due"],
        resolution_sla_due=policy["resolution_sla_due"],
    )

    correlate_ticket(ticket)

    ActivityEntry.objects.create(
        ticket=ticket,
        actor=f"ResolveIQ ({ai_data.get('ai_source', 'Assistant')})",
        action="AI_ANALYZED",
        new_values={
            "priority": policy["priority"],
            "team": policy["assigned_team"],
            "confidence": f"{confidence}%",
        },
        reason=policy["rule_explanation"],
    )
    return ticket
