from datetime import timedelta
from django.core.management.base import BaseCommand
from django.utils import timezone

from triage.models import (
    ActivityEntry,
    RelatedTicket,
    ServiceCatalog,
    Ticket,
    TicketAnalysis,
)
from triage.services.routing_rules import evaluate_routing_and_sla

SERVICES = [
    ("Payment Gateway", "Critical", "Payments Engineering", "Online checkout, card authorization, and webhook settlement."),
    ("SSO / Identity Provider", "Critical", "Identity & Access Team", "Central OAuth2/SAML single sign-on for all employees."),
    ("Core Database", "Critical", "Database Reliability Team", "Primary PostgreSQL cluster backing production apps."),
    ("Corporate VPN", "High", "Network Operations", "Remote WireGuard/OpenVPN access to internal resources."),
    ("Email & Calendar", "High", "Workplace IT", "Corporate email, shared mailboxes, and calendar sync."),
    ("Reporting Dashboard", "Standard", "BI & Analytics Team", "Internal executive metrics and scheduled CSV exports."),
]

HISTORICAL_INCIDENTS = [
    (
        "INC-0901",
        "Payment Gateway 504 timeouts after connection pool exhaustion",
        "Customers reported 504 Gateway Timeout errors during peak checkout traffic. Logs showed exhausted upstream DB connections on payment-api pods.",
        "Payment Gateway", "API & Performance", "High", "Organization",
        "Increased PgBouncer max_client_conn from 200 to 500, restarted stalled payment-api pods, and enabled circuit-breaker retry backoff.",
    ),
    (
        "INC-0902",
        "Expired SAML signing certificate broke SSO login",
        "All employees received 'Invalid SAML Signature' when logging into email and ERP after midnight.",
        "SSO / Identity Provider", "Authentication", "High", "Organization",
        "Rotated the SAML signing certificate in IdP metadata, pushed updated XML to ERP and Mail SPs, and set a 30-day renewal alert.",
    ),
    (
        "INC-0903",
        "Corporate VPN connected but internal DNS failed",
        "Remote engineers could establish VPN tunnels, but internal hostnames (*.corp.local) failed to resolve.",
        "Corporate VPN", "Network & Connectivity", "High", "Department",
        "Updated split-tunnel DNS push directive on VPN gateway to include 10.20.0.53 and flushed client resolver cache.",
    ),
    (
        "INC-0904",
        "Core Database high replication lag causing stale reads",
        "Read replicas fell 45 seconds behind primary during nightly analytics bulk load, causing checkout balances to look outdated.",
        "Core Database", "Database", "High", "Organization",
        "Throttled batch ETL workers, vacuumed bloated orders table, and moved analytics queries to a dedicated read replica.",
    ),
    (
        "INC-0905",
        "Shared Finance mailbox rejecting incoming vendor invoices",
        "External vendors received 552 Mailbox Full bounce messages when emailing invoices@company.com.",
        "Email & Calendar", "Messaging & Email", "Medium", "Department",
        "Archived 2023-2024 attachments to cold storage, raised shared mailbox quota from 50 GB to 100 GB, and enabled auto-archiving.",
    ),
    (
        "INC-0906",
        "Reporting Dashboard scheduled PDF export returning blank pages",
        "Weekly leadership report emails arrived with 0-byte PDF attachments after headless Chrome worker ran out of memory.",
        "Reporting Dashboard", "Reporting & BI", "Low", "Department",
        "Raised PDF renderer container memory limit from 512 MB to 1.5 GB and restarted the export scheduler.",
    ),
    (
        "INC-0907",
        "Card webhook retries causing duplicate payment alerts",
        "Stripe webhook endpoint returned HTTP 500 due to strict schema validation on a new metadata field.",
        "Payment Gateway", "API & Performance", "Medium", "Department",
        "Updated webhook parser to ignore unknown metadata keys and replayed failed webhook events from the dead-letter queue.",
    ),
    (
        "INC-0908",
        "MFA push notifications delayed by 3+ minutes for mobile users",
        "Staff logging in from mobile devices saw MFA prompts expire before arriving on authenticator apps.",
        "SSO / Identity Provider", "Authentication", "Medium", "Department",
        "Switched MFA relay region from secondary EU node back to primary regional relay and verified <3s push delivery.",
    ),
    (
        "INC-0909",
        "VPN client disconnecting every 15 minutes on Wi-Fi",
        "Several remote support agents reported frequent VPN drops requiring re-authentication.",
        "Corporate VPN", "Network & Connectivity", "Medium", "Single User",
        "Enabled UDP keepalive every 25 seconds and lowered MTU to 1380 on client profile.",
    ),
    (
        "INC-0910",
        "Database disk usage hit 92% due to unrotated WAL logs",
        "Monitoring fired high-disk alerts on db-primary-01 after archive command failed silently.",
        "Core Database", "Database", "High", "Organization",
        "Fixed S3 WAL archive credentials, verified archive_command succeeded, and reclaimed 180 GB of old WAL segments.",
    ),
]

