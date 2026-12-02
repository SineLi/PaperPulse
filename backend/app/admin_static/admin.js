const feedback = document.querySelector('#feedback');
const rows = [...document.querySelectorAll('.row-select')];
const selectAll = document.querySelector('#select-all');
const bulkButtons = [...document.querySelectorAll('.bulk-action')];
let busy = false;

function showFeedback(message, error = false) {
  feedback.textContent = message;
  feedback.className = `alert ${error ? 'alert-danger' : 'alert-success'} py-2 small`;
  feedback.hidden = false;
}

function updateSelection() {
  const count = rows.filter(row => row.checked).length;
  const counter = document.querySelector('#selection-count');
  if (counter) counter.textContent = `已选 ${count} 项`;
  bulkButtons.forEach(button => { button.disabled = busy || count === 0; });
  if (selectAll) {
    selectAll.checked = rows.length > 0 && count === rows.length;
    selectAll.indeterminate = count > 0 && count < rows.length;
  }
}

async function sendAction(url, payload) {
  if (busy) return;
  busy = true;
  const controls = [...document.querySelectorAll('button, input, select')];
  const disabledStates = controls.map(control => control.disabled);
  controls.forEach(control => { control.disabled = true; });
  showFeedback('正在处理演示操作…');
  try {
    const response = await fetch(url, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '操作失败，请刷新后重试');
    sessionStorage.setItem('admin-demo-message', data.message);
    window.location.reload();
  } catch (error) {
    showFeedback(error.message || '请求失败，请稍后重试', true);
    busy = false;
    controls.forEach((control, index) => { control.disabled = disabledStates[index]; });
    updateSelection();
  }
}

selectAll?.addEventListener('change', () => {
  rows.forEach(row => { row.checked = selectAll.checked; });
  updateSelection();
});
rows.forEach(row => row.addEventListener('change', updateSelection));
bulkButtons.forEach(button => button.addEventListener('click', () => {
  const ids = rows.filter(row => row.checked).map(row => Number(row.value));
  sendAction('/admin/actions', { ids, action: button.dataset.action });
}));
document.querySelectorAll('.row-action').forEach(button => button.addEventListener('click', () => {
  sendAction('/admin/actions', { ids: [Number(button.dataset.id)], action: button.dataset.action });
}));
document.querySelector('#reset-demo').addEventListener('click', () => sendAction('/admin/reset', {}));
const message = sessionStorage.getItem('admin-demo-message');
if (message) {
  showFeedback(message);
  sessionStorage.removeItem('admin-demo-message');
}
updateSelection();
