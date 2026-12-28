from functools import partial

from django.conf import settings
from django.contrib.auth.context_processors import PermWrapper
from django.contrib.sites.shortcuts import get_current_site
from django.utils import timezone
from django.utils.functional import SimpleLazyObject, new_method_proxy

from judge import event_poster as event
from judge.utils.caniuse import CanIUse, SUPPORT
from judge.utils.proctoring import exam_notifications
from .models import NavigationBar, Profile


class FixedSimpleLazyObject(SimpleLazyObject):
    if not hasattr(SimpleLazyObject, '__iter__'):
        __iter__ = new_method_proxy(iter)


def get_resource(request):
    use_https = settings.DMOJ_SSL
    if use_https == 1:
        scheme = 'https' if request.is_secure() else 'http'
    elif use_https > 1:
        scheme = 'https'
    else:
        scheme = 'http'
    return {
        'INLINE_JQUERY': settings.INLINE_JQUERY,
        'INLINE_FONTAWESOME': settings.INLINE_FONTAWESOME,
        'JQUERY_JS': settings.JQUERY_JS,
        'FONTAWESOME_CSS': settings.FONTAWESOME_CSS,
        'DMOJ_SCHEME': scheme,
        'DMOJ_CANONICAL': settings.DMOJ_CANONICAL,
        'DMOJ_SELECT2_THEME': settings.DMOJ_SELECT2_THEME,
    }


def get_profile(request):
    if request.user.is_authenticated:
        return Profile.objects.get_or_create(user=request.user)[0]
    return None


def comet_location(request):
    if request.is_secure():
        websocket = getattr(settings, 'EVENT_DAEMON_GET_SSL', settings.EVENT_DAEMON_GET)
        poll = getattr(settings, 'EVENT_DAEMON_POLL_SSL', settings.EVENT_DAEMON_POLL)
    else:
        websocket = settings.EVENT_DAEMON_GET
        poll = settings.EVENT_DAEMON_POLL
    return {'EVENT_DAEMON_LOCATION': websocket,
            'EVENT_DAEMON_POLL_LOCATION': poll,
            'EVENT_LAST_MSG': event.last()}


def __nav_tab(path):
    result = list(NavigationBar.objects.extra(where=['%s REGEXP BINARY regex'], params=[path])[:1])
    return result[0].get_ancestors(include_self=True).values_list('key', flat=True) if result else []


def is_christmas(request):
    # Nothing should distract users from a contest.
    today = timezone.localdate()
    return today.month == 12 and 20 <= today.day <= 31 and not getattr(request, 'participation', None)


def general_info(request):
    path = request.get_full_path()
    info = {
        'nav_tab': FixedSimpleLazyObject(partial(__nav_tab, request.path)),
        'nav_bar': NavigationBar.objects.all(),
        'LOGIN_RETURN_PATH': '' if path.startswith('/accounts/') else path,
        'REGISTRATION_OPEN': settings.REGISTRATION_OPEN,
        'perms': PermWrapper(request.user),
        'HAS_WEBAUTHN': bool(settings.WEBAUTHN_RP_ID),
        'christmas': is_christmas(request),
    }
    if hasattr(request.user, 'profile'):
        info['NOTIFICATION_SECRET'] = request.profile.notification_secret
        notifications = exam_notifications(request)
        if notifications is None:
            info['UNREAD_NOTIFICATION_COUNT'] = request.profile.unread_notification_count
        else:
            info['quiet_exam'] = request.participation.proctor_session.pk
            info['UNREAD_NOTIFICATION_COUNT'] = notifications.filter(read=False).count()
    return info


def site(request):
    return {'site': get_current_site(request)}


def misc_config(request):
    return {'misc_config': request.misc_config}


def site_name(request):
    return {'SITE_NAME': settings.SITE_NAME,
            'SITE_LONG_NAME': settings.SITE_LONG_NAME,
            'SITE_ADMIN_EMAIL': settings.SITE_ADMIN_EMAIL}


def site_theme(request):
    # Middleware populating `profile` may not have loaded at this point if we're called from an error context.
    if hasattr(request.user, 'profile'):
        site_theme = request.profile.site_theme
    else:
        site_theme = request.COOKIES.get(settings.SITE_THEME_COOKIE_NAME, 'auto')
        if site_theme not in settings.DMOJ_THEME_CSS and site_theme != 'auto':
            site_theme = 'auto'

    is_modern = getattr(request, 'vnoj_ui_version', 'classic') == 'modern'

    if is_modern:
        dark_css = settings.DMOJ_THEME_CSS['dark']
        light_css = settings.DMOJ_THEME_CSS['light']
        preferred_css = settings.DMOJ_THEME_CSS.get(site_theme) if site_theme != 'auto' else None
    else:
        dark_css = 'classic/dark/style.css'
        light_css = 'classic/style.css'
        preferred_css = dark_css if site_theme == 'dark' else light_css if site_theme == 'light' else None

    return {
        'DARK_STYLE_CSS': dark_css,
        'LIGHT_STYLE_CSS': light_css,
        'PREFERRED_STYLE_CSS': preferred_css,
        'SITE_THEME_NAME': site_theme,
        'SITE_THEME_COOKIE_NAME': settings.SITE_THEME_COOKIE_NAME,
        'IS_MODERN_UI': is_modern,
    }


def math_setting(request):
    caniuse = CanIUse(request.headers.get('user-agent', ''))

    # Middleware populating `profile` may not have loaded at this point if we're called from an error context.
    if hasattr(request.user, 'profile'):
        engine = request.profile.math_engine
    else:
        engine = settings.MATHOID_DEFAULT_TYPE
    if engine == 'auto':
        engine = 'mml' if bool(settings.MATHOID_URL) and caniuse.mathml == SUPPORT else 'jax'
    return {'MATH_ENGINE': engine, 'REQUIRE_JAX': engine == 'jax', 'caniuse': caniuse}


def proctoring(request):
    participation = getattr(request, 'participation', None)
    if not participation or not participation.is_proctored:
        return {}

    from django.urls import reverse

    from judge.models import effective_features
    from judge.utils.proctoring import get_active_session

    session = get_active_session(request, participation)
    if not session:
        return dict(ignore_user_script=True, proctor_presence=None)

    match = request.resolver_match
    page = (match.url_name or '') if match else ''
    if match and 'problem' in match.kwargs:
        page += ':' + str(match.kwargs['problem'])
    return dict(ignore_user_script=True, proctor_presence=dict(
        session=session.pk, page=page[:100], end_time=int(participation.end_time.timestamp() * 1000),
        sync_url=reverse('contest_proctor_sync', args=[participation.contest.key]),
        features=effective_features(participation.contest, participation.user),
    ))
