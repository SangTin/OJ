from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.utils.translation import gettext as _
from django.views import View
from django.views.generic import ListView

from judge.models import Notification
from judge.notification_actions import NotificationActionError, display_title, get_actions, get_handler, \
    serialize_actions
from judge.utils.cache_helper import unread_notification_count_cache_factory
from judge.utils.diggpaginator import DiggPaginator
from judge.utils.proctoring import exam_notifications, unread_count
from judge.utils.views import TitleMixin, paginate_query_context

__all__ = ['NotificationList', 'NotificationAjax', 'NotificationMarkRead', 'NotificationActionView']

STATUS_CHOICES = ('all', 'unread', 'read')


def visible_notifications(request):
    notifications = exam_notifications(request)
    return request.profile.notifications.all() if notifications is None else notifications


class NotificationMixin(LoginRequiredMixin):
    @property
    def status(self):
        status = self.request.GET.get('status', 'all')
        return status if status in STATUS_CHOICES else 'all'

    def base_queryset(self):
        return visible_notifications(self.request).order_by('read', '-priority', '-time')

    def filtered_queryset(self):
        queryset = self.base_queryset()
        if self.status == 'unread':
            queryset = queryset.filter(read=False).order_by('-priority', '-time')
        elif self.status == 'read':
            queryset = queryset.filter(read=True)
        return queryset


class NotificationList(NotificationMixin, TitleMixin, ListView):
    model = Notification
    template_name = 'notification/list.html'
    context_object_name = 'notifications'
    paginate_by = 50
    paginator_class = DiggPaginator

    def get_title(self):
        return _('Notifications')

    def get_queryset(self):
        return self.filtered_queryset()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['status'] = self.status
        context['actions'] = {n.id: get_actions(n, self.request) for n in context['notifications'] if n.kind}
        for notification in context['notifications']:
            notification.title = display_title(notification)
        context.update(paginate_query_context(self.request))
        return context


class NotificationAjax(NotificationMixin, View):
    """Recent notifications for the navbar dropdown."""

    def get(self, request, *args, **kwargs):
        notifications = list(self.filtered_queryset()[:10])
        data = [{
            'id': n.id,
            'title': display_title(n),
            'body': n.body,
            'url': n.url,
            'read': n.read,
            'time': n.time.isoformat(),
            'actions': serialize_actions(n, request),
        } for n in notifications]
        return JsonResponse({
            'notifications': data,
            'unread_count': unread_count(request),
        })


class NotificationMarkRead(LoginRequiredMixin, View):
    """Mark a single notification read/unread, or all of them read."""

    def post(self, request, *args, **kwargs):
        profile = request.profile
        queryset = visible_notifications(request)
        if request.POST.get('all') == '1':
            queryset.filter(read=False).update(read=True)
        else:
            try:
                notification_id = int(request.POST.get('id'))
            except (TypeError, ValueError):
                return JsonResponse({'error': 'invalid id'}, status=400)
            read = request.POST.get('read', '1') == '1'
            queryset.filter(id=notification_id).update(read=read)
        unread_notification_count_cache_factory(profile.id).delete_cache()
        return JsonResponse({'unread_count': unread_count(request)})


class NotificationActionView(LoginRequiredMixin, View):
    """Perform a quick action on one of the user's notifications, then mark it read."""

    def post(self, request, *args, **kwargs):
        profile = request.profile
        notification = get_object_or_404(visible_notifications(request), id=request.POST.get('id'))
        handler = get_handler(notification.kind)
        action = request.POST.get('action')
        if handler is None or action not in {a.name for a in handler.get_actions(notification, request)}:
            return JsonResponse({'error': _('This action is no longer available.')}, status=400)
        try:
            message = handler.perform(notification, action, request)
        except NotificationActionError as e:
            return JsonResponse({'error': str(e)}, status=400)
        Notification.objects.filter(id=notification.id).update(read=True)
        unread_notification_count_cache_factory(profile.id).delete_cache()
        return JsonResponse({'message': message, 'unread_count': unread_count(request)})
