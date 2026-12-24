from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.utils import timezone

from judge.models import ProctorDraft, ProctorEvent, ProctorOps, ProctorSession

__all__ = ('delete_old_proctoring_data',)

BATCH_SIZE = 1000


def _batches(queryset):
    keys = queryset.order_by('pk').values_list('pk', flat=True)
    last_pk = 0
    while True:
        # Materialize the keys because MySQL disallows LIMIT in an IN subquery.
        ids = list(keys.filter(pk__gt=last_pk)[:BATCH_SIZE])
        if not ids:
            break
        yield queryset.model.objects.filter(pk__in=ids)
        last_pk = ids[-1]


@shared_task
def delete_old_proctoring_data():
    cutoff = timezone.now() - timedelta(days=settings.PROCTOR_RETENTION_DAYS)
    sessions = ProctorSession.objects.filter(participation__contest__end_time__lt=cutoff)
    # Delete operations first so cascading from a draft cannot bypass the batch size.
    for rows in (ProctorOps.objects.filter(draft__session__in=sessions),
                 ProctorDraft.objects.filter(session__in=sessions),
                 ProctorEvent.objects.filter(session__in=sessions)):
        for batch in _batches(rows):
            batch.delete()

    for batch in _batches(sessions.exclude(ip=None, user_agent='')):
        batch.update(ip=None, user_agent='')
