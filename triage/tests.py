from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from triage.models import ActivityEntry, RelatedTicket, ServiceCatalog, Ticket, TicketAnalysis
from triage.services.routing_rules import evaluate_routing_and_sla
from triage.services.triage_pipeline import process_new_ticket


class RoutingRulesTests(TestCase):
    def test_p1_for_org_wide_critical_service(self):
        res = evaluate_routing_and_sla("Payment Gateway", "Critical", "Payments Engineering", "Organization", "High")
        self.assertEqual(res["priority"], "P1")
        self.assertEqual(res["rule_id"], "R1")
        self.assertEqual(res["assigned_team"], "Payments Engineering")
        self.assertIn("15 min response", res["rule_explanation"])

    def test_p2_for_department_high_urgency(self):
        res = evaluate_routing_and_sla("Corporate VPN", "High", "Network Operations", "Department", "High")
        self.assertEqual(res["priority"], "P2")
        self.assertEqual(res["rule_id"], "R2")

    def test_p3_for_medium_urgency(self):
        res = evaluate_routing_and_sla("Email & Calendar", "High", "Workplace IT", "Single User", "Medium")
        self.assertEqual(res["priority"], "P3")
        self.assertEqual(res["rule_id"], "R3")

    def test_p4_for_single_user_low_urgency_standard(self):
        res = evaluate_routing_and_sla("Reporting Dashboard", "Standard", "BI & Analytics Team", "Single User", "Low")
        self.assertEqual(res["priority"], "P4")
        self.assertEqual(res["rule_id"], "R4")


class SeedDataTests(TestCase):
    def test_seed_data_is_idempotent(self):
        call_command("seed_data")
        first_counts = (
            ServiceCatalog.objects.count(),
            Ticket.objects.count(),
            TicketAnalysis.objects.count(),
            RelatedTicket.objects.count(),
            ActivityEntry.objects.count(),
        )
        call_command("seed_data")
        second_counts = (
            ServiceCatalog.objects.count(),
            Ticket.objects.count(),
            TicketAnalysis.objects.count(),
            RelatedTicket.objects.count(),
            ActivityEntry.objects.count(),
        )
        self.assertEqual(first_counts, second_counts)
        self.assertEqual(ServiceCatalog.objects.count(), 6)
        self.assertEqual(Ticket.objects.filter(is_historical=True).count(), 10)
        self.assertEqual(Ticket.objects.filter(is_historical=False).count(), 6)

    def test_auto_ticket_code_generation(self):
        t = Ticket.objects.create(title="Printer offline", description="Floor 2 printer unreachable")
        self.assertTrue(t.ticket_code.startswith("INC-"))
        self.assertLessEqual(t.created_at, timezone.now())


