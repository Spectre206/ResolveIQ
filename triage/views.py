from collections import defaultdict
from datetime import timedelta
import json
from django.conf import settings
from django.core.management import call_command
from django.db.models import Count, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from triage.models import ActivityEntry, RelatedTicket, ServiceCatalog, Ticket
from triage.services.routing_rules import RULE_DEFINITIONS, SLA_TARGETS, evaluate_routing_and_sla
from triage.services.triage_pipeline import process_new_ticket, reanalyze_ticket_with_clarification

DEMO_SCENARIOS = [
    {
        "key": "vague",
        "short_title": "Vague Ticket",
        "subtitle": "Low confidence -> Follow-up Qs",
        "label": "1. Vague Ticket",
        "badge": "Clarification",
        "accent": "amber",
        "title": "App is acting weird and super slow today",
        "description": "Hi IT, things have been really sluggish since this morning and it is hard to get work done. Please fix this as soon as possible.",
        "reporter": "Tariq Mahmood (Sales)",
    },
    {
        "key": "outage",
        "short_title": "Payment 504 Outage",
        "subtitle": "Groups duplicates + past fix",
        "label": "2. Payment 504 Outage",
        "badge": "Outage + Fix",
        "accent": "teal",
        "title": "Checkout page returning 504 timeout on card payment",
        "description": "Multiple online customers report HTTP 504 Gateway Timeout when submitting card payments on the checkout page. Payment Gateway API requests are timing out across the store.",
        "reporter": "Nadia Gul (Customer Support)",
    },
    {
        "key": "critical",
        "short_title": "SSO Down (400 Users)",
        "subtitle": "P1 Critical · 15m SLA",
        "label": "3. SSO Down (400 Users)",
        "badge": "P1 Escalation",
        "accent": "red",
        "title": "SSO login completely down for all 400 employees",
        "description": "All employees across the organization are getting Invalid SAML Signature errors when signing into SSO / Identity Provider. Nobody can access email or internal ERP.",
        "reporter": "Faisal Rehman (IT Operations)",
    },
]

DEMO_SCENARIOS_BY_KEY = {s["key"]: s for s in DEMO_SCENARIOS}

SAMPLE_CLARIFICATION_REPLY = (
    "It is the Payment Gateway checkout portal. Since 10:15 AM, multiple customers in our "
    "online store are seeing HTTP 504 Gateway Timeout errors when submitting card payments."
)


def _count_outage_clusters():
    """Return list of open-ticket clusters (size >= 2) built from related_open links."""
    open_tickets = {
        t.pk: t
        for t in Ticket.objects.filter(is_historical=False)
        .exclude(status="Resolved")
        .select_related("analysis__affected_service")
    }
    adj = defaultdict(set)
    edge_scores = {}
    for link in RelatedTicket.objects.filter(relation_type="related_open"):
        if link.source_ticket_id in open_tickets and link.target_ticket_id in open_tickets:
            adj[link.source_ticket_id].add(link.target_ticket_id)
            adj[link.target_ticket_id].add(link.source_ticket_id)
            pair = tuple(sorted((link.source_ticket_id, link.target_ticket_id)))
            edge_scores[pair] = max(edge_scores.get(pair, 0.0), link.similarity_score)

    visited = set()
    clusters = []
    for tid in open_tickets:
        if tid in visited or not adj[tid]:
            continue
        comp = []
        stack = [tid]
        while stack:
            cur = stack.pop()
            if cur in visited:
                continue
            visited.add(cur)
            comp.append(open_tickets[cur])
            stack.extend(adj[cur] - visited)
        if len(comp) >= 2:
            comp.sort(key=lambda x: x.created_at, reverse=True)
            scores = [
                edge_scores[tuple(sorted((a.pk, b.pk)))]
                for i, a in enumerate(comp)
                for b in comp[i + 1 :]
                if tuple(sorted((a.pk, b.pk))) in edge_scores
            ]
            avg_sim = int(round((sum(scores) / len(scores)) * 100)) if scores else 85
            primary_svc = next(
                (t.analysis.affected_service.name for t in comp if hasattr(t, "analysis") and t.analysis.affected_service),
                "Multiple Services",
            )
            clusters.append({
                "service": primary_svc,
                "tickets": comp,
                "count": len(comp),
                "avg_similarity": avg_sim,
                "highest_priority": min(
                    (t.analysis.computed_priority for t in comp if hasattr(t, "analysis")),
                    default="P3",
                ),
            })
    clusters.sort(key=lambda c: (c["highest_priority"], -c["count"]))
    return clusters


