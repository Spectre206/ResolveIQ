"""
Gemini AI Ticket Analyzer & Embedding Client (using official google-genai SDK).

Uses `gemini-helium` via the Interactions API for structured JSON extraction and
`gemini-embedding-001` for semantic embeddings. Falls back gracefully to a
built-in heuristic analyzer when GEMINI_API_KEY is unset or unavailable.
"""
import json
import logging
import re
from django.conf import settings

logger = logging.getLogger(__name__)

ANALYSIS_SCHEMA = {
    "type": "object",
    "properties": {
        "category": {"type": "string"},
        "affected_service": {"type": "string"},
        "urgency": {"type": "string", "enum": ["Low", "Medium", "High"]},
        "impact": {"type": "string", "enum": ["Single User", "Department", "Organization"]},
        "confidence_score": {"type": "integer"},
        "summary": {"type": "string"},
        "evidence_quotes": {"type": "array", "items": {"type": "string"}},
        "missing_info": {"type": "array", "items": {"type": "string"}},
        "followup_questions": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "category",
        "affected_service",
        "urgency",
        "impact",
        "confidence_score",
        "summary",
        "evidence_quotes",
        "missing_info",
        "followup_questions",
    ],
}


def _heuristic_analyze(title: str, description: str, service_names: list[str]) -> dict:
    """Clean local fallback when GEMINI_API_KEY is not configured."""
    text = f"{title} {description}".lower()
    words = re.findall(r"[a-z0-9]+", text)

    # Detect affected service
    service_keywords = {
        "Payment Gateway": ["payment", "checkout", "504", "card", "stripe", "pay", "webhook", "billing"],
        "SSO / Identity Provider": ["sso", "login", "saml", "mfa", "auth", "sign-on", "sign in", "password", "okta"],
        "Core Database": ["database", "postgres", "postgresql", "db", "replica", "sql", "disk", "wal", "query"],
        "Corporate VPN": ["vpn", "dns", "nxdomain", "wireguard", "tunnel", "remote", "corp.local"],
        "Email & Calendar": ["email", "mailbox", "mail", "calendar", "bounce", "outlook", "invoice"],
        "Reporting Dashboard": ["report", "dashboard", "csv", "pdf", "export", "analytics", "bi"],
    }
    matched_service = "Unidentified"
    best_hits = 0
    for svc in service_names:
        hits = sum(1 for kw in service_keywords.get(svc, []) if kw in text)
        if hits > best_hits:
            best_hits = hits
            matched_service = svc

    cat_map = {
        "Payment Gateway": "API & Performance",
        "SSO / Identity Provider": "Authentication",
        "Core Database": "Database",
        "Corporate VPN": "Network & Connectivity",
        "Email & Calendar": "Messaging & Email",
        "Reporting Dashboard": "Reporting & BI",
    }
    category = cat_map.get(matched_service, "General IT")

    # Detect impact
    if any(k in text for k in ["all employees", "all users", "everyone", "customers", "company-wide", "organization", "400", "production", "checkout"]):
        impact = "Organization"
    elif any(k in text for k in ["team", "department", "several", "multiple", "finance", "engineering", "operations"]):
        impact = "Department"
    else:
        impact = "Single User"

    # Detect urgency
    if any(k in text for k in ["down", "outage", "504", "timeout", "cannot access", "completely", "failing", "critical", "nxdomain", "crash"]):
        urgency = "High"
    elif any(k in text for k in ["slow", "delayed", "lag", "intermittent", "retry", "minutes"]):
        urgency = "Medium"
    else:
        urgency = "Low"

    # Detect vagueness / missing info
    missing = []
    followups = []
    if matched_service == "Unidentified":
        missing.append("Affected application or service name")
        followups.append("Which specific application, system, or website is affected?")
    if len(words) < 18 or not any(k in text for k in ["error", "504", "500", "nxdomain", "timeout", "down", "missing", "expired", "bounce", "crash", "cannot"]):
        missing.append("Specific error message, symptom, or timestamp")
        followups.append("What exact error message or behavior are you seeing, and when did it start?")
    if impact == "Single User" and len(words) < 20:
        missing.append("Scope of affected users")
        followups.append("Are any other colleagues or teams experiencing the same issue?")

    confidence = 90 if not missing else max(38, 82 - len(missing) * 18)

    # Extract 1-2 short evidence quotes from description
    sentences = [s.strip() for s in re.split(r"[.!?]+", description) if len(s.strip()) > 10]
    evidence = sentences[:2] if sentences else [title]

    return {
        "category": category,
        "affected_service": matched_service,
        "urgency": urgency,
        "impact": impact,
        "confidence_score": confidence,
        "summary": title.strip(),
        "evidence_quotes": evidence,
        "missing_info": missing,
        "followup_questions": followups,
        "ai_source": "local-fallback",
    }


