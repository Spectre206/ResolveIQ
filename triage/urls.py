from django.urls import path
from . import views

urlpatterns = [
    path("health/", views.health_check, name="health_check"),
    path("", views.dashboard, name="dashboard"),
    path("tickets/submit/", views.submit_ticket, name="submit_ticket"),
    path("tickets/<int:pk>/", views.ticket_workspace, name="ticket_workspace"),
    path("tickets/<int:pk>/review/", views.review_ticket, name="review_ticket"),
    path("outages/", views.grouped_outages, name="grouped_outages"),
    path("rules/", views.routing_rules_view, name="routing_rules"),
]
