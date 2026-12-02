const feedback = document.querySelector('#feedback');
const csrf = document.querySelector('meta[name="admin-csrf"]').content;
const rows = Array.from(document.querySelectorAll('.row-select'));
const selectAll = document.querySelector('#select-all');
const bulkButtons = Array.from(document.querySelectorAll('.bulk-action, .bulk-fetch'));
let busy = false;

function showFeedback(message, isError) {
  feedback.textContent = message;
  feedback.className = 'alert py-2 small ' + (isError ? 'alert-danger' : 'alert-success');
  feedback.hidden = false;
}

function selectedIds() {
  const ids = [];
  for (const row of rows) {
    if (row.checked) ids.push(Number(row.value));
  }
  return ids;
}

function updateSelection() {
  const count = selectedIds().length;
  const label = document.querySelector('#selection-count');
  if (label) label.textContent = '已选 ' + count + ' 项';
  for (const button of bulkButtons) button.disabled = busy || count === 0;
  if (selectAll) {
    selectAll.checked = rows.length > 0 && count === rows.length;
    selectAll.indeterminate = count > 0 && count < rows.length;
  }
}

for (const button of document.querySelectorAll('.llm-requeue')) {
  button.addEventListener('click', function () {
    const confirmed = window.confirm('请先确认原服务的批次确实无法领取。重新排队可能重复提交并产生费用。继续吗？');
    if (!confirmed) return;
    sendAction('/admin/api/llm/batches/requeue', {
      reference: button.dataset.reference,
      expected_count: Number(button.dataset.count),
      unavailable_confirmed: true,
    }, '/admin/llm', '未完成文章已重新排队。');
  });
}

async function sendAction(path, payload, destination, message, method) {
  if (busy) return;
  busy = true;
  const controls = Array.from(document.querySelectorAll('button, input, select, textarea'));
  const previous = controls.map(function (control) { return control.disabled; });
  for (const control of controls) control.disabled = true;
  showFeedback('正在处理…', false);
  try {
    const response = await fetch(path, {
      method: method || 'POST', headers: { 'Content-Type': 'application/json', 'X-Admin-CSRF': csrf },
      body: JSON.stringify(payload),
    });
    const data = await response.json();
    if (response.status === 401) {
      window.location.assign('/admin/login');
      return;
    }
    if (!response.ok) {
      const detail = typeof data.detail === 'string' ? data.detail : '操作失败，请检查输入';
      throw new Error(detail);
    }
    // 连接检查只显示结果；资料保存仍刷新服务端页面，读取最终数据库状态。
    if (destination === false) {
      showFeedback(data.message || message || '操作成功', false);
      return;
    }
    if (message) sessionStorage.setItem('admin-message', message);
    if (destination) window.location.assign(destination);
    else window.location.reload();
  } catch (error) {
    showFeedback(error.message || '请求失败，请重试', true);
  } finally {
    busy = false;
    for (let i = 0; i < controls.length; i++) controls[i].disabled = previous[i];
    updateSelection();
  }
}

// CSV 预览数据只用于显示；确认时只提交令牌，由服务端取回原计划并检查版本。
const csvForm = document.querySelector('#journal-import-form');
const csvFile = document.querySelector('#csv-file');
const csvConfirm = document.querySelector('#csv-confirm');
let csvPreview = null;

function addPreviewCell(row, value) {
  const cell = document.createElement('td');
  cell.textContent = value;
  row.appendChild(cell);
  return cell;
}

function displayCsvPreview(data) {
  csvPreview = data;
  const summary = '共 ' + data.total + ' 条：新增 ' + data.created + '，更新 ' + data.updated + '，未变化 ' + data.unchanged + '，错误 ' + data.error_count;
  document.querySelector('#csv-summary').textContent = summary;
  let note = '这里只显示前 ' + data.preview_limit + ' 条预览；确认会处理全部 ' + data.total + ' 条数据。';
  if (data.error_count > 0) note = '存在错误，本次不会写入任何期刊。请修正后重新上传；最多显示前 100 条错误。';
  document.querySelector('#csv-preview-note').textContent = note;
  const errors = document.querySelector('#csv-errors');
  errors.replaceChildren();
  for (const error of data.errors) {
    const item = document.createElement('li');
    item.textContent = '第 ' + error.line + ' 行：' + error.message;
    errors.appendChild(item);
  }
  errors.hidden = data.error_count === 0;
  const body = document.querySelector('#csv-preview-rows');
  body.replaceChildren();
  const labels = {created: '新增', updated: '更新', unchanged: '未变化'};
  for (const entry of data.items) {
    const row = document.createElement('tr');
    addPreviewCell(row, entry.line);
    addPreviewCell(row, entry.id === null ? '自动分配' : entry.id);
    addPreviewCell(row, entry.name);
    addPreviewCell(row, labels[entry.action]);
    const cell = addPreviewCell(row, entry.changes.length === 0 ? '—' : '');
    if (entry.changes.length > 0) {
      const details = document.createElement('details');
      const title = document.createElement('summary');
      title.textContent = '查看 ' + entry.changes.length + ' 处变更';
      details.appendChild(title);
      for (const change of entry.changes) {
        const line = document.createElement('p');
        const before = change.before === null ? '空' : String(change.before);
        const after = change.after === null ? '空' : String(change.after);
        line.className = 'small text-break mb-1';
        line.textContent = change.field + '：' + before + ' → ' + after;
        details.appendChild(line);
      }
      cell.appendChild(details);
    }
    body.appendChild(row);
  }
  document.querySelector('#csv-preview').hidden = false;
}

