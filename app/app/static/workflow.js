(function () {
  'use strict';
  const $ = id => document.getElementById(id);
  const apiRoot = '/api/workflow';
  let state = {categories: [], jobs: [], active_categories: []};
  let profile = null;
  let fieldEditors = [];
  let validationKey = null;
  let polling = false;
  let pollTimer = null;
  let pollError = '';
  let renderedJobsKey = null;
  let draftTimer = null;
  let draftPending = false;
  let draftFailed = false;

  function node(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = String(text);
    return element;
  }
  function feedback(message, kind) {
    const target = $('feedback');
    target.textContent = message;
    target.className = 'feedback' + (kind ? ' ' + kind : '');
    target.hidden = !message;
  }
  async function request(path, body, method, keepalive) {
    const options = {method: method || (body === undefined ? 'GET' : 'POST'), headers: {}, keepalive: !!keepalive};
    if (body !== undefined) {
      options.headers['X-Workflow-Request'] = '1';
      if (body instanceof FormData) options.body = body;
      else {
        options.headers['Content-Type'] = 'application/json';
        options.body = JSON.stringify(body);
      }
    }
    const response = await fetch(apiRoot + path, options);
    let result;
    try { result = await response.json(); }
    catch (_) { throw new Error('The server returned an unreadable response. Try again or check the server log.'); }
    if (!response.ok) throw new Error(result.error || 'The request failed (' + response.status + ').');
    return result;
  }
  async function busy(button, label, action) {
    const previous = button.textContent;
    button.disabled = true;
    button.setAttribute('aria-busy', 'true');
    button.textContent = label;
    feedback(label);
    try { await action(); }
    catch (error) { feedback(error.message, 'error'); }
    finally {
      button.disabled = false;
      button.removeAttribute('aria-busy');
      button.textContent = previous;
      updateTrainButton();
      updateApprove();
    }
  }
  function selectedCategory(select) { return state.categories.find(item => item.id === $(select).value); }
  function remembered(key) { try { return localStorage.getItem(key) || ''; } catch (_) { return ''; } }
  function remember(key, value) { try { localStorage.setItem(key, value); } catch (_) { /* Optional convenience only. */ } }
  function fillSelect(select, items, placeholder, preferred) {
    const previous = preferred === undefined ? select.value : preferred;
    select.replaceChildren();
    const blank = node('option', '', placeholder);
    blank.value = '';
    select.append(blank);
    items.forEach(item => {
      const option = node('option', '', item.label || item.name || item.id);
      option.value = item.id;
      select.append(option);
    });
    if (items.some(item => item.id === previous)) select.value = previous;
  }
  function downloadLink(file, label) {
    if (!file) return null;
    const url = file.download_url || (file.id ? apiRoot + '/downloads/' + encodeURIComponent(file.id) : '');
    if (!url.startsWith(apiRoot + '/downloads/')) return null;
    const link = node('a', '', label || file.name || 'Download');
    link.href = url;
    return link;
  }
  function downloads(target, files) {
    const row = node('div', 'downloads');
    files.forEach(([file, label]) => { const link = downloadLink(file, label); if (link) row.append(link); });
    if (row.childElementCount) target.append(row);
  }
  function summaryTable(target, summary) {
    if (!summary) return;
    const labels = {included_queries: 'Queries', selected_event_count: 'Search events', catalog_rows: 'Catalogue rows', matched_sku_count: 'Matched SKUs', missing_sku_count: 'Missing SKUs', duplicate_sku_count: 'Duplicate SKUs', dropdown_attribute_count: 'Attribute dropdown choices'};
    const available = Object.entries(labels).filter(([key]) => summary[key] !== undefined);
    if (!available.length) return;
    const wrap = node('div', 'table-wrap');
    const table = node('table');
    const body = node('tbody');
    available.forEach(([key, label]) => { const row = node('tr'); row.append(node('th', '', label), node('td', '', summary[key])); body.append(row); });
    table.append(body); wrap.append(table); target.append(wrap);
  }
  function renderGeneration(target, value, heading) {
    const generation = value.generation || value;
    target.hidden = false;
    target.replaceChildren(node('h2', '', heading || 'Workbook ready'));
    const approved = generation.kind === 'approved' || generation.attribute_map_approved;
    target.append(node('span', 'badge ' + (approved ? 'approved' : 'draft'), approved ? 'Approved attribute names' : 'Draft · match attributes first'));
    summaryTable(target, generation.summary);
    downloads(target, [[generation.workbook || generation, approved ? 'Download workbook for AI review' : 'Download draft']]);
    const link = target.querySelector('.downloads a'); if (link && approved) link.className = 'button-link primary';
    const next = node('p', 'hint', 'Human-review fields are blank. Give the workbook to your AI to fill in, then import what it returns on ');
    const reviews = node('a', '', 'Review AI annotations'); reviews.href = '/reviews' + (generation.category_id ? '?category=' + encodeURIComponent(generation.category_id) : ''); next.append(reviews, '.');
    target.append(next);
  }
  async function loadState(silent) {
    const value = await request('/state');
    state = value;
    pollError = '';
    state.categories = state.categories || [];
    state.jobs = state.jobs || [];
    state.active_categories = state.active_categories || [];
    if (!silent) feedback('');
    return value;
  }
  function renderCategorySelect(select, preferred) {
    const queryCategory = new URLSearchParams(location.search).get('category');
    fillSelect($(select), state.categories, 'Choose a category', preferred === undefined ? ($(select).value || queryCategory || remembered('capstone-' + select)) : preferred);
    remember('capstone-' + select, $(select).value);
  }
  async function matchAttributes(categoryId) {
    window.showTab('/attributes');
    renderCategorySelect('attribute-category', categoryId);
    await loadProfile();
    if (profile && profile.category_id === categoryId) {
      feedback('Step 2 of 4 · Match attributes. Download the fields for the AI, upload the map it returns, check it, then approve to get the workbook for AI review.');
      window.scrollTo(0, 0);
    }
  }
  const PENDING = 'capstone-pending-category';
  function dialogError(id, message) { $(id).textContent = message || ''; $(id).hidden = !message; }
  function openInputs(category) {
    $('inputs-category').textContent = category.name;
    $('generate-form').reset(); dialogError('inputs-dialog-error'); $('query-field-wrap').hidden = true;
    $('generate-form').dataset.categoryId = category.id;
    $('inputs-back').hidden = !!category.catalog_id;
    $('inputs-replace').hidden = !category.catalog_id;
    $('inputs-dialog').showModal();
  }
  function openCategory(category) {
    $('category-form').reset(); dialogError('category-dialog-error');
    $('category-form').dataset.categoryId = category ? category.id : '';
    if (category) $('category-name').value = category.name;
    $('category-dialog').showModal();
  }
  function startCategory() {
    const pending = state.categories.find(item => item.id === remembered(PENDING) && !item.catalog_id);
    if (pending) return openInputs(pending);
    openCategory(null);
  }
  async function dialogStep(button, label, errorId, action) {
    const dialog = button.closest('dialog'), buttons = Array.from(dialog.querySelectorAll('button'));
    const previous = button.textContent;
    dialog.dataset.busy = '1'; buttons.forEach(item => { item.disabled = true; });
    button.textContent = label; dialogError(errorId);
    try { await action(); }
    catch (error) { dialogError(errorId, error.message); if (/query text field|query column/i.test(error.message)) { $('query-field-wrap').hidden = false; $('query-field').focus(); } }
    finally { delete dialog.dataset.busy; buttons.forEach(item => { item.disabled = false; }); button.textContent = previous; }
  }
  function initWorkbooks() {
    $('start-category').addEventListener('click', startCategory);
    document.querySelectorAll('[data-close-dialog]').forEach(button => button.addEventListener('click', () => {
      const dialog = button.closest('dialog');
      if (dialog === $('inputs-dialog')) remember(PENDING, '');
      dialog.close();
    }));
    document.querySelectorAll('dialog').forEach(dialog => dialog.addEventListener('cancel', event => {
      if (dialog.dataset.busy) event.preventDefault();
      else if (dialog === $('inputs-dialog')) remember(PENDING, '');
    }));
    $('inputs-back').addEventListener('click', () => {
      const category = state.categories.find(item => item.id === $('generate-form').dataset.categoryId);
      $('inputs-dialog').close(); openCategory(category);
    });
    $('back-to-inputs').addEventListener('click', async () => {
      if (!profile) return;
      await saveDraft();
      const category = state.categories.find(item => item.id === profile.category_id);
      if (category) openInputs(category);
    });
    $('category-form').addEventListener('submit', event => {
      event.preventDefault();
      const name = $('category-name').value.trim();
      if (!name) return;
      const editing = state.categories.find(item => item.id === $('category-form').dataset.categoryId);
      dialogStep($('category-next'), editing ? 'Saving…' : 'Creating…', 'category-dialog-error', async () => {
        let category = editing;
        if (editing && editing.name !== name) {
          await request('/categories/' + encodeURIComponent(editing.id) + '/rename', {name});
          await loadState(true);
          category = state.categories.find(item => item.id === editing.id);
        }
        if (!category) category = state.categories.find(item => item.name.toLocaleLowerCase() === name.toLocaleLowerCase());
        if (category && category.catalog_id && !editing) throw new Error('“' + category.name + '” already exists. Continue it on Review attributes or Review AI annotations.');
        if (!category) {
          const response = await request('/categories', {name});
          await loadState(true);
          category = state.categories.find(item => item.id === (response.category || response).id);
        }
        remember(PENDING, category.id);
        $('category-dialog').close();
        openInputs(category);
      });
    });
    $('generate-form').addEventListener('submit', event => {
      event.preventDefault();
      const categoryId = event.target.dataset.categoryId;
      const data = new FormData(event.target);
      if (!$('atc-file').files.length) data.delete('atc');
      if (!$('query-field').value.trim()) data.delete('query_field');
      dialogStep($('generate-button'), 'Reading the catalogue and queries…', 'inputs-dialog-error', async () => {
        await request('/categories/' + encodeURIComponent(categoryId) + '/generate', data);
        remember(PENDING, '');
        await loadState(true);
        $('inputs-dialog').close();
        await matchAttributes(categoryId);
      });
    });
  }
  function filePanel(generation) {
    const panel = node('article', 'file-row');
    const file = generation.workbook || generation;
    const title = node('div', 'job-title');
    title.append(node('strong', '', file.name || 'Workbook'), node('span', 'badge ' + generation.kind, generation.kind === 'approved' ? 'For AI review' : 'Draft · attribute matching only'));
    panel.append(title);
    if (generation.created_at) panel.append(node('p', 'hint', new Date(generation.created_at * 1000).toLocaleString() + (generation.summary && generation.summary.included_queries ? ' · ' + generation.summary.included_queries + ' queries' : '')));
    downloads(panel, [[file, generation.kind === 'draft' ? 'Download draft' : 'Download workbook for AI review']]);
    return panel;
  }
  async function renderFiles() {
    const target = $('saved-files');
    const batches = (await request('/review-batches')).batches;
    target.replaceChildren();
    if (!state.categories.length) { target.append(node('p', 'empty', 'Nothing saved yet. Start a category on Create workbook.')); return; }
    const activity = category => Math.max(0, ...(category.generated || []).map(item => item.created_at || 0), ...batches.filter(batch => batch.category_id === category.id).map(batch => batch.created_at || 0));
    state.categories.slice().sort((a, b) => activity(b) - activity(a)).forEach(category => {
      const panel = node('section', 'panel');
      panel.append(node('h2', '', category.name));
      const generated = category.generated || [];
      const ready = generated.filter(item => item.kind !== 'draft'), drafts = generated.filter(item => item.kind === 'draft');
      panel.append(node('h3', '', 'Workbooks for AI review'));
      if (!ready.length) panel.append(node('p', 'hint', drafts.length ? 'None yet. Approve the attribute map on Review attributes to create one.' : 'None yet.'));
      const newestFirst = ready.slice().reverse();
      if (newestFirst.length) { const current = filePanel(newestFirst[0]); current.querySelector('.job-title').append(node('span', 'badge approved', 'Current')); panel.append(current); }
      if (newestFirst.length > 1) {
        const older = node('details'); older.append(node('summary', '', 'Older workbooks (' + (newestFirst.length - 1) + ')'));
        newestFirst.slice(1).forEach(item => older.append(filePanel(item)));
        panel.append(older);
      }
      if (drafts.length) {
        const details = node('details'); details.append(node('summary', '', 'Drafts used for attribute matching (' + drafts.length + ')'));
        drafts.slice().reverse().forEach(item => details.append(filePanel(item)));
        panel.append(details);
      }
      const queues = batches.filter(batch => batch.category_id === category.id);
      panel.append(node('h3', '', 'Review queues and team exports'));
      if (!queues.length) panel.append(node('p', 'hint', 'No AI workbook imported yet.'));
      queues.forEach(batch => {
        const row = node('article', 'file-row');
        const title = node('div', 'job-title');
        title.append(node('strong', '', 'AI workbook imported ' + new Date(batch.created_at * 1000).toLocaleString()), node('span', 'badge', batch.counts.eligible + ' / ' + batch.counts.total + ' approved'));
        const result = node('div', 'hint');
        const exportButton = node('button', '', 'Export for the team'); exportButton.type = 'button'; exportButton.disabled = !batch.counts.eligible;
        exportButton.addEventListener('click', () => busy(exportButton, 'Exporting…', async () => {
          const exported = await request('/review-batches/' + encodeURIComponent(batch.id) + '/team-export', {});
          result.replaceChildren(node('p', '', 'Saved to ' + exported.folder + '. Push that folder, or send the zip.'));
          downloads(result, [[exported.zip, 'Download zip']]);
          feedback('Exported ' + exported.batch.counts.eligible + ' approved queries for the team.', 'success');
        }));
        const open = node('a', '', 'Open the review queue'); open.href = '/reviews?category=' + encodeURIComponent(category.id);
        const actions = node('div', 'review-actions'); actions.append(exportButton, open);
        row.append(title, actions, result);
        if (!batch.counts.eligible) row.append(node('p', 'hint', 'Approve queries in the review queue before exporting.'));
        panel.append(row);
      });
      const snapshots = (category.reviewed || []).filter(file => file.review_batch_id);
      if (snapshots.length) {
        const details = node('details'); details.append(node('summary', '', 'Training snapshots (' + snapshots.length + ')'));
        snapshots.slice().reverse().forEach(file => { const row = node('article', 'file-row'); row.append(node('strong', '', file.name), node('p', 'hint', (file.eligible_queries || 0) + ' approved of ' + file.total_queries + ' queries')); downloads(row, [[file, 'Download']]); details.append(row); });
        panel.append(details);
      }
      target.append(panel);
    });
  }
  function editorField(label, element) {
    const wrapper = node('div');
    const labelNode = node('label', '', label);
    labelNode.htmlFor = element.id;
    wrapper.append(labelNode, element);
    return wrapper;
  }
  function addSplitRule(editor, rule) {
    const row = node('div', 'split-rule');
    const index = editor.ruleIndex++;
    const value = node('input'); value.id = 'split-value-' + editor.index + '-' + index; value.value = rule ? rule.value : ''; value.placeholder = 'Exact catalogue value';
    const attribute = node('input'); attribute.id = 'split-attribute-' + editor.index + '-' + index; attribute.value = rule ? rule.attribute : ''; attribute.placeholder = 'Canonical attribute'; attribute.maxLength = 80; attribute.setAttribute('list', 'attribute-names');
    const remove = node('button', '', 'Remove'); remove.type = 'button'; remove.setAttribute('aria-label', 'Remove split rule for ' + editor.field.source); remove.addEventListener('click', () => { row.remove(); scheduleDraft(); });
    row.append(editorField('Exact value', value), editorField('Map to attribute', attribute), remove);
    editor.rules.append(row);
    return {value, attribute};
  }
  function createFieldEditor(field, index) {
    const panel = node('article', 'field-card');
    panel.append(node('h3', '', field.source));
    const evidence = node('div', 'evidence');
    const populated = node('p'); populated.append(node('strong', '', (field.fill_percent || 0) + '% filled'), ' · ' + (field.catalog_rows_with_value || 0).toLocaleString() + ' catalogue rows');
    const examples = node('p', '', 'Sample values: ' + ((field.sample_values || []).join(' · ') || 'No populated values'));
    evidence.append(populated, examples); panel.append(evidence);
    const status = node('p', 'hint'); panel.append(status);
    if ((field.possible_matches || []).length) {
      const details = node('details'); details.append(node('summary', '', 'Suggested overlaps (' + field.possible_matches.length + ')'));
      const list = node('ul', 'overlaps');
      field.possible_matches.forEach(match => list.append(node('li', '', match.source + ' — ' + match.reason + '; ' + match.shared_value_percent + '% frequent-value overlap')));
      details.append(list); panel.append(details);
    }
    const decision = node('select'); decision.id = 'decision-' + index;
    [['', 'Choose a reviewed decision'], ['keep', 'Keep distinct'], ['map', 'Map to attribute'], ['split', 'Split by value'], ['ignore', 'Ignore']].forEach(([value, text]) => { const option = node('option', '', text); option.value = value; decision.append(option); });
    const canonical = node('input'); canonical.id = 'attribute-' + index; canonical.maxLength = 80; canonical.setAttribute('list', 'attribute-names'); canonical.value = field.attribute || field.suggested_name || '';
    const canonicalWrapper = editorField('Canonical attribute name', canonical);
    const controls = node('div', 'two-column'); controls.append(editorField('Field decision', decision), canonicalWrapper); panel.append(controls);
    const split = node('div'); split.hidden = true;
    const fallback = node('input'); fallback.id = 'fallback-' + index; fallback.maxLength = 80; fallback.setAttribute('list', 'attribute-names'); fallback.placeholder = 'Leave blank to omit other values';
    const rules = node('div', 'rule-list');
    const add = node('button', '', 'Add exact-value rule'); add.type = 'button';
    split.append(editorField('Optional fallback attribute for all other values', fallback), rules, add); panel.append(split);
    const editor = {field, index, panel, decision, canonical, canonicalWrapper, split, fallback, rules, ruleIndex:0};
    add.addEventListener('click', () => { const row = addSplitRule(editor); row.value.focus(); });
    if (field.hasDecision) {
      decision.value = field.decision || '';
      if (field.decision === 'split') {
        fallback.value = field.attribute || '';
        (field.split_rules || []).forEach(rule => addSplitRule(editor, rule));
      }
    }
    function update() {
      const labels = {keep:'Keep distinct as', map:'Map to', split:'Split by value', ignore:'Ignored'};
      status.textContent = decision.value ? 'Decided: ' + labels[decision.value] + (['keep', 'map'].includes(decision.value) ? ' “' + canonical.value.trim() + '”' : '') : 'Suggested name: ' + field.suggested_name + ' · needs a decision';
      canonicalWrapper.hidden = !['keep', 'map'].includes(decision.value);
      split.hidden = decision.value !== 'split';
      if (decision.value === 'split' && !rules.childElementCount) addSplitRule(editor);
      updateFieldCount();
    }
    decision.addEventListener('change', () => { $('confirm-reviewed').checked = false; update(); });
    panel.addEventListener('input', () => { $('confirm-reviewed').checked = false; updateFieldCount(); });
    update();
    return editor;
  }
  let approvedBy = null;
  function updateFieldCount() {
    const count = fieldEditors.filter(editor => editor.decision.value).length;
    $('field-count').textContent = count + ' / ' + fieldEditors.length + ' decisions chosen';
    scheduleMap();
    updateApprove();
  }
  function updateApprove() {
    const button = $('approve-button');
    if (!button || button.getAttribute('aria-busy') === 'true') return;
    const undecided = fieldEditors.filter(editor => !editor.decision.value).length;
    const reviewer = $('map-reviewer').value.trim().length >= 2, ticked = $('confirm-reviewed').checked;
    button.classList.toggle('approved-state', !!approvedBy);
    button.textContent = approvedBy ? 'Approved by ' + approvedBy : 'Approve map and build the workbook';
    button.disabled = !!approvedBy || !!undecided || !reviewer || !ticked;
    $('approve-help').textContent = approvedBy ? 'Change anything above to approve again.' : undecided ? 'Decide the remaining ' + undecided + (undecided === 1 ? ' field' : ' fields') + ' to approve. Use the AI’s map or the suggested names.' : !reviewer ? 'Enter your name to approve.' : !ticked ? 'Tick the box to confirm you reviewed the map.' : '';
  }
  let mapFrame = null;
  function scheduleMap() { cancelAnimationFrame(mapFrame); mapFrame = requestAnimationFrame(renderMap); }
  const rows = editor => editor.field.catalog_rows_with_value || 0;
  function setDecision(editor, decision, attribute) {
    editor.decision.value = decision;
    if (attribute !== undefined) editor.canonical.value = attribute;
    editor.decision.dispatchEvent(new Event('change'));
  }
  function tidyKeeps() {
    const kept = new Set();
    fieldEditors.slice().sort((a, b) => rows(b) - rows(a)).forEach(editor => {
      if (!['keep', 'map'].includes(editor.decision.value)) return;
      const key = editor.canonical.value.trim().toLocaleLowerCase();
      const wanted = kept.has(key) ? 'map' : 'keep';
      kept.add(key);
      if (editor.decision.value !== wanted) setDecision(editor, wanted);
    });
  }
  let undoStack = [];
  function snapshot(label) { undoStack.push({label, fields:currentFields()}); if (undoStack.length > 50) undoStack.shift(); updateUndo(); }
  function updateUndo() {
    const last = undoStack[undoStack.length - 1];
    $('undo-map').disabled = !last;
    $('undo-map').textContent = last ? 'Undo ' + last.label : 'Undo';
  }
  function applyFields(fields) {
    const chosen = new Map(fields.map(field => [field.source, field]));
    fieldEditors.forEach(editor => {
      const field = chosen.get(editor.field.source) || {decision:'', attribute:'', split_rules:[]};
      editor.rules.replaceChildren();
      editor.decision.value = field.decision || '';
      if (field.decision === 'split') { editor.fallback.value = field.attribute || ''; (field.split_rules || []).forEach(rule => addSplitRule(editor, rule)); }
      else editor.canonical.value = field.attribute || editor.field.suggested_name || '';
      editor.decision.dispatchEvent(new Event('change'));
    });
  }
  function undoMap() {
    const last = undoStack.pop();
    if (!last) return;
    applyFields(last.fields);
    mapChanged();
    updateUndo();
    feedback('Undid ' + last.label + '.');
  }
  let toastTimer = null;
  function toast(text) {
    const box = $('map-toast');
    const undo = node('button', '', 'Undo'); undo.type = 'button'; undo.addEventListener('click', () => { box.hidden = true; undoMap(); });
    box.replaceChildren(node('span', '', text), undo); box.hidden = false;
    clearTimeout(toastTimer); toastTimer = setTimeout(() => { box.hidden = true; }, 6000);
  }
  function filterMap() {
    const term = $('map-filter').value.toLocaleLowerCase().trim(), several = $('map-several').checked;
    $('attribute-map').querySelectorAll('.map-row').forEach(row => {
      const text = (row.querySelector('.map-name') ? row.querySelector('.map-name').value + ' ' : '') + row.textContent;
      const multiple = row.querySelectorAll('.map-chip').length > 1 && row.querySelector('.map-name');
      row.hidden = (!!term && !text.toLocaleLowerCase().includes(term)) || (several && !multiple);
    });
  }
  function mapChanged() { tidyKeeps(); approvedBy = null; $('confirm-reviewed').checked = false; updateFieldCount(); scheduleDraft(); }
  function renameAttribute(from, to) {
    snapshot('rename to ' + to);
    const old = from.toLocaleLowerCase();
    const same = input => input.value.trim().toLocaleLowerCase() === old;
    fieldEditors.forEach(editor => {
      const decision = editor.decision.value;
      if (['keep', 'map'].includes(decision) && same(editor.canonical)) editor.canonical.value = to;
      if (decision === 'split') {
        if (same(editor.fallback)) editor.fallback.value = to;
        editor.rules.querySelectorAll('input[list]').forEach(input => { if (same(input)) input.value = to; });
      }
    });
    const option = node('option'); option.value = to; $('attribute-names').append(option);
    mapChanged();
    toast('Renamed ' + from + ' to ' + to + '.');
  }
  let editing = null;
  function editField(editor) {
    if (editing) $('field-dialog').close();
    const marker = document.createComment('field');
    editor.panel.before(marker); editor.panel.hidden = false;
    editing = {editor, marker, before:JSON.stringify(currentFields())};
    $('field-dialog-body').append(editor.panel);
    $('field-dialog').showModal();
    editor.decision.focus();
  }
  function closeFieldEditor() {
    if (!editing) return;
    const {editor, marker, before} = editing;
    editing = null;
    marker.replaceWith(editor.panel);
    if (JSON.stringify(currentFields()) !== before) {
      undoStack.push({label:'edit of ' + editor.field.source, fields:JSON.parse(before)}); updateUndo();
      mapChanged();
    }
  }
  function mapChip(editor, label, actions) {
    const chip = node('span', 'map-chip');
    chip.title = (editor.field.sample_values || []).join(' · ') || 'No populated values';
    chip.append(node('span', '', label), node('span', 'map-fill', (editor.field.fill_percent || 0) + '%'));
    actions.forEach(([text, action, name]) => {
      const button = node('button', 'link-button', text); button.type = 'button';
      button.setAttribute('aria-label', text + ' ' + name);
      button.addEventListener('click', action); chip.append(button);
    });
    return chip;
  }
  function renderMap() {
    const target = $('attribute-map');
    if (!target || !fieldEditors.length) return;
    const groups = new Map(), ignored = [], undecided = [];
    const add = (name, item) => {
      const key = name.toLocaleLowerCase();
      if (!groups.has(key)) groups.set(key, {name, items:[], fill:0});
      const group = groups.get(key); group.items.push(item); group.fill = Math.max(group.fill, item.editor.field.fill_percent || 0);
    };
    fieldEditors.forEach(editor => {
      const decision = editor.decision.value, source = editor.field.source;
      if (!decision) undecided.push(editor);
      else if (decision === 'ignore') ignored.push(editor);
      else if (decision === 'split') {
        editor.rules.querySelectorAll('.split-rule').forEach(row => {
          const [value, attribute] = row.querySelectorAll('input');
          if (attribute.value.trim()) add(attribute.value.trim(), {editor, label:source + ' = ' + value.value.trim(), split:true});
        });
        if (editor.fallback.value.trim()) add(editor.fallback.value.trim(), {editor, label:source + ' · other values', split:true});
      } else if (editor.canonical.value.trim()) add(editor.canonical.value.trim(), {editor, label:source});
      else undecided.push(editor);
    });
    const byFill = (a, b) => (b.field.fill_percent || 0) - (a.field.fill_percent || 0);
    ignored.sort(byFill); undecided.sort(byFill);
    target.replaceChildren();
    $('map-count').textContent = groups.size + ' attributes · ' + ignored.length + ' ignored · ' + undecided.length + ' undecided';
    if (undecided.length) {
      const row = node('div', 'map-row map-undecided');
      row.append(node('strong', '', 'Undecided (' + undecided.length + ')'));
      const chips = node('div', 'map-chips');
      undecided.forEach(editor => chips.append(mapChip(editor, editor.field.source, [['Edit', () => editField(editor), editor.field.source]])));
      row.append(chips); target.append(row);
    }
    Array.from(groups.values()).sort((a, b) => b.fill - a.fill || a.name.localeCompare(b.name)).forEach(group => {
      const row = node('div', 'map-row');
      const name = node('input', 'map-name'); name.value = group.name; name.maxLength = 80; name.setAttribute('aria-label', 'Attribute name ' + group.name); name.setAttribute('list', 'attribute-names');
      name.addEventListener('change', () => { const to = name.value.trim(); if (to && to !== group.name) renameAttribute(group.name, to); else name.value = group.name; });
      const heading = node('div', 'map-heading'); heading.append(name, node('span', 'hint', group.items.length + (group.items.length === 1 ? ' field · ' : ' fields · ') + 'up to ' + group.fill + '% filled'));
      const chips = node('div', 'map-chips');
      group.items.forEach(item => {
        const actions = [['Edit', () => editField(item.editor), item.label]];
        if (!item.split) actions.push(['Remove', () => { snapshot('remove ' + item.label); setDecision(item.editor, 'ignore'); mapChanged(); toast('Moved ' + item.label + ' to Ignored.'); }, item.label]);
        chips.append(mapChip(item.editor, item.label, actions));
      });
      row.append(heading, chips); target.append(row);
    });
    if (ignored.length) {
      const details = node('details', 'map-row'); details.append(node('summary', '', 'Ignored fields (' + ignored.length + ')'));
      const chips = node('div', 'map-chips');
      ignored.forEach(editor => chips.append(mapChip(editor, editor.field.source, [
        ['Restore', () => { snapshot('restore ' + editor.field.source); setDecision(editor, 'keep', editor.canonical.value.trim() || editor.field.suggested_name); mapChanged(); toast('Restored ' + editor.field.source + '.'); }, editor.field.source],
        ['Edit', () => editField(editor), editor.field.source]])));
      details.append(chips); target.append(details);
    }
    filterMap();
  }
  function renderProfile(value) {
    profile = value;
    $('approval-form').hidden = false;
    $('approval-result').hidden = true;
    $('confirm-reviewed').checked = false;
    $('field-search').value = '';
    $('profile-heading').textContent = value.catalog_filename || 'Catalogue profile';
    $('profile-meta').textContent = value.catalog_rows.toLocaleString() + ' catalogue rows · ' + value.fields.length + ' fields';
    $('profile-meta').title = 'SHA-256 ' + value.catalog_sha256;
    $('profile-approval').textContent = value.approved ? 'A current approved map is loaded. Review all decisions again before approving changes.' : 'These are unapproved suggestions. Choose a decision for every field and name the human reviewer.';
    const category = selectedCategory('attribute-category');
    const batches = (category.generated || []).filter(item => !item.catalog_id || (category.catalog && item.catalog_id === category.catalog.id));
    fillSelect($('approval-generation'), batches.map((item, index) => ({id:item.id, label:(item.summary && item.summary.query_name ? item.summary.query_name : 'Queries ' + (index + 1)) + ' · ' + new Date(item.created_at * 1000).toLocaleString()})), 'Choose the queries');
    $('approval-generation-wrap').hidden = batches.length <= 1;
    if (batches.length) $('approval-generation').value = batches[batches.length - 1].id;
    const draft = value.draft;
    if (draft && batches.some(item => item.id === draft.generation_id)) $('approval-generation').value = draft.generation_id;
    $('map-reviewer').value = (draft && draft.reviewed_by) || $('map-reviewer').value || remembered('capstone-reviewer');
    approvedBy = null;
    const attributeNames = $('attribute-names'); attributeNames.replaceChildren();
    const names = new Set(value.fields.map(field => field.suggested_name));
    [...(value.approved_fields || []), ...(draft ? draft.fields : [])].forEach(field => { if (field.attribute) names.add(field.attribute); (field.split_rules || []).forEach(rule => names.add(rule.attribute)); });
    Array.from(names).filter(Boolean).sort().forEach(name => { const option = node('option'); option.value = name; attributeNames.append(option); });
    fieldEditors = [];
    const list = $('field-list'); list.replaceChildren();
    const approvedFields = new Map((value.approved_fields || []).map(field => [field.source, field]));
    const draftFields = new Map((draft ? draft.fields : []).map(field => [field.source, field]));
    value.fields.forEach((suggestion, index) => { const chosen = draftFields.get(suggestion.source) || approvedFields.get(suggestion.source); const field = chosen ? {...suggestion, ...chosen, hasDecision:true} : suggestion; const editor = createFieldEditor(field, index); fieldEditors.push(editor); list.append(editor.panel); });
    updateFieldCount();
    draftFailed = false;
    $('discard-draft').hidden = !draft;
    $('draft-state').textContent = draft ? 'Restored your saved draft from ' + new Date(draft.saved_at * 1000).toLocaleString() + '.' : 'Your decisions save automatically as a draft.';
  }
  function currentFields() {
    return fieldEditors.map(editor => ({source:editor.field.source, decision:editor.decision.value, attribute:editor.decision.value === 'split' ? editor.fallback.value.trim() : editor.canonical.value.trim(), split_rules:Array.from(editor.rules.children).map(row => { const inputs = row.querySelectorAll('input'); return {value:inputs[0].value.trim(), attribute:inputs[1].value.trim()}; })}));
  }
  function draftPath(categoryId) { return '/categories/' + encodeURIComponent(categoryId) + '/attribute-draft'; }
  function scheduleDraft() {
    if (!profile) return;
    clearTimeout(draftTimer);
    draftTimer = setTimeout(saveDraft, 400);
    draftPending = true;
  }
  async function saveDraft(leaving) {
    clearTimeout(draftTimer);
    if (!profile || !draftPending) return;
    draftPending = false;
    const categoryId = profile.category_id;
    const data = {catalog_sha256:profile.catalog_sha256, fields:currentFields(), reviewed_by:$('map-reviewer').value.trim(), generation_id:$('approval-generation').value, saved_at:Date.now() / 1000};
    const small = JSON.stringify(data).length < 60000;
    try {
      await request(draftPath(categoryId), {draft:data}, undefined, leaving === true && small);
      draftFailed = false;
      const category = state.categories.find(item => item.id === categoryId);
      if (category) category.attribute_draft = true;
      if (profile && profile.category_id === categoryId) {
        $('discard-draft').hidden = false;
        $('draft-state').textContent = 'Draft saved at ' + new Date().toLocaleTimeString() + '.';
      }
    } catch (error) {
      draftFailed = true;
      if (profile && profile.category_id === categoryId) $('draft-state').textContent = 'Draft not saved: ' + error.message;
    }
  }
  function loadProfile() {
    undoStack = []; updateUndo();
    const category = selectedCategory('attribute-category');
    if (!category) return feedback('Choose a category with a saved catalogue and query batch.', 'error');
    return busy($('load-profile'), 'Profiling catalogue…', async () => {
      const value = await request('/categories/' + encodeURIComponent(category.id) + '/profile');
      if ($('attribute-category').value !== category.id) return;
      renderProfile(value);
      feedback(value.draft ? 'Your saved draft is restored. Keep reviewing below.' : 'Catalogue fields loaded. Review every decision below.');
    });
  }
  function initAttributes() {
    renderCategorySelect('attribute-category');
    $('attribute-category').addEventListener('change', async () => {
      await saveDraft();
      profile = null; $('approval-form').hidden = true; $('approval-result').hidden = true;
      remember('capstone-attribute-category', $('attribute-category').value);
      const category = selectedCategory('attribute-category');
      if (category && category.attribute_draft) loadProfile();
    });
    $('load-profile').addEventListener('click', async () => { await saveDraft(); loadProfile(); });
    $('approval-form').addEventListener('input', event => {
      if (event.target === $('map-reviewer')) remember('capstone-reviewer', $('map-reviewer').value.trim());
      if (![$('field-search'), $('confirm-reviewed'), $('map-filter'), $('map-several')].includes(event.target) && !event.target.closest('#attribute-map')) { approvedBy = null; scheduleDraft(); }
      updateApprove();
    });
    $('approval-form').addEventListener('change', updateApprove);
    $('map-filter').addEventListener('input', filterMap);
    $('map-several').addEventListener('change', filterMap);
    $('field-dialog-done').addEventListener('click', () => $('field-dialog').close());
    $('field-dialog').addEventListener('close', closeFieldEditor);
    $('field-dialog-body').addEventListener('input', () => { scheduleDraft(); updateApprove(); });
    $('discard-draft').addEventListener('click', async () => {
      if (!profile || !await window.confirmAction('Discard your saved draft and go back to the suggested fields?', 'Discard draft')) return;
      const categoryId = profile.category_id;
      undoStack = []; updateUndo();
      clearTimeout(draftTimer); draftPending = false;
      busy($('discard-draft'), 'Discarding…', async () => {
        await request(draftPath(categoryId), {draft:null});
        const category = state.categories.find(item => item.id === categoryId);
        if (category) category.attribute_draft = false;
        renderProfile(await request('/categories/' + encodeURIComponent(categoryId) + '/profile'));
        feedback('Draft discarded.');
      });
    });
    const initial = selectedCategory('attribute-category');
    if (initial && initial.attribute_draft) loadProfile();
    $('ai-map-download').addEventListener('click', () => {
      const category = selectedCategory('attribute-category');
      if (category) window.location.href = apiRoot + '/categories/' + encodeURIComponent(category.id) + '/ai-map-request';
    });
    $('ai-map-upload').addEventListener('click', () => $('ai-map-file').click());
    $('ai-map-file').addEventListener('change', async () => {
      const file = $('ai-map-file').files[0], category = selectedCategory('attribute-category');
      if (!file || !category) return;
      if (fieldEditors.some(editor => editor.decision.value) && !await window.confirmAction('Replace your current decisions with the AI’s map? Fields the AI left out keep no decision. You can undo this.', 'Replace decisions')) { $('ai-map-file').value = ''; return; }
      const data = new FormData(); data.append('map', file);
      const before = currentFields();
      await saveDraft();
      busy($('ai-map-upload'), 'Reading the AI’s map…', async () => {
        try {
          const result = await request('/categories/' + encodeURIComponent(category.id) + '/ai-map', data);
          renderProfile(await request('/categories/' + encodeURIComponent(category.id) + '/profile'));
          undoStack.push({label:'the AI’s map', fields:before}); updateUndo();
          const notes = [result.decided + ' fields decided by the AI.'];
          if (result.missing.length) notes.push(result.missing.length + ' left undecided: ' + result.missing.slice(0, 5).join(', ') + (result.missing.length > 5 ? '…' : '') + '.');
          if (result.unclear.length) notes.push(result.unclear.length + ' had a decision this app doesn’t know, so they are undecided: ' + result.unclear.slice(0, 5).join(', ') + (result.unclear.length > 5 ? '…' : '') + '.');
          if (result.unknown.length) notes.push(result.unknown.length + ' not in this catalogue and skipped: ' + result.unknown.slice(0, 5).join(', ') + (result.unknown.length > 5 ? '…' : '') + '.');
          feedback(notes.join(' ') + ' Check the map, then approve.', result.missing.length || result.unknown.length || result.unclear.length ? '' : 'success');
          $('attribute-map').scrollIntoView({block:'start'});
        } finally { $('ai-map-file').value = ''; }
      });
    });
    $('undo-map').addEventListener('click', undoMap);
    $('use-suggestions').addEventListener('click', () => {
      const undecided = fieldEditors.filter(editor => !editor.decision.value);
      if (!undecided.length) return feedback('Every field already has a decision.');
      snapshot('suggested names');
      undecided.forEach(editor => setDecision(editor, editor.field.decision || 'keep', editor.field.suggested_name));
      mapChanged();
      feedback(undecided.length + ' fields now use their suggested names. Check the map, then approve.');
    });
    $('field-search').addEventListener('input', event => {
      const term = event.target.value.toLocaleLowerCase().trim();
      fieldEditors.forEach(editor => { editor.panel.hidden = !!term && ![editor.field.source, editor.field.suggested_name, ...(editor.field.sample_values || [])].join(' ').toLocaleLowerCase().includes(term); });
    });
    $('approval-form').addEventListener('submit', event => {
      event.preventDefault();
      const category = selectedCategory('attribute-category');
      if (!profile || !category) return feedback('Reload the category profile first.', 'error');
      const missing = fieldEditors.find(editor => !editor.decision.value || (['keep', 'map'].includes(editor.decision.value) && !editor.canonical.value.trim()) || (editor.decision.value === 'split' && !editor.rules.childElementCount));
      if (missing) {
        editField(missing);
        return feedback('Review every field and provide its required canonical name or split rules.', 'error');
      }
      const data = {category:profile.category, catalog_sha256:profile.catalog_sha256, fields:currentFields(), reviewed_by:$('map-reviewer').value.trim(), confirm_reviewed:$('confirm-reviewed').checked, generation_id:$('approval-generation').value};
      busy($('approve-button'), 'Approving and rebuilding…', async () => {
        await saveDraft();
        const result = await request('/categories/' + encodeURIComponent(category.id) + '/approve', data);
        await loadState(true);
        renderCategorySelect('attribute-category', category.id);
        $('discard-draft').hidden = true;
        $('draft-state').textContent = 'Approved. The draft is cleared.';
        renderGeneration($('approval-result'), result, 'Step 3 of 4 · Workbook ready for AI review');
        const approval = result.approval || {};
        const files = node('details'); files.append(node('summary', '', 'Approved map files'));
        downloads(files, [[approval.dictionary, 'Download approved dictionary'], [approval.map, 'Download approved map']]);
        $('approval-result').append(files);
        $('confirm-reviewed').checked = false;
        approvedBy = data.reviewed_by;
        $('approval-result').scrollIntoView({block:'start'});
        feedback('Attribute map approved. Download the workbook for AI review below.', 'success');
      });
    });
  }
  function selections() {
    return Array.from(document.querySelectorAll('[data-training-category]')).filter(panel => panel.querySelector('.category-check').checked).map(panel => ({category_id:panel.dataset.trainingCategory, workbook_ids:Array.from(panel.querySelectorAll('.workbook-check:checked')).map(input => input.value)}));
  }
  function selectionKey() { return JSON.stringify(selections()); }
  function invalidateValidation() {
    validationKey = null;
    $('validation-result').hidden = true;
    $('confirm-coverage').checked = false;
    updateCoverage(); updateTrainButton();
  }
  function updateTrainButton() {
    if (!$('train-button')) return;
    $('train-button').disabled = validationKey !== selectionKey() || !$('confirm-coverage').checked || $('train-button').getAttribute('aria-busy') === 'true';
  }
  function updateCoverage() {
    const selected = selections().map(item => state.categories.find(category => category.id === item.category_id).name);
    $('selected-coverage').textContent = selected.length ? 'Categories selected for training: ' + selected.join(', ') + '.' : 'No categories selected.';
    const omitted = state.active_categories.filter(name => !selected.includes(name));
    $('omitted-coverage').hidden = !omitted.length;
    $('omitted-coverage').textContent = 'Carried forward unchanged: ' + omitted.join(', ') + '. Their catalogs and models remain in the candidate.';
  }
  function dictionaryDetails(category, panel) {
    const approval = category.approval;
    if (!approval) { panel.append(node('p', 'notice', 'No approved dictionary. Review this category’s attribute map before training.')); return; }
    if (String(approval.origin).includes('historical') || String(approval.origin).includes('legacy')) panel.append(node('p', 'notice', 'Retained legacy catalog names. This is not a new human approval of source fields. Replacing the catalog requires explicit map review.'));
    panel.append(node('p', approval.fresh ? 'hint' : 'notice', approval.fresh ? (approval.map ? 'Approved dictionary' : 'Retained dictionary') + (approval.reviewed_by ? ' · reviewed by ' + approval.reviewed_by : '') + (String(approval.origin).includes('runtime') ? ' · serving runtime' : '') : 'Approval is stale because the catalogue changed. Review its attribute map again.'));
    const details = node('details'); details.append(node('summary', '', 'Inspect approved attribute names'));
    const names = approval.attributes || [];
    details.append(node('p', 'hint details-body', names.length ? names.map(item => typeof item === 'string' ? item : item.name).join(' · ') : 'Download the dictionary to inspect its canonical names.'));
    downloads(details, [[approval.dictionary, 'Download dictionary'], [approval.map, 'Download approved map']]);
    panel.append(details);
  }
  function renderTrainingCategories() {
    const target = $('training-categories');
    const chosen = new Set(Array.from(target.querySelectorAll('input:checked')).map(input => input.value));
    target.replaceChildren();
    if (!state.categories.length) { target.append(node('p', 'empty', 'No saved categories. Start with Create workbook, then review its attribute map.')); return; }
    state.categories.forEach(category => {
      const panel = node('section', 'panel'); panel.dataset.trainingCategory = category.id;
      const check = node('input', 'category-check'); check.type = 'checkbox'; check.setAttribute('aria-label', 'Include category ' + category.name); check.value = category.id; check.checked = chosen.has(category.id); check.addEventListener('change', invalidateValidation);
      const title = node('label', 'check title'); title.append(check, node('span', '', category.name)); panel.append(title);
      dictionaryDetails(category, panel);
      const reviewed = (category.reviewed || []).filter(file => file.review_batch_id);
      if (!reviewed.length) panel.append(node('p', 'hint', 'No reviewed workbooks saved for this category.'));
      reviewed.forEach(file => {
        const wrap = node('div', 'workbook-choice');
        const choice = node('input', 'workbook-check'); choice.type = 'checkbox'; choice.value = file.id; choice.checked = chosen.has(file.id) && !file.stale; choice.addEventListener('change', invalidateValidation);
        const label = node('label', 'check'); label.append(choice, node('span', '', file.name));
        const detail = node('small', 'hint', (file.eligible_queries || 0) + ' eligible / ' + file.total_queries + ' total queries · ');
        const link = downloadLink(file, 'Download'); if (link) detail.append(link);
        if (file.stale) { choice.disabled = true; detail.append(document.createTextNode(' · Outdated review snapshot; prepare a fresh one in the review queue.')); }
        wrap.append(label, detail); panel.append(wrap);
      });
      const queue = node('a', '', 'Import AI workbook or review suggestions'); queue.href = '/reviews?category=' + encodeURIComponent(category.id);
      panel.append(queue); target.append(panel);
    });
    if (validationKey && validationKey !== selectionKey()) invalidateValidation();
    else updateCoverage();
  }
  function renderValidation(result) {
    const target = $('validation-result'); target.hidden = false; target.replaceChildren();
    target.append(node('h3', result.valid ? '' : 'error-text', result.valid ? 'Reviewed data is eligible' : 'Resolve these validation errors'));
    if ((result.errors || []).length) {
      const list = node('ul', 'compact error-text'); result.errors.forEach(error => list.append(node('li', '', error))); target.append(list);
    }
    if ((result.categories || []).length) {
      const table = node('table'); const head = node('thead'); const header = node('tr');
      ['Category', 'Eligible distinct queries', 'Total query rows', 'Partial-span queries'].forEach(label => header.append(node('th', '', label))); head.append(header); table.append(head);
      const body = node('tbody'); result.categories.forEach(category => { const row = node('tr'); [category.name, category.eligible_queries, category.total_queries, category.partial_span_queries || 0].forEach(value => row.append(node('td', '', value === undefined ? '—' : value))); body.append(row); }); table.append(body);
      const wrap = node('div', 'table-wrap'); wrap.append(table); target.append(wrap);
    }
    if (result.candidate_categories) target.append(node('p', 'hint', 'Complete candidate coverage: ' + result.candidate_categories.join(', ')));
    if (result.reserved_queries !== undefined) target.append(node('p', 'hint', result.fit_queries + ' fit queries; ' + result.reserved_queries + ' reserved query groups. ' + (result.evaluation_note || '')));
    target.append(node('p', 'hint', 'Only complete, human-signed rows train DistilBERT. Partial boundaries and truncated queries are rejected. Reserved groups do not fit weights or reviewed lookups.'));
  }
  function renderJobs(force) {
    const target = $('jobs');
    const key = JSON.stringify({jobs:state.jobs, activeJob:state.active_job_id});
    if (!force && key === renderedJobsKey) return;
    const focused = document.activeElement;
    const focusedPanel = focused && focused.closest('[data-job-id]');
    const focusJob = focusedPanel && focusedPanel.dataset.jobId;
    const focusControl = focused && focused.dataset.jobControl;
    const preserved = new Map(Array.from(target.querySelectorAll('[data-job-id]')).map(panel => {
      const details = panel.querySelector('details');
      const confirmation = panel.querySelector('[data-job-control="confirmation"]');
      return [panel.dataset.jobId, {open:!!(details && details.open), confirmed:!!(confirmation && confirmation.checked)}];
    }));
    renderedJobsKey = key;
    target.replaceChildren();
    if (!state.jobs.length) { target.append(node('p', 'empty', 'No training jobs yet. Validate your selected reviewed data first.')); return; }
    state.jobs.slice().reverse().forEach(job => {
      const panel = node('article', 'panel'); panel.dataset.jobId = job.id;
      const saved = preserved.get(job.id) || {};
      const title = node('div', 'job-title');
      title.append(node('h3', '', 'Model ' + job.id.slice(0, 12)), node('span', 'badge status-' + job.status, state.active_job_id === job.id ? 'In use' : job.status)); panel.append(title);
      panel.append(node('p', 'hint', 'Category coverage: ' + (job.categories || []).join(', ')));
      if (job.reviewed_queries !== undefined) panel.append(node('p', 'hint', job.reviewed_queries + ' reviewed queries' + (job.partial_span_queries ? ' · ' + job.partial_span_queries + ' partial-span queries skipped by token fitting' : '')));
      if (job.status === 'queued' || job.status === 'running') panel.append(node('p', 'hint', 'Training runs in the background. You can continue testing queries or leave this page and return to its saved status.'));
      if (job.error) panel.append(node('p', 'error-text', job.error));
      if (job.evaluation) {
        const details = node('details'); details.open = !!saved.open;
        const summary = node('summary', '', 'Evaluation results · ' + (job.evaluation.status || 'available')); summary.dataset.jobControl = 'evaluation'; details.append(summary);
        details.append(node('p', 'hint details-body', job.evaluation.note || job.evaluation.reason || 'Classifier scores are uncalibrated. Review category and attribute performance before activation.'));
        details.append(node('pre', '', JSON.stringify(job.evaluation, null, 2))); panel.append(details);
      }
      if (job.status === 'completed' && state.active_job_id !== job.id) {
        const confirmation = node('input'); confirmation.type = 'checkbox'; confirmation.dataset.jobControl = 'confirmation'; confirmation.checked = !!saved.confirmed;
        const label = node('label', 'check'); label.append(confirmation, node('span', '', 'I intend this model to serve exactly these categories: ' + (job.categories || []).join(', ') + '.'));
        const activate = node('button', 'primary', 'Use this model'); activate.type = 'button'; activate.dataset.jobControl = 'activate'; activate.disabled = !confirmation.checked;
        confirmation.addEventListener('change', () => { activate.disabled = !confirmation.checked; });
        activate.addEventListener('click', () => busy(activate, 'Validating and activating…', async () => {
          await request('/jobs/' + encodeURIComponent(job.id) + '/activate', {confirm_categories:job.categories});
          await loadState(true); renderActive(); renderJobs(true); updateCoverage();
          feedback('Model activated. Query testing now uses this candidate; the selection is saved across restarts.', 'success');
        }));
        panel.append(label, activate);
      }
      target.append(panel);
    });
    if (focusJob && focusControl) {
      const restoredPanel = Array.from(target.querySelectorAll('[data-job-id]')).find(panel => panel.dataset.jobId === focusJob);
      const restored = restoredPanel && Array.from(restoredPanel.querySelectorAll('[data-job-control]')).find(control => control.dataset.jobControl === focusControl);
      if (restored && !restored.disabled) restored.focus({preventScroll:true});
    }
  }
  function renderActive() {
    $('active-coverage').textContent = state.active_categories.length ? 'Serving ' + state.active_categories.join(', ') + (state.active_job_id ? ' · model ' + state.active_job_id.slice(0, 12) : ' · configured trusted runtime') + '.' : 'No validated serving model is currently available. Training and workbook preparation remain available.';
  }
  function schedulePoll() {
    clearTimeout(pollTimer);
    const running = state.jobs.some(job => job.status === 'queued' || job.status === 'running');
    const status = $('job-poll-state');
    status.textContent = pollError ? 'Status check failed: ' + pollError + (running ? ' Retrying in 3 seconds…' : '') : running ? 'Checking job status every 3 seconds…' : 'Saved job status';
    status.className = pollError ? 'hint error-text' : 'hint';
    status.setAttribute('aria-live', 'polite');
    if (!running) return;
    pollTimer = setTimeout(async () => {
      if (polling) return schedulePoll();
      polling = true;
      try { await loadState(true); renderActive(); renderJobs(); }
      catch (error) { pollError = error.message; }
      finally { polling = false; schedulePoll(); }
    }, 3000);
  }
  function initTraining() {
    renderActive(); renderTrainingCategories(); renderJobs(); schedulePoll();
    $('refresh-training').addEventListener('click', () => busy($('refresh-training'), 'Refreshing…', async () => { await loadState(true); renderActive(); renderTrainingCategories(); renderJobs(); invalidateValidation(); schedulePoll(); feedback('Saved data refreshed.'); }));
    $('confirm-coverage').addEventListener('change', updateTrainButton);
    $('validate-button').addEventListener('click', () => busy($('validate-button'), 'Validating selected data…', async () => {
      const submitted = selections();
      const key = JSON.stringify(submitted);
      const result = await request('/validate', {selections:submitted});
      renderValidation(result);
      validationKey = result.valid && key === selectionKey() ? key : null;
      updateTrainButton();
      feedback(result.valid ? 'Validation passed. Confirm the full category coverage before training.' : 'Validation found errors. Resolve the details below.', result.valid ? 'success' : 'error');
    }));
    $('train-button').addEventListener('click', () => busy($('train-button'), 'Starting training…', async () => {
      if (validationKey !== selectionKey() || !$('confirm-coverage').checked) throw new Error('Validate this selection and confirm full category coverage first.');
      const createdJob = await request('/jobs', {selections:selections(), confirm_coverage:true});
      validationKey = null; $('confirm-coverage').checked = false;
      await loadState(true); renderJobs(); schedulePoll();
      const job = state.jobs.find(item => item.id === createdJob.id) || createdJob;
      if (job.status === 'failed') feedback(job.error || 'Training failed to start. The current model remains available. See the saved job details below.', 'error');
      else if (job.status === 'completed') feedback('Training completed. Review the candidate and evaluation below before choosing Use this model.', 'success');
      else feedback('Training job started. The current model remains available. Watch the saved job status below.', 'success');
    }));
  }
  document.addEventListener('tabshown', async event => {
    saveDraft();
    if (!['workbooks', 'attributes', 'training', 'files'].includes(event.detail.tab)) return;
    try { await loadState(true); if (event.detail.tab === 'files') await renderFiles(); }
    catch (error) { return feedback(error.message, 'error'); }
    if (['workbooks', 'files'].includes(event.detail.tab)) return;
    if (event.detail.tab === 'attributes') renderCategorySelect('attribute-category');
    else { renderActive(); renderTrainingCategories(); renderJobs(); schedulePoll(); }
  });
  window.addEventListener('pagehide', () => saveDraft(true));
  window.addEventListener('beforeunload', event => { if (draftFailed) { event.preventDefault(); event.returnValue = ''; } });
  loadState().then(() => { initWorkbooks(); initAttributes(); initTraining(); if (document.body.dataset.page === 'files') return renderFiles(); }).catch(error => feedback(error.message, 'error'));
}());
