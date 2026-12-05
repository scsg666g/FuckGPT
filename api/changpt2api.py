from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field as RequestField, SecretStr
from sqlmodel import Field, Session, SQLModel

from core.db import engine

router = APIRouter(prefix="/changpt2api", tags=["changpt2api"])


class ManagementConnection(SQLModel, table=True):
    __tablename__ = "changpt2api_connection"
    id: int = Field(default=1, primary_key=True)
    address: str = "http://154.40.59.137:8000"
    timeout: int = 30
    admin_key: str = ""
    enabled: bool = False

    def public_settings(self):
        return {"address": self.address, "timeout": self.timeout,
                "has_key": bool(self.admin_key), "enabled": self.enabled}


class ConnectionForm(BaseModel):
    address: str
    timeout: int = RequestField(ge=1, le=120)
    admin_key: SecretStr | None = None

    def apply(self, connection: ManagementConnection):
        try:
            url = urlsplit(self.address.strip())
            if (url.scheme not in {"http", "https"} or not url.hostname or url.username is not None
                    or url.password is not None or url.path not in {"", "/"} or url.query or url.fragment
                    or any(c.isspace() or c == chr(92) for c in url.netloc)):
                raise ValueError
            url.port  # Validate port before saving.
        except ValueError:
            raise HTTPException(400, "请输入有效的 HTTP(S) 站点根地址")
        address = f"{url.scheme}://{url.netloc.lower()}"
        if address != connection.address:
            connection.admin_key = ""
        connection.address = address
        connection.timeout = self.timeout
        if self.admin_key is not None:
            connection.admin_key = self.admin_key.get_secret_value().strip()


@router.get("")
def read_connection():
    with Session(engine) as session:
        connection = session.get(ManagementConnection, 1) or ManagementConnection()
        return connection.public_settings()


@router.put("")
def save_connection(form: ConnectionForm):
    with Session(engine) as session:
        connection = session.get(ManagementConnection, 1) or ManagementConnection()
        form.apply(connection)
        session.add(connection)
        session.commit()
        return connection.public_settings()


class EnableRequest(BaseModel):
    enabled: bool


@router.put("/enabled")
def set_enabled(form: EnableRequest):
    with Session(engine) as session:
        connection = session.get(ManagementConnection, 1) or ManagementConnection()
        connection.enabled = form.enabled
        session.add(connection)
        session.commit()
        return connection.public_settings()


@router.post("/test")
def test_connection(form: ConnectionForm | None = None):
    with Session(engine) as session:
        connection = session.get(ManagementConnection, 1) or ManagementConnection()
        if form is not None:
            form.apply(connection)
        if not connection.admin_key:
            return {"ok": False, "message": "请填写该服务地址的管理员密钥"}
        try:
            response = httpx.post(
                connection.address + "/auth/login", json={},
                headers={"Authorization": f"Bearer {connection.admin_key}"},
                timeout=connection.timeout, follow_redirects=False,
            )
            if response.status_code in (401, 403):
                return {"ok": False, "message": "密钥无效或缺少管理员权限"}
            if response.status_code != 200:
                return {"ok": False, "message": f"管理服务返回 HTTP {response.status_code}"}
            identity = response.json()
        except httpx.TimeoutException:
            return {"ok": False, "message": "请求超时"}
        except (ValueError, httpx.HTTPError):
            return {"ok": False, "message": "无法连接服务或读取登录结果"}
        valid = isinstance(identity, dict) and identity.get("ok") is True and identity.get("role") == "admin"
        return {"ok": valid, "message": "管理员密钥验证成功" if valid else "未验证到管理员权限"}