def _filtered_tickets(request):
    qs = (
        Ticket.objects.filter(is_historical=False)
        .select_related("analysis__affected_service")
        .annotate(
            open_link_count=Count(
                "related_links",
                filter=Q(related_links__relation_type="related_open"),
                distinct=True,
            )
        )
    )
    priority = request.GET.get("priority", "").strip()
    status = request.GET.get("status", "").strip()
    service = request.GET.get("service", "").strip()
    q = request.GET.get("q", "").strip()

    if priority:
        qs = qs.filter(analysis__computed_priority=priority)
    if status:
        qs = qs.filter(status=status)
    if service:
        qs = qs.filter(analysis__affected_service__name=service)
    if q:
        qs = qs.filter(
            Q(ticket_code__icontains=q)
            | Q(title__icontains=q)
            | Q(description__icontains=q)
            | Q(reporter__icontains=q)
        )
    return qs


def _sidebar_context(clusters=None):
    all_open = Ticket.objects.filter(is_historical=False).select_related("analysis")
    if clusters is None:
        clusters = _count_outage_clusters()
    open_qs = all_open.exclude(status="Resolved")
    return {
        "open_count": open_qs.count(),
        "p1_count": open_qs.filter(analysis__computed_priority="P1").count(),
        "needs_info_count": open_qs.filter(status="Needs Clarification").count(),
        "pending_review": open_qs.filter(status="Pending Review").count(),
        "awaiting_action": open_qs.filter(status__in=["Pending Review", "Needs Clarification"]).count(),
        "cluster_count": len(clusters),
        "ai_live": bool(getattr(settings, "GEMINI_API_KEY", "")),
        "ai_model": getattr(settings, "GEMINI_MODEL", "gemini-helium"),
        "demo_scenarios": DEMO_SCENARIOS,
    }


def health_check(request):
    return HttpResponse("ResolveIQ OK")


def dashboard(request):
    tickets = _filtered_tickets(request)
    if request.headers.get("HX-Request"):
        return render(request, "triage/partials/ticket_rows.html", {"tickets": tickets})

    clusters = _count_outage_clusters()
    sidebar = _sidebar_context(clusters=clusters)
    return render(
        request,
        "triage/dashboard.html",
        {
            "tickets": tickets,
            "kpis": sidebar,
            "sidebar": sidebar,
            "services": ServiceCatalog.objects.all(),
            "demo_scenarios": DEMO_SCENARIOS,
            "ai_live": sidebar["ai_live"],
            "ai_model": sidebar["ai_model"],
            "active_nav": "dashboard",
            "active_priority": request.GET.get("priority", "").strip(),
            "active_status": request.GET.get("status", "").strip(),
            "active_service": request.GET.get("service", "").strip(),
            "active_q": request.GET.get("q", "").strip(),
        },
    )


@require_POST
def submit_ticket(request):
    title = request.POST.get("title", "").strip()
    description = request.POST.get("description", "").strip()
    reporter = request.POST.get("reporter", "").strip() or "Support Portal User"
    if not title or not description:
        return redirect("dashboard")
    ticket = process_new_ticket(title=title, description=description, reporter=reporter)
    return redirect("ticket_workspace", pk=ticket.pk)


@require_POST
def run_demo_scenario(request, key):
    scenario = DEMO_SCENARIOS_BY_KEY.get(key)
    if not scenario:
        return redirect("dashboard")
    ticket = process_new_ticket(
        title=scenario["title"],
        description=scenario["description"],
        reporter=scenario["reporter"],
    )
    return redirect("ticket_workspace", pk=ticket.pk)


@require_POST
def clarify_ticket(request, pk):
    ticket = get_object_or_404(Ticket.objects.select_related("analysis"), pk=pk)
    reply = request.POST.get("reply", "").strip() or SAMPLE_CLARIFICATION_REPLY
    reanalyze_ticket_with_clarification(ticket, reply)
    return redirect("ticket_workspace", pk=ticket.pk)


