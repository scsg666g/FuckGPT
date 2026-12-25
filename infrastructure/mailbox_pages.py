"""Read-only mailbox list projection. Full resource details stay on the detail route."""
from __future__ import annotations

from collections import Counter

from sqlalchemy import String, cast, func, or_
from sqlmodel import Session, select

from core import db
from core.datetime_utils import serialize_datetime
from core.db import MailboxAccountLinkModel as Link
from core.db import MailboxAllocationModel as Allocation
from core.db import MailboxResourceModel as Resource
import json

from core.mailbox_lifecycle import (
    RESOURCE_ARCHIVED,
    RESOURCE_PENDING_REVIEW,
    MailboxAllocationLifecycle,
    classify_failure,
)
from core.mailbox_store import MailboxStore


SUMMARY_FIELDS = (
    "id", "mailbox_account_id", "mailbox_address_id", "address", "address_type", "provider",
    "parent_email", "login_account", "status", "chatgpt_account_id", "chatgpt_account_email",
    "created_at", "updated_at", "allocation_id",
    "review_category", "failure_code", "failure_stage", "recoverable", "recover_action",
    "review_reason",
)


def _review_meta(row: dict, status: str) -> dict:
    metadata = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
    category = str(row.get("review_category") or metadata.get("review_category") or "").strip()
    failure_code = str(row.get("failure_code") or metadata.get("failure_code") or "").strip()
    stage = str(row.get("failure_stage") or metadata.get("failure_stage") or "").strip()
    reason = str(
        row.get("review_reason")
        or metadata.get("review_reason")
        or metadata.get("last_failure_reason")
        or ""
    ).strip()
    recoverable = row.get("recoverable")
    action = str(row.get("recover_action") or metadata.get("recover_action") or "").strip()
    if not category and status in {RESOURCE_PENDING_REVIEW, RESOURCE_ARCHIVED} and reason:
        review = classify_failure(reason)
        category = str(review.get("review_category") or "")
        failure_code = failure_code or str(review.get("failure_code") or "")
        stage = stage or str(review.get("failure_stage") or "")
        recoverable = review.get("recoverable") if recoverable is None else recoverable
        action = action or str(review.get("recover_action") or "")
    return {
        "review_category": category,
        "failure_code": failure_code,
        "failure_stage": stage,
        "recoverable": recoverable,
        "recover_action": action,
        "review_reason": reason,
    }


def _status(value: str) -> str:
    return "bound" if value == "registered" else value


def _mixed_page(store, status, provider, search, pool_keys, offset, limit, category="all"):
    # Older installations can have JSON-only rows. Preserve the store's deduplication
    # and ordering when the two sources need to be merged.
    rows = store.list_resources()
    counts = Counter(_status(row["status"]) for row in rows)
    providers = sorted({row["provider"] for row in rows if row["provider"]})
    review_counts = Counter()
    for row in rows:
        if row["status"] in {RESOURCE_PENDING_REVIEW, RESOURCE_ARCHIVED}:
            meta = _review_meta(row, _status(row["status"]))
            if meta["review_category"]:
                review_counts[meta["review_category"]] += 1
                row.update({k: meta[k] for k in SUMMARY_FIELDS if k in meta})
    matches = []
    for row in rows:
        if provider != "all" and row["provider"] != provider:
            continue
        if category != "all" and row.get("review_category") != category:
            continue
        if status == "outside_api_pool":
            if (row["status"] != "available" or row["provider"] != "api_mailbox"
                    or pool_keys is None or row["address"].strip().lower() in pool_keys):
                continue
        elif status == "all":
            if row["status"] == "archived" and category == "all":
                continue
        elif status != "any" and _status(row["status"]) != status:
            continue
        if search and not any(search in str(row.get(k) or "").lower() for k in (
            "address", "parent_email", "login_account", "provider", "chatgpt_account_email", "chatgpt_account_id"
        )):
            continue
        matches.append(row)
    matches.sort(key=lambda row: row["status"] != "available")
    page = matches[offset:offset + limit] if limit else matches
    return {
        "items": [{k: row.get(k) for k in SUMMARY_FIELDS} for row in page],
        "total": len(matches), "counts": counts, "providers": providers,
        "review_counts": dict(review_counts),
    }


