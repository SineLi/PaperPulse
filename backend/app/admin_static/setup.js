const setupForm = document.querySelector('#setup-form');
const setupFeedback = document.querySelector('#setup-feedback');
let setupBusy = false;

async function configureSetup(complete) {
  if (setupBusy) return;
  const payload = {
    setup_code: setupForm.elements.setup_code.value,
    database_url: setupForm.elements.database_url.value,
    redis_url: setupForm.elements.redis_url.value,
  };
  if (complete) {
    if (!setupForm.reportValidity()) return;
    if (setupForm.elements.password.value !== document.querySelector('#password_confirm').value) {
      setupFeedback.textContent = '两次输入的密码不一致';
      setupFeedback.className = 'alert alert-danger';
      setupFeedback.hidden = false;
      return;
    }
    payload.username = setupForm.elements.username.value;
    payload.email = setupForm.elements.email.value;
    payload.password = setupForm.elements.password.value;
  }
  setupBusy = true;
  const buttons = Array.from(setupForm.querySelectorAll('button'));
  for (const button of buttons) button.disabled = true;
  setupFeedback.className = 'alert alert-info';
  setupFeedback.textContent = complete ? '正在初始化，请稍候…' : '正在检查连接…';
  setupFeedback.hidden = false;
  try {
    const path = complete ? '/setup/api/complete' : '/setup/api/check';
    const response = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || '配置失败，请重试');
    setupFeedback.textContent = result.message;
    setupFeedback.className = 'alert alert-success';
    if (complete) {
      // 初始化服务退出后，同一端口切换到正常应用；等待登录页可用再跳转。
      setupForm.hidden = true;
      const timer = setInterval(async function () {
        try {
          const page = await fetch('/admin/login', { cache: 'no-store' });
          const html = await page.text();
          if (html.includes('id="admin-login-form"')) {
            clearInterval(timer);
            window.location.assign('/admin/login');
          }
        } catch (error) { /* 服务切换时短暂断开，下一次继续检查。 */ }
      }, 1500);
    }
  } catch (error) {
    setupFeedback.textContent = error.message || '连接中断，请重试';
    setupFeedback.className = 'alert alert-danger';
  } finally {
    setupBusy = false;
    for (const button of buttons) button.disabled = false;
  }
}

setupForm.addEventListener('submit', function (event) {
  event.preventDefault();
  configureSetup(true);
});
document.querySelector('#setup-check').addEventListener('click', function () { configureSetup(false); });
