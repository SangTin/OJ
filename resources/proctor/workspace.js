'use strict';

const examElement = id => document.getElementById(id);

class ExamRoom {
    constructor() {
        this.modern = examElement('exam-room').classList.contains('modern');
        this.room = JSON.parse(examElement('room-data').textContent);
        this.messages = JSON.parse(examElement('room-messages').textContent);
        this.room.token = document.querySelector('#exam-room [name=csrfmiddlewaretoken]').value;
        this.clock(this.room.now, this.room.end_time);
        this.language = examElement('id_language');
        this.submitButton = examElement('exam-submit');
        this.runButton = examElement('run-code-btn');
        this.tabs = examElement('exam-tabs');
        this.media = matchMedia('(prefers-color-scheme: dark)');
    }

    start() {
        if (!navigator.locks) return this.init();
        navigator.locks.request('proctor:' + this.room.session, {ifAvailable: true}, lock => {
            if (!lock) return this.status('locked');
            this.init();
            return new Promise(() => {});
        });
    }

    init() {
        this.editor = window.ace_source = ace.edit('exam-editor');
        this.editor.setOption('dragEnabled', false);
        this.editor.setFontSize(14);
        this.editor.setPrintMarginColumn(100);
        this.editor.textInput.getElement().setAttribute('aria-label', this.messages.source);
        this.theme();
        this.media.addEventListener('change', () => this.theme());
        this.recorder = new ProctorRecorder(this.room, this.editor, this);
        this.presence = window.proctorPresence;
        if (this.presence.stopped) return this.recorder.stop(this.presence.stopped);
        this.presence.quiet = true;
        this.guard = new ProctorGuard(this.presence, this);
        this.leaves(this.presence.leaveCount ?? this.room.leave_count);
        this.bind();
        this.resize();
        if (this.room.statements_url) {
            this.statements = new ExamStatements(this.room, examElement);
            this.statements.load();
        }
        for (const problem of this.room.problems) this.bindTab(problem);
        const initial = this.room.problems.find(p => p.code === location.hash.slice(1)) || this.room.problems[0];
        if (initial) {
            this.open(initial);
            initial.tab.scrollIntoView({block: 'nearest', inline: 'nearest'});
        }
        this.timer = setInterval(() => this.tick(), 250);
        this.tick();
    }

    theme() {
        if (window.updateAceTheme) return window.updateAceTheme(this.editor);
        const theme = document.body.dataset.theme;
        const dark = theme === 'dark' || (theme === 'auto' && this.media.matches);
        const fallback = dark ? this.room.dark_theme : this.room.light_theme;
        this.editor.setTheme('ace/theme/' + (this.room.ace_theme === 'auto' ? fallback : this.room.ace_theme));
    }

    resize() {
        const top = examElement('navigation').getBoundingClientRect().bottom;
        examElement('exam-room').style.setProperty('--exam-top', Math.max(0, top) + 'px');
        this.editor.resize();
    }

    bind() {
        examElement('exam-review').onclick = () => this.finish(false);
        examElement('exam-confirm').onclick = () => this.finish(true);
        examElement('exam-back').onclick = () => {
            this.review = false;
            this.panes();
            examElement('exam-review').focus();
        };
        // A stray click on the notice must not move the focus or reach the site menu below it.
        examElement('exam-notice').onmousedown = e => e.preventDefault();
        this.panes();
        this.tabs.onkeydown = e => this.navigate(e);
        $(this.language).on('change', () => this.setLanguage(this.current, Number(this.language.value)));
        this.submitButton.onclick = () => this.submit(this.current);
        examElement('exam-reload').onclick = () => location.reload();
        const close = examElement('exam-warning-close');
        close.onmousedown = e => e.preventDefault(); // the editor keeps the focus
        close.onclick = () => {
            this.leaveNotice = '';
            this.question(this.asking);
        };
        // Capture phase: the editor text must be clean before the shared Run handler reads it.
        this.runButton.addEventListener('click', event => {
            if (this.runLocked) return event.stopImmediatePropagation();
            this.current.track.cleanText();
            this.recorder.sync();
        }, true);
        window.addEventListener('resize', () => this.resize());
        window.addEventListener('keydown', e => this.shortcut(e), true);
        for (const event of ['dragover', 'drop']) document.addEventListener(event, e => {
            e.preventDefault();
            e.stopPropagation();
        }, true);
    }

    shortcut(event) {
        const key = event.key.toLowerCase();
        if (!(event.ctrlKey || event.metaKey) || !['s', 'o'].includes(key)) return;
        event.preventDefault();
        event.stopPropagation();
        if (key === 's') this.recorder.sync();
    }

