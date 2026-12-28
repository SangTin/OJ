'use strict';

(() => {
    const display = document.getElementById('room-code');
    const progress = display.nextElementSibling;
    let timer, request;

    function tick(end) {
        progress.value = Math.max(0, end - performance.now());
        if (!progress.value) return refresh();
        timer = setTimeout(() => tick(end), Math.min(100, progress.value));
    }

    async function refresh() {
        clearTimeout(timer);
        request?.abort();
        display.textContent = '—';
        if (document.hidden) return;
        request = new AbortController();
        try {
            const response = await fetch(display.dataset.url, {signal: request.signal, cache: 'no-store'});
            if (!response.ok) throw new Error();
            const {code, remaining_ms} = await response.json();
            display.textContent = code.slice(0, 3) + ' ' + code.slice(3);
            tick(performance.now() + remaining_ms);
        } catch (error) {
            if (error.name !== 'AbortError') timer = setTimeout(refresh, 2000);
        }
    }

    document.addEventListener('visibilitychange', refresh);
    refresh();
})();