def mailbox_page(store: MailboxStore, *, status: str, provider: str, search: str,
                 pool_keys: set[str] | None, offset: int, limit: int | None,
                 category: str = "all") -> dict:
    search = search.strip().lower()
    if store.list_addresses():
        return _mixed_page(store, status, provider, search, pool_keys, offset, limit, category)

    with Session(db.engine) as session:
        counts = Counter()
        providers = set()
        review_counts = Counter()
        for state, name, count in session.exec(
            select(Resource.status, Resource.provider_name, func.count())
            .group_by(Resource.status, Resource.provider_name)
        ):
            counts[_status(state)] += count
            if name:
                providers.add(name)
        for state, metadata_json in session.exec(
            select(Resource.status, Resource.metadata_json).where(
                Resource.status.in_((RESOURCE_PENDING_REVIEW, RESOURCE_ARCHIVED))
            )
        ):
            try:
                metadata = json.loads(metadata_json or "{}")
            except (TypeError, ValueError):
                metadata = {}
            row_category = str(metadata.get("review_category") or "").strip()
            if not row_category:
                reason = str(
                    metadata.get("review_reason") or metadata.get("last_failure_reason") or ""
                ).strip()
                if reason:
                    row_category = str(classify_failure(reason).get("review_category") or "")
            if row_category:
                review_counts[row_category] += 1

        ids = select(Resource.id)
        if provider != "all":
            ids = ids.where(Resource.provider_name == provider)
        if category != "all":
            ids = ids.where(
                Resource.metadata_json.contains(f'"review_category": "{category}"')
            )
        if status == "all":
            if category == "all":
                ids = ids.where(Resource.status != "archived")
        elif status == "bound":
            ids = ids.where(Resource.status.in_(("bound", "registered")))
        elif status == "outside_api_pool":
            # Compare only available addresses. Avoid binding thousands of pool keys to SQL.
            available = session.exec(
                select(Resource.id, Resource.address)
                .where(Resource.provider_name == "api_mailbox", Resource.status == "available")
            )
            outside = [i for i, address in available if pool_keys is not None and address.strip().lower() not in pool_keys]
            ids = ids.where(Resource.id.in_(outside))
        elif status != "any":
            ids = ids.where(Resource.status == status)
        if search:
            ids = ids.outerjoin(Link, Link.resource_id == Resource.id).where(or_(*(
                func.lower(field).contains(search, autoescape=True)
                for field in (Resource.address, Resource.parent_address, Resource.provider_name,
                              Link.account_email, cast(Link.account_id, String))
            )))
        total = session.exec(select(func.count()).select_from(ids.subquery())).one()
        order = [Resource.updated_at.desc(), Resource.id.desc()]
        if status in {"all", "any"}:
            order.insert(0, (Resource.status == "available").desc())
        ids = ids.order_by(*order)
        if limit:
            ids = ids.offset(offset).limit(limit)

        latest = (
            select(Allocation.id).where(Allocation.resource_id == Resource.id)
            .order_by(Allocation.started_at.desc(), Allocation.id.desc()).limit(1)
            .correlate(Resource).scalar_subquery()
        )
        # Apply the page boundary before joining history. No provider JSON or metadata.
        query = (
            select(Resource.id, Resource.address, Resource.parent_address, Resource.provider_name,
                   Resource.status, Resource.created_at, Resource.updated_at,
                   Resource.metadata_json,
                   Link.account_id, Link.account_email, latest.label("allocation_id"))
            .outerjoin(Link, Link.resource_id == Resource.id)
            .where(Resource.id.in_(ids)).order_by(*order)
        )
        items = []
        for row in session.exec(query):
            public_id = MailboxAllocationLifecycle.public_resource_id(row.id)
            parent = row.parent_address
            try:
                metadata = json.loads(row.metadata_json or "{}")
            except (TypeError, ValueError):
                metadata = {}
            review_meta = _review_meta(metadata, row.status)
            items.append({
                "id": public_id, "mailbox_account_id": public_id, "mailbox_address_id": public_id,
                "address": row.address, "provider": row.provider_name, "status": row.status,
                "address_type": "alias" if parent and parent.lower() != row.address.lower() else "primary",
                "parent_email": parent, "login_account": parent,
                "chatgpt_account_id": row.account_id, "chatgpt_account_email": row.account_email or "",
                "created_at": serialize_datetime(row.created_at), "updated_at": serialize_datetime(row.updated_at),
                "allocation_id": row.allocation_id or "",
                **review_meta,
            })
    return {"items": items, "total": total, "counts": counts, "providers": sorted(providers),
            "review_counts": dict(review_counts)}