async function previewJournalCsv(event) {
  event.preventDefault();
  if (busy) return;
  const file = csvFile.files[0];
  if (!file || file.size > 10 * 1024 * 1024 || file.size === 0) {
    showFeedback('请选择非空且不超过 10 MiB 的 CSV 文件', true);
    return;
  }
  csvPreview = null;
  busy = true;
  document.querySelector('#csv-preview').hidden = true;
  const controls = Array.from(document.querySelectorAll('button, input, select'));
  const previous = controls.map(function (control) { return control.disabled; });
  for (const control of controls) control.disabled = true;
  showFeedback('正在上传并校验 CSV…', false);
  try {
    const response = await fetch('/admin/api/journal-import/preview', {
      method: 'POST', headers: {'Content-Type': 'text/csv', 'X-Admin-CSRF': csrf}, body: file,
    });
    const data = await response.json();
    if (response.status === 401) {
      window.location.assign('/admin/login');
      return;
    }
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'CSV 预览失败');
    displayCsvPreview(data);
    showFeedback(data.error_count > 0 ? '校验未通过，请修正错误后重新上传' : '预览已生成，尚未写入数据库', data.error_count > 0);
  } catch (error) {
    showFeedback(error.message || '上传失败，请重试', true);
  } finally {
    busy = false;
    for (let i = 0; i < controls.length; i++) controls[i].disabled = previous[i];
    csvConfirm.disabled = !csvPreview || !csvPreview.token;
  }
}

if (csvForm) {
  csvForm.addEventListener('submit', previewJournalCsv);
  csvFile.addEventListener('change', function () {
    csvPreview = null;
    csvConfirm.disabled = true;
    document.querySelector('#csv-preview').hidden = true;
  });
  csvConfirm.addEventListener('click', function () {
    if (!csvPreview || !csvPreview.token || busy) return;
    const message = '新增 ' + csvPreview.created + '，更新 ' + csvPreview.updated + '，未变化 ' + csvPreview.unchanged;
    if (!window.confirm('确认导入全部 ' + csvPreview.total + ' 条期刊资料？' + message)) return;
    sendAction('/admin/api/journal-import/confirm', {token: csvPreview.token}, '/admin/journals', 'CSV 导入完成：' + message);
  });
}

const journalForm = document.querySelector('#journal-form');
if (journalForm) {
  journalForm.addEventListener('submit', function (event) {
    event.preventDefault();
    const form = new FormData(journalForm);
    const payload = {};
    for (const field of ['name', 'abbreviation', 'publisher', 'official_url', 'rss_url', 'issn', 'eissn', 'cas_upper', 'cas_basic']) {
      payload[field] = form.get(field) || null;
    }
    for (const field of ['impact_factor', 'impact_factor_5year']) {
      payload[field] = form.get(field) === '' ? null : Number(form.get(field));
    }
    payload.sci = Number(form.get('sci'));
    const id = journalForm.dataset.id;
    let path = '/admin/api/journals';
    let destination = '/admin/journals';
    let method = 'POST';
    if (id) {
      payload.expected_updated_at = journalForm.dataset.version;
      path += '/' + id;
      destination += '/' + id;
      method = 'PUT';
    }
    sendAction(path, payload, destination, '期刊资料已保存', method);
  });
}
const deleteJournalForm = document.querySelector('#journal-delete-form');
if (deleteJournalForm) {
  deleteJournalForm.addEventListener('submit', function (event) {
    event.preventDefault();
    if (!window.confirm('确认删除此期刊？删除后无法恢复。')) return;
    sendAction('/admin/api/journals/' + deleteJournalForm.dataset.id, {
      expected_updated_at: deleteJournalForm.dataset.version,
      name_confirmation: new FormData(deleteJournalForm).get('name_confirmation'),
    }, '/admin/journals', '期刊已删除', 'DELETE');
  });
}
const operationalForm = document.querySelector('#operational-settings-form');
if (operationalForm) {
  const group = operationalForm.dataset.group;
  const secretField = operationalForm.dataset.secretField;
  operationalForm.addEventListener('submit', function (event) {
    event.preventDefault();
    const form = new FormData(operationalForm);
    const payload = {expected_revision: Number(operationalForm.dataset.revision)};
    for (const input of operationalForm.querySelectorAll('[data-setting]')) {
      payload[input.name] = input.type === 'number' ? Number(input.value) : input.value;
    }
    payload[secretField] = form.get(secretField);
    payload['clear_' + secretField] = form.has('clear_secret');
    sendAction('/admin/api/settings/' + group, payload, null, '配置已保存，将用于下一次发信或任务', 'PUT');
  });
  document.querySelector('#operational-reset').addEventListener('click', function () {
    if (!window.confirm('恢复本组环境默认值，并移除该组数据库密钥？')) return;
    sendAction('/admin/api/settings/' + group + '/reset', {expected_revision: Number(operationalForm.dataset.revision)}, null, '已恢复本组环境默认值');
  });
  const smtpTest = document.querySelector('#smtp-test');
  if (smtpTest) {
    smtpTest.addEventListener('click', function () {
      sendAction('/admin/api/settings/mail/test', {}, false);
    });
  }
}

