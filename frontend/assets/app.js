/* Decision Provenance Agent: shared shell (sidebar, top bar) and helpers for every page.
   Load it as the first thing inside <body>, so the navigation is there before the page paints.
   Pages use it through one global: DPA. */
window.DPA = (() => {
  const me = JSON.parse(sessionStorage.getItem('dpa_user') || '{}');  // only for showing; the server checks everything
  const canCreate = ['proposer', 'admin'].includes(me.role);

  const LOGO = `<svg width="34" height="34" viewBox="0 0 34 34" aria-hidden="true"><rect width="34" height="34" rx="10" fill="#14735c"/>
    <path d="M12 17 22 10.5M12 17l10 6.5" stroke="#78d9bd" stroke-width="2"/><circle cx="11.5" cy="17" r="4" fill="#fff"/>
    <circle cx="23" cy="10" r="3" fill="#78d9bd"/><circle cx="23" cy="24" r="3" fill="#78d9bd"/></svg>`;

  const STATUS = {
    draft: ['Draft', 'var(--muted)', 'ti-pencil'], pending: ['Pending', 'var(--warn)', 'ti-hourglass'],
    in_review: ['In review', 'var(--warn)', 'ti-hourglass'], in_progress: ['In progress', 'var(--info)', 'ti-progress'],
    changes_requested: ['Changes requested', 'var(--high)', 'ti-arrow-back-up'],
    approved: ['Approved', 'var(--ok)', 'ti-circle-check'], implemented: ['Implemented', 'var(--accent-deep)', 'ti-rocket'],
    rejected: ['Rejected', 'var(--err)', 'ti-circle-x'],
    active: ['Active', 'var(--info)', 'ti-eye'], validated: ['Validated', 'var(--ok)', 'ti-circle-check'],
    invalid: ['Invalid', 'var(--err)', 'ti-circle-x'], completed: ['Completed', 'var(--ok)', 'ti-circle-check'],
    open: ['Open', 'var(--warn)', 'ti-alert-triangle'], mitigated: ['Mitigated', 'var(--ok)', 'ti-shield-check'],
    occurred: ['Occurred', 'var(--err)', 'ti-alert-octagon'],
  };
  const LEVELS = {
    low: ['Low', 'var(--low)', 1], medium: ['Medium', 'var(--medium)', 2],
    high: ['High', 'var(--high)', 3], critical: ['Critical', 'var(--critical)', 4],
  };
  // How each activity type looks on a timeline: icon, colour, name
  const EVENTS = {
    decision_created: ['ti-file-plus', 'var(--info)', 'Created'],
    decision_updated: ['ti-edit', 'var(--warn)', 'Updated'],
    approvers_assigned: ['ti-users', 'var(--muted)', 'Approvers assigned'],
    submitted_for_approval: ['ti-send', 'var(--info)', 'Submitted'],
    resubmitted_for_approval: ['ti-refresh', 'var(--warn)', 'Resubmitted'],
    approved: ['ti-circle-check', 'var(--ok)', 'Approved'],
    rejected: ['ti-circle-x', 'var(--err)', 'Rejected'],
    changes_requested: ['ti-arrow-back-up', 'var(--warn)', 'Changes requested'],
    implemented: ['ti-rocket', 'var(--ok)', 'Implemented'],
    evidence_uploaded: ['ti-paperclip', 'var(--accent-deep)', 'Evidence'],
    evidence_deleted: ['ti-trash', 'var(--err)', 'Evidence removed'],
    assumption_created: ['ti-bulb', 'var(--warn)', 'Assumption'],
    assumption_updated: ['ti-bulb', 'var(--warn)', 'Assumption updated'],
    assumption_deleted: ['ti-bulb-off', 'var(--err)', 'Assumption removed'],
    task_created: ['ti-checklist', 'var(--info)', 'Task'],
    task_status_changed: ['ti-checklist', 'var(--info)', 'Task update'],
    risk_assessed: ['ti-chart-line', 'var(--warn)', 'Risk assessment'],
    // Sifat: task follow-up, decision review and assumption monitoring
    task_updated: ['ti-pencil', 'var(--info)', 'Task edited'],
    task_deleted: ['ti-trash', 'var(--err)', 'Task deleted'],
    risk_created: ['ti-alert-triangle', 'var(--warn)', 'Risk'],
    risk_updated: ['ti-alert-triangle', 'var(--warn)', 'Risk updated'],
    risk_deleted: ['ti-trash', 'var(--err)', 'Risk removed'],
    review_recorded: ['ti-zoom-check', 'var(--tab-4)', 'Review'],
    transcript_added: ['ti-microphone-2', 'var(--tab-4)', 'Transcript'],
    // Pritam: outcome tracking
    outcome_recorded: ['ti-target', 'var(--ok)', 'Outcome recorded'],
    outcome_updated: ['ti-target', 'var(--warn)', 'Outcome changed'],
  };

  // Ifreet: result of comparing a file with its SHA-256 fingerprint
  const INTEGRITY = {
    verified: { label: 'Verified original', color: 'var(--low)', icon: 'ti-shield-check' },
    changed: { label: 'File changed', color: 'var(--critical)', icon: 'ti-shield-x' },
    unverified: { label: 'Not verified', color: 'var(--muted)', icon: 'ti-shield' },
    failed: { label: 'Verification failed', color: 'var(--medium)', icon: 'ti-alert-triangle' },
  };
  const FILE_ICONS = {
    pdf: 'ti-file-type-pdf', txt: 'ti-file-text', csv: 'ti-file-spreadsheet', xlsx: 'ti-file-spreadsheet',
    png: 'ti-photo', jpg: 'ti-photo', jpeg: 'ti-photo',
    mp3: 'ti-microphone', wav: 'ti-microphone', m4a: 'ti-microphone', webm: 'ti-microphone', mp4: 'ti-microphone',
    docx: 'ti-file-word', srt: 'ti-file-text', vtt: 'ti-file-text',
  };

  /* ---------- helpers ---------- */

  // Stops user text from being run as HTML
  function esc(value) {
    return String(value ?? '').replace(/[&<>"']/g, (c) =>
      ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }
  const label = (s) => String(s ?? '').replace(/_/g, ' ');

  // Every call goes through here. A 401 means the login expired.
  async function api(path, options = {}) {
    if (typeof options.body === 'string') options = { headers: { 'Content-Type': 'application/json' }, ...options };
    try {
      const res = await fetch('/api' + path, options);
      if (res.status === 401) { sessionStorage.removeItem('dpa_user'); location.replace('/login'); }
      const body = await res.json().catch(() => ({}));
      return { ok: res.ok, status: res.status, body };
    } catch {
      return { ok: false, status: 0, body: { error: 'Cannot reach the server. Is it running?' } };
    }
  }
  const sendJson = (method, body) => ({ method, body: JSON.stringify(body) });

  // Calendar dates (deadline, review date) are stored as midnight UTC: read only the date part, so the day never shifts.
  function day(iso) {
    if (!iso) return '';
    const [y, m, d] = String(iso).slice(0, 10).split('-').map(Number);
    const date = new Date(y, m - 1, d);
    return isNaN(date) ? '' : date.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
  }
  // Moments come from MongoDB in UTC, sometimes without a zone: show them in the user's local time.
  function moment(iso) {
    return new Date(/Z$|[+-]\d\d:\d\d$/.test(iso) ? iso : iso + 'Z');
  }
  function time(iso) {
    const date = iso ? moment(iso) : NaN;
    return isNaN(date) ? '' : date.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
  }

  function badge(text, color, icon) {
    return `<span class="badge" style="--c:${color || 'var(--muted)'}">${icon ? `<i class="ti ${icon}" aria-hidden="true"></i>` : ''}${esc(label(text))}</span>`;
  }
  function statusBadge(status) {
    const [text, color, icon] = STATUS[status] || [status || 'draft', 'var(--muted)', 'ti-point'];
    return badge(text, color, icon);
  }
  // "Impact ▮▮▯ High": the word is always there, so colour is never the only signal
  function levelBars(name, level) {
    const [text, color, n] = LEVELS[level] || [level, 'var(--muted)', 0];
    return `<span class="level" style="--c:${color}">${esc(name)} <span class="bars" aria-hidden="true">${[1, 2, 3].map((i) =>
      `<span class="${i <= n ? 'on' : ''}"></span>`).join('')}</span> <b style="color:${color}">${esc(text)}</b></span>`;
  }
  function empty(icon, text, more = '') {
    return `<div class="empty big"><i class="ti ${icon}" aria-hidden="true"></i><p>${text}</p>${more}</div>`;
  }
  const loading = '<div class="empty big"><div class="spinner" role="img" aria-label="Loading"></div><p>Loading…</p></div>';

  // One row of a timeline, used by the history page, the dashboard and the decision page
  function eventRow(e, extra = '') {
    const [icon, color, name] = EVENTS[e.type] || ['ti-point', 'var(--muted)', label(e.type)];
    return `<li><div class="dot" style="--c:${color}" title="${esc(name)}"><i class="ti ${icon}" aria-hidden="true"></i></div>
      <div><div class="what">${esc(e.description)}</div>
      <div class="when"><span>${esc(time(e.at))}</span><span>${e.actor ? 'By ' + esc(e.actor) : 'Person not recorded'}</span></div>${extra}</div></li>`;
  }

  // The approval chain as numbered steps, used by the approvals page and the decision page
  function approvalSteps(chain) {
    if (!chain.approval_steps.length) return '<p class="empty">No approvers assigned yet.</p>';
    const icon = { approved: 'ti-check', rejected: 'ti-x', changes_requested: 'ti-arrow-back-up' };
    return `<ol class="steps">${chain.approval_steps.map((s) => {
      const now = chain.waiting_for_id === s.approver_id && s.status === 'pending';
      return `<li class="${esc(s.status)}${now ? ' now' : ''}"><span class="dot">${icon[s.status] ? `<i class="ti ${icon[s.status]}" aria-hidden="true"></i>` : s.order}</span>
        <div><div class="head"><span class="title">${esc(s.approver_name)}</span>${now ? badge('Reviewing now', 'var(--accent-deep)', 'ti-clock') : statusBadge(s.status)}</div>
        ${s.comment ? `<p class="quote">“${esc(s.comment)}”</p>` : ''}
        ${s.acted_at ? `<div class="meta">${esc(time(s.acted_at))}</div>` : ''}</div></li>`;
    }).join('')}</ol>`;
  }

  // The sign-off log with what each approver saw, used by the approvals page and the decision page
  const CHANGE = { file_changed: 'file changed', removed: 'removed', added: 'added later' };
  function signoffTiles(signoffs) {
    return signoffs.map((s) => `<li class="item">
      <div class="person"><span class="avatar">${esc(initials(s.approver_name))}</span><div class="who"><div class="title">${esc(s.approver_name)}</div>
        <div class="small muted">Round ${esc(s.round)}, step ${esc(s.step)}</div></div>${statusBadge(s.action)}</div>
      ${s.comment ? `<p class="desc">“${esc(s.comment)}”</p>` : ''}
      ${s.acknowledged_risks.length ? `<div class="notice" style="margin:12px 0 0"><i class="ti ti-eye-check" aria-hidden="true"></i> Acknowledged High risks: ${s.acknowledged_risks.map(esc).join('; ')}</div>` : ''}
      ${s.snapshot ? `<details class="reading"><summary>Snapshot: ${s.snapshot.evidence.length} evidence file(s), ${s.snapshot.risk_notes.length} risk note(s)</summary>
        ${s.snapshot.evidence.map((e) => `<p><strong>${esc(e.title)}</strong><br><span class="mono">ID ${esc(e.evidence_id)}<br>SHA-256 ${esc(e.sha256 || 'no file')}</span></p>`).join('')}
        ${s.snapshot.risk_notes.map((n) => `<p>${badge(n.severity + ' risk', (LEVELS[n.severity] || [])[1])} ${esc(n.text)}</p>`).join('')}</details>` : ''}
      ${(s.evidence_changes || []).length ? `<div class="meta">${s.evidence_changes.map((c) => badge(`${c.title}: ${CHANGE[c.change] || c.change}`, 'var(--err)', 'ti-alert-triangle')).join('')}</div>` : ''}
      <div class="meta"><span><i class="ti ti-calendar-check" aria-hidden="true"></i> Signed ${esc(time(s.signed_at))}</span></div>
    </li>`).join('');
  }

  function initials(name) {
    return String(name || '?').trim().split(/\s+/).slice(0, 2).map((w) => w[0]).join('').toUpperCase();
  }

  /* ---------- decision cards (dashboard and All decisions) ---------- */

  function decisionCard(d) {
    const url = `/decision?decision=${encodeURIComponent(d._id)}`;
    return `<article class="decision-card">
      <div class="top">${statusBadge(d.status)}${LEVELS[d.importance] ? badge(LEVELS[d.importance][0] + ' importance', LEVELS[d.importance][1]) : ''}</div>
      <h3><a href="${url}">${esc(d.title || 'Untitled decision')}</a></h3>
      <p class="about">${esc(d.description)}</p>
      <div class="meta">${d.proposed_by ? `<span><i class="ti ti-user" aria-hidden="true"></i> ${esc(d.proposed_by)}</span>` : ''}
        ${d.decision_date ? `<span><i class="ti ti-calendar" aria-hidden="true"></i> ${esc(day(d.decision_date))}</span>` : ''}</div>
      <div class="facts-row" data-card="${esc(d._id)}"><span class="skeleton"></span><span class="skeleton"></span><span class="skeleton"></span></div>
      <div class="foot"><a class="btn small" href="/graph?decision=${encodeURIComponent(d._id)}"><i class="ti ti-affiliate" aria-hidden="true"></i> Graph</a>
        <span class="actions"><a class="btn small primary" href="${url}">View details <i class="ti ti-arrow-right" aria-hidden="true"></i></a></span></div>
    </article>`;
  }

  function cardFacts(g) {
    const notes = g.decision.risk_notes || [], steps = g.decision.approval_steps || [];
    const worst = ['high', 'medium', 'low'].find((s) => notes.some((n) => n.severity === s));
    const count = (type) => g.nodes.filter((n) => n.type === type).length;
    const done = steps.filter((s) => s.status === 'approved').length;
    return `<div><b>${count('evidence')} file${count('evidence') === 1 ? '' : 's'}</b>Evidence</div>
      <div><b style="--c:${worst ? LEVELS[worst][1] : 'var(--muted)'}">${worst ? LEVELS[worst][0] : 'Not noted'}</b>${notes.length ? `${notes.length} risk note${notes.length === 1 ? '' : 's'}` : 'Risk'}</div>
      <div><b>${steps.length ? `${done} of ${steps.length}` : 'None yet'}</b>Approvals
        ${steps.length ? `<div class="progress" aria-hidden="true">${steps.map((s) => `<span class="${esc(s.status)}"></span>`).join('')}</div>` : ''}</div>`;
  }

  // Counts for a card come from the existing graph API, and only once the card is on screen.
  const seen = new IntersectionObserver((entries) => entries.filter((e) => e.isIntersecting).forEach(async ({ target }) => {
    seen.unobserve(target);
    const { ok, body } = await api(`/decisions/${target.dataset.card}/graph`);
    target.innerHTML = ok ? cardFacts(body) : '<div class="wide">Details could not be loaded.</div>';
  }), { rootMargin: '200px' });
  const watchCards = (box) => box.querySelectorAll('[data-card]').forEach((el) => seen.observe(el));

  // Importance is only in the intake list, the rest in the main list: join them by id.
  async function decisions() {
    const [all, intake] = await Promise.all([api('/decisions'), api('/intake/decisions')]);
    if (!all.ok) return { ok: false, error: all.body.error || 'Could not load decisions', list: [] };
    const more = new Map((intake.body.decisions || []).map((d) => [d._id, d]));
    return { ok: true, list: all.body.decisions.filter((d) => d.title).map((d) => ({ ...d, importance: more.get(d._id)?.importance })) };
  }

  // Run fn over items, a few at a time (each API call opens its own database connection).
  async function pool(items, fn, size = 5) {
    const out = [], queue = items.map((item, i) => [item, i]);
    await Promise.all(Array.from({ length: size }, async () => {
      for (let next; (next = queue.shift());) out[next[1]] = await fn(next[0]);
    }));
    return out;
  }

  /* ---------- confirm dialog (instead of the browser's grey box) ---------- */

  function confirm(title, text = '', action = 'Delete', danger = true) {
    return new Promise((resolve) => {
      const box = document.createElement('dialog');
      box.className = 'ask';
      box.setAttribute('aria-labelledby', 'ask-title');
      box.innerHTML = `<form method="dialog"><h2 id="ask-title">${esc(title)}</h2>${text ? `<p>${esc(text)}</p>` : ''}
        <div class="row-btns"><button class="btn plain" value="no" autofocus>Cancel</button>
        <button class="btn ${danger ? 'danger-fill' : 'primary'}" value="yes">${esc(action)}</button></div></form>`;
      box.addEventListener('close', () => { resolve(box.returnValue === 'yes'); box.remove(); });
      document.body.append(box);
      box.showModal();
    });
  }

  /* ---------- tabs: <div role="tablist"> buttons with data-tab, panels with data-panel. The hash remembers the tab. ---------- */

  function tabs(onShow) {
    const list = document.querySelector('[role=tablist]');
    const all = [...list.querySelectorAll('[role=tab]')];
    const names = all.map((t) => t.dataset.tab);
    all.forEach((t) => {
      const panel = document.querySelector(`[data-panel="${t.dataset.tab}"]`);
      t.id = `tab-${t.dataset.tab}`;
      panel.id = `panel-${t.dataset.tab}`;
      panel.setAttribute('role', 'tabpanel');
      panel.setAttribute('aria-labelledby', t.id);
      t.setAttribute('aria-controls', panel.id);
    });
    function show(name, save) {
      if (!names.includes(name)) name = names[0];
      all.forEach((t) => {
        const on = t.dataset.tab === name;
        t.setAttribute('aria-selected', on);
        t.tabIndex = on ? 0 : -1;
        document.getElementById(`panel-${t.dataset.tab}`).hidden = !on;
        if (on) list.scrollLeft = t.offsetLeft - list.offsetLeft - 60;
      });
      if (save) history.replaceState(null, '', location.pathname + location.search + '#' + name);
      markNav();
      if (onShow) onShow(name);
    }
    list.addEventListener('click', (e) => { const t = e.target.closest('[role=tab]'); if (t) show(t.dataset.tab, true); });
    list.addEventListener('keydown', (e) => {
      const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
      if (!step) return;
      const next = all[(all.indexOf(document.activeElement) + step + all.length) % all.length];
      show(next.dataset.tab, true);
      next.focus();
    });
    window.addEventListener('hashchange', () => show(location.hash.slice(1)));
    show(location.hash.slice(1));
    return show;
  }

  /* ---------- the chosen decision follows the user from page to page ---------- */

  const chosen = () => document.getElementById('decision-select')?.value || new URLSearchParams(location.search).get('decision') || '';

  // Pages call this after a decision is picked: keeps the address shareable and shows "Open decision".
  function decisionChanged(id) {
    const q = new URLSearchParams(location.search);
    if (id) q.set('decision', id); else q.delete('decision');
    history.replaceState(null, '', location.pathname + (q.size ? `?${q}` : '') + location.hash);
    const open = document.getElementById('open-decision');
    if (open) { open.hidden = !id; open.href = `/decision?decision=${encodeURIComponent(id || '')}`; }
  }

  /* ---------- shell ---------- */

  const NAV = [
    ['', [['/', 'Dashboard', 'ti-layout-dashboard']]],
    ['Decisions', [
      ['/decisions', 'All decisions', 'ti-stack-2'],
      ...(canCreate ? [['/intake#new', 'Create decision', 'ti-file-plus']] : []),
      ['/graph', 'Decision graph', 'ti-affiliate'],
      ['/timeline', 'Decision history', 'ti-timeline'],
      ['/why', 'Why did we do this?', 'ti-help-circle']]],
    ['Risk and evidence', [
      ['/intake#evidence', 'Evidence', 'ti-paperclip'],
      ['/assumptions', 'Assumptions', 'ti-bulb'],
      ['/intake#notes', 'Risk notes', 'ti-alert-triangle'],
      ['/review', 'Review and monitoring', 'ti-radar'],
      ['/meetings', 'Meeting transcripts', 'ti-microphone-2']]],
    ['Approvals', [
      ['/approvals', 'Approval requests', 'ti-shield-check'],
      ['/approvals#signoffs', 'Sign-off log', 'ti-signature']]],
    ['Workspace', [
      ['/tasks', 'Tasks', 'ti-checklist'],
      ['/alerts', 'Alerts', 'ti-bell'],
      ['/search', 'Search', 'ti-search']]],
    ['Results', [
      ['/outcome', 'Outcome tracking', 'ti-target'],
      ['/followup', 'Follow-up log', 'ti-history']]],
    ...(me.role === 'admin' ? [['Administration', [['/admin', 'Users and roles', 'ti-users']]]] : []),
  ];
  const NO_DECISION = ['/', '/decisions', '/intake#new', '/alerts', '/search', '/admin'];

  function markNav() {
    const here = location.pathname === '/decision' ? '/decisions' : location.pathname;
    const links = [...document.querySelectorAll('.side-nav a')];
    const exact = links.find((a) => a.dataset.to === here + location.hash);
    const active = exact || links.find((a) => a.dataset.to === here) || links.find((a) => a.dataset.to.split('#')[0] === here);
    links.forEach((a) => (a === active ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current')));
    const nav = document.querySelector('.side-nav');
    if (active && active.offsetTop + active.offsetHeight > nav.scrollTop + nav.clientHeight) nav.scrollTop = active.offsetTop - nav.clientHeight / 2;
  }

  function shell() {
    document.body.classList.add('shell');
    if (localStorage.getItem('dpa_nav') === 'mini') document.body.classList.add('nav-mini');
    document.body.insertAdjacentHTML('afterbegin', `
      <a class="skip" href="#page">Skip to content</a>
      <aside class="sidebar" id="sidebar">
        <a class="brand" href="/">${LOGO}<span>Decision<br>Provenance Agent</span></a>
        <nav class="side-nav" aria-label="Main">${NAV.map(([group, links]) => `${group ? `<h2>${group}</h2>` : ''}${links.map(([to, text, icon]) =>
          `<a href="${to}" data-to="${to}" title="${text}"><i class="ti ${icon}" aria-hidden="true"></i><span>${text}</span></a>`).join('')}`).join('')}</nav>
        <button class="collapse" type="button" id="nav-collapse" title="Collapse or expand the menu"><i class="ti ti-layout-sidebar-left-collapse" aria-hidden="true"></i><span>Collapse menu</span></button>
      </aside>
      <header class="topbar">
        <button class="icon-btn menu-btn" type="button" id="nav-open" aria-label="Open menu" aria-controls="sidebar" aria-expanded="false"><i class="ti ti-menu-2" aria-hidden="true"></i></button>
        ${location.pathname === '/search' ? '' : `<form class="top-search" action="/search" role="search"><i class="ti ti-search" aria-hidden="true"></i>
          <input type="search" name="q" maxlength="100" placeholder="Search decisions and transcripts" aria-label="Search decisions and transcripts" autocomplete="off"></form>`}
        <div class="top-right">
          <a class="icon-btn" href="/alerts" id="bell" aria-label="Notifications"><i class="ti ti-bell" aria-hidden="true"></i></a>
          <details class="user"><summary><span class="avatar">${esc(initials(me.name))}</span><span class="name">${esc(me.name)}</span><i class="ti ti-chevron-down" aria-hidden="true"></i></summary>
            <div class="menu"><strong>${esc(me.name)}</strong><p>${esc(me.email)}</p><p>Role: ${esc(me.role)}</p>
            <button class="btn small" type="button" id="logout-btn"><i class="ti ti-logout" aria-hidden="true"></i> Log out</button></div></details>
        </div>
      </header>`);
    markNav();

    const $ = (id) => document.getElementById(id);
    $('nav-collapse').addEventListener('click', () => {
      localStorage.setItem('dpa_nav', document.body.classList.toggle('nav-mini') ? 'mini' : 'full');
    });
    function openNav(open) {
      document.body.classList.toggle('nav-open', open);
      $('nav-open').setAttribute('aria-expanded', open);
      document.querySelector('.scrim')?.remove();
      if (!open) { $('nav-open').focus(); return; }
      const scrim = document.createElement('button');
      scrim.className = 'scrim';
      scrim.setAttribute('aria-label', 'Close menu');
      scrim.addEventListener('click', () => openNav(false));
      $('sidebar').after(scrim);
      document.querySelector('.side-nav a').focus();
    }
    $('nav-open').addEventListener('click', () => openNav(true));
    const user = document.querySelector('.user');
    document.addEventListener('keydown', (e) => {
      if (e.key !== 'Escape') return;
      if (document.body.classList.contains('nav-open')) openNav(false);
      user.open = false;
    });
    document.addEventListener('click', (e) => { if (!user.contains(e.target)) user.open = false; });

    // Take the chosen decision along to pages that work on one decision
    document.querySelector('.side-nav').addEventListener('click', (e) => {
      const a = e.target.closest('a');
      if (!a) return;
      const id = chosen(), [path, hash] = a.dataset.to.split('#');
      if (id && !NO_DECISION.includes(a.dataset.to)) a.href = `${path}?decision=${encodeURIComponent(id)}${hash ? '#' + hash : ''}`;
      else a.href = a.dataset.to;
      if (document.body.classList.contains('nav-open')) openNav(false);
    });

    $('logout-btn').addEventListener('click', async () => {
      await fetch('/api/auth/logout', { method: 'POST' }).catch(() => {});
      sessionStorage.removeItem('dpa_user');
      location.replace('/login');
    });
    document.addEventListener('DOMContentLoaded', () => {
      const bar = document.querySelector('.context');
      if (bar && $('decision-select')) $('decision-select').insertAdjacentHTML('afterend',
        '<a class="btn small" id="open-decision" hidden>Open decision <i class="ti ti-arrow-right" aria-hidden="true"></i></a>');
      loadBell();
    });
  }

  // Sifat: unread alerts on the bell (asking for them also runs the deadline check if it is due)
  async function loadBell() {
    const { ok, body } = await api('/notifications?unread=1');
    document.querySelectorAll('#bell .count, .side-nav .count').forEach((el) => el.remove());
    const n = ok ? body.unread : 0;
    document.getElementById('bell').setAttribute('aria-label', n ? `Notifications, ${n} unread` : 'Notifications');
    if (!n) return;
    const count = `<span class="count">${n > 99 ? '99+' : n}</span>`;
    document.getElementById('bell').insertAdjacentHTML('beforeend', count);
    document.querySelector('.side-nav [data-to="/alerts"]').insertAdjacentHTML('beforeend', count);
  }

  if (me.name && location.pathname !== '/login') shell();

  return { me, canCreate, LOGO, STATUS, LEVELS, EVENTS, INTEGRITY, FILE_ICONS, esc, label, api, sendJson, day, moment, time, badge, statusBadge, levelBars, empty, loading,
    eventRow, approvalSteps, signoffTiles, initials, decisionCard, watchCards, decisions, pool, confirm, tabs, chosen, decisionChanged, loadBell };
})();
