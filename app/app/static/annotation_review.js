(function () {
  'use strict';
  const $ = id => document.getElementById(id);
  let state, batch = null, index = 0, labels = [], dirty = false, saving = false, selection = null;
  let draftTimer = null, draftPending = false, draftFailed = false;
  const onThisTab = () => document.body.dataset.page === 'reviews';
  const node = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined) e.textContent = text; if (cls) e.className = cls; return e; };
  function message(text, error = false) { $('feedback').textContent = text; $('feedback').className = 'feedback' + (error ? ' error' : ''); $('feedback').hidden = !text; }
  async function api(path, data, keepalive) {
    const options = data === undefined ? {} : {method:'POST', headers:{'X-Workflow-Request':'1'}, keepalive:!!keepalive};
    if (data instanceof FormData) options.body = data;
    else if (data !== undefined) { options.headers['Content-Type'] = 'application/json'; options.body = JSON.stringify(data); }
    const response = await fetch('/api/workflow' + path, options);
    const value = await response.json();
    if (!response.ok) throw new Error(value.error || 'The change could not be saved.');
    return value;
  }
  const copy = value => JSON.parse(JSON.stringify(value));
  const card = () => batch.cards[index];
  function option(select, value, text = value) { const e = node('option', text); e.value = value; select.append(e); }
  function safeLink(file, text) {
    const e = node('a', text);
    if (file && /^\/api\/workflow\/downloads\/[a-zA-Z0-9_-]+$/.test(file.download_url)) e.href = file.download_url;
    return e;
  }
  function field(parent, title, input) { const label = node('label'); input.setAttribute('aria-label',title); label.append(node('span', title), input); parent.append(label); }
  function select(values, value, change) { const e = node('select'); values.forEach(v => option(e,v)); e.value = value || values[0] || ''; e.addEventListener('change', () => change(e.value)); return e; }
  function changed() { dirty = true; saveState('Unsaved changes · kept as a draft until you save a decision or discard them.'); controls(); scheduleDraft(); }
  const draftPath = () => '/review-batches/' + encodeURIComponent(batch.id) + '/draft';
  function scheduleDraft() { clearTimeout(draftTimer); draftPending = true; draftTimer = setTimeout(saveDraft,400); }
  async function saveDraft(leaving) {
    clearTimeout(draftTimer);
    if (!batch || !dirty || !draftPending) return;
    draftPending = false;
    const data = {query_id:card().query_id, revision:batch.revision, labels};
    try { await api(draftPath(),{draft:data},leaving === true && JSON.stringify(data).length < 60000); draftFailed = false; }
    catch(error) { draftFailed = true; saveState('Draft not saved: ' + error.message); }
  }
  function clearDraft() {
    clearTimeout(draftTimer); draftPending = false; draftFailed = false;
    return api(draftPath(),{draft:null}).catch(() => {});
  }
  function saveState(text) { $('review-save-state').textContent = text; }
  function controls() {
    const blocked = dirty || saving;
    $('previous-query').disabled = blocked || index === 0;
    $('next-query').disabled = blocked || !batch || index >= batch.cards.length - 1;
    $('pending-query').disabled = blocked || !batch || !batch.cards.some(c => !c.decision);
    $('review-batch').disabled = blocked;
    $('export-review').disabled = blocked || !batch || !batch.counts.eligible;
    $('team-export-review').disabled = blocked || !batch || !batch.counts.eligible;
    $('discard-review').hidden = !dirty;
    $('discard-review').disabled = saving;
    document.querySelectorAll('[data-review-status]').forEach(b => { b.disabled = saving; });
    $('import-review').disabled = blocked;
    $('review-editing').disabled = saving;
    $('review-reviewer').disabled = saving;
    document.querySelectorAll('.dictionary-action').forEach(b => { b.disabled = blocked; });
    $('open-dictionary').disabled = blocked;
  }
  function renderHighlights() {
    const query = card().query, chars = Array.from(query), target = $('raw-review-query');
    target.replaceChildren();
    let cursor = 0;
    labels.slice().sort((a,b) => a.start - b.start).forEach(label => {
      if (!Number.isInteger(label.start) || !Number.isInteger(label.end) || label.start < cursor || label.end > chars.length) return;
      target.append(document.createTextNode(chars.slice(cursor,label.start).join('')));
      const mark = node('mark',chars.slice(label.start,label.end).join(''));
      mark.title = label.attribute || label.role; target.append(mark); cursor = label.end;
    });
    target.append(document.createTextNode(chars.slice(cursor).join('')));
  }
  function renderLabels() {
    const target = $('review-labels'); target.replaceChildren();
    if (!labels.length) target.append(node('p','No labels in this draft. Use “No attributes” to explicitly approve an empty query.','hint'));
    labels.forEach((label, i) => {
      const row = node('article',undefined,'review-label');
      const heading = node('div',undefined,'section-heading');
      heading.append(node('strong', '“' + Array.from(card().query).slice(label.start,label.end).join('') + '”'));
      const remove = node('button','Remove'); remove.type = 'button'; remove.addEventListener('click', () => { labels.splice(i,1); changed(); renderLabels(); renderHighlights(); }); heading.append(remove); row.append(heading);
      const use = node('button','Use selected query text'); use.type = 'button'; use.addEventListener('click', () => {
        if (!selection) return message('Select the exact text in the raw query first.',true);
        label.start = selection.start; label.end = selection.end; changed(); renderLabels(); renderHighlights();
      }); heading.insertBefore(use,remove);
      const grid = node('div',undefined,'two-column');
      field(grid,'Label type',select(batch.roles,label.role,value => { label.role = value; label.attribute = value === 'ATTRIBUTE' ? batch.attributes[0] : null; label.normalized_value = ''; changed(); renderLabels(); renderHighlights(); }));
      if (label.role === 'ATTRIBUTE') field(grid,'Approved attribute',select(batch.attributes,label.attribute,value => { label.attribute = value; label.normalized_value = ''; changed(); renderLabels(); renderHighlights(); }));
      const allowed = label.role === 'ATTRIBUTE' && batch.allowed_values[label.attribute];
      if (allowed && allowed.length) {
        const input = select(['',...allowed],label.normalized_value,value => { label.normalized_value = value; changed(); });
        input.options[0].textContent = 'Choose an approved value'; field(grid,'Normalized value',input);
      } else {
        const input = node('input'); input.value = label.normalized_value || ''; input.addEventListener('input', () => { label.normalized_value = input.value; changed(); }); field(grid,'Normalized value',input);
      }
      field(grid,'Request type',select(batch.requests,label.request_type,value => { label.request_type = value; changed(); }));
      row.append(grid); target.append(row);
    });
  }
  function describeLabels(target, items) {
    if (!items.length) { target.append(node('p','No resolved AI labels. An empty suggestion still needs your explicit review.','hint')); return; }
    const list = node('ul',undefined,'compact');
    items.forEach(label => {
      const text = label.text === undefined ? Array.from(card().query).slice(label.start,label.end).join('') : label.text;
      const li = node('li','“' + text + '” · ' + (label.attribute || label.role) + ' · ' + (label.normalized_value || '(no value)') + ' · ' + (label.request_type || '(no request type)'));
      if (label.confidence != null || label.evidence || label.notes) li.append(node('p', [label.confidence != null ? 'AI confidence: ' + label.confidence : '',label.evidence,label.notes].filter(Boolean).join(' · '),'hint'));
      list.append(li);
    }); target.append(list);
  }
  const plural = (n, one, many) => n + ' ' + (n === 1 ? one : many);
  function dictionaryMessage(text, error = false) { const e = $('dictionary-feedback'); e.textContent = text; e.className = 'feedback' + (error ? ' error' : ''); e.hidden = !text; }
  function openDictionary() {
    if (!batch || !(batch.phrases || []).length || $('dictionary-dialog').open) return;
    $('dictionary-reviewer').value = $('review-reviewer').value;
    dictionaryMessage(''); renderDictionary(); controls(); $('dictionary-dialog').showModal();
  }
  function renderDictionary() {
    const phrases = batch ? batch.phrases || [] : [];
    $('review-dictionary-summary').hidden = !phrases.length;
    if (!phrases.length) { if ($('dictionary-dialog').open) $('dictionary-dialog').close(); return; }
    const decided = phrases.filter(p => p.status !== 'pending').length;
    const fromDictionary = batch.cards.filter(c => c.decision && c.decision.source === 'dictionary').length;
    const progress = decided + ' of ' + phrases.length + ' phrases decided · ' + plural(fromDictionary, 'query', 'queries') + ' approved';
    $('dictionary-progress').textContent = progress; $('dictionary-summary-progress').textContent = progress;
    $('dictionary-remaining').textContent = plural(batch.counts.pending, 'query is', 'queries are') + ' left to review one by one.';
    const target = $('dictionary-rows'); target.replaceChildren();
    const shown = $('dictionary-undecided').checked ? phrases.filter(p => p.status === 'pending') : phrases;
    if (!shown.length) { const row = node('tr'), cell = node('td','Every phrase has a decision. Clear the box above to see them.','hint'); cell.colSpan = 6; row.append(cell); target.append(row); }
    shown.forEach(phrase => {
      const row = node('tr'), text = node('td');
      text.append(node('strong','“' + phrase.text + '”'),node('p','e.g. ' + phrase.examples.join(' · '),'hint'));
      const decision = node('td');
      const button = (title, status) => { const b = node('button',title,'dictionary-action'); b.type = 'button'; b.addEventListener('click',() => decidePhrase(phrase,status)); decision.append(b,document.createTextNode(' ')); };
      if (phrase.status === 'pending') { button('Approve','approved'); button('Reject','rejected'); }
      else { decision.append(node('span',phrase.status,'badge ' + (phrase.status === 'approved' ? 'approved' : 'draft')),document.createTextNode(' ')); button('Undo','pending'); }
      const cell = (title, value) => { const e = node('td',value); e.dataset.label = title; return e; };
      row.append(text,cell('Label',phrase.attribute || phrase.role),cell('Value',phrase.normalized_value || '(no value)'),
                 cell('Request',phrase.request_type || ''),cell('Queries',String(phrase.queries)),decision);
      target.append(row);
    });
  }
  async function decidePhrase(phrase, status) {
    if (dirty || saving) return dictionaryMessage('Save or discard the current query first.',true);
    const reviewer = $('dictionary-reviewer').value.trim();
    if (!reviewer) { $('dictionary-reviewer').focus(); return dictionaryMessage('Enter the name of the human reviewer before saving.',true); }
    $('review-reviewer').value = reviewer;
    saving = true; controls(); dictionaryMessage('');
    try {
      const result = await api('/review-batches/' + encodeURIComponent(batch.id) + '/phrases',{
        revision:batch.revision, reviewed_by:reviewer, phrases:[{id:phrase.id,status}]
      });
      batch = result.batch; $('review-export-result').hidden = true;
      try { localStorage.setItem('capstone-reviewer',reviewer); } catch (_) { /* Saving works without browser storage. */ }
      const done = {approved:'Approved', rejected:'Rejected', pending:'Undid the decision on'}[status] + ' “' + phrase.text + '”.';
      const applied = result.applied;
      dictionaryMessage([done, applied.approved ? plural(applied.approved, 'more query is', 'more queries are') + ' now approved.' : '',
                         applied.reverted ? plural(applied.reverted, 'query is', 'queries are') + ' back to pending.' : ''].filter(Boolean).join(' '));
    } catch(error) { dictionaryMessage(error.message,true); }
    finally { saving = false; renderCard(); }
  }
  function renderCard() {
    const current = card();
    selection = null; $('selection-description').textContent = 'Select text in the query to add a missing label or adjust an existing span.';
    labels = copy(current.decision && ['approved','empty'].includes(current.decision.status) ? current.decision.labels : current.ai_labels || []);
    dirty = false;
    $('review-card').hidden = false;
    const c = batch.counts, decided = c.total - c.pending;
    const queueOption = Array.from($('review-batch').options).find(o => o.value === batch.id);
    if (queueOption) queueOption.textContent = batch.category_name + ' · ' + batch.id.slice(0,8) + ' · ' + c.eligible + '/' + c.total + ' eligible';
    $('review-progress').textContent = 'Query ' + (index+1) + ' of ' + c.total + ' · ' + decided + ' reviewed · ' + c.eligible + ' eligible · ' + c.pending + ' pending';
    $('review-progress-bar').max = c.total; $('review-progress-bar').value = decided;
    $('review-status').textContent = current.decision ? current.decision.status + ' · ' + current.decision.reviewed_by + (current.decision.source === 'dictionary' ? ' · from the dictionary' : '') : 'Pending human review';
    $('ai-suggestions').replaceChildren(node('p','Original AI suggestions · provisional until you approve','notice'));
    describeLabels($('ai-suggestions'),current.ai_labels || []);
    if (current.suggestion_error) $('ai-suggestions').append(node('p',current.suggestion_error,'error-text'));
    const evidence = $('review-evidence'); evidence.replaceChildren();
    function details(title,value) { const d = node('details'); d.append(node('summary',title),node('pre',JSON.stringify(value,null,2))); evidence.append(d); }
    details('Catalogue / SKU evidence · reviewer context only',current.evidence || {});
    details('Original AI annotation details',current.ai_rows || current.original_suggestion || current.ai_labels || []);
    details('Saved human decision history',current.history || []);
    $('review-downloads').replaceChildren(safeLink(batch.original_workbook,'Download original AI workbook'));
    renderLabels(); renderHighlights(); renderDictionary();
    saveState(current.decision ? 'Saved locally · ' + new Date(current.decision.reviewed_at * 1000).toLocaleString() : 'Loaded · no human decision saved');
    controls();
  }
  async function loadBatch(id) {
    if (!id) { batch = null; $('review-card').hidden = true; $('review-dictionary-summary').hidden = true; if ($('dictionary-dialog').open) $('dictionary-dialog').close(); return; }
    saving = true; controls(); $('review-export-result').hidden = true; saveState('Loading review queue…');
    try {
      batch = await api('/review-batches/' + encodeURIComponent(id));
      const draft = batch.draft;
      const drafted = draft && draft.revision === batch.revision ? batch.cards.findIndex(c => c.query_id === draft.query_id) : -1;
      index = drafted >= 0 ? drafted : Math.max(0,batch.cards.findIndex(c => !c.decision)); renderCard();
      if (drafted >= 0) { labels = copy(draft.labels); dirty = true; renderLabels(); renderHighlights(); saveState('Restored your unsaved edits on this query.'); }
      if (onThisTab()) message(batch.stale ? 'This batch uses an older dictionary approval. Import a workbook generated with the current approved dictionary before saving decisions.' : '');
    } finally { saving = false; controls(); }
  }
  async function refreshBatches(preferred) {
    const result = await api('/review-batches');
    const target = $('review-batch'); target.replaceChildren(); option(target,'','Choose a saved review batch');
    result.batches.forEach(b => option(target,b.id,b.category_name + ' · ' + (b.name || b.id.slice(0,8)) + ' · ' + b.counts.eligible + '/' + b.counts.total + ' eligible'));
    if (preferred) { target.value = preferred; await loadBatch(preferred); }
    else if (result.batches.length) { target.value = result.batches[result.batches.length-1].id; await loadBatch(target.value); }
    else if (onThisTab()) message('Upload an AI-filled workbook to start a review queue.');
  }
  function fillBatches(batches) {
    const target = $('review-batch'), current = target.value; target.replaceChildren(); option(target,'','Choose a saved review batch');
    batches.forEach(b => option(target,b.id,b.category_name + ' · ' + (b.name || b.id.slice(0,8)) + ' · ' + b.counts.eligible + '/' + b.counts.total + ' eligible'));
    target.value = current;
  }
  async function sync() {
    state = await api('/state');
    const category = $('review-category').value, generation = $('review-generation').value;
    fillCategories(); generationOptions();
    if (Array.from($('review-generation').options).some(o => o.value === generation) && $('review-category').value === category) $('review-generation').value = generation;
    const result = await api('/review-batches');
    fillBatches(result.batches);
    if (!batch && result.batches.length) { $('review-batch').value = result.batches[result.batches.length-1].id; await loadBatch($('review-batch').value); }
    else if (!batch) message('Upload an AI-filled workbook to start a review queue.');
    else if (!dirty && !saving) {
      const fresh = await api('/review-batches/' + encodeURIComponent(batch.id));
      if (!dirty && !saving && (fresh.revision !== batch.revision || fresh.stale !== batch.stale)) { batch = fresh; renderCard(); }
      if (batch.stale) message('This batch uses an older dictionary approval. Import a workbook generated with the current approved dictionary before saving decisions.');
    }
  }
  async function save(status) {
    if (saving) return;
    const reviewer = $('review-reviewer').value.trim();
    if (!reviewer) return message('Enter the name of the human reviewer before saving.',true);
    clearTimeout(draftTimer); draftPending = false;
    saving = true; controls(); saveState('Saving…'); message('');
    const submittedIndex = index;
    try {
      const result = await api('/review-batches/' + encodeURIComponent(batch.id) + '/queries/' + encodeURIComponent(card().query_id),{
        revision:batch.revision, status, labels:status === 'approved' ? labels : [], reviewed_by:reviewer
      });
      batch = result; dirty = false; draftFailed = false; $('review-export-result').hidden = true;
      try { localStorage.setItem('capstone-reviewer',reviewer); } catch (_) { /* Saving works without browser storage. */ }
      index = Math.min(submittedIndex + 1,batch.cards.length-1); renderCard(); $('review-card').scrollIntoView({block:'start'});
      message('Saved ' + status + ' decision for query ' + (submittedIndex+1) + '.',false);
    } catch(error) { saveState('Save failed · your draft is still on this card'); message(error.message,true); }
    finally { saving = false; controls(); }
  }
  function generationOptions() {
    const category = state.categories.find(c => c.id === $('review-category').value);
    const target = $('review-generation'); target.replaceChildren(); option(target,'','Choose the original generated workbook');
    if (category) category.generated.forEach(g => option(target,g.id,g.workbook.name + ' · ' + new Date(g.created_at * 1000).toLocaleString()));
    if (target.options.length > 1) target.selectedIndex = target.options.length-1;
  }
  function fillCategories() {
    const target = $('review-category'), current = target.value; target.replaceChildren();
    option(target,'','Choose a category');
    state.categories.forEach(c => option(target,c.id,c.name));
    target.value = new URLSearchParams(location.search).get('category') || current;
  }
  async function init() {
    try {
      state = await api('/state');
      fillCategories(); generationOptions();
      $('review-category').addEventListener('change',generationOptions);
      try { $('review-reviewer').value = localStorage.getItem('capstone-reviewer') || $('review-reviewer').value; } catch (_) { /* Optional convenience only. */ }
      await refreshBatches();
    } catch(error) { message(error.message,true); }
  }
  $('review-import').addEventListener('submit',async event => {
    event.preventDefault(); if (dirty || saving) return message('Save or discard the current changes first.',true);
    const button = $('import-review'); saving = true; controls(); message('Validating source queries, offsets and dictionary…');
    try {
      const result = await api('/categories/' + encodeURIComponent($('review-category').value) + '/reviewed',new FormData(event.target));
      await refreshBatches(result.batches[0].id);
      message('AI suggestions imported as provisional. No query is training eligible until you save a human decision.');
      $('ai-workbooks').value = ''; $('original-workbook').value = ''; originalChanged();
      state = await api('/state'); generationOptions();
      saving = false; openDictionary();
    } catch(error) { message(error.message,true); }
    finally { saving = false; controls(); button.disabled = false; }
  });
  $('review-batch').addEventListener('change',async event => {
    try { await loadBatch(event.target.value); } catch(error) { event.target.value = batch ? batch.id : ''; saveState('Queue loading failed · previous card retained'); message(error.message,true); }
  });
  $('previous-query').addEventListener('click',() => { if (!dirty && !saving && index > 0) { index--; renderCard(); $('review-card').scrollIntoView({block:'start'}); } });
  $('next-query').addEventListener('click',() => { if (!dirty && !saving && index < batch.cards.length-1) { index++; renderCard(); $('review-card').scrollIntoView({block:'start'}); } });
  $('pending-query').addEventListener('click',() => { if (!dirty && !saving) { const found = batch.cards.findIndex(c => !c.decision); if (found >= 0) { index = found; renderCard(); $('review-card').scrollIntoView({block:'start'}); } } });
  $('discard-review').addEventListener('click',() => { clearDraft(); renderCard(); });
  $('dictionary-undecided').addEventListener('change',() => { renderDictionary(); controls(); });
  $('open-dictionary').addEventListener('click',openDictionary);
  $('close-dictionary').addEventListener('click',() => $('dictionary-dialog').close());
  $('dictionary-dialog').addEventListener('close',() => {
    const found = batch ? batch.cards.findIndex(c => !c.decision) : -1;
    if (found >= 0 && !dirty && !saving) { index = found; renderCard(); }
    if (batch) message(plural(batch.counts.pending, 'query is', 'queries are') + ' left to review one by one.');
    $('review-card').scrollIntoView({block:'start'});
  });
  function originalChanged() {
    const uploading = !!$('original-workbook').value;
    $('review-generation').disabled = uploading; $('review-generation').required = !uploading;
  }
  $('original-workbook').addEventListener('change',originalChanged);
  document.querySelectorAll('[data-review-status]').forEach(b => b.addEventListener('click',() => save(b.dataset.reviewStatus)));
  function captureSelection() {
    const selected = window.getSelection(), raw = $('raw-review-query');
    if (!selected || selected.isCollapsed || !raw.contains(selected.anchorNode) || !raw.contains(selected.focusNode)) return;
    const range = selected.getRangeAt(0), prefix = document.createRange(); prefix.selectNodeContents(raw); prefix.setEnd(range.startContainer,range.startOffset);
    const start = Array.from(prefix.toString()).length, end = start + Array.from(range.toString()).length;
    selection = {start,end}; $('selection-description').textContent = 'Selected: “' + Array.from(card().query).slice(start,end).join('') + '”';
  }
  ['mouseup','keyup','touchend'].forEach(event => $('raw-review-query').addEventListener(event,captureSelection));
  $('add-review-label').addEventListener('click',() => {
    if (!selection) return message('Select the exact text in the raw query first.',true);
    labels.push({...selection,role:'ATTRIBUTE',attribute:batch.attributes[0],normalized_value:'',request_type:'Wanted'}); changed(); renderLabels(); renderHighlights();
  });
  $('export-review').addEventListener('click',async () => {
    if (dirty || saving) return;
    saving = true; controls(); saveState('Preparing human-approved training snapshot…');
    try {
      const result = await api('/review-batches/' + encodeURIComponent(batch.id) + '/export',{});
      batch = result.batch; renderCard();
      const target = $('review-export-result'); target.replaceChildren(node('p','Human-approved snapshot ready. Select it on Train extractor, then validate before training.'));
      target.append(safeLink(result.workbook,'Download approved workbook'),document.createTextNode(' · ')); const link = node('a','Open Train extractor'); link.href = '/training'; target.append(link); target.hidden = false;
      message('Saved snapshot with ' + batch.counts.eligible + ' human-approved queries. Pending, unsure and skipped queries are excluded.');
    } catch(error) { saveState('Snapshot failed'); message(error.message,true); }
    finally { saving = false; controls(); }
  });
  $('team-export-review').addEventListener('click',async () => {
    if (dirty || saving) return;
    saving = true; controls(); saveState('Exporting human-approved queries…');
    try {
      const result = await api('/review-batches/' + encodeURIComponent(batch.id) + '/team-export',{});
      batch = result.batch; renderCard();
      const target = $('review-export-result'); target.replaceChildren(node('p','Export saved to ' + result.folder + '. Push that folder, or send the zip.'));
      target.append(safeLink(result.zip,'Download zip')); target.hidden = false;
      message('Exported ' + batch.counts.eligible + ' human-approved queries. ' + (batch.counts.total - batch.counts.eligible) + ' not approved were left out.');
    } catch(error) { saveState('Export failed'); message(error.message,true); }
    finally { saving = false; controls(); }
  });
  document.addEventListener('tabshown',event => {
    saveDraft();
    if (event.detail.tab === 'reviews') sync().catch(error => message(error.message,true));
  });
  window.addEventListener('pagehide',() => saveDraft(true));
  window.addEventListener('beforeunload',event => { if (saving || draftFailed) { event.preventDefault(); event.returnValue = ''; } });
  init();
}());