ACTIVE_TICKETS = [
    {
        "code": "INC-1001",
        "title": "Checkout failing with 504 Gateway Timeout for web customers",
        "description": "Multiple customers on the web store are getting HTTP 504 Gateway Timeout when clicking Pay Now. Payment Gateway logs show slow upstream responses over the last 12 minutes.",
        "reporter": "Ayesha Tariq (E-Commerce Ops)",
        "service": "Payment Gateway",
        "category": "API & Performance",
        "urgency": "High",
        "impact": "Organization",
        "confidence": 94,
        "evidence": ["HTTP 504 Gateway Timeout when clicking Pay Now", "Payment Gateway logs show slow upstream responses"],
        "missing": [],
        "followups": [],
        "status": "Pending Review",
        "hours_ago": 0.4,
    },
    {
        "code": "INC-1002",
        "title": "Mobile app card payments hanging and timing out",
        "description": "Our iOS and Android checkout screens spin for 30 seconds and fail with a timeout error. Support queue already has 15 customer complaints in 10 minutes.",
        "reporter": "Bilal Khan (Mobile Support)",
        "service": "Payment Gateway",
        "category": "API & Performance",
        "urgency": "High",
        "impact": "Organization",
        "confidence": 91,
        "evidence": ["checkout screens spin for 30 seconds and fail with a timeout error", "15 customer complaints in 10 minutes"],
        "missing": [],
        "followups": [],
        "status": "Pending Review",
        "hours_ago": 0.25,
    },
    {
        "code": "INC-1003",
        "title": "Remote engineering team cannot resolve internal Git host over VPN",
        "description": "Connected to Corporate VPN successfully, but git.corp.local and jira.corp.local return DNS NXDOMAIN for everyone in the Peshawar remote team.",
        "reporter": "Usman Afridi (Backend Eng)",
        "service": "Corporate VPN",
        "category": "Network & Connectivity",
        "urgency": "High",
        "impact": "Department",
        "confidence": 92,
        "evidence": ["Connected to Corporate VPN successfully", "git.corp.local and jira.corp.local return DNS NXDOMAIN"],
        "missing": [],
        "followups": [],
        "status": "Approved",
        "hours_ago": 1.2,
    },
    {
        "code": "INC-1004",
        "title": "System feels slow since morning, please fix ASAP",
        "description": "Things have been lagging since I opened my laptop today. Can someone check and fix it?",
        "reporter": "Hina Shah (HR Coordinator)",
        "service": None,
        "category": "General IT",
        "urgency": "Medium",
        "impact": "Single User",
        "confidence": 42,
        "evidence": ["Things have been lagging since I opened my laptop today"],
        "missing": ["Affected application or service name", "Exact error message or screenshot", "Whether other colleagues are impacted"],
        "followups": [
            "Which specific application or website is running slowly?",
            "Are you seeing any error messages, and are colleagues in your team experiencing the same delay?",
            "Are you connected via office Wi-Fi or Corporate VPN?",
        ],
        "status": "Needs Clarification",
        "hours_ago": 2.0,
    },
    {
        "code": "INC-1005",
        "title": "Monthly sales CSV export missing last 2 days of data",
        "description": "When I download the monthly revenue CSV from the Reporting Dashboard, rows after Monday night are missing. No error banner appears.",
        "reporter": "Sanaullah Jan (Finance Analyst)",
        "service": "Reporting Dashboard",
        "category": "Reporting & BI",
        "urgency": "Low",
        "impact": "Single User",
        "confidence": 88,
        "evidence": ["download the monthly revenue CSV from the Reporting Dashboard", "rows after Monday night are missing"],
        "missing": [],
        "followups": [],
        "status": "Pending Review",
        "hours_ago": 3.5,
    },
    {
        "code": "INC-1006",
        "title": "MFA approval prompt taking 4 minutes to arrive on phone",
        "description": "Several staff in Operations say SSO login prompts are arriving after the login window already timed out.",
        "reporter": "Kamran Ali (Operations Lead)",
        "service": "SSO / Identity Provider",
        "category": "Authentication",
        "urgency": "Medium",
        "impact": "Department",
        "confidence": 89,
        "evidence": ["SSO login prompts are arriving after the login window already timed out"],
        "missing": [],
        "followups": [],
        "status": "Pending Review",
        "hours_ago": 1.8,
    },
]


