from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from triage.models import ActivityEntry, RelatedTicket, ServiceCatalog, Ticket, TicketAnalysis
from triage.services.routing_rules import evaluate_routing_and_sla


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
