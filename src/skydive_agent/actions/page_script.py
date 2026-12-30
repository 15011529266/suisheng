"""The script that reads a web page and points at its elements.

It runs in an isolated world: the page can neither see it nor change what it returns. Every element gets
a number that stays the same until the page is left. `QUESTIONS` runs in the page itself.
"""

# A real message box or a new tab would bring the browser window to the front. Messages are passed on instead, and tabs are opened
# in the background. A question counts as cancelled, and the step is repeated with an answer once the user has decided.
QUESTIONS = r"""
(() => {
  const tell = (kind, text) => document.dispatchEvent(new CustomEvent('suisheng-says', {detail: kind + '|' + String(text ?? '').slice(0, 2000)}));
  let answer = null;
  document.addEventListener('suisheng-answers', e => { answer = e.detail; });
  const put = (name, value) => Object.defineProperty(window, name, {value, writable: true, configurable: true});
  const open = url => { try { tell('open', new URL(url, document.baseURI).href); } catch {} };
  const place = {assign: open, replace: open, get href() { return 'about:blank'; }, set href(url) { open(url); }};
  put('open', (url = '') => {
    if (url && url !== 'about:blank') open(url);
    return {closed: false, close() {}, focus() {}, blur() {}, postMessage() {}, get location() { return place; }, set location(to) { open(to); }};
  });
  put('alert', text => tell('alert', text));
  put('confirm', text => { if (answer === null) tell('confirm', text); return answer !== null; });
  put('prompt', (text, start = '') => { if (answer === null) tell('prompt', text); return answer === null ? null : answer === 'ok' ? String(start) : answer; });
})();
"""

