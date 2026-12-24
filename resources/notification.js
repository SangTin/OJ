$(function () {
    var cfg = window.notificationConfig;
    if (!cfg) return;

    var CACHE_KEY = cfg.cacheKey;
    var CACHE_TTL = 5 * 60 * 1000; // 5 minutes

    var $nav = $('#notification-nav');
    var $badge = $nav.find('.notification-badge');
    var $items = $nav.find('.notification-items');
    var $empty = $nav.find('.notification-empty');
    var $banner = $('.unread-notification-banner');

    var inRoom = !!document.getElementById('exam-room');
    if (inRoom) $nav.find('.notification-panel-footer').hide();
    if (window.proctorPresence) cfg.syncUnread = function (count, quiet) {
        if (quiet !== !!cfg.quiet) {
            cfg.clearCache();
            var suffix = '_exam_' + window.proctorPresence.config.session;
            CACHE_KEY = cfg.cacheKey = quiet ? cfg.cacheKey + suffix : cfg.cacheKey.slice(0, -suffix.length);
            $items.empty();
            cfg.quiet = quiet;
            cfg.clearCache();
        }
        if (Number($badge.text()) !== count) cfg.clearCache();
        setBadge(count);
    };

    function setBadge(count) {
        count = parseInt(count, 10) || 0;
        $badge.text(count);
        $badge.toggleClass('hidden', count === 0);
        $banner.toggleClass('hidden', cfg.quiet || count === 0);
    }

    function readCache() {
        try {
            var raw = localStorage.getItem(CACHE_KEY);
            if (!raw) return null;
            var cached = JSON.parse(raw);
            if (Date.now() - cached.ts > CACHE_TTL) return null;
            return cached;
        } catch (e) { return null; }
    }

    function writeCache(data) {
        try {
            localStorage.setItem(CACHE_KEY, JSON.stringify({
                ts: Date.now(),
                unread_count: data.unread_count,
                notifications: data.notifications,
            }));
        } catch (e) {}
    }

    // Quick action buttons sent by the server, see judge/notification_actions.py.
    function renderActions(n, $container, onDone) {
        if (inRoom || !n.actions || !n.actions.length) return;
        var $actions = $('<div>').addClass('notification-item-actions').appendTo($container);
        n.actions.forEach(function (action) {
            $('<button>').attr('type', 'button').addClass('notification-action ' + action.style)
                .text(action.label).on('click', function (e) {
                    e.preventDefault();
                    e.stopPropagation();
                    if (action.confirm && !window.confirm(action.confirm)) return;
                    $actions.find('button').prop('disabled', true);
                    $.post(cfg.actionUrl, {id: n.id, action: action.name}).done(onDone).fail(function (xhr) {
                        var error = xhr.responseJSON && xhr.responseJSON.error;
                        $actions.empty().append($('<span>').addClass('notification-action-result').text(error || xhr.statusText));
                        cfg.clearCache();
                    });
                }).appendTo($actions);
        });
    }

    function renderItem(n) {
        var $item = $('<a>').addClass('notification-item unread').attr('href', inRoom ? '#' : n.url || '#')
            .attr('data-id', n.id);
        $('<div>').addClass('notification-item-title').text(n.title).appendTo($item);
        if (n.body) {
            $('<div>').addClass('notification-item-body').text(n.body).appendTo($item);
        }
        if (n.time && window.moment) {
            $('<div>').addClass('notification-item-time').text(moment(n.time).fromNow()).appendTo($item);
        }
        renderActions(n, $item, function (data) {
            $item.find('.notification-item-actions').empty()
                .append($('<span>').addClass('notification-action-result').text(data.message));
            setBadge(data.unread_count);
            cfg.clearCache();
            setTimeout(function () { $item.remove(); }, 2000);
        });
        $item.on('click', function (e) {
            if (inRoom || !n.url) e.preventDefault();
            $.post(cfg.markReadUrl, {id: n.id, read: '1'}, function (data) {
                if (inRoom) $item.removeClass('unread');
                else $item.remove();
                setBadge(data.unread_count);
                cfg.clearCache();
            });
        });
        return $item;
    }

    function renderPanel(data) {
        setBadge(data.unread_count);
        $items.empty();
        if (data.notifications.length === 0) {
            $empty.removeClass('hidden');
        } else {
            $empty.addClass('hidden');
            data.notifications.forEach(function (n) {
                $items.append(renderItem(n));
            });
        }
    }

    function loadPanel() {
        var cached = readCache();
        if (cached) {
            renderPanel(cached);
            return;
        }
        var key = CACHE_KEY;
        $.get(cfg.ajaxUrl, {status: 'unread'}, function (data) {
            if (key !== CACHE_KEY) return;
            writeCache(data);
            renderPanel(data);
        });
    }

    function markAllRead() {
        $.post(cfg.markReadUrl, {all: '1'}, function (data) {
            setBadge(data.unread_count);
            $items.empty();
            $empty.removeClass('hidden');
            cfg.clearCache();
        });
    }

    var $li = $nav.children('li');

    $nav.find('.notification-bell').on('click', function (e) {
        e.preventDefault();
        e.stopPropagation();
        if ($li.hasClass('open')) {
            $li.removeClass('open');
        } else {
            $li.addClass('open');
            loadPanel();
        }
    });

    $(document).on('click.notificationPanel', function () {
        $li.removeClass('open');
    });

    $nav.find('.notification-panel').on('click', function (e) {
        e.stopPropagation();
    });

    $nav.find('.notification-mark-all').on('click', function (e) {
        e.preventDefault();
        e.stopPropagation();
        markAllRead();
    });

    $(document).on('click', '.banner-open-notifications', function (e) {
        e.preventDefault();
        e.stopPropagation();
        $li.addClass('open');
        loadPanel();
    });
});