    clock(now, end) {
        this.deadline = performance.now() + end - now;
    }

    tick() {
        const seconds = Math.max(0, Math.ceil((this.deadline - performance.now()) / 1000));
        const parts = [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60];
        examElement('exam-time').textContent = parts.map(n => String(n).padStart(2, '0')).join(':');
        if (!seconds) {
            clearInterval(this.timer);
            this.editor.setReadOnly(true);
            this.recorder.stop('ended');
        } else if ([1, 5].includes(seconds) && this.finalSync !== seconds) {
            this.finalSync = seconds;
            this.recorder.sync();
        }
        this.remind(seconds);
    }

    remind(seconds) {
        const stage = !seconds || seconds > 300 ? 0 : seconds > 60 ? 5 : 1;
        if (stage === this.stage) return;
        this.stage = stage;
        if (this.modern) examElement('exam-time').classList.toggle('low', !!stage);
        const minutes = Math.ceil(seconds / 60);
        const text = stage === 1 ? this.messages.lastMinute : this.messages.minutes.replace('{count}', minutes);
        this.notice(stage && !this.recorder.stopped ? text : '');
    }

    // The last-minute notice stays until the end, the earlier one goes away by itself.
    async notice(text) {
        clearTimeout(this.noticeTimer);
        this.noticeText = text;
        const element = examElement('exam-notice');
        element.textContent = text;
        element.hidden = !text;
        if (!text) return;
        if (this.stage !== 1) this.noticeTimer = setTimeout(() => this.notice(''), 30000);
        const rows = await this.recorder.sync() && (await this.finishRequest(false)).rows;
        if (!rows || this.noticeText !== text || this.recorder.stopped) return;
        const labels = rows.filter(row => row.unsubmitted).map(row => row.label).join(', ');
        element.textContent = labels ? text + ' ' + this.messages.unsubmittedIn.replace('{problems}', labels) : text;
    }

    status(key) {
        const element = examElement('exam-status');
        if (element.textContent !== this.messages[key]) element.textContent = this.messages[key];
    }

    features(features) {
        this.guard.apply(features);
    }

    leaves(count) {
        const leaves = examElement('exam-leaves');
        leaves.hidden = !count;
        leaves.textContent = this.messages.leaves.replace('{count}', count);
        if (count > this.leaveCount) {
            this.leaveNotice = this.messages.left.replace('{count}', count);
            this.question(this.asking);
        }
        this.leaveCount = count;
    }

    question(asking) {
        this.asking = asking;
        const passing = asking ? this.messages.idle : this.warning;
        const text = passing || this.leaveNotice || '';
        examElement('exam-warning').hidden = !text;
        examElement('exam-warning-close').hidden = !!passing;
        const element = examElement('exam-warning-text');
        if (element.textContent !== text) element.textContent = text;
    }

    warn(text) {
        clearTimeout(this.warningTimer);
        this.warning = text;
        if (text) this.warningTimer = setTimeout(() => this.warn(''), 5000);
        this.question(this.asking);
    }

    panes(gated = this.gated) {
        this.gated = gated;
        examElement('exam-end').hidden = !this.ended;
        examElement('exam-gate').hidden = !gated || !!this.ended;
        const panes = examElement('exam-panes');
        const panel = examElement('exam-finish');
        const opening = panel.hidden && this.review && !gated;
        panel.hidden = !!gated || !this.review;
        this.tabs.hidden = !!(this.review || this.ended);
        examElement('exam-review').hidden = !!(gated || this.review || this.recorder?.stopped);
        panes.hidden = !!(gated || this.review || this.ended || !this.current);
        if (opening) panel.focus();
        if (gated) examElement('exam-enter').focus();
        if (!panes.hidden) this.editor.resize();
    }

    summary(rows) {
        const body = examElement('finish-rows');
        body.replaceChildren();
        for (const row of rows) {
            const line = body.insertRow();
            const name = line.insertCell();
            if (this.modern) {
                const problem = this.room.problems.find(item => item.label === row.label);
                if (problem?.state) name.append(problem.tab.querySelector('i').cloneNode(true));
            }
            name.append(row.label + '. ' + row.name);
            line.insertCell().textContent = row.points + ' / ' + row.max_points;
            line.insertCell().textContent = row.submissions;
            const draft = line.insertCell();
            if (row.unsubmitted) {
                const tag = this.modern ? draft.appendChild(document.createElement('span')) : draft;
                tag.textContent = this.messages.unsubmitted;
            }
        }
    }

