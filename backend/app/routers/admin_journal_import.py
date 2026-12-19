"""上传文件只进行预览；确认接口只接受服务端暂存的计划，不接受客户端改写数据。"""

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.core.admin_dependency import get_current_admin
from app.core.admin_rollout import enforce_rollout
from app.routers.admin import disable_admin_cache
from services.admin_journal_import import AdminJournalImportService
from services.journal_csv import MAX_CSV_BYTES, TEMPLATE_HEADER

router = APIRouter(prefix="/admin/api/journal-import", tags=["admin-journal-import"],
                   dependencies=[Depends(get_current_admin), Depends(disable_admin_cache), Depends(enforce_rollout)])
service = AdminJournalImportService()


class ImportConfirmation(BaseModel):
    token: str = Field(min_length=43, max_length=43, pattern=r"^[A-Za-z0-9_-]+$")


async def uploaded_csv(request: Request) -> bytes:
    # 直接流式读取 CSV 文件，不新增 multipart 解析依赖；先限大小再解析内容。
    content_type = request.headers.get("content-type", "").split(";")[0].lower()
    if content_type not in ("text/csv", "application/octet-stream", "application/vnd.ms-excel"):
        raise HTTPException(status_code=415, detail="请上传 CSV 文件")
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > MAX_CSV_BYTES:
            raise HTTPException(status_code=413, detail="CSV 文件不能超过 10 MiB")
        content.extend(chunk)
    return bytes(content)


@router.get("/template")
def download_template():
    # BOM 使 Excel 直接打开时能正确识别中文；模板不含真实数据或示例写入行。
    return Response(content=("\ufeff" + TEMPLATE_HEADER).encode("utf-8"), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="journal-import-template.csv"',
                             "Cache-Control": "no-store"})


@router.post("/preview")
def preview_csv(content: bytes = Depends(uploaded_csv), actor: dict = Depends(get_current_admin)):
    try:
        return service.preview(actor, content)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="CSV 预览存储暂不可用，请稍后重试") from exc


@router.post("/confirm")
def confirm_csv(body: ImportConfirmation, actor: dict = Depends(get_current_admin)):
    try:
        return service.confirm(actor, body.token)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="CSV 预览存储暂不可用，请稍后重试") from exc
