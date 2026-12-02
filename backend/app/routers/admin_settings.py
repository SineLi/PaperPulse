"""管理员 LLM 配置；独立于部署环境配置，所有操作继续使用同一鉴权与 CSRF。"""

from fastapi import APIRouter, Depends, HTTPException

from app.core.admin_dependency import get_current_admin
from app.core.admin_rollout import enforce_rollout
from app.routers.admin import disable_admin_cache
from app.schemas.admin_settings import LLMSettingsWrite, SettingsReset
from services.runtime_settings import RuntimeSettingsService
from services.environment_inventory import ENVIRONMENT_INVENTORY
from app.schemas.operational_settings import MailSettingsWrite, CrawlerSettingsWrite
from services.operational_settings import OperationalSettingsService

router = APIRouter(prefix="/admin/api/settings", tags=["admin-settings"],
                   dependencies=[Depends(get_current_admin), Depends(disable_admin_cache), Depends(enforce_rollout)])
settings = RuntimeSettingsService()
operational = OperationalSettingsService()


@router.get("/llm")
def llm_settings():
    return settings.public_view()


@router.put("/llm")
def save_llm(body: LLMSettingsWrite, actor: dict = Depends(get_current_admin)):
    try:
        return settings.save(actor, body)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/llm/reset")
def reset_llm(body: SettingsReset, actor: dict = Depends(get_current_admin)):
    try:
        return settings.reset(actor, body.expected_revision)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/llm/test")
def test_llm():
    try:
        return settings.test_connection()
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/environment")
def environment_settings():
    return ENVIRONMENT_INVENTORY


@router.get("/mail")
def mail_settings():
    return operational.public_view("mail")


@router.put("/mail")
def save_mail(body: MailSettingsWrite, actor: dict = Depends(get_current_admin)):
    try:
        return operational.save("mail", actor, body)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/mail/reset")
def reset_mail(body: SettingsReset, actor: dict = Depends(get_current_admin)):
    try:
        return operational.reset("mail", actor, body.expected_revision)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/mail/test")
def test_mail():
    try:
        return operational.test_mail_connection()
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/crawler")
def crawler_settings():
    return operational.public_view("crawler")


@router.put("/crawler")
def save_crawler(body: CrawlerSettingsWrite, actor: dict = Depends(get_current_admin)):
    try:
        return operational.save("crawler", actor, body)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/crawler/reset")
def reset_crawler(body: SettingsReset, actor: dict = Depends(get_current_admin)):
    try:
        return operational.reset("crawler", actor, body.expected_revision)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