    async finish(confirming) {
        this.review = true;
        this.panes();
        const back = examElement('exam-back');
        const confirmButton = examElement('exam-confirm');
        const message = examElement('finish-message');
        back.disabled = confirmButton.disabled = true;
        message.textContent = this.messages.saving;
        if (!confirming) examElement('finish-rows').replaceChildren();
        try {
            if (!await this.recorder.sync()) throw new Error(this.messages.unsent);
            if (this.recorder.tracks.some(track => track.tooLong)) throw new Error(this.messages.long);
            if (confirming && !await this.presence.flush()) throw new Error(this.messages.offline);
            const result = await this.finishRequest(confirming);
            if (result.error) throw new Error(result.error);
            if (confirming && result.status !== 'finished') throw new Error(this.messages.finishError);
            if (confirming) return this.finished(result.url);
            this.summary(result.rows);
            message.textContent = '';
            confirmButton.disabled = false;
        } catch (error) {
            message.textContent = error.message || this.messages.finishError;
            confirmButton.disabled = !confirming;
        } finally {
            back.disabled = false;
            if (!this.gated && this.review) back.focus();
        }
    }

    async finishRequest(confirming) {
        try {
            const response = await fetch(this.room.finish_url, {
                method: confirming ? 'POST' : 'GET', headers: {'X-CSRFToken': this.room.token},
                redirect: 'error', cache: 'no-store', signal: AbortSignal.timeout(15000),
            });
            return await response.json();
        } catch {
            return {error: this.messages.finishError};
        }
    }

    async finished(url) {
        this.recorder.stop('ended');
        clearTimeout(this.redirectTimer);
        if (document.fullscreenElement) await document.exitFullscreen().catch(() => {});
        location.assign(url);
    }

    stop(reason) {
        this.review = false;
        this.panes();
        this.guard?.stop();
        this.presence.quiet = false;
        if (reason !== 'reload') this.presence.stop(reason);
        this.editor.setReadOnly(reason !== 'off');
        this.language.disabled = reason !== 'off';
        this.lockSubmit(true);
        this.runButton.disabled = this.runLocked = reason !== 'off';
        this.notice('');
        if (['ended', 'disqualified'].includes(reason)) return this.end(reason);
        const links = {session: 'start', off: 'normal', reload: 'reload'};
        examElement('exam-' + links[reason]).hidden = false;
    }

    end(reason) {
        const out = reason === 'disqualified';
        const timeUp = this.deadline - performance.now() < 2000;
        examElement('exam-end-title').textContent = this.messages[!out && timeUp ? 'timeUp' : reason];
        examElement('exam-end-text').textContent = out ? this.messages.appeal : this.messages.notGraded;
        examElement('exam-results').hidden = out;
        examElement('exam-warning').hidden = true;
        this.ended = true;
        this.panes();
        examElement('exam-end').focus();
        if (!out) this.countdown(performance.now() + 10000);
    }

    countdown(until) {
        const seconds = Math.max(0, Math.ceil((until - performance.now()) / 1000));
        examElement('exam-end-countdown').textContent = this.messages.redirect.replace('{count}', seconds);
        if (!seconds) return location.assign(this.room.contest_url);
        this.redirectTimer = setTimeout(() => this.countdown(until), 250);
    }

    // The page no longer shows the problem, so a submission cut off by the end is reported here.
    submitFailed(problem) {
        clearTimeout(this.redirectTimer);
        examElement('exam-end-countdown').textContent = problem.label + '. ' + problem.name + ': ' + problem.message;
    }

    bindTab(problem) {
        problem.tab = examElement('tab-' + problem.code);
        problem.statement = examElement('statement-' + problem.code);
        problem.tab.onclick = event => {
            event.preventDefault();
            this.open(problem);
        };
        this.updateTab(problem);
    }

    updateTab(problem) {
        const icon = problem.tab.querySelector('i');
        icon.hidden = !problem.state;
        if (!problem.state) return;
        icon.className = problem.state === 'solved' ? 'fa fa-check-circle solved-problem-color' :
            'fa fa-frown-o attempted-problem-color';
        icon.title = this.messages[problem.state];
        icon.setAttribute('aria-label', icon.title);
    }

    navigate(event) {
        const problems = this.room.problems;
        const index = problems.indexOf(this.current);
        const keys = {ArrowLeft: index - 1, ArrowRight: index + 1, Home: 0, End: problems.length - 1};
        if (!Object.hasOwn(keys, event.key)) return;
        event.preventDefault();
        const problem = problems[(keys[event.key] + problems.length) % problems.length];
        this.open(problem);
        problem.tab.focus();
    }