def analyze_ticket_with_ai(title: str, description: str, service_names: list[str]) -> dict:
    """Call Gemini (gemini-3.5-flash-lite primary, with automatic model failover and local fallback)."""
    api_key = getattr(settings, "GEMINI_API_KEY", "")
    if not api_key:
        return _heuristic_analyze(title, description, service_names)

    primary = getattr(settings, "GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
    candidate_models = list(dict.fromkeys([primary, "gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-helium"]))

    from google import genai

    client = genai.Client(api_key=api_key, http_options={"timeout": 15000})
    services_list = ", ".join(service_names) if service_names else "General IT"
    system_prompt = (
        "You are ResolveIQ, an IT Helpdesk Assistant that extracts structured facts from "
        "unstructured IT support tickets. Return ONLY valid JSON matching the schema.\n"
        f"Known services: [{services_list}]. If the ticket does not clearly identify a service, "
        "set affected_service to 'Unidentified'.\n"
        "Be honest about uncertainty: if the ticket is vague or lacks key details (affected service, "
        "error message, scope of users), set confidence_score below 65, list specific items in "
        "missing_info, and write 2-3 concise followup_questions. Extract exact short phrases from "
        "the ticket text into evidence_quotes."
    )
    user_input = f"Ticket Title: {title}\nTicket Description: {description}"

    last_exc = None
    for model_name in candidate_models:
        try:
            interaction = client.interactions.create(
                model=model_name,
                system_instruction=system_prompt,
                input=user_input,
                response_format=ANALYSIS_SCHEMA,
                store=False,
                timeout=15.0,
            )
            raw_text = (getattr(interaction, "output_text", None) or "").strip()
            if not raw_text and getattr(interaction, "outputs", None):
                for out in reversed(interaction.outputs):
                    if getattr(out, "text", None):
                        raw_text = out.text.strip()
                        break
            if raw_text.startswith("```"):
                raw_text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text, flags=re.S)
            data = json.loads(raw_text)
            data["ai_source"] = model_name
            data["confidence_score"] = max(0, min(100, int(data.get("confidence_score", 75))))
            return data
        except Exception as exc:
            last_exc = exc
            logger.warning("Gemini model '%s' failed, trying next model: %s", model_name, exc)

    logger.warning("All Gemini models failed, falling back to local analyzer: %s", last_exc)
    fallback = _heuristic_analyze(title, description, service_names)
    fallback["ai_source"] = "local-fallback (API error)"
    return fallback


def generate_embedding(text: str) -> list[float]:
    """Generate a semantic embedding vector via gemini-embedding-001 (empty list if no API key)."""
    api_key = getattr(settings, "GEMINI_API_KEY", "")
    if not api_key:
        return []

    try:
        from google import genai

        client = genai.Client(api_key=api_key, http_options={"timeout": 8000})
        resp = client.models.embed_content(
            model=getattr(settings, "GEMINI_EMBEDDING_MODEL", "gemini-embedding-001"),
            contents=text,
        )
        if resp and getattr(resp, "embeddings", None):
            return list(resp.embeddings[0].values)
    except Exception as exc:
        logger.warning("Gemini embedding failed (using lexical similarity): %s", exc)
    return []