@require_POST
def reset_demo_data(request):
    RelatedTicket.objects.all().delete()
    ActivityEntry.objects.all().delete()
    Ticket.objects.all().delete()
    call_command("seed_data")
    return redirect("dashboard")


def ticket_workspace(request, pk):
    ticket = get_object_or_404(
        Ticket.objects.select_related("analysis__affected_service"), pk=pk
    )
    related_open = (
        ticket.related_links.filter(relation_type="related_open")
        .select_related("target_ticket__analysis__affected_service")
    )
    past_fixes = (
        ticket.related_links.filter(relation_type="past_fix")
        .select_related("target_ticket__analysis__affected_service")
    )
    activities = ticket.activities.all()
    teams = sorted(set(ServiceCatalog.objects.values_list("owning_team", flat=True)) | {"Service Desk L1"})
    analysis = getattr(ticket, "analysis", None)
    raw_json_pretty = ""
    if analysis:
        payload = analysis.raw_ai_json or {
            "category": analysis.category,
            "affected_service": analysis.affected_service.name if analysis.affected_service else "Unidentified",
            "urgency": analysis.ai_urgency,
            "impact": analysis.ai_impact,
            "confidence_score": analysis.confidence_score,
            "evidence_quotes": analysis.evidence_quotes,
            "missing_info": analysis.missing_info,
            "followup_questions": analysis.followup_questions,
        }
        raw_json_pretty = json.dumps(payload, indent=2)
    return render(
        request,
        "triage/ticket_workspace.html",
        {
            "ticket": ticket,
            "analysis": analysis,
            "raw_json_pretty": raw_json_pretty,
            "sample_clarification_reply": SAMPLE_CLARIFICATION_REPLY,
            "related_open": related_open,
            "past_fixes": past_fixes,
            "activities": activities,
            "teams": teams,
            "priorities": ["P1", "P2", "P3", "P4"],
            "now": timezone.now(),
            "active_nav": "dashboard",
            "sidebar": _sidebar_context(),
        },
    )


@require_POST
def review_ticket(request, pk):
    ticket = get_object_or_404(Ticket.objects.select_related("analysis"), pk=pk)
    analysis = ticket.analysis
    decision = request.POST.get("decision", "").strip()
    reason = request.POST.get("reason", "").strip()
    actor = request.POST.get("actor", "").strip() or "Support Agent"

    prev = {"status": ticket.status, "priority": analysis.computed_priority, "team": analysis.assigned_team}

    if decision == "approve":
        ticket.status = "Approved"
        ticket.save(update_fields=["status", "updated_at"])
        ActivityEntry.objects.create(
            ticket=ticket,
            actor=actor,
            action="APPROVED",
            previous_values=prev,
            new_values={"status": "Approved", "priority": analysis.computed_priority, "team": analysis.assigned_team},
            reason=reason or "Agent reviewed AI summary and routing rules and approved.",
        )
    elif decision == "override":
        new_priority = request.POST.get("priority", analysis.computed_priority).strip()
        new_team = request.POST.get("assigned_team", analysis.assigned_team).strip()
        if new_priority not in SLA_TARGETS:
            new_priority = analysis.computed_priority
        sla = SLA_TARGETS[new_priority]
        base_time = ticket.created_at or timezone.now()
        analysis.computed_priority = new_priority
        analysis.assigned_team = new_team
        analysis.response_sla_due = base_time + timedelta(minutes=sla["response_mins"])
        analysis.resolution_sla_due = base_time + timedelta(hours=sla["resolution_hours"])
        analysis.save(
            update_fields=[
                "computed_priority",
                "assigned_team",
                "response_sla_due",
                "resolution_sla_due",
                "analyzed_at",
            ]
        )
        ticket.status = "Overridden"
        ticket.save(update_fields=["status", "updated_at"])
        ActivityEntry.objects.create(
            ticket=ticket,
            actor=actor,
            action="OVERRIDDEN",
            previous_values=prev,
            new_values={"status": "Overridden", "priority": new_priority, "team": new_team},
            reason=reason or "Priority/team adjusted by support agent.",
        )
    elif decision == "clarify":
        ticket.status = "Needs Clarification"
        ticket.save(update_fields=["status", "updated_at"])
        ActivityEntry.objects.create(
            ticket=ticket,
            actor=actor,
            action="CLARIFICATION_REQUESTED",
            previous_values=prev,
            new_values={"status": "Needs Clarification"},
            reason=reason or "Sent follow-up questions to reporter for missing details.",
        )
    elif decision == "resolve":
        ticket.status = "Resolved"
        if reason:
            ticket.resolution_summary = reason
        ticket.save(update_fields=["status", "resolution_summary", "updated_at"])
        ActivityEntry.objects.create(
            ticket=ticket,
            actor=actor,
            action="RESOLVED",
            previous_values=prev,
            new_values={"status": "Resolved"},
            reason=reason or "Marked resolved by support agent.",
        )

    if request.headers.get("HX-Request"):
        teams = sorted(set(ServiceCatalog.objects.values_list("owning_team", flat=True)) | {"Service Desk L1"})
        return render(
            request,
            "triage/partials/review_and_activity.html",
            {
                "ticket": ticket,
                "analysis": analysis,
                "activities": ticket.activities.all(),
                "teams": teams,
                "priorities": ["P1", "P2", "P3", "P4"],
                "oob_update": True,
            },
        )
    return redirect("ticket_workspace", pk=ticket.pk)


