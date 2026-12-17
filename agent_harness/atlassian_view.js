function readAtlassian({key, heading, pageURL, pageId, maxChars}) {
    if (pageURL && location.origin + location.pathname !== pageURL) return {changed: true};
    if (pageURL && location.pathname.endsWith('/viewpage.action')) {
        const ids = new URLSearchParams(location.search).getAll('pageId');
        if (ids.length !== 1 || ids[0] !== pageId) return {changed: true};
    }
    const visible = el => el && el.getClientRects().length && getComputedStyle(el).visibility === 'visible'
        && el.checkVisibility?.({opacityProperty: true, visibilityProperty: true}) !== false
        && !el.closest('[hidden],[aria-hidden=true],input,textarea,[contenteditable=true],script,style,template');
    const root = (pageURL ? [...document.querySelectorAll('main,[role=main]')].find(visible)
                          : document.querySelector('main,[role=main]')) || document.body;
    const text = el => visible(el) ? (el.innerText || '').trim().replace(/\s+/g, ' ') : '';
    const first = (selector, within=root) => [...within.querySelectorAll(selector)].find(el => text(el));
    const title = text(first('#summary-val,[data-testid$="summary.heading"]') ||
        first('h1,[role=heading][aria-level="1"]')).slice(0, 300);
    const alert = text(first('[role=alert]', document)).slice(0, 400);
    const result = {title, alert, detail: '', busy: Boolean(root.closest('[aria-busy=true]'))};
    if (title || alert) {
        result.detail = text(first('p')).slice(0, 400);
    }
    if (pageURL) {
        const excluded = 'nav,aside,footer,form,button,input,textarea,select,[contenteditable]:not([contenteditable=false]),' +
            '[role=navigation],[role=button],[role=toolbar],[role=dialog],[role=menu],[role=banner],[role=contentinfo],' +
            '#comments-section,[data-testid="comments-section"],[data-macro-name=toc],[hidden],[aria-hidden=true],script,style,template';
        const findBody = selector => [...root.querySelectorAll(selector)].find(el => visible(el) && !el.closest(excluded));
        const content = findBody('#main-content,[data-testid="page-content"],.wiki-content') || findBody('article') || root;
        const headingSelector = '#title-text,h1,[role=heading][aria-level="1"]';
        const titleNode = findBody(headingSelector) || [...document.querySelectorAll(headingSelector)]
            .find(el => visible(el) && !el.closest(excluded));
        const labelText = el => {
            if (!el) return '';
            const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
            let value = '', node;
            while (value.length < 300 && (node = walker.nextNode())) {
                if (visible(node.parentElement) && !node.parentElement.closest(excluded)) value += node.data;
            }
            return value.trim().replace(/\s+/g, ' ').slice(0, 300);
        };
        const pageTitle = labelText(titleNode) || document.title.trim().slice(0, 300);
        result.title = pageTitle;
        if (!pageTitle || content.closest(excluded) ||
            /^(?:(?:sign in|log in|verify your identity|loading)\b|登录|加载中)/i.test(pageTitle)) return result;
        const links = new Map(), gaps = new Set();
        if (content === document.body) gaps.add('The article boundary could not be identified.');
        result.busy ||= Boolean(content.closest('[aria-busy=true]'));
        const addLink = node => {
            if (node.origin !== location.origin || node.username || node.password || node.hasAttribute('download')) return;
            const path = node.pathname;
            let url = node.origin + path;
            if (path.endsWith('/viewpage.action')) {
                const ids = new URL(node.href).searchParams.getAll('pageId');
                if (ids.length !== 1 || !/^\d+$/.test(ids[0])) return;
                url += '?pageId=' + ids[0];
            }
            if (links.size < 64 && url.length <= 1024) links.set(url, labelText(node).slice(0, 200));
        };

        // Only walk rendered nodes. Read each text node once, retaining row and cell boundaries.
        let body = '', hasBody = false, remaining = 25000;
        const visit = (node, inLabel = false, depth = 0, inCell = false) => {
            if (--remaining < 0 || body.length >= maxChars || depth > 90) {
                gaps.add('The rendered article exceeded the read limit.');
                return;
            }
            if (node.nodeType === Node.TEXT_NODE) {
                const value = node.data.replace(/\s+/g, ' ');
                if (!inLabel && value.trim() && !/^(?:loading|加载中)[. …]*$/i.test(value.trim())) hasBody = true;
                if (value.length > maxChars - body.length) gaps.add('The rendered article exceeded the read limit.');
                body += value.slice(0, maxChars - body.length);
                return;
            }
            if (node.nodeType !== Node.ELEMENT_NODE || node === titleNode) return;
            if (!visible(node) && getComputedStyle(node).display !== 'contents') return;
            if (node.matches('details:not([open]),[aria-expanded=false]')) {
                gaps.add('Collapsed content was not opened.');
                return;
            }
            if (node.matches(excluded)) return;
            if (node.matches('[role=tab][aria-selected=false]') ||
                (node.matches('.expand-container') && !visible(node.querySelector('.expand-content')))) {
                gaps.add('Collapsed content was not opened.');
            }
            if (node.matches('[aria-busy=true],[role=progressbar]')) result.busy = true;
            if (node.matches('iframe,object,embed,canvas,img,video,svg,[role=img]')) {
                gaps.add('Text extraction omitted images or embedded content.');
                return;
            }
            if (node.matches('a[href]')) addLink(node);
            const block = node.matches('div,p,li,blockquote,pre,h1,h2,h3,h4,h5,h6,section,tr,br,[role=heading],[role=row]');
            const label = inLabel || node.matches('a,h1,h2,h3,h4,h5,h6,[role=heading]');
            const cell = node.matches('td,th,[role=cell],[role=columnheader],[role=rowheader],[role=gridcell]');
            const separator = inCell ? ' ' : '\n';
            if (block) body += separator;
            if (node.matches('h1,h2,h3,h4,h5,h6,[role=heading]')) {
                const level = Number(node.getAttribute('aria-level') || node.tagName.slice(1));
                body += '#'.repeat(Number.isInteger(level) && level >= 1 && level <= 6 ? level : 2) + ' ';
            }
            if (cell) body += ' | ';
            for (const child of node.childNodes) {
                visit(child, label, depth + 1, inCell || cell);
                if (remaining < 0) break;
            }
            if (block) body += separator;
        };
        visit(content);
        if (hasBody) {
            result.article = {
                title: pageTitle, text: body.replace(/[ \t]+/g, ' ').replace(/ *\n[ \n]*/g, '\n').trim(),
                gaps: [...gaps], links: [...links].map(([url, title]) => ({url, title}))
            };
        } else {
            if (gaps.size) result.gaps = [...gaps];
            if (links.size && content !== document.body) {
                result.index = {title: pageTitle, links: [...links].map(([url, title]) => ({url, title}))};
            }
        }
        return result;
    }
    if (key) {
        const keyNode = [...root.querySelectorAll('#key-val,a,span,[data-testid*="breadcrumbs"]')]
            .find(el => text(el).toUpperCase() === key);
        let status = first('#status-val,[data-testid$="status-field-wrapper"],[data-testid$="status-field"]');
        if (!status) {
            const label = [...root.querySelectorAll('dt,label,th,span')].find(el => /^status:?$/i.test(text(el)));
            status = label?.control || label?.nextElementSibling;
        }
        const value = text(status).replace(/^Status\s*:\s*/i, '').trim().slice(0, 160);
        if (keyNode && title) {
            const issue = result.jira_issue = {key: text(keyNode), title};
            if (value) issue.status = value;
            const label = [...root.querySelectorAll('h2,h3,h4,[role=heading],dt,label')]
                .find(el => /^description:?$/i.test(text(el)));
            const field = [...root.querySelectorAll('#description-val,[data-testid$="description-content"],' +
                '[data-testid$="rich-text.description"],[data-testid$="description-field"]')]
                .find(visible) || label?.control || label?.nextElementSibling;
            const description = text(field).replace(/^Description(?:\s*:\s*|\s+)/i, '').trim();
            if (description && !field.closest('[aria-busy=true]')) {
                if (/^(?:no description(?: (?:has been )?(?:provided|added))?|add (?:a )?description|click to (?:add|edit)(?: a| the)? description)[.!]?$/i.test(description)) {
                    issue.description_state = "empty";
                } else {
                    issue.description_state = "present";
                    issue.description = description.slice(0, 1600);
                    if (description.length > 1600) issue.description_truncated = true;
                }
            }
        }
    }
    if (heading) {
        const content = first('article,#main-content,[data-testid="page-content"]') || root;
        const headings = [...content.querySelectorAll('h1,h2,h3,h4,h5,h6,[role=heading]')].filter(visible);
        const level = el => Number(el.getAttribute('aria-level') || el.tagName.slice(1)) || 6;
        const parents = [], paths = new Map();
        for (const el of headings) {
            while (parents.length && level(parents.at(-1)) >= level(el)) parents.pop();
            parents.push(el);
            paths.set(el, parents.map(text).join(' > '));
        }
        const query = heading.toLowerCase().trim();
        const matches = headings.filter(el => text(el).toLowerCase() === query ||
            (' > ' + paths.get(el).toLowerCase()).endsWith(' > ' + query));
        result.section_matches = matches.length;
        if (matches.length !== 1) result.heading_choices = (matches.length ? matches : headings)
            .slice(0, 8).map(el => paths.get(el).slice(0, 240));
        if (matches.length === 1) {
            const start = matches[0];
            const end = headings.slice(headings.indexOf(start) + 1).find(el => level(el) <= level(start));
            const walker = document.createTreeWalker(content, NodeFilter.SHOW_TEXT);
            walker.currentNode = start;
            let node, lastBlock, passage = '';
            while (passage.length < 1200 && (node = walker.nextNode())) {
                if (end && !(node.compareDocumentPosition(end) & Node.DOCUMENT_POSITION_FOLLOWING)) break;
                if (start.contains(node) || !visible(node.parentElement) ||
                    node.parentElement.closest('nav,aside,footer,[role=navigation]')) continue;
                const block = node.parentElement.closest('p,li,td,th,blockquote,pre,h1,h2,h3,h4,h5,h6,div');
                if (lastBlock !== block) passage += ' ';
                passage += node.textContent.replace(/\s+/g, ' ');
                lastBlock = block;
            }
            passage = passage.replace(/\s+/g, ' ').trim();
            if (title && passage) {
                result.section = {title, heading: text(start), passage: passage.slice(0, 1200)};
                if (query.includes(' > ')) result.section.path = paths.get(start);
            }
        }
    }
    return result;
}
