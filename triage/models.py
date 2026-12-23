from django.db import models
from django.utils import timezone


class ServiceCatalog(models.Model):
    CRITICALITY_CHOICES = [
        ("Critical", "Critical (Tier 1)"),
        ("High", "High (Tier 2)"),
        ("Standard", "Standard (Tier 3)"),
    ]

    name = models.CharField(max_length=100, unique=True)
    criticality = models.CharField(max_length=20, choices=CRITICALITY_CHOICES, default="Standard")
    owning_team = models.CharField(max_length=100)
    description = models.TextField(blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return f"{self.name} ({self.criticality})"


class Ticket(models.Model):
    STATUS_CHOICES = [
        ("Pending Review", "Pending Review"),
        ("Approved", "Approved"),
        ("Overridden", "Overridden"),
        ("Needs Clarification", "Needs Clarification"),
        ("Resolved", "Resolved"),
    ]

    ticket_code = models.CharField(max_length=20, unique=True, blank=True)
    title = models.CharField(max_length=200)
    description = models.TextField()
    reporter = models.CharField(max_length=120, default="Support Portal User")
    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default="Pending Review")
    is_historical = models.BooleanField(default=False)
    resolution_summary = models.TextField(blank=True)
    embedding = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        is_new = self.pk is None
        super().save(*args, **kwargs)
        if is_new and not self.ticket_code:
            self.ticket_code = f"INC-{1000 + self.pk}"
            Ticket.objects.filter(pk=self.pk).update(ticket_code=self.ticket_code)

    def __str__(self):
        return f"{self.ticket_code}: {self.title}"


class TicketAnalysis(models.Model):
    PRIORITY_CHOICES = [
        ("P1", "P1 - Critical"),
        ("P2", "P2 - High"),
        ("P3", "P3 - Medium"),
        ("P4", "P4 - Low"),
    ]

    ticket = models.OneToOneField(Ticket, on_delete=models.CASCADE, related_name="analysis")
    # AI-extracted fields
    category = models.CharField(max_length=100, default="General IT")
    affected_service = models.ForeignKey(
        ServiceCatalog, on_delete=models.SET_NULL, null=True, blank=True, related_name="analyses"
    )
    ai_urgency = models.CharField(max_length=20, default="Medium")       # Low / Medium / High
    ai_impact = models.CharField(max_length=30, default="Single User")   # Single User / Department / Organization
    confidence_score = models.IntegerField(default=80)                   # 0 - 100
    evidence_quotes = models.JSONField(default=list, blank=True)
    missing_info = models.JSONField(default=list, blank=True)
    followup_questions = models.JSONField(default=list, blank=True)
    needs_clarification = models.BooleanField(default=False)
    ai_summary = models.TextField(blank=True)
    ai_source = models.CharField(max_length=40, default="gemini-2.5-flash")

    # Routing & SLA Rules output (separate from AI)
    computed_priority = models.CharField(max_length=5, choices=PRIORITY_CHOICES, default="P3")
    assigned_team = models.CharField(max_length=100, default="Service Desk L1")
    rule_id = models.CharField(max_length=20, default="R3")
    rule_explanation = models.TextField(blank=True)
    response_sla_due = models.DateTimeField(null=True, blank=True)
    resolution_sla_due = models.DateTimeField(null=True, blank=True)
    analyzed_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.ticket.ticket_code} -> {self.computed_priority} ({self.assigned_team})"


class RelatedTicket(models.Model):
    RELATION_CHOICES = [
        ("related_open", "Related Open Ticket / Potential Duplicate"),
        ("past_fix", "Matching Past Resolved Fix"),
    ]

    source_ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="related_links")
    target_ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="linked_from")
    similarity_score = models.FloatField()  # 0.0 - 1.0
    relation_type = models.CharField(max_length=20, choices=RELATION_CHOICES)

    class Meta:
        ordering = ["-similarity_score"]
        unique_together = ("source_ticket", "target_ticket", "relation_type")

    @property
    def similarity_pct(self):
        return int(round(self.similarity_score * 100))

    def __str__(self):
        return f"{self.source_ticket.ticket_code} ~ {self.target_ticket.ticket_code} ({self.similarity_pct}%)"


class ActivityEntry(models.Model):
    ACTION_CHOICES = [
        ("AI_ANALYZED", "AI Analysis & Routing Completed"),
        ("APPROVED", "Agent Approved Recommendation"),
        ("OVERRIDDEN", "Agent Overrode Priority / Team"),
        ("CLARIFICATION_REQUESTED", "Agent Requested Follow-Up Info"),
        ("RESOLVED", "Ticket Marked Resolved"),
    ]

    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="activities")
    actor = models.CharField(max_length=100, default="ResolveIQ Assistant")
    action = models.CharField(max_length=40, choices=ACTION_CHOICES)
    previous_values = models.JSONField(default=dict, blank=True)
    new_values = models.JSONField(default=dict, blank=True)
    reason = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.ticket.ticket_code} | {self.action} by {self.actor}"
