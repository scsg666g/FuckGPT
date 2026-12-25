import json
import os
import secrets
from dataclasses import replace
from pathlib import Path
from string import ascii_lowercase, digits
from tempfile import NamedTemporaryFile
from threading import Lock

from sqlalchemy.dialects.sqlite import insert
from sqlmodel import Session, select

from core.api_mailbox import (
    ApiMailboxEntry,
    MAX_POOL_FILE_SIZE,
    PROJECT_ROOT,
    parse_api_mailbox_json,
    parse_api_mailbox_rows,
)
from core.db import KaikaiMailAliasModel, engine

_pool_write_lock = Lock()


def kaikaimail_pool_path(value: str) -> Path:
    path = (PROJECT_ROOT / Path(value).expanduser()).resolve()
    if path.suffix.lower() != ".json":
        raise ValueError("邮箱池文件必须以 .json 结尾")
    if path.exists() and not path.is_file():
        raise ValueError("邮箱池路径必须指向文件")
    return path


def _pool_array(items: list, indent: str = "") -> str:
    entries = [f"{indent}  {json.dumps(item, ensure_ascii=False)}" for item in items]
    return "[\n" + ",\n".join(entries) + f"\n{indent}]"


def _mailbox_aliases(mailboxes: list[ApiMailboxEntry], known: set[str]) -> list[ApiMailboxEntry]:
    table = KaikaiMailAliasModel.__table__
    aliases = []
    reserved = known | {mailbox.key for mailbox in mailboxes}
    with Session(engine) as session:
        for offset in range(0, len(mailboxes), 500):
            batch = mailboxes[offset:offset + 500]
            keys = [mailbox.key for mailbox in batch]
            query = select(KaikaiMailAliasModel).where(KaikaiMailAliasModel.mother_email.in_(keys))
            existing = {item.mother_email: item.alias_email for item in session.exec(query)}
            new_rows = []
            for mailbox in batch:
                if mailbox.key in existing:
                    continue
                local, domain = mailbox.email.rsplit("@", 1)
                while True:
                    suffix = "".join(secrets.choice(ascii_lowercase + digits) for _ in range(6))
                    alias = f"{local}+{suffix}@{domain}"
                    if alias.lower() not in reserved:
                        break
                reserved.add(alias.lower())
                new_rows.append({"mother_email": mailbox.key, "alias_email": alias})
            if new_rows:
                session.execute(insert(table).on_conflict_do_nothing(index_elements=["mother_email"]), new_rows)
                existing = {item.mother_email: item.alias_email for item in session.exec(query)}
            aliases.extend(replace(mailbox, email=existing[mailbox.key]) for mailbox in batch)
        session.commit()
    return aliases


def _merge_pool(existing: str, export_text: str, *, split_alias: bool) -> tuple[str, int, int]:
    if any("----" not in line for line in export_text.splitlines() if line.strip()):
        raise ValueError("提取文件应为每行一个邮箱和取码 URL")
    exported = parse_api_mailbox_rows(export_text)
    if not exported:
        raise ValueError("提取文件没有可保存的邮箱")

    # New pools use one plain email----URL row per line, even with a .json suffix.
    # Keep existing structured pools intact, including any additional fields.
    payload = None
    if existing.lstrip().startswith(("[", "{")):
        try:
            payload = json.loads(existing)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"现有邮箱池 JSON 格式有误，第 {exc.lineno} 行第 {exc.colno} 列，请勿混用 JSON 和逐行文本"
            ) from exc

    current = parse_api_mailbox_rows(existing) if payload is None else parse_api_mailbox_json(payload)
    known = {entry.key for entry in current}
    rows = [f"{entry.email}----{entry.api_url}" for entry in exported if entry.key not in known]
    aliases_added = 0
    if split_alias:
        known.update(entry.key for entry in exported)
        alias_rows = [f"{entry.email}----{entry.api_url}" for entry in _mailbox_aliases(exported, known)
                      if entry.key not in known]
        rows.extend(alias_rows)
        aliases_added = len(alias_rows)
    if not rows:
        return existing, 0, 0

    if payload is None:
        newline = "\r\n" if "\r\n" in existing else "\n"
        if not existing.strip():
            existing = ""
        separator = "" if not existing or existing.endswith(("\r", "\n")) else newline
        return existing + separator + newline.join(rows) + newline, len(rows), aliases_added

    if isinstance(payload, dict) and "mailboxes" in payload:
        fields = [
            f"  {json.dumps(key, ensure_ascii=False)}: "
            + (_pool_array(value + rows, "  ") if key == "mailboxes" else json.dumps(value, ensure_ascii=False))
            for key, value in payload.items()
        ]
        return "{\n" + ",\n".join(fields) + "\n}\n", len(rows), aliases_added

    items = payload if isinstance(payload, list) else [payload]
    return _pool_array(items + rows) + "\n", len(rows), aliases_added


def append_kaikaimail_pool(path: Path, export: bytes, *, split_alias: bool = False) -> tuple[int, int]:
    with _pool_write_lock:
        existing = ""
        if path.exists():
            if path.stat().st_size > MAX_POOL_FILE_SIZE:
                raise ValueError("现有邮箱池文件超过大小限制")
            with path.open(encoding="utf-8-sig", newline="") as file:
                existing = file.read()

        merged, added, aliases_added = _merge_pool(existing, export.decode("utf-8-sig"), split_alias=split_alias)
        if not added:
            return 0, 0
        data = merged.encode("utf-8")
        if len(data) > MAX_POOL_FILE_SIZE:
            raise ValueError("追加后邮箱池文件会超过 5 MB")

        path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = None
        try:
            with NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as temporary:
                temporary_path = Path(temporary.name)
                temporary.write(data)
            os.replace(temporary_path, path)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)
        return added, aliases_added