class Command(BaseCommand):
    help = "Seed ResolveIQ with realistic services, historical fixes, and open IT tickets (idempotent)."

    def handle(self, *args, **options):
        now = timezone.now()

        # 1. Seed Services
        svc_map = {}
        for name, crit, team, desc in SERVICES:
            svc, _ = ServiceCatalog.objects.update_or_create(
                name=name,
                defaults={"criticality": crit, "owning_team": team, "description": desc},
            )
            svc_map[name] = svc

        # 2. Seed Historical Resolved Incidents
        hist_map = {}
        for idx, (code, title, desc, svc_name, cat, urg, imp, resolution) in enumerate(HISTORICAL_INCIDENTS):
            t, created = Ticket.objects.get_or_create(
                ticket_code=code,
                defaults={
                    "title": title,
                    "description": desc,
                    "reporter": "Historical Knowledge Base",
                    "status": "Resolved",
                    "is_historical": True,
                    "resolution_summary": resolution,
                    "created_at": now - timedelta(days=30 - idx * 2),
                },
            )
            hist_map[code] = t
            if created:
                svc = svc_map[svc_name]
                policy = evaluate_routing_and_sla(svc.name, svc.criticality, svc.owning_team, imp, urg, now=t.created_at)
                TicketAnalysis.objects.create(
                    ticket=t,
                    category=cat,
                    affected_service=svc,
                    ai_urgency=urg,
                    ai_impact=imp,
                    confidence_score=95,
                    ai_summary=title,
                    ai_source="seeded-knowledge",
                    computed_priority=policy["priority"],
                    assigned_team=policy["assigned_team"],
                    rule_id=policy["rule_id"],
                    rule_explanation=policy["rule_explanation"],
                    response_sla_due=policy["response_sla_due"],
                    resolution_sla_due=policy["resolution_sla_due"],
                )

        # 3. Seed Active Open Tickets
        open_map = {}
        for item in ACTIVE_TICKETS:
            created_at = now - timedelta(hours=item["hours_ago"])
            t, created = Ticket.objects.get_or_create(
                ticket_code=item["code"],
                defaults={
                    "title": item["title"],
                    "description": item["description"],
                    "reporter": item["reporter"],
                    "status": item["status"],
                    "is_historical": False,
                    "created_at": created_at,
                },
            )
            open_map[item["code"]] = t
            if created:
                svc = svc_map.get(item["service"])
                needs_clar = item["confidence"] < 70 or bool(item["missing"])
                policy = evaluate_routing_and_sla(
                    svc.name if svc else "Unidentified",
                    svc.criticality if svc else "Standard",
                    svc.owning_team if svc else "Service Desk L1",
                    item["impact"],
                    item["urgency"],
                    needs_clarification=needs_clar,
                    now=created_at,
                )
                TicketAnalysis.objects.create(
                    ticket=t,
                    category=item["category"],
                    affected_service=svc,
                    ai_urgency=item["urgency"],
                    ai_impact=item["impact"],
                    confidence_score=item["confidence"],
                    evidence_quotes=item["evidence"],
                    missing_info=item["missing"],
                    followup_questions=item["followups"],
                    needs_clarification=needs_clar,
                    ai_summary=item["title"],
                    ai_source="seeded-demo",
                    computed_priority=policy["priority"],
                    assigned_team=policy["assigned_team"],
                    rule_id=policy["rule_id"],
                    rule_explanation=policy["rule_explanation"],
                    response_sla_due=policy["response_sla_due"],
                    resolution_sla_due=policy["resolution_sla_due"],
                )
                ActivityEntry.objects.create(
                    ticket=t,
                    actor="ResolveIQ Assistant",
                    action="AI_ANALYZED",
                    new_values={"priority": policy["priority"], "team": policy["assigned_team"]},
                    reason=policy["rule_explanation"],
                    created_at=created_at,
                )
                if item["status"] == "Approved":
                    ActivityEntry.objects.create(
                        ticket=t,
                        actor="Support Agent (Demo)",
                        action="APPROVED",
                        new_values={"status": "Approved"},
                        reason="Confirmed DNS outage affecting remote team; escalated to Network Operations.",
                        created_at=created_at + timedelta(minutes=8),
                    )

        # 4. Seed initial correlations so Dashboard & Outages look rich immediately
        seed_links = [
            (open_map["INC-1001"], open_map["INC-1002"], 0.89, "related_open"),
            (open_map["INC-1002"], open_map["INC-1001"], 0.89, "related_open"),
            (open_map["INC-1001"], hist_map["INC-0901"], 0.91, "past_fix"),
            (open_map["INC-1002"], hist_map["INC-0901"], 0.86, "past_fix"),
            (open_map["INC-1003"], hist_map["INC-0903"], 0.93, "past_fix"),
            (open_map["INC-1006"], hist_map["INC-0908"], 0.90, "past_fix"),
        ]
        for src, tgt, score, rtype in seed_links:
            RelatedTicket.objects.get_or_create(
                source_ticket=src,
                target_ticket=tgt,
                relation_type=rtype,
                defaults={"similarity_score": score},
            )

        self.stdout.write(
            self.style.SUCCESS(
                f"Seeded {ServiceCatalog.objects.count()} services, "
                f"{Ticket.objects.filter(is_historical=True).count()} past fixes, "
                f"{Ticket.objects.filter(is_historical=False).count()} open tickets."
            )
        )
