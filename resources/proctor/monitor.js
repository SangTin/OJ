(() => {
    'use strict';
    const get = id => document.getElementById(id);
    const msg = JSON.parse(get('monitor-messages').textContent);
    const table = get('monitor-table');
    const body = table.tBodies[0];
    const panel = get('monitor-settings');
    const individual = get('individual-settings');
    const selects = [...individual.querySelectorAll('select')];
    const headers = [...table.querySelectorAll('[data-key]')];
    const keys = headers.map(button => button.dataset.key);
    const all = get('select-visible');
    const selected = new Set();
    const elements = new Map();
    const collator = new Intl.Collator(undefined, {numeric: true, sensitivity: 'base'});
    let data = JSON.parse(get('monitor-data').textContent);
    let visible = [], sort = 'status', direction = 1, message = '';

    function elapsed(value) {
        const seconds = Math.floor(value);
        return Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0');
    }

    function display(row, key) {
        const item = row[key];
        if (key === 'name') return row.name === row.username ? row.name : row.name + ' (' + row.username + ')';
        if (key === 'status') return msg.statuses[item] + (row.since ? ' ' + msg.since.replace('{value}', row.since) : '');
        if (key === 'overrides') {
            const names = Object.keys(item).map(name => msg.features[name]);
            return names.length ? msg.own + ' · ' + names.join(', ') : '—';
        }
        if (typeof item !== 'object') return String(item || '—');
        const value = key === 'leave_seconds' ? elapsed(item.value) : String(item.value);
        if (!item.enabled) return msg.off + (item.value ? ' (' + value + ')' : '');
        return value + (item.off ? ' (' + msg.duration.replace('{value}', elapsed(item.off)) + ')' : '');
    }

    function compare(a, b) {
        const rank = row => ({away: 0, offline: 1}[row.status] ?? 2);
        if (sort === 'status') return direction * (rank(a) - rank(b)) || collator.compare(a.username, b.username);
        if (typeof a[sort].value === 'number') return direction * (a[sort].value - b[sort].value);
        return direction * collator.compare(display(a, sort), display(b, sort)) || a.id - b.id;
    }

    function create(row) {
        const tr = body.insertRow();
        const box = document.createElement('input');
        box.type = 'checkbox';
        box.onchange = () => {
            if (box.checked) selected.add(row.id);
            else selected.delete(row.id);
            selection(true);
        };
        tr.insertCell().append(box);
        keys.forEach(() => tr.insertCell());
        const link = document.createElement('a');
        tr.cells[1].append(link);
        elements.set(row.id, {tr, box, link});
        return elements.get(row.id);
    }

    function update(row, index) {
        const {tr, box, link} = elements.get(row.id) || create(row);
        box.setAttribute('aria-label', row.username);
        box.checked = selected.has(row.id);
        link.href = row.detail;
        keys.forEach((key, i) => {
            const cell = key === 'name' ? link : tr.cells[i + 1];
            const text = display(row, key);
            if (cell.textContent !== text) cell.textContent = text;
        });
        if (tr !== body.rows[index]) body.insertBefore(tr, body.rows[index]);
        const query = get('monitor-search').value.trim().toLowerCase();
        const status = get('monitor-filter').value;
        tr.hidden = (status && status !== row.status) ||
            ![row.name, row.username, row.ip].some(value => value.toLowerCase().includes(query));
        if (!tr.hidden) visible.push(row.id);
    }

    function selection(reset) {
        const count = visible.filter(id => selected.has(id)).length;
        all.checked = count > 0 && count === visible.length;
        all.indeterminate = count > 0 && !all.checked;
        individual.hidden = !selected.size;
        if (reset) {
            const single = selected.size === 1 && data.rows.find(row => selected.has(row.id));
            for (const input of selects) input.value = single ? String(single.overrides[input.name] ?? null) : '';
            get('reason').value = '';
        }
        const summary = [msg.summary.replace('{value}', visible.length), msg.selected.replace('{value}', selected.size), message];
        const text = summary.filter(Boolean).join(' · ');
        if (get('monitor-summary').textContent !== text) get('monitor-summary').textContent = text;
    }

    function render(reset = false) {
        const focus = document.activeElement;
        const ids = new Set(data.rows.map(row => row.id));
        for (const [id, item] of elements) {
            if (ids.has(id)) continue;
            item.tr.remove();
            elements.delete(id);
            if (selected.delete(id)) reset = true;
        }
        visible = [];
        data.rows.sort(compare).forEach(update);
        if (focus.isConnected && focus !== document.activeElement) focus.focus({preventScroll: true});
        for (const input of panel.querySelectorAll('[type=checkbox]')) input.checked = data.features[input.name];
        const count = data.rows.filter(row => Object.keys(row.overrides).length).length;
        get('individual-count').hidden = !count;
        get('individual-count').firstChild.textContent = count;
        selection(reset);
    }

    let busy = false, timer;
    const queue = [];
    async function refresh() {
        clearTimeout(timer);
        if (busy || (document.hidden && !queue.length)) return;
        busy = true;
        const payload = queue.shift();
        const options = payload ? {
            method: 'POST', body: JSON.stringify(payload),
            headers: {'Content-Type': 'application/json', 'X-CSRFToken': panel.querySelector('[name=csrfmiddlewaretoken]').value},
        } : {};
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), payload ? 60000 : 15000);
        options.signal = controller.signal;
        try {
            const response = await fetch((payload ? panel : table).dataset.url, options);
            if (!response.ok) throw Error();
            data = await response.json();
            message = payload ? msg.saved : '';
        } catch {
            message = payload ? msg.failed : msg.lost;
        }
        clearTimeout(timeout);
        busy = false;
        if (queue.length) return refresh();
        render(Boolean(payload && payload.participations && message === msg.saved));
        timer = setTimeout(refresh, 5000);
    }

    function save(payload) {
        queue.push(payload);
        refresh();
    }

    panel.onchange = event => save({features: {[event.target.name]: event.target.checked}});
    get('save-settings').onclick = () => {
        const features = {};
        for (const input of selects) if (input.value) features[input.name] = JSON.parse(input.value);
        if (Object.keys(features).length) save({participations: [...selected], features, reason: get('reason').value});
    };
    get('disable-monitor').onclick = () => save({
        participations: [...selected], features: {enabled: false}, reason: get('reason').value,
    });
    get('clear-settings').onclick = () => save({participations: [...selected], clear: true});
    all.onchange = () => {
        for (const id of visible) {
            if (all.checked) selected.add(id);
            else selected.delete(id);
            elements.get(id).box.checked = all.checked;
        }
        selection(true);
    };
    function sortHeaders() {
        for (const button of headers) {
            const order = direction === 1 ? 'ascending' : 'descending';
            button.parentElement.setAttribute('aria-sort', sort === button.dataset.key ? order : 'none');
        }
    }
    for (const button of headers) button.onclick = event => {
        event.preventDefault();
        direction = sort === button.dataset.key ? -direction : 1;
        sort = button.dataset.key;
        sortHeaders();
        render();
    };
    get('monitor-search').oninput = get('monitor-filter').onchange = () => render();
    document.addEventListener('visibilitychange', refresh);
    sortHeaders();
    render();
    timer = setTimeout(refresh, 5000);
})();