const llmForm = document.querySelector('#llm-settings-form');
const schedulerToggle = document.querySelector('#scheduler-toggle');
if (schedulerToggle) {
  schedulerToggle.addEventListener('click', function () {
    sendAction('/admin/api/scheduler/' + schedulerToggle.dataset.action,
      { expected_revision: Number(schedulerToggle.dataset.revision) }, null, '调度状态已更新');
  });
}
if (llmForm) {
  llmForm.addEventListener('submit', function (event) {
    event.preventDefault();
    const form = new FormData(llmForm);
    const payload = { expected_revision: Number(llmForm.dataset.revision) };
    for (const field of ['base_url', 'model', 'api_key']) payload[field] = form.get(field);
    for (const field of ['http_timeout_secs', 'submission_limit', 'temperature', 'top_p']) payload[field] = Number(form.get(field));
    payload.enabled = form.has('enabled');
    payload.clear_api_key = form.has('clear_api_key');
    sendAction('/admin/api/settings/llm', payload, null, 'LLM 配置已保存，将于下一轮任务生效', 'PUT');
  });
  document.querySelector('#llm-test').addEventListener('click', function () {
    sendAction('/admin/api/settings/llm/test', {}, false);
  });
  document.querySelector('#llm-reset').addEventListener('click', function () {
    if (!window.confirm('移除全部 LLM 数据库覆盖值，恢复部署环境默认值？')) return;
    sendAction('/admin/api/settings/llm/reset', { expected_revision: Number(llmForm.dataset.revision) }, null, '已恢复环境默认值');
  });
}

if (selectAll) {
  selectAll.addEventListener('change', function () {
    for (const row of rows) row.checked = selectAll.checked;
    updateSelection();
  });
}
for (const row of rows) row.addEventListener('change', updateSelection);
for (const button of document.querySelectorAll('.bulk-action')) {
  button.addEventListener('click', function () {
    sendAction('/admin/api/journals/crawler-mode', { ids: selectedIds(), mode: button.dataset.mode }, null, '抓取模式已更新');
  });
}
for (const button of document.querySelectorAll('.row-mode')) {
  button.addEventListener('click', function () {
    sendAction('/admin/api/journals/crawler-mode', { ids: [Number(button.dataset.id)], mode: button.dataset.mode }, null, '抓取模式已更新');
  });
}
const fetchButton = document.querySelector('.bulk-fetch');
if (fetchButton) {
  fetchButton.addEventListener('click', function () {
    const ids = selectedIds();
    if (!window.confirm('立即抓取所选 ' + ids.length + ' 本期刊？这会访问期刊源站，不会提交 LLM 摘要。')) return;
    sendAction('/admin/api/fetch-runs', { ids: ids }, '/admin/runs', '已接受抓取请求，可在此查看运行记录');
  });
}
const roleForm = document.querySelector('#user-role-form');
if (roleForm) {
  roleForm.addEventListener('submit', function (event) {
    event.preventDefault();
    const roleSelect = document.querySelector('#new-role');
    const role = Number(roleSelect.value);
    const expectedRole = Number(roleForm.dataset.expectedRole);
    if (role === expectedRole) {
      showFeedback('角色没有变化', false);
      return;
    }
    const roleName = roleSelect.options[roleSelect.selectedIndex].text;
    if (!window.confirm('将用户 ' + roleForm.dataset.username + ' 调整为“' + roleName + '”？')) return;
    sendAction('/admin/api/users/' + roleForm.dataset.userId + '/role',
      { role: role, expected_role: expectedRole }, null, '用户角色已更新', 'PATCH');
  });
}
document.querySelector('#admin-logout').addEventListener('click', function () {
  sendAction('/admin/session/logout', {}, '/admin/login');
});
document.querySelector('#admin-refresh').addEventListener('click', function () { window.location.reload(); });
const message = sessionStorage.getItem('admin-message');
if (message) {
  showFeedback(message, false);
  sessionStorage.removeItem('admin-message');
}
if (document.querySelector('[data-auto-refresh="true"]')) {
  window.setTimeout(function () { if (!busy) window.location.reload(); }, 10000);
}
updateSelection();
