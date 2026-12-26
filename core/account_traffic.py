"""Persistence and aggregation for per-account traffic events."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from sqlmodel import Session, select

from core.datetime_utils import serialize_datetime
from core.db import AccountTrafficEventModel, engine

REGISTRATION_STAGES = frozenset({"register"})
TWO_FA_STAGES = frozenset({"two_fa_auto", "enable_2fa"})
MEASURED_STAGES = frozenset(
    {"register", "two_fa_auto", "enable_2fa", "relogin", "reset_password", "codex_oauth"}
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _int(value: Any) -> int:
    try:
        return max(int(value or 0), 0)
    except (TypeError, ValueError):
        return 0


def build_traffic_event(
    *,
    stage: str,
    egress_mode: str,
    via_front_proxy: bool,
    snapshot: dict[str, Any],
    success: bool,
    error: str = "",
    duration_ms: int = 0,
    detail: dict[str, Any] | None = None,
    task_id: str = "",
) -> dict[str, Any]:
    upload = _int((snapshot or {}).get("upload_bytes"))
    download = _int((snapshot or {}).get("download_bytes"))
    return {
        "task_id": str(task_id or ""),
        "stage": str(stage or "register"),
        "egress_mode": str(egress_mode or "direct"),
        "via_front_proxy": bool(via_front_proxy),
        "bytes_upload": upload,
        "bytes_download": download,
        "connections": _int((snapshot or {}).get("connections")),
        "success": bool(success),
        "error": str(error or "")[:500],
        "duration_ms": max(int(duration_ms or 0), 0),
        "detail": dict(detail or {}),
    }


def has_measured_traffic(event: dict[str, Any]) -> bool:
    upload = _int(event.get("bytes_upload"))
    download = _int(event.get("bytes_download"))
    connections = _int(event.get("connections"))
    return (upload + download) > 0 or connections > 0


def record_traffic_events(
    events: list[dict[str, Any]],
    *,
    account_id: int | None,
    task_id: str = "",
) -> int:
    cleaned = []
    for event in events or []:
        if not isinstance(event, dict):
            continue
        upload = _int(event.get("bytes_upload"))
        download = _int(event.get("bytes_download"))
        connections = _int(event.get("connections"))
        if upload + download <= 0 and connections <= 0:
            continue
        cleaned.append(
            AccountTrafficEventModel(
                account_id=int(account_id) if account_id else None,
                task_id=str(event.get("task_id") or task_id or ""),
                stage=str(event.get("stage") or "register"),
                egress_mode=str(event.get("egress_mode") or "direct"),
                via_front_proxy=bool(event.get("via_front_proxy")),
                bytes_upload=upload,
                bytes_download=download,
                connections=connections,
                success=bool(event.get("success")),
                error=str(event.get("error") or "")[:500],
                duration_ms=_int(event.get("duration_ms")),
                detail_json=json.dumps(
                    event.get("detail") if isinstance(event.get("detail"), dict) else {},
                    ensure_ascii=False,
                    default=str,
                ),
                created_at=event.get("created_at") or _utcnow(),
            )
        )
    if not cleaned:
        return 0
    try:
        with Session(engine) as session:
            for row in cleaned:
                session.add(row)
            session.commit()
        return len(cleaned)
    except Exception:
        return 0


def record_traffic_event(
    *,
    account_id: int | None,
    stage: str,
    egress_mode: str,
    via_front_proxy: bool,
    snapshot: dict[str, Any],
    success: bool,
    error: str = "",
    duration_ms: int = 0,
    detail: dict[str, Any] | None = None,
    task_id: str = "",
) -> int:
    event = build_traffic_event(
        stage=stage,
        egress_mode=egress_mode,
        via_front_proxy=via_front_proxy,
        snapshot=snapshot,
        success=success,
        error=error,
        duration_ms=duration_ms,
        detail=detail,
        task_id=task_id,
    )
    return record_traffic_events([event], account_id=account_id, task_id=task_id)


def _event_to_dict(row: AccountTrafficEventModel) -> dict[str, Any]:
    return {
        "id": int(row.id or 0),
        "account_id": int(row.account_id) if row.account_id else None,
        "task_id": str(row.task_id or ""),
        "stage": str(row.stage or ""),
        "egress_mode": str(row.egress_mode or "direct"),
        "via_front_proxy": bool(row.via_front_proxy),
        "bytes_upload": _int(row.bytes_upload),
        "bytes_download": _int(row.bytes_download),
        "bytes_total": _int(row.bytes_upload) + _int(row.bytes_download),
        "connections": _int(row.connections),
        "success": bool(row.success),
        "error": str(row.error or ""),
        "duration_ms": _int(row.duration_ms),
        "created_at": serialize_datetime(row.created_at),
        "detail": row.get_detail(),
    }


def summarize_traffic_events(events: list[dict[str, Any]]) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "has_data": False,
        "upload_bytes": 0,
        "download_bytes": 0,
        "total_bytes": 0,
        "connections": 0,
        "proxy_service_bytes": 0,
        "front_proxy_bytes": 0,
        "direct_bytes": 0,
        "manual_bytes": 0,
        "other_bytes": 0,
        "via_front_proxy_bytes": 0,
        "registration_bytes": 0,
        "two_fa_bytes": 0,
        "other_stage_bytes": 0,
        "failed_bytes": 0,
        "stages": [],
        "events": [],
        "updated_at": "",
    }
    if not events:
        return summary
    normalized = [_event_to_dict(row) if isinstance(row, AccountTrafficEventModel) else dict(row) for row in events]
    normalized.sort(key=lambda item: (str(item.get("created_at") or ""), int(item.get("id") or 0)))
    stage_groups: dict[tuple[str, str, bool], dict[str, Any]] = {}
    for event in normalized:
        upload = _int(event.get("bytes_upload"))
        download = _int(event.get("bytes_download"))
        total = upload + download
        connections = _int(event.get("connections"))
        egress = str(event.get("egress_mode") or "manual")
        stage = str(event.get("stage") or "")
        via_front = bool(event.get("via_front_proxy"))
        summary["has_data"] = True
        summary["upload_bytes"] += upload
        summary["download_bytes"] += download
        summary["total_bytes"] += total
        summary["connections"] += connections
        if egress == "proxy_service":
            summary["proxy_service_bytes"] += total
        elif egress == "front_proxy":
            summary["front_proxy_bytes"] += total
        elif egress == "direct":
            summary["direct_bytes"] += total
        elif egress == "manual":
            summary["manual_bytes"] += total
        else:
            summary["other_bytes"] += total
        if via_front:
            summary["via_front_proxy_bytes"] += total
        if stage in REGISTRATION_STAGES:
            summary["registration_bytes"] += total
        elif stage in TWO_FA_STAGES:
            summary["two_fa_bytes"] += total
        else:
            summary["other_stage_bytes"] += total
        if not bool(event.get("success")):
            summary["failed_bytes"] += total
        created_at = str(event.get("created_at") or "")
        if created_at:
            summary["updated_at"] = max(summary["updated_at"], created_at)
        key = (stage, egress, via_front)
        group = stage_groups.get(key)
        if group is None:
            group = {
                "stage": stage,
                "egress_mode": egress,
                "via_front_proxy": via_front,
                "upload_bytes": 0,
                "download_bytes": 0,
                "total_bytes": 0,
                "connections": 0,
                "events": 0,
                "failed_events": 0,
                "failed_bytes": 0,
                "first_at": created_at,
                "last_at": created_at,
                "last_success": bool(event.get("success")),
                "last_error": str(event.get("error") or ""),
            }
            stage_groups[key] = group
        group["upload_bytes"] += upload
        group["download_bytes"] += download
        group["total_bytes"] += total
        group["connections"] += connections
        group["events"] += 1
        if not bool(event.get("success")):
            group["failed_events"] += 1
            group["failed_bytes"] += total
        if not group["first_at"] or (created_at and created_at < group["first_at"]):
            group["first_at"] = created_at
        if created_at and created_at >= str(group.get("last_at") or ""):
            group["last_at"] = created_at
            group["last_success"] = bool(event.get("success"))
            group["last_error"] = str(event.get("error") or "")
    summary["stages"] = sorted(
        stage_groups.values(),
        key=lambda item: (
            0 if item["stage"] in REGISTRATION_STAGES else (1 if item["stage"] in TWO_FA_STAGES else 2),
            str(item.get("last_at") or ""),
        ),
        reverse=False,
    )
    summary["events"] = list(reversed(normalized[-50:]))
    return summary


def load_traffic_summaries(
    session: Session,
    account_ids: list[int],
) -> dict[int, dict[str, Any]]:
    normalized_ids = list(dict.fromkeys(int(value) for value in account_ids if int(value or 0) > 0))
    if not normalized_ids:
        return {}
    rows = session.exec(
        select(AccountTrafficEventModel)
        .where(AccountTrafficEventModel.account_id.in_(normalized_ids))
        .order_by(AccountTrafficEventModel.created_at, AccountTrafficEventModel.id)
    ).all()
    grouped: dict[int, list[AccountTrafficEventModel]] = {account_id: [] for account_id in normalized_ids}
    for row in rows:
        if row.account_id:
            grouped.setdefault(int(row.account_id), []).append(row)
    return {
        account_id: summarize_traffic_events(items)
        for account_id, items in grouped.items()
        if items
    }


def stage_for_action(action_id: str) -> str:
    normalized = str(action_id or "").strip().lower()
    if normalized == "enable_2fa":
        return "enable_2fa"
    if normalized == "relogin":
        return "relogin"
    if normalized == "reset_password":
        return "reset_password"
    if normalized == "codex_oauth_authorize":
        return "codex_oauth"
    return ""
