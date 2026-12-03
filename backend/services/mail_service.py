import os
import logging
import smtplib
import ssl
from contextlib import contextmanager
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from services.operational_settings import OperationalSettingsService, environment_values


logger = logging.getLogger(__name__)


def mail_settings() -> dict:
    if os.getenv("DATABASE_URL"):
        return OperationalSettingsService().for_worker("mail")
    config = environment_values("mail")
    config["password"] = os.getenv("SMTP_KEY") or None
    return config


def require_mail_config(config: dict) -> None:
    if not config["server"] or not config["username"] or not config["password"]:
        raise ValueError("邮件配置不完整，请填写服务器、用户名及密钥")


@contextmanager
def smtp_connection(config: dict):
    # 两种模式都校验证书；连接检查复用此函数，只认证，不调用 send_message。
    context = ssl.create_default_context()
    factory = smtplib.SMTP
    options = {"timeout": config["timeout_secs"]}
    if config["security"] == "ssl":
        factory = smtplib.SMTP_SSL
        options["context"] = context
    with factory(config["server"], config["port"], **options) as server:
        if config["security"] == "starttls":
            server.starttls(context=context)
        server.login(config["username"], config["password"])
        yield server


def send_verification_email(to_email: str, code: str) -> None:
    # 每次发送获取快照，已建立的 SMTP 连接不受中途保存影响。
    try:
        config = mail_settings()
        require_mail_config(config)
    except Exception:
        # 验证码路由捕获 RuntimeError 撤销预占配额；配置不完整/读取失败也走同一回滚路径。
        logger.error("event=mail_config_unavailable")
        raise RuntimeError("SMTP configuration unavailable") from None
    
    msg = MIMEMultipart("alternative")
    msg["Subject"] = "您的PaperPulse验证码"
    msg["From"] = config["source_email"] or config["username"]
    msg["To"] = to_email
   

    # Create the email content
    text = f"您的验证码是：{code}"
    # HTML 版本（推荐，便于样式控制）
    html = f"""\
    <html>
      <body>
        <p>您的验证码是：<strong>{code}</strong></p>
        <p>验证码有效期为30分钟</p>
        <p>请勿将此验证码泄露给他人。</p>
      </body>
    </html>
    """
    msg.attach(MIMEText(text, "plain"))
    msg.attach(MIMEText(html, "html"))


    try:
        with smtp_connection(config) as server:
            server.send_message(msg)
        logger.info("event=verification_email_sent")
    except Exception:
        # 服务商异常可能回显认证信息，不记录原文或异常链。
        logger.error("event=verification_email_failed")
        raise RuntimeError("Failed to send verification email") from None