def grouped_outages(request):
    clusters = _count_outage_clusters()
    return render(
        request,
        "triage/outages.html",
        {
            "clusters": clusters,
            "active_nav": "outages",
            "sidebar": _sidebar_context(clusters=clusters),
        },
    )


@require_POST
def bulk_outage_action(request):
    action = request.POST.get("action", "").strip()
    raw_ids = request.POST.getlist("ticket_ids")
    note = request.POST.get("note", "").strip()
    tickets = Ticket.objects.filter(pk__in=raw_ids, is_historical=False).select_related("analysis")
    for t in tickets:
        prev = {"status": t.status}
        if action == "approve":
            t.status = "Approved"
            t.save(update_fields=["status", "updated_at"])
            ActivityEntry.objects.create(
                ticket=t,
                actor="Incident Commander",
                action="APPROVED",
                previous_values=prev,
                new_values={"status": "Approved"},
                reason=note or "Bulk-approved as part of correlated outage cluster.",
            )
        elif action == "resolve":
            t.status = "Resolved"
            t.resolution_summary = note or "Resolved together as part of correlated outage cluster."
            t.save(update_fields=["status", "resolution_summary", "updated_at"])
            ActivityEntry.objects.create(
                ticket=t,
                actor="Incident Commander",
                action="RESOLVED",
                previous_values=prev,
                new_values={"status": "Resolved"},
                reason=t.resolution_summary,
            )
    return redirect("grouped_outages")


def routing_rules_view(request):
    services = list(ServiceCatalog.objects.all())
    default_svc = services[0] if services else None
    sim_result = evaluate_routing_and_sla(
        service_name=default_svc.name if default_svc else "Payment Gateway",
        service_criticality=default_svc.criticality if default_svc else "Critical",
        owning_team=default_svc.owning_team if default_svc else "Payments Engineering",
        impact="Organization",
        urgency="High",
    )
    return render(
        request,
        "triage/rules.html",
        {
            "services": services,
            "rules": RULE_DEFINITIONS,
            "sla_targets": SLA_TARGETS,
            "sim_result": sim_result,
            "sim_sla": SLA_TARGETS[sim_result["priority"]],
            "active_nav": "rules",
            "sidebar": _sidebar_context(),
        },
    )


def simulate_rule(request):
    svc_id = request.GET.get("service_id", "").strip()
    impact = request.GET.get("impact", "Organization").strip()
    urgency = request.GET.get("urgency", "High").strip()
    svc = ServiceCatalog.objects.filter(pk=svc_id).first() if svc_id.isdigit() else ServiceCatalog.objects.first()
    res = evaluate_routing_and_sla(
        service_name=svc.name if svc else "Unidentified",
        service_criticality=svc.criticality if svc else "Standard",
        owning_team=svc.owning_team if svc else "Service Desk L1",
        impact=impact,
        urgency=urgency,
    )
    return render(
        request,
        "triage/partials/rule_simulator_result.html",
        {
            "sim_result": res,
            "sim_sla": SLA_TARGETS[res["priority"]],
        },
    )
