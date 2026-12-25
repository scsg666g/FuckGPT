from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from application.tasks import deletable_task_ids, delete_task_records

from application.tasks_query import TasksQueryService

router = APIRouter(prefix="/tasks", tags=["tasks"])
service = TasksQueryService()


@router.get("")
def list_tasks(
    limit: int = 50,
    offset: int = 0,
    status: str = "",
    platform: str = "",
    type: str = "",
):
    return service.list_tasks(
        limit=limit,
        offset=offset,
        status=status,
        platform=platform,
        task_type=type,
    )


class TaskDeleteRequest(BaseModel):
    ids: list[str] = Field(min_length=1)


@router.get("/deletable-ids")
def list_deletable_tasks(status: str = "", platform: str = "", type: str = ""):
    return {"ids": deletable_task_ids(status, platform, type)}


@router.post("/batch-delete")
def batch_delete_tasks(payload: TaskDeleteRequest):
    return delete_task_records(payload.ids)


@router.delete("/{task_id}")
def delete_task(task_id: str):
    result = delete_task_records([task_id])
    if result["protected_ids"]:
        raise HTTPException(409, "任务尚未结束，不能删除")
    if result["missing"]:
        raise HTTPException(404, "任务不存在")
    return result


@router.get("/{task_id}")
def get_task(task_id: str):
    task = service.get_task(task_id)
    if not task:
        raise HTTPException(404, "任务不存在")
    return task


@router.get("/{task_id}/events")
def list_task_events(
    task_id: str,
    since: int = 0,
    before: int = 0,
    limit: int = 200,
    latest: bool = False,
):
    task = service.get_task(task_id)
    if not task:
        raise HTTPException(404, "任务不存在")
    return service.list_events(
        task_id,
        since=since,
        before=before,
        limit=limit,
        latest=latest,
    )
