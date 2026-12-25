import re
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Path, Response
from pydantic import BaseModel, Field

from core.kaikaimail import KaikaiMailError, read_kaikaimail_json, request_kaikaimail
from core.kaikaimail_pool import append_kaikaimail_pool, kaikaimail_pool_path
from infrastructure.provider_settings_repository import ProviderSettingsRepository

router = APIRouter(prefix="/kaikaimail", tags=["kaikaimail"])
EXPORT_ID_PATTERN = r"^uex_[A-Za-z0-9_-]{1,100}$"
EXPORT_STATUSES = {"queued", "running", "writing", "completed", "failed", "reversed"}
ExportID = Annotated[str, Path(pattern=EXPORT_ID_PATTERN)]


class ExportRequest(BaseModel):
    account_type: Literal["child", "mother"]
    count: int = Field(ge=1, le=20000, strict=True)
    request_id: str = Field(pattern=r"^[A-Za-z0-9._-]{1,128}$")
    split_alias: bool = False


class SaveExportRequest(BaseModel):
    split_alias: bool = False


def _request(config: dict, method: str, path: str, **kwargs):
    try:
        return request_kaikaimail(config, method, path, **kwargs)
    except KaikaiMailError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


def _config() -> dict:
    return ProviderSettingsRepository().resolve_runtime_settings("mailbox_connection", "kaikaimai")


def _pool_path(value: str):
    try:
        return kaikaimail_pool_path(value)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except (OSError, RuntimeError) as exc:
        raise HTTPException(400, "无法访问邮箱池文件路径") from exc


def _read_result(response, field: str):
    try:
        return read_kaikaimail_json(response, field)
    except KaikaiMailError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


def _export_summary(response):
    result = _read_result(response, "export")
    export_id, status = result.get("id"), result.get("status")
    if not isinstance(export_id, str) or not re.fullmatch(EXPORT_ID_PATTERN, export_id):
        raise HTTPException(502, "KaikaiMail 未返回有效的提取任务编号")
    if not isinstance(status, str) or status not in EXPORT_STATUSES:
        raise HTTPException(502, "KaikaiMail 未返回有效的任务状态")
    return {
        "id": export_id,
        "status": status,
        "actual_count": result.get("actual_count"),
        "charged_cents": result.get("charged_cents"),
    }


@router.get("/inventory")
def get_inventory(response: Response) -> dict[str, int]:
    response.headers["Cache-Control"] = "no-store"
    inventory = _read_result(_request(_config(), "GET", "/inventory"), "inventory")
    counts = {key: inventory.get(key) for key in ("child", "mother")}
    if any(type(count) is not int or count < 0 for count in counts.values()):
        raise HTTPException(502, "KaikaiMail 未返回有效的子号和母号库存")
    return counts


@router.post("/exports")
def create_export(body: ExportRequest):
    config = _config()
    pool_file = config.get("kaikaimai_pool_file", "").strip()
    if body.split_alias and not pool_file:
        raise HTTPException(400, "请先设置邮箱池文件路径")
    if pool_file:
        _pool_path(pool_file)
    return _export_summary(_request(
        config,
        "POST",
        "/exports",
        headers={"Idempotency-Key": body.request_id},
        json={"account_type": body.account_type, "count": body.count},
    ))


@router.get("/exports/{export_id}")
def get_export(export_id: ExportID):
    return _export_summary(_request(_config(), "GET", f"/exports/{export_id}"))


def _download(config: dict, export_id: str):
    response = _request(config, "GET", f"/exports/{export_id}/download")
    if not response.is_success:
        _read_result(response, "export")
    content_type = response.headers.get("content-type", "").split(";", 1)[0].lower()
    if content_type not in {"text/plain", "application/octet-stream"}:
        raise HTTPException(502, "KaikaiMail 未返回 TXT 文件")
    return response.content


@router.get("/exports/{export_id}/download")
def download_export(export_id: ExportID):
    return Response(
        _download(_config(), export_id),
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="kaikaimail-{export_id}.txt"', "Cache-Control": "no-store"},
    )


@router.post("/exports/{export_id}/save")
def save_export(export_id: ExportID, body: SaveExportRequest | None = None):
    config = _config()
    pool_file = config.get("kaikaimai_pool_file", "").strip()
    if not pool_file:
        raise HTTPException(400, "请先保存 KaikaiMail 邮箱池文件路径")
    destination = _pool_path(pool_file)
    split_alias = body is not None and body.split_alias
    if split_alias:
        result = _read_result(_request(config, "GET", f"/exports/{export_id}"), "export")
        if result.get("account_type") not in ("child", "mother") or result.get("status") != "completed":
            raise HTTPException(400, "只有已完成的子号或母号提取任务支持邮箱分裂")
    content = _download(config, export_id)
    try:
        added, aliases_added = append_kaikaimail_pool(destination, content, split_alias=split_alias)
    except UnicodeError as exc:
        raise HTTPException(400, "邮箱池或提取文件编码有误，请使用 UTF-8") from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except OSError as exc:
        raise HTTPException(500, "无法写入邮箱池文件，请检查路径和权限") from exc
    result = {"added": added}
    if split_alias:
        result["aliases_added"] = aliases_added
    return result
