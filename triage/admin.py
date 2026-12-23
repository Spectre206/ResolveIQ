from django.contrib import admin
from .models import ActivityEntry, RelatedTicket, ServiceCatalog, Ticket, TicketAnalysis

admin.site.register(ServiceCatalog)
admin.site.register(Ticket)
admin.site.register(TicketAnalysis)
admin.site.register(RelatedTicket)
admin.site.register(ActivityEntry)