    open(problem) {
        if (this.current === problem) return;
        if (this.current) this.recorder.sync();
        this.current = problem;
        history.replaceState(null, '', '#' + problem.code);
        window.resetRunPanel();
        this.runButton.disabled = !!this.runLocked;
        this.runButton.dataset.url = problem.run_url;
        for (const item of this.room.problems) {
            item.tab.parentElement.classList.toggle('active', item === problem);
            item.tab.tabIndex = item === problem ? 0 : -1;
            item.tab.setAttribute('aria-selected', item === problem);
            item.statement.hidden = item !== problem;
        }
        this.presence.problem = problem.code;
        if (this.presence.active) this.presence.send('active');
        this.panes();
        examElement('exam-statements').scrollTop = 0;
        examElement('exam-right').scrollTop = 0;
        examElement('exam-normal').href = problem.normal_url;
        examElement('exam-unavailable').hidden = !!problem.track;
        examElement('exam-tools').hidden = !problem.track;
        if (problem.track) this.showEditor(problem);
        this.showResult(problem);
        if (problem.latest && !problem.opened) this.poll(problem, problem.latest);
        problem.opened = true;
    }

    showEditor(problem) {
        const track = problem.track;
        const options = problem.languages.map(lang => {
            const option = new Option(lang.name, lang.id);
            option.dataset.id = lang.id;
            option.dataset.info = lang.info;
            return option;
        });
        this.language.replaceChildren(...options);
        $(this.language).val(track.state.language).trigger('change.select2');
        track.session.setUseWrapMode(true);
        this.editor.setSession(track.session);
        this.editor.resize();
        if (!problem.opened) this.setLanguage(problem, track.state.language);
    }

    setLanguage(problem, id) {
        const track = problem.track;
        const language = problem.languages.find(lang => lang.id === id);
        const template = language.template.replace(/\r\n?/g, '\n');
        const text = track.doc.getValue();
        const replace = problem.opened ? !text || text === problem.template : !problem.draft && !track.state.dirty;
        track.session.setMode('ace/mode/' + (language.ace || 'text'));
        if (track.state.language !== id) track.state.select(id);
        if (replace && template !== text && !this.editor.getReadOnly()) track.replace(template, 't');
        problem.template = template;
        track.changed();
    }

    lockSubmit(locked) {
        this.submitButton.disabled = locked;
        this.submitButton.classList.toggle('disabled', locked);
    }

    showResult(problem) {
        if (problem !== this.current) return;
        this.lockSubmit(!!(problem.busy || this.recorder.stopped || problem.submissions_left === 0));
        const left = problem.submissions_left;
        const limit = examElement('exam-limit');
        limit.hidden = left === null;
        if (this.modern) limit.classList.toggle('exhausted', left === 0);
        const wording = left === 0 ? this.messages.zero : left === 1 ? this.messages.one : this.messages.many;
        limit.textContent = limit.hidden ? '' : wording.replace('{left}', left);
        const message = examElement('exam-message');
        message.hidden = !problem.message;
        message.textContent = problem.message || '';
        const results = examElement('test-cases');
        if (this.shownProblem === problem && this.shownHtml === problem.html) return;
        this.shownProblem = problem;
        this.shownHtml = problem.html;
        results.innerHTML = problem.html || '';
        $(results).find('.toggle').each(function() { register_toggle($(this)); });
        if (problem.reveal && problem.html) results.scrollIntoView({block: 'nearest'});
    }

    async submit(problem) {
        problem.busy = true;
        problem.reveal = true;
        problem.message = '';
        $('#run-code-output').hide();
        this.showResult(problem);
        const answer = await this.recorder.submit(problem);
        problem.busy = false;
        if (answer && answer.submission_id) {
            problem.latest = answer.submission_id;
            problem.html = '';
            this.poll(problem, problem.latest);
        } else {
            problem.message = answer ? answer.error || this.messages.unknown : this.messages.unsent;
            if (this.ended) this.submitFailed(problem);
        }
        if (this.stage === 1) this.notice(this.noticeText);
        this.showResult(problem);
    }

    async poll(problem, id) {
        if (id !== problem.latest || this.recorder.stopped) return;
        const url = this.room.result_url.replace(/0$/, String(id));
        const result = await this.recorder.enqueue(() => this.recorder.request(url));
        if (id !== problem.latest || this.recorder.stopped) return;
        if (result && result.status === 200) {
            const data = result.data;
            problem.state = data.state;
            problem.submissions_left = data.submissions_left;
            problem.html = data.html;
            this.updateTab(problem);
            this.showResult(problem);
            if (data.graded) {
                problem.reveal = false;
                return;
            }
        } else if (result) {
            return;
        }
        setTimeout(() => this.poll(problem, id), 2000);
    }
}

$(function() { new ExamRoom().start(); });
