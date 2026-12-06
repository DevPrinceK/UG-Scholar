from django.shortcuts import render
from django.utils.decorators import method_decorator
from django.utils.dateparse import parse_date
from django.views import View

from accounts.models import UserLog
from ug_scholar.library.decorators import AdministratorsOnly
from ug_scholar.library.utils_functions import log_user_action


class LogsView(View):
    '''Renders the logs page'''
    template_name = 'pages/logs.html'
    
    @method_decorator(AdministratorsOnly)
    def get(self, request):
        user = request.user
        created_from_value = request.GET.get("created_from", "").strip()
        created_to_value = request.GET.get("created_to", "").strip()
        created_from = parse_date(created_from_value) if created_from_value else None
        created_to = parse_date(created_to_value) if created_to_value else None

        logs = UserLog.objects.select_related("user")
        filter_error = ""
        if created_from_value and created_from is None:
            filter_error = "Enter a valid start date."
        elif created_to_value and created_to is None:
            filter_error = "Enter a valid end date."
        elif created_from and created_to and created_from > created_to:
            filter_error = "The start date cannot be later than the end date."
        else:
            if created_from:
                logs = logs.filter(created_at__date__gte=created_from)
            if created_to:
                logs = logs.filter(created_at__date__lte=created_to)

        logs = logs.order_by("-created_at", "-pk")
        context = {
           "logs": logs,
           "created_from": created_from_value,
           "created_to": created_to_value,
           "filter_error": filter_error,
        }
        log_user_action(user, "Accessed the logs page")
        return render(request, self.template_name, context)
    
