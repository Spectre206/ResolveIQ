"""
Explicit Routing & SLA Rules Engine (pure Python, separate from AI).

Priority is determined strictly by:
  1. Service Criticality (Critical / High / Standard)
  2. Business Impact     (Organization / Department / Single User)
  3. Urgency             (High / Medium / Low)
"""
from datetime import timedelta
from django.utils import timezone

SLA_TARGETS = {
    "P1": {"label": "Critical", "response_mins": 15,   "resolution_hours": 2,  "response_label": "15 mins",  "resolution_label": "2 hours"},
    "P2": {"label": "High",     "response_mins": 60,   "resolution_hours": 8,  "response_label": "1 hour",   "resolution_label": "8 hours"},
    "P3": {"label": "Medium",   "response_mins": 240,  "resolution_hours": 24, "response_label": "4 hours",  "resolution_label": "24 hours"},
    "P4": {"label": "Low",      "response_mins": 1440, "resolution_hours": 72, "response_label": "24 hours", "resolution_label": "72 hours"},
}

RULE_DEFINITIONS = [
    {
        "id": "R1",
        "priority": "P1",
        "condition": "Organization-wide impact on a Critical service, OR Organization-wide impact with High urgency",
        "chips": [
            ["Critical Service", "Org Impact"],
            ["Org Impact", "High Urgency"],
        ],
    },
    {
        "id": "R2",
        "priority": "P2",
        "condition": "Critical service with High urgency, OR Department-level impact with High urgency, OR Organization-wide impact on non-critical service",
        "chips": [
            ["Critical Service", "High Urgency"],
            ["Dept Impact", "High Urgency"],
            ["Org Impact", "Any Service"],
        ],
    },
    {
        "id": "R3",
        "priority": "P3",
        "condition": "Medium urgency or Department-level impact (not matching P1/P2), OR High urgency affecting a single user on a Standard service",
        "chips": [
            ["Medium Urgency", "Standard/High"],
            ["Single User", "High Urgency"],
        ],
    },
    {
        "id": "R4",
        "priority": "P4",
        "condition": "Single-user impact with Low urgency on a Standard or High service",
        "chips": [
            ["Single User", "Low Urgency"],
        ],
    },
]


def evaluate_routing_and_sla(
    service_name: str,
    service_criticality: str,
    owning_team: str,
    impact: str,
    urgency: str,
    needs_clarification: bool = False,
    now=None,
) -> dict:
    """Compute Priority (P1-P4), SLA deadlines, assigned team, and a clear explanation."""
    now = now or timezone.now()
    crit = (service_criticality or "Standard").strip()
    imp = (impact or "Single User").strip()
    urg = (urgency or "Medium").strip()
    team = owning_team or "Service Desk L1"

    if (imp == "Organization" and crit == "Critical") or (imp == "Organization" and urg == "High"):
        priority, rule_id = "P1", "R1"
    elif (crit == "Critical" and urg == "High") or (imp == "Department" and urg == "High") or (imp == "Organization"):
        priority, rule_id = "P2", "R2"
    elif urg == "Low" and imp == "Single User" and crit != "Critical":
        priority, rule_id = "P4", "R4"
    else:
        priority, rule_id = "P3", "R3"

    # If ticket is too vague to identify service/impact, cap auto-priority at P3 until clarified
    clarification_note = ""
    if needs_clarification and priority in ("P1", "P2") and crit == "Standard":
        priority, rule_id = "P3", "R3-CLARIFY"
        clarification_note = " Held at P3 pending follow-up clarification."

    sla = SLA_TARGETS[priority]
    resp_due = now + timedelta(minutes=sla["response_mins"])
    res_due = now + timedelta(hours=sla["resolution_hours"])

    explanation = (
        f"Rule {rule_id}: Service '{service_name or 'Unidentified'}' ({crit}) + "
        f"Impact '{imp}' + Urgency '{urg}' -> {priority} ({sla['label']}). "
        f"SLA: {sla['response_mins']} min response / {sla['resolution_hours']} hr resolution. "
        f"Routed to {team}.{clarification_note}"
    )

    return {
        "priority": priority,
        "rule_id": rule_id,
        "assigned_team": team,
        "response_sla_due": resp_due,
        "resolution_sla_due": res_due,
        "rule_explanation": explanation,
    }
