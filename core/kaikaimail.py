from urllib.parse import urlsplit

import httpx


class KaikaiMailError(Exception):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


def request_kaikaimail(config: dict, method: str, path: str, **kwargs) -> httpx.Response:
    api_key = config.get("kaikaimai_api_key", "").strip()
    if not api_key:
        raise KaikaiMailError("请填写 KaikaiMail API Key", 400)

    base_url = config.get("kaikaimai_base_url", "").strip().rstrip("/")
    api_prefix = "/user/api/v1"
    try:
        parsed = urlsplit(base_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.query
            or parsed.fragment
            or any(character.isspace() or character == "\\" for character in parsed.netloc)
            or parsed.path not in {"", api_prefix}
        ):
            raise ValueError
        address = httpx.URL(f"{parsed.scheme}://{parsed.netloc}{api_prefix}{path}")
    except (ValueError, httpx.InvalidURL):
        raise KaikaiMailError("请输入有效的 KaikaiMail API 地址", 400) from None

    headers = {"Authorization": f"Bearer {api_key}", **kwargs.pop("headers", {})}
    try:
        return httpx.request(method, address, headers=headers, timeout=15, follow_redirects=False, **kwargs)
    except httpx.TimeoutException:
        raise KaikaiMailError("KaikaiMail 连接超时，请重试", 504) from None
    except (httpx.HTTPError, ValueError):
        raise KaikaiMailError("无法连接 KaikaiMail") from None


def read_kaikaimail_json(response: httpx.Response, field: str) -> dict:
    if response.status_code in {401, 403}:
        raise KaikaiMailError("KaikaiMail 拒绝鉴权，请检查 API Key", 400)
    if response.status_code == 409 and field == "export":
        raise KaikaiMailError("KaikaiMail 可用积分不足", 409)
    if response.status_code == 404 and field == "export":
        raise KaikaiMailError("找不到提取任务，或文件已过期", 404)
    if not response.is_success:
        raise KaikaiMailError(f"KaikaiMail 返回 HTTP {response.status_code}")
    try:
        data = response.json()
    except ValueError:
        raise KaikaiMailError("无法读取 KaikaiMail 响应") from None
    if not isinstance(data, dict) or data.get("ok") is not True or not isinstance(data.get(field), dict):
        raise KaikaiMailError("KaikaiMail 返回的数据格式有误")
    return data[field]
