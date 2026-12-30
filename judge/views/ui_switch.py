from django import forms
from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404
from django.utils.translation import gettext_lazy as _
from django.views import View
from django.views.generic import TemplateView

from judge.models import UISwitch
from judge.utils.ui_switch import GOAL_PERCENT, QUESTION_COOKIE, TRIAL_DAYS, summarize
from judge.utils.views import TitleMixin


class AnswerForm(forms.ModelForm):
    class Meta:
        model = UISwitch
        fields = ['reason', 'note']

    reason = forms.ChoiceField(choices=UISwitch.REASONS)


class UISwitchAnswer(LoginRequiredMixin, View):
    """Stores why somebody went back; a second request may add a note, but nothing is asked again."""
    raise_exception = True

    def post(self, request, pk):
        switch = get_object_or_404(UISwitch, pk=pk, user=request.profile, asked=True)
        if switch.note:
            return JsonResponse({'error': 'answered'}, status=409)
        form = AnswerForm(request.POST, instance=switch)
        if not form.is_valid():
            return JsonResponse({'error': 'invalid'}, status=400)
        form.save()
        response = JsonResponse({'ok': True})
        response.delete_cookie(QUESTION_COOKIE, path='/', samesite='Lax')
        return response


class UISwitchResults(TitleMixin, TemplateView):
    template_name = 'misc_config/ui-switches.html'
    title = _('Trying the modern UI')
    # The numbers cover everybody, the list only the latest accounts.
    list_length = 200

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_superuser:
            raise Http404()
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(summarize(), trial_days=TRIAL_DAYS, goal=GOAL_PERCENT)
        context['hidden_accounts'] = max(0, len(context['accounts']) - self.list_length)
        context['accounts'] = context['accounts'][:self.list_length]
        return context
