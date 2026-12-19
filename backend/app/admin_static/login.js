const loginForm = document.querySelector('#admin-login-form');
const loginFeedback = document.querySelector('#feedback');
const loginButton = document.querySelector('#login-submit');

loginForm.addEventListener('submit', async function (event) {
  event.preventDefault();
  if (loginButton.disabled) return;
  loginButton.disabled = true;
  loginButton.textContent = '正在登录…';
  loginFeedback.hidden = true;
  try {
    // 每次提交取新的 nonce，避免多标签页登录时使用已过期的登录凭据。
    const nonceResponse = await fetch('/admin/session/csrf', { cache: 'no-store' });
    if (!nonceResponse.ok) throw new Error('无法建立登录会话，请稍后重试');
    const nonce = await nonceResponse.json();
    const response = await fetch('/admin/session/login', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        username: document.querySelector('#username').value,
        password: document.querySelector('#password').value,
        csrf_token: nonce.csrf_token,
      }),
    });
    const data = await response.json();
    if (!response.ok) {
      const messages = { 401: '用户名或密码不正确', 403: '该账号没有管理员权限，请确认账号后重试',
        429: '尝试次数过多，请在 15 分钟后重试', 503: '登录服务暂不可用，请检查数据库与 Redis' };
      throw new Error(messages[response.status] || '登录失败，请检查输入后重试');
    }
    // 浏览器自动接收 HttpOnly cookie；不把登录令牌放入 localStorage。
    window.location.assign('/admin');
  } catch (error) {
    loginFeedback.textContent = error.message || '请求失败，请重试';
    loginFeedback.className = 'alert alert-danger py-2 small';
    loginFeedback.hidden = false;
    loginButton.disabled = false;
    loginButton.textContent = '登录';
  }
});