@override_settings(GEMINI_API_KEY="")
class EndToEndPipelineAndViewsTests(TestCase):
    def setUp(self):
        call_command("seed_data")

    def test_vague_ticket_triggers_clarification(self):
        t = process_new_ticket("Slow today", "Things are slow please fix it.")
        self.assertEqual(t.status, "Needs Clarification")
        self.assertTrue(t.analysis.needs_clarification)
        self.assertTrue(len(t.analysis.followup_questions) > 0)

    def test_payment_outage_correlates_open_and_past_fix(self):
        t = process_new_ticket(
            "Checkout 504 timeout on card payment",
            "Multiple customers get 504 Gateway Timeout on Payment Gateway checkout.",
        )
        self.assertEqual(t.analysis.computed_priority, "P1")
        self.assertTrue(t.related_links.filter(relation_type="related_open").exists())
        self.assertTrue(t.related_links.filter(relation_type="past_fix").exists())

    def test_all_pages_render_200(self):
        t = Ticket.objects.filter(is_historical=False).first()
        for url in [
            reverse("dashboard"),
            reverse("ticket_workspace", args=[t.pk]),
            reverse("grouped_outages"),
            reverse("routing_rules"),
            reverse("health_check"),
        ]:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, f"Failed on {url}")

    def test_htmx_filter_and_agent_override(self):
        # HTMX filter
        resp = self.client.get(reverse("dashboard") + "?priority=P1", HTTP_HX_REQUEST="true")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "INC-1001")

        # Agent override via HTMX
        t = Ticket.objects.get(ticket_code="INC-1001")
        old_response_due = t.analysis.response_sla_due
        resp = self.client.post(
            reverse("review_ticket", args=[t.pk]),
            {"decision": "override", "priority": "P2", "assigned_team": "Payments Engineering", "reason": "Mitigated via failover"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'id="ticket-priority-badge" hx-swap-oob="outerHTML"')
        self.assertContains(resp, 'id="routing-sla-card" hx-swap-oob="outerHTML"')
        self.assertContains(resp, "P2 High")
        t.refresh_from_db()
        self.assertEqual(t.status, "Overridden")
        self.assertEqual(t.analysis.computed_priority, "P2")
        self.assertNotEqual(t.analysis.response_sla_due, old_response_due)
        self.assertTrue(t.activities.filter(action="OVERRIDDEN").exists())

    def test_workspace_renders_ai_fields_and_sla_dates(self):
        t = Ticket.objects.get(ticket_code="INC-1001")
        resp = self.client.get(reverse("ticket_workspace", args=[t.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, t.analysis.ai_urgency)
        self.assertContains(resp, t.analysis.ai_impact)
        self.assertContains(resp, "UTC")
        self.assertContains(resp, "INC-1002")

    def test_rules_page_renders_sla_labels(self):
        resp = self.client.get(reverse("routing_rules"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "15 mins")
        self.assertContains(resp, "2 hours")
        self.assertContains(resp, "72 hours")

    def test_sidebar_pending_review_count_matches_filter(self):
        resp = self.client.get(reverse("dashboard"))
        self.assertEqual(resp.status_code, 200)
        sidebar = resp.context["sidebar"]
        exact_pending = Ticket.objects.filter(is_historical=False, status="Pending Review").count()
        exact_clarify = Ticket.objects.filter(is_historical=False, status="Needs Clarification").count()
        self.assertEqual(sidebar["pending_review"], exact_pending)
        self.assertEqual(sidebar["needs_info_count"], exact_clarify)
        self.assertEqual(sidebar["awaiting_action"], exact_pending + exact_clarify)

    def test_default_ai_model_is_gemini_3_5_flash_lite(self):
        self.assertEqual(TicketAnalysis._meta.get_field("ai_source").default, "gemini-3.5-flash-lite")

    def test_auto_submit_demo_scenario_and_clarification_retriage(self):
        # 1-click auto-submit vague demo scenario
        resp = self.client.post(reverse("run_demo_scenario", args=["vague"]))
        self.assertEqual(resp.status_code, 302)
        new_ticket = Ticket.objects.filter(is_historical=False).order_by("-pk").first()
        self.assertEqual(new_ticket.status, "Needs Clarification")
        old_conf = new_ticket.analysis.confidence_score

        # Simulate reporter reply -> live re-triage upgrades confidence & priority
        resp = self.client.post(
            reverse("clarify_ticket", args=[new_ticket.pk]),
            {
                "reply": (
                    "It is the Payment Gateway checkout page. All customers are seeing HTTP 504 "
                    "Gateway Timeout errors on card payments since 10:15 AM."
                )
            },
        )
        self.assertEqual(resp.status_code, 302)
        new_ticket.refresh_from_db()
        self.assertGreater(new_ticket.analysis.confidence_score, old_conf)
        self.assertEqual(new_ticket.analysis.computed_priority, "P1")
        self.assertTrue(new_ticket.activities.filter(action="AI_REANALYZED").exists())

    def test_bulk_outage_action_and_rule_simulator(self):
        t1 = Ticket.objects.get(ticket_code="INC-1001")
        t2 = Ticket.objects.get(ticket_code="INC-1002")
        resp = self.client.post(
            reverse("bulk_outage_action"),
            {"action": "approve", "ticket_ids": [t1.pk, t2.pk]},
        )
        self.assertEqual(resp.status_code, 302)
        t1.refresh_from_db()
        t2.refresh_from_db()
        self.assertEqual(t1.status, "Approved")
        self.assertEqual(t2.status, "Approved")

        svc = ServiceCatalog.objects.get(name="Payment Gateway")
        sim_resp = self.client.get(
            reverse("simulate_rule"),
            {"service_id": svc.pk, "impact": "Organization", "urgency": "High"},
        )
        self.assertEqual(sim_resp.status_code, 200)
        self.assertContains(sim_resp, "R1")
        self.assertContains(sim_resp, "15 mins")

    def test_reset_demo_data(self):
        Ticket.objects.filter(is_historical=False).delete()
        self.assertEqual(Ticket.objects.filter(is_historical=False).count(), 0)
        resp = self.client.post(reverse("reset_demo_data"))
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(Ticket.objects.filter(is_historical=False).count(), 6)
