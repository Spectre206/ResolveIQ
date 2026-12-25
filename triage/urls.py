from django.urls import path
from . import views

urlpatterns = [
    path("health/", views.health_check, name="health_check"),
    path("", views.dashboard, name="dashboard"),
    path("tickets/submit/", views.submit_ticket, name="submit_ticket"),
    path("tickets/demo/<str:key>/", views.run_demo_scenario, name="run_demo_scenario"),
    path("tickets/<int:pk>/", views.ticket_workspace, name="ticket_workspace"),
    path("tickets/<int:pk>/review/", views.review_ticket, name="review_ticket"),
    path("tickets/<int:pk>/clarify/", views.clarify_ticket, name="clarify_ticket"),
    path("outages/", views.grouped_outages, name="grouped_outages"),
    path("outages/bulk/", views.bulk_outage_action, name="bulk_outage_action"),
    path("rules/", views.routing_rules_view, name="routing_rules"),
    path("rules/simulate/", views.simulate_rule, name="simulate_rule"),
    path("demo/reset/", views.reset_demo_data, name="reset_demo_data"),
]