SCRIPT = r"""
globalThis.__ss ??= (() => {
  const numbers = new WeakMap(), elements = new Map();
  let next = 1, changed = performance.now();
  new MutationObserver(() => { changed = performance.now(); }).observe(document, {subtree: true, childList: true, characterData: true, attributes: true});

  document.addEventListener('suisheng-says', e => globalThis.suishengSays?.(String(e.detail)));

  const SKIP = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'HEAD', 'LINK', 'META', 'CANVAS', 'VIDEO', 'AUDIO', 'OBJECT', 'EMBED', 'svg', 'SVG', 'OPTION', 'DATALIST']);
  const ROLES = {button: '按钮', link: '链接', checkbox: '勾选', switch: '勾选', radio: '单选', tab: '标签页', menuitem: '菜单项', menuitemcheckbox: '菜单项', menuitemradio: '菜单项',
    option: '选项', combobox: '下拉框', textbox: '输入框', searchbox: '输入框', spinbutton: '输入框', treeitem: '选项', slider: '滑块'};
  const PUSH = new Set(['button', 'submit', 'reset', 'image']);
  const DIALOGS = 'dialog[open],[role=dialog],[role=alertdialog],[aria-modal=true]';
  const clean = (s, n = 80) => { s = String(s ?? '').replace(/\s+/g, ' ').trim(); return s.length > n ? s.slice(0, n) + '…' : s; };
  const view = el => el.ownerDocument.defaultView ?? window;

  function seen(el) {
    if (el.checkVisibility && !el.checkVisibility({opacityProperty: true, visibilityProperty: true})) return view(el).getComputedStyle(el).display === 'contents';
    const r = el.getBoundingClientRect();
    return !(r.width <= 1 && r.height <= 1 && view(el).getComputedStyle(el).overflow === 'hidden');
  }

  function kind(el) {
    const tag = el.tagName, role = (el.getAttribute('role') || '').split(' ')[0];
    if (tag === 'INPUT') {
      const t = el.type;
      return t === 'hidden' ? '' : PUSH.has(t) ? '按钮' : t === 'checkbox' ? '勾选' : t === 'radio' ? '单选' : t === 'password' ? '密码框' : t === 'file' ? '选文件' : t === 'range' ? '滑块' : '输入框';
    }
    if (tag === 'TEXTAREA') return '输入框';
    if (tag === 'SELECT') return '下拉框';
    if (el.isContentEditable && !el.parentElement?.isContentEditable) return '输入框';
    if (ROLES[role]) return ROLES[role];
    if (tag === 'BUTTON') return '按钮';
    if (tag === 'A' && el.hasAttribute('href')) return '链接';
    if (tag === 'SUMMARY') return '展开';
    if (el.hasAttribute('onclick')) return '可点';
    return '';
  }

  // Something without a role that the page made clickable: the pointer changes over it.
  function pressable(el) {
    const p = el.parentElement;
    return view(el).getComputedStyle(el).cursor === 'pointer' && !(p && view(p).getComputedStyle(p).cursor === 'pointer') && clean(el.innerText, 60).length > 0
      && clean(el.innerText, 61).length <= 60 && !el.closest('label') && !el.querySelector('a[href],button,input,select,textarea,[role]');
  }

  function near(el) {
    for (let e = el, i = 0; e && i < 4; e = e.parentElement, i++) {
      const t = clean(e.previousElementSibling?.innerText, 31);
      if (t) return t.length <= 30 ? t : '';
    }
    return '';
  }

  function name(el, k) {
    const field = ['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName) || k === '输入框', root = el.getRootNode();
    const by = (el.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean).map(i => root.getElementById?.(i)?.innerText ?? '').join(' ');
    const push = el.tagName === 'INPUT' && PUSH.has(el.type);
    const labels = [...(el.labels ?? [])].map(l => [...l.childNodes].filter(n => n !== el && !(n.contains && n.contains(el) && n.tagName === 'SELECT')).map(n => n.innerText ?? n.data ?? '').join(' ')).join(' ');
    return clean(el.getAttribute('aria-label')) || clean(by) || clean(labels) || (push ? clean(el.value) || clean(el.alt) || {submit: '提交', reset: '重置'}[el.type] : '') || (field ? '' : clean(el.innerText)) || clean(el.getAttribute('placeholder'))
      || clean(el.getAttribute('data-placeholder')) || clean(el.getAttribute('title')) || clean(el.getAttribute('alt')) || clean(el.querySelector?.('img[alt]')?.alt) || (field ? near(el) : '') || clean(el.getAttribute('name'), 30);
  }

  function value(el, k) {
    if (k === '密码框') return el.value ? '（已填）' : '';
    if (el.tagName === 'SELECT') return clean(el.selectedOptions[0]?.text);
    if (k === '勾选' || k === '单选') return (el.checked ?? el.getAttribute('aria-checked') === 'true') ? '已选' : '';
    if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') return PUSH.has(el.type) || el.type === 'file' ? '' : el.value;
    return k === '输入框' ? el.innerText.trim() : k === '标签页' && el.getAttribute('aria-selected') === 'true' ? '当前' : '';
  }

  // Does this send a form? "search": it only looks something up.
  function sends(el, k) {
    const form = el.form ?? el.closest('form');
    if (!form) return '';
    const button = k === '按钮';
    if (button && !(el.tagName === 'BUTTON' ? el.type === 'submit' : el.tagName === 'INPUT' && ['submit', 'image'].includes(el.type))) return '';
    if (!button && (k !== '输入框' && k !== '密码框' || el.tagName !== 'INPUT')) return '';
    const fields = [...form.elements].filter(e => ['INPUT', 'TEXTAREA', 'SELECT'].includes(e.tagName) && e.type !== 'hidden' && !PUSH.has(e.type));
    return form.getAttribute('role') === 'search' || form.querySelector('input[type=search]') || (form.method === 'get' && fields.length === 1 && fields[0].type !== 'password') ? 'search' : 'form';
  }

  function number(el) {
    let n = numbers.get(el);
    if (!n) { n = next++; numbers.set(el, n); elements.set(n, new WeakRef(el)); }
    return n;
  }

  function item(el, k) {
    const v = value(el, k);
    return {k, n: name(el, k), t: k === '输入框' || k === '下拉框' ? '' : clean(el.innerText ?? '', 60), v: clean(v, 200), s: sends(el, k), off: !!el.disabled || el.getAttribute('aria-disabled') === 'true',
      h: el.tagName === 'A' ? el.href : '', o: el.tagName === 'SELECT' ? [...el.options].map(o => clean(o.text, 30)) : []};
  }

  function read(limit) {
    const lines = [], items = {}, done = new Set();
    let cur = '', size = 0, count = 0, inline = 0, login = false, full = false;
    const push = t => { lines.push(t); size += t.length; };
    const br = () => { if (inline) { cur += ' '; return; } const t = cur.replace(/[ \t\u00a0\u200b]+/g, ' ').trim(); if (t) push(t); cur = ''; };
    const put = (el, k) => {
      const id = number(el), it = items[id] = item(el, k);
      login ||= k === '密码框';
      let s = `${id} ${k}` + (it.n ? ` "${it.n}"` : '');
      if (it.v) s += k === '输入框' || k === '下拉框' || k === '密码框' || k === '滑块' ? ` = "${it.v}"` : `，${it.v}`;
      if (it.o.length) s += ` 可选：${it.o.slice(0, 12).join('/')}` + (it.o.length > 12 ? `…共 ${it.o.length} 项` : '');
      cur += ` [${s}${it.off ? '，不能用' : ''}] `;
      return it;
    };
    function kids(el) { for (const c of (el.shadowRoot ?? el).childNodes) walk(c); }
    function walk(node) {
      if (full) return;
      if (++count > 60000 || size > limit) { full = true; return; }
      if (node.nodeType === 3) { cur += node.data.replace(/\s+/g, ' ').replace(/\[(?=\d+ )/g, '('); return; }
      if (node.nodeType !== 1 || SKIP.has(node.tagName) || done.has(node)) return;
      const el = node, tag = el.tagName;
      if (tag === 'SLOT') { const a = el.assignedNodes({flatten: true}); if (a.length) { a.forEach(walk); return; } }
      if (tag === 'BR') { br(); return; }
      if (!seen(el)) return;
      if (tag === 'IFRAME' || tag === 'FRAME') {
        let doc = null;
        try { doc = el.contentDocument; } catch {}
        br();
        if (doc?.body) walk(doc.body);
        else if (el.getBoundingClientRect().height > 40) { let h = ''; try { h = new URL(el.src).host; } catch {} if (h) push(`（这里嵌着 ${h} 的网页，读不到）`); }
        br();
        return;
      }
      if (tag === 'IMG') { const a = clean(el.alt, 40); if (a) cur += ` ${a} `; return; }
      const k = kind(el) || (pressable(el) ? '可点' : '');
      if (k) {
        const it = put(el, k);
        const field = ['输入框', '下拉框', '密码框', '滑块'].includes(k);
        if (!field && (el.innerText ?? '').trim().length > 80) { inline++; cur += ' ' + clean(el.innerText, 500) + ' '; inline--; }
        else if (!field && it.n && !it.t && el.childElementCount && tag !== 'BUTTON') kids(el);
        return;
      }
      if (tag === 'LABEL' && el.control && ['checkbox', 'radio'].includes(el.control.type) && !seen(el.control) && !items[number(el.control)]) put(el.control, kind(el.control));
      if (tag === 'PRE') { br(); for (const l of el.innerText.split('\n')) push(l); return; }
      const style = view(el).getComputedStyle(el).display, cell = tag === 'TD' || tag === 'TH';
      const block = !cell && !(style.startsWith('inline') || style === 'contents');
      if (block) br();
      if (/^H[1-6]$/.test(tag)) cur += '# ';
      if (tag === 'LI' && !cur) cur += '- ';
      if (cell) { inline++; if (cur.trim()) cur += ' | '; }
      kids(el);
      if (cell) inline--;
      if (block) br();
    }
    const boxes = [...document.querySelectorAll(DIALOGS)].filter(d => seen(d) && !d.parentElement?.closest(DIALOGS));
    for (const d of boxes) { push('【弹出框】'); walk(d); br(); push('【弹出框到这里】'); done.add(d); }
    if (document.body) walk(document.body);
    br();
    const act = document.activeElement;
    return {url: location.href, title: document.title, lines, items, full, login, focus: act && numbers.get(act) || 0, more: innerHeight + scrollY < document.documentElement.scrollHeight - 40};
  }

  const find = id => { const el = elements.get(id)?.deref(); return el?.isConnected ? el : null; };
  const describe = el => clean(el.getAttribute('aria-label') || el.innerText || el.id || el.tagName, 30);

  // Bring it into view and say where to press. Covered or renamed elements are refused.
  function aim(id, expected) {
    const el = find(id);
    if (!el) return {bad: '已经不在网页上了'};
    const k = kind(el) || '可点', now = item(el, k);
    if (expected !== null && now.n !== expected) return {bad: `变成了“${now.n}”`};
    if (now.off) return {bad: '现在不能用'};
    el.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'});
    let at = el;
    if (!seen(el) || el.getBoundingClientRect().width < 2) { at = [...(el.labels ?? [])].find(l => seen(l)); if (!at) return {hidden: true}; }
    const r = at.getClientRects()[0] ?? at.getBoundingClientRect();
    let x = r.left + r.width / 2, y = r.top + r.height / 2;
    const hit = at.getRootNode().elementFromPoint?.(x, y);
    if (hit && hit !== at && !at.contains(hit) && !hit.contains(at) && !(hit.getRootNode() !== at.getRootNode()) && !hit.closest('label')?.contains(at)) return {bad: `被“${describe(hit)}”挡住了`};
    for (let w = view(at); w !== window && w.frameElement; w = w.parent) { const f = w.frameElement, b = f.getBoundingClientRect(); x += b.left + f.clientLeft; y += b.top + f.clientTop; }
    return {x, y};
  }

  function enter(id) {
    const el = find(id);
    el.focus({preventScroll: true});
    if (el.select && el.type !== 'number') { try { el.select(); } catch {} }
    else if (el.isContentEditable) { const s = view(el).getSelection(), r = el.ownerDocument.createRange(); r.selectNodeContents(el); s.removeAllRanges(); s.addRange(r); }
    return {plain: el.tagName === 'TEXTAREA' || el.isContentEditable || (el.tagName === 'INPUT' && ['text', 'search', 'email', 'tel', 'url', 'password'].includes(el.type)), has: !!(el.value ?? el.innerText)};
  }

  const told = el => { for (const t of ['input', 'change']) el.dispatchEvent(new (view(el).Event)(t, {bubbles: true})); };
  function assign(id, text) {
    const el = find(id), proto = el.tagName === 'TEXTAREA' ? view(el).HTMLTextAreaElement : view(el).HTMLInputElement;
    if (el.isContentEditable) el.innerText = text;
    else Object.getOwnPropertyDescriptor(proto.prototype, 'value').set.call(el, text);
    told(el);
  }

  const same = (a, b) => String(a).replace(/\s+/g, '') === String(b).replace(/\s+/g, '');
  const holds = (id, text) => { const el = find(id); return !!el && same(el.value ?? el.innerText, text); };

  function choose(id, text) {
    const el = find(id), all = [...el.options];
    const hit = all.find(o => same(o.text, text) || same(o.label, text)) ?? all.find(o => o.value === text) ?? (all.filter(o => o.text.includes(text)).length === 1 ? all.find(o => o.text.includes(text)) : null);
    if (!hit) return `没有“${text}”这一项`;
    if (hit.disabled) return `“${text}”不能选`;
    el.focus({preventScroll: true});
    el.value = hit.value;
    hit.selected = true;
    told(el);
    return '';
  }

  const state = () => ({ready: document.readyState, quiet: performance.now() - changed, url: location.href});
  // A click made inside the page. One from outside, as a mouse event, would bring the browser window to the front.
  function press(id) {
    const el = find(id), w = view(el), r = el.getBoundingClientRect();
    let at = el.getRootNode().elementFromPoint?.(r.left + r.width / 2, r.top + r.height / 2);
    if (!at || !el.contains(at)) at = el;
    const how = {bubbles: true, cancelable: true, composed: true, view: w, clientX: r.left + r.width / 2, clientY: r.top + r.height / 2, button: 0, detail: 1};
    const send = (type, buttons, C = w.MouseEvent) => at.dispatchEvent(new C(type, {...how, buttons, ...(C === w.PointerEvent ? {pointerId: 1, isPrimary: true, pointerType: 'mouse'} : {})}));
    send('pointerdown', 1, w.PointerEvent);
    if (send('mousedown', 1)) (el.closest('a[href],button,input,select,textarea,summary,[tabindex],[contenteditable]') ?? w.document.activeElement)?.focus?.({preventScroll: true});
    send('pointerup', 0, w.PointerEvent);
    send('mouseup', 0);
    if (!el.isConnected) return;
    const link = el.closest('a[href]'), other = link && link.target && !['_self', '_top', '_parent'].includes(link.target);
    const aside = e => { if (!e.defaultPrevented && /^https?:/.test(link.href)) { e.preventDefault(); globalThis.suishengSays?.('open|' + link.href); } };
    if (other) w.addEventListener('click', aside, {once: true});
    (at.click ? at : el).click();
    if (other) w.removeEventListener('click', aside);
  }

  function answer(text, doc = document) {
    doc.dispatchEvent(new CustomEvent('suisheng-answers', {detail: text}));
    for (const f of doc.querySelectorAll('iframe')) { let d = null; try { d = f.contentDocument; } catch {} if (d) answer(text, d); }
  }
  const chosen = id => value(find(id), kind(find(id))) === '已选';
  const roll = how => { const e = document.scrollingElement, h = innerHeight * 0.9; e.scrollTo({top: {down: e.scrollTop + h, up: e.scrollTop - h, top: 0, bottom: e.scrollHeight}[how] ?? e.scrollTop + h, behavior: 'instant'}); };
  const says = text => document.body?.innerText.includes(text) ?? false;
  return {read, aim, enter, assign, holds, choose, state, press, answer, chosen, roll, says};
})();
"""
