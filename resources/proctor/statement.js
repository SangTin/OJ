'use strict';

// Loads the problems after the page and keeps each one in a closed shadow root,
// so page source, saved pages and simple page readers do not contain the text.
class ExamStatements {
    constructor(room, element) {
        this.room = room;
        this.element = element;
        this.roots = [];
        this.links = [...document.querySelectorAll('link[rel="stylesheet"]')];
        this.clones = [];
        // The theme button switches the page stylesheets through their attributes.
        new MutationObserver(() => this.syncTheme()).observe(document.head,
            {subtree: true, attributes: true, attributeFilter: ['media']});
    }

    async load() {
        const statements = await this.request();
        if (!statements) return setTimeout(() => this.load(), 3000);
        const sections = [];
        for (const [code, html] of Object.entries(statements)) {
            const section = this.element('statement-' + code);
            section.innerHTML = html;
            sections.push(section);
        }
        const math = await this.typeset(sections);
        await Promise.all(sections.map(section => this.enclose(section, math)));
    }

    async request() {
        try {
            const response = await fetch(this.room.statements_url, {
                method: 'POST', headers: {'X-CSRFToken': this.room.token}, redirect: 'error',
                cache: 'no-store', signal: AbortSignal.timeout(15000),
            });
            return response.ok && await response.json();
        } catch {
            return null;
        }
    }

    // MathJax measures and styles the page, so it runs before the problems move out of it.
    async typeset(sections) {
        const sheet = new CSSStyleSheet();
        try {
            await window.MathJax?.startup?.promise;
            await window.MathJax?.typesetPromise?.(sections);
            const rules = document.getElementById('MJX-CHTML-styles')?.sheet.cssRules || [];
            sheet.replaceSync([...rules].map(rule => rule.cssText).join('\n'));
        } catch (error) {
            console.error(error);
        }
        return sheet;
    }

    async enclose(section, math) {
        const root = section.attachShadow({mode: 'closed'});
        const slot = document.createElement('slot');
        root.adoptedStyleSheets = [math];
        const loaded = this.links.map(link => new Promise(resolve => {
            const clone = link.cloneNode();
            clone.onload = clone.onerror = resolve;
            this.clones.push([link, clone]);
            root.append(clone);
        }));
        // The slot keeps the problem on screen until the copied stylesheets are ready.
        root.append(slot);
        await Promise.all(loaded);
        slot.replaceWith(...section.childNodes);
        this.roots.push(root);
    }

    syncTheme() {
        for (const [link, clone] of this.clones) {
            if (clone.media !== link.media) clone.media = link.media;
        }
    }

    selection() {
        for (const root of this.roots) {
            const text = root.getSelection?.().toString();
            if (text) return text;
        }
        return '';
    }
}
