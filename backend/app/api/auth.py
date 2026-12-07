"""访问认证 API。

端点:
  GET  /api/auth/status        — 是否已设密码、当前会话是否有效
  POST /api/auth/setup         — 首次设置密码(仅限本机回环, 防公网/局域网抢占)
  POST /api/auth/login         — 登录(密码 → 会话 token, 含限流)
  POST /api/auth/logout        — 注销当前会话
  POST /api/auth/change-password — 改密码(需已登录)

安全:
  - setup 端点只接受本机回环请求(request.client.host), 公网/局域网请求 403。
    否则黑客可比用户更早扫到域名或局域网地址, 抢先设密码, 反客为主。
  - login 限流: 同一来源 IP 连续失败 5 次, 锁 5 分钟(内存计数)。
  - 会话 token 通过 HttpOnly cookie 下发, 前端无需手动管理。
"""
from __future__ import annotations

import logging
import time
from collections import defaultdict
from threading import Lock
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.services import auth
from app.services.api_gateway import is_local_network as _is_local_network
from app.services.api_gateway import is_loopback as _is_loopback

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["auth"])

COOKIE_NAME = "tf_session"
_COOKIE_MAX_AGE = 30 * 24 * 3600  # 与 SESSION_TTL 一致

# 限流: { ip: (fail_count, lock_until_ts) }
_fail_counter: dict[str, tuple[int, float]] = defaultdict(lambda: (0, 0.0))
_fail_lock = Lock()
_MAX_FAILS = 5
_LOCK_SECONDS = 300


def _client_ip(request: Request) -> str:
    """取真实客户端 IP。

    安全关键: 仅当直连 peer(request.client.host)本身是回环/内网地址
    (即请求确实经过同机/内网的可信反代)时, 才采信 X-Forwarded-For。
    反代会把真实对端 IP 追加在 X-Forwarded-For 最右侧, 必须从右向左解析:
    本机反代取首个非回环 IP(不能跳过 LAN 地址, 否则会被左侧伪造的公网 IP
    顶替); 内网反代链先取最右侧公网客户端, 全内网时取最右侧非回环地址。
    """
    direct = request.client.host if request.client else ""
    xff = request.headers.get("x-forwarded-for")
    if xff and direct and _is_local_network(direct):
        hops = [h.strip() for h in xff.split(",") if h.strip()]
        if hops:
            if _is_loopback(direct):
                # 本机反代: 最右侧不可信跳就是真实客户端; 不能跳过 LAN 地址,
                # 否则攻击者可在左侧伪造公网 IP 顶替真实 LAN 客户端。
                for hop in reversed(hops):
                    if not _is_loopback(hop):
                        return hop
                return hops[-1]
            # 内网反代链: 优先取最右侧公网客户端; 全内网时取最右侧非回环地址。
            for hop in reversed(hops):
                if not _is_local_network(hop):
                    return hop
            for hop in reversed(hops):
                if not _is_loopback(hop):
                    return hop
            return hops[-1]
    return direct or "unknown"


def _rate_limit_key(request: Request) -> str:
    """登录限流键: LAN/公网直连用不可伪造的直连 peer, 回环反代才采信 XFF。"""
    direct = request.client.host if request.client else ""
    return direct if direct and not _is_loopback(direct) else _client_ip(request)


def _host_name(host_header: str) -> str:
    """Host 头/来源 → 纯主机名 (去协议/端口/方括号/末尾点, 小写)。"""
    raw = (host_header or "").strip().lower()
    if "://" in raw:
        raw = urlsplit(raw).hostname or ""
    raw = raw.rstrip(".")
    if not raw:
        return ""
    if raw.startswith("["):
        end = raw.find("]")
        return raw[1:end] if end != -1 else raw
    if raw.count(":") == 1:  # name:port / ipv4:port (裸 IPv6 的分号不止一个)
        return raw.split(":", 1)[0]
    return raw


def host_header_allowed(host_header: str, allowed_hosts: tuple[str, ...] | list[str] = ()) -> bool:
    """Host 头是否可信 —— 防 DNS rebinding。

    攻击者把域名解析到 127.0.0.1 后, 浏览器发出的 Origin 与 Host 都是攻击者
    域名, 仅比较 Origin==Host 会通过。这里只放行本机/内网 IP、localhost、
    单标签主机名、*.local / *.localhost, 以及显式配置的域名/来源。
    """
    host = _host_name(host_header)
    if not host:
        return False
    if host in {"localhost", "testserver"}:
        return True
    if host.endswith((".localhost", ".local")):
        return True
    # 单标签主机名 (局域网短名, 如 http://nas:8000): 公网 DNS 域名必含点。
    if "." not in host and ":" not in host:
        return True
    if _is_local_network(host):
        return True
    return host in {_host_name(h) for h in allowed_hosts if h}


def is_cross_origin_request(
    request: Request,
    allowed_origins: tuple[str, ...] | list[str] = (),
) -> bool:
    """判断浏览器请求是否来自非同源/跨站上下文。"""
    origin = (request.headers.get("origin") or "").strip()
    if origin:
        if origin in allowed_origins:
            return False
        if urlsplit(origin).netloc != (request.headers.get("host") or ""):
            return True
    if request.headers.get("sec-fetch-site") == "cross-site":
        return not (origin and origin in allowed_origins)
    return False


def require_management(request: Request) -> None:
    """高危管理操作统一门禁 (代码/插件写入、密钥导出、备份恢复、Token 管理、目录删除)。

    与只读/业务接口不同, 高危操作不接受 API Token, 拒绝跨站来源,
    且未设密码时仅允许本机回环同源访问 (局域网须先设密码并登录)。
    """
    if request.headers.get("authorization"):
        raise HTTPException(403, "管理操作仅供面板管理会话使用")
    origin = (request.headers.get("origin") or "").strip()
    if origin and urlsplit(origin).netloc != (request.headers.get("host") or ""):
        raise HTTPException(403, "管理操作需要同源访问")
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "拒绝跨站管理请求")
    if auth.is_configured():
        if not auth.is_valid_session(request.cookies.get(COOKIE_NAME, "")):
            raise HTTPException(401, "请先登录")
    else:
        direct_ip = request.client.host if request.client else ""
        # 与 /setup 相同: LAN 直连 peer 可伪造 XFF=127.0.0.1 和 Host=localhost,
        # 必须同时校验直连 peer, 不能只看解析后的客户端 IP / Host。
        if not (
            _is_loopback(direct_ip)
            and _is_loopback(_client_ip(request))
            and _is_loopback(request.url.hostname)
        ):
            raise HTTPException(403, "请先设置访问密码并登录，或通过本机访问此管理功能")


def _login_rate_limited(ip: str) -> str | None:
    """返回锁定提示 (若该 IP 仍在限流窗口), 否则 None。锁定过期后重置计数。"""
    with _fail_lock:
        _, until = _fail_counter.get(ip, (0, 0.0))
        now = time.time()
        if until > now:
            return f"登录失败次数过多, 请 {int(until - now)} 秒后重试"
        if until and until <= now:
            # 锁定已过期: 清除旧计数, 否则之后每失败一次都会立刻再锁 5 分钟
            _fail_counter.pop(ip, None)
    return None


def _record_login_fail(ip: str) -> None:
    """记录一次登录失败, 达阈值则锁定。"""
    with _fail_lock:
        # 防内存膨胀: 条目过多时清掉已过锁定期的记录
        if len(_fail_counter) > 1000:
            now = time.time()
            for stale in [k for k, (_, u) in _fail_counter.items() if u <= now]:
                _fail_counter.pop(stale, None)
        count, until = _fail_counter.get(ip, (0, 0.0))
        count += 1
        if count >= _MAX_FAILS:
            until = time.time() + _LOCK_SECONDS
            logger.warning("auth login locked for %s after %d fails", ip, count)
        _fail_counter[ip] = (count, until)


def _clear_login_fails(ip: str) -> None:
    """登录成功后清除该 IP 的失败计数。"""
    with _fail_lock:
        _fail_counter.pop(ip, None)


# ================================================================
# 端点
# ================================================================

class PasswordIn(BaseModel):
    password: str = Field(min_length=6, max_length=128)


class LoginIn(BaseModel):
    password: str = Field(min_length=1, max_length=128)


class ChangePasswordIn(BaseModel):
    old_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=6, max_length=128)


@router.get("/status")
def auth_status(request: Request) -> dict:
    """认证状态: 是否已设密码 + 当前请求是否已登录。"""
    token = request.cookies.get(COOKIE_NAME)
    return {
        "configured": auth.is_configured(),
        "authenticated": bool(token and auth.is_valid_session(token)),
    }


@router.post("/setup")
def setup_password(req: PasswordIn, request: Request) -> dict:
    """首次设置访问密码。仅限本机回环 + 同源请求(防公网/局域网抢占)。

    若已设置过密码, 返回 409(改密码走 /change-password)。
    """
    if is_cross_origin_request(request):
        raise HTTPException(status_code=403, detail="首次设置密码需要同源访问")
    # 关键: 首次设密码只允许服务器本机回环。局域网内任意主机都能访问
    # RFC1918 地址, 若允许内网设密码, 共享局域网中的其他设备可以抢先设置
    # 并把主人锁在外面。局域网/远程部署请先通过 SSH 端口转发从本机设置。
    direct_ip = request.client.host if request.client else ""
    client_ip = _client_ip(request)
    # 同时校验直连 peer 与解析后的客户端 IP: 局域网攻击者可伪造
    # X-Forwarded-For: 127.0.0.1, 只信任 _client_ip 会被绕过。
    if not (_is_loopback(direct_ip) and _is_loopback(client_ip)):
        logger.warning(
            "setup rejected from non-loopback ip: direct=%s client=%s", direct_ip, client_ip
        )
        raise HTTPException(
            status_code=403,
            detail="首次设置密码仅允许本机回环访问,请通过 SSH 端口转发/本地浏览器操作",
        )

    if auth.is_configured():
        raise HTTPException(status_code=409, detail="密码已设置,如需修改请登录后使用改密码功能")

    auth.set_password(req.password)
    logger.info("access password set up from %s", client_ip)
    return {"ok": True, "configured": True}


@router.post("/login")
def login(req: LoginIn, request: Request, response: Response) -> dict:
    """登录: 密码 → 会话 token(写 HttpOnly cookie)。含失败限流。"""
    ip = _rate_limit_key(request)
    limited = _login_rate_limited(ip)

    if not auth.is_configured():
        raise HTTPException(status_code=409, detail="尚未设置访问密码")

    token = auth.verify_and_create_session(req.password)
    if not token:
        if limited:
            raise HTTPException(status_code=429, detail=limited)
        _record_login_fail(ip)
        raise HTTPException(status_code=401, detail="密码错误")

    _clear_login_fails(ip)
    # HttpOnly: 防 XSS 窃取; SameSite=Lax: 防 CSRF; Path=/: 全站生效
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=_COOKIE_MAX_AGE,
        httponly=True,
        samesite="lax",
        path="/",
        secure=False,  # 自托管可能无 HTTPS, 不强制 secure(建议反代加 HTTPS)
    )
    return {"ok": True, "authenticated": True}


@router.post("/logout")
def logout(request: Request, response: Response) -> dict:
    """注销当前会话。"""
    token = request.cookies.get(COOKIE_NAME)
    if token:
        auth.revoke_session(token)
    response.delete_cookie(key=COOKIE_NAME, path="/")
    return {"ok": True}


@router.post("/change-password")
def change_password(req: ChangePasswordIn, request: Request) -> dict:
    """修改密码: 需验证旧密码, 成功后所有会话失效(含当前, 需重新登录)。"""
    token = request.cookies.get(COOKIE_NAME)
    if not (token and auth.is_valid_session(token)):
        raise HTTPException(status_code=401, detail="请先登录")

    if not auth.is_configured():
        raise HTTPException(status_code=409, detail="尚未设置访问密码")

    ip = _rate_limit_key(request)
    limited = _login_rate_limited(ip)

    # 验证旧密码; 即使限流窗口内也验证一次, 正确密码不应被共享代理键误锁
    new_token = auth.verify_and_create_session(req.old_password)
    if not new_token:
        if limited:
            raise HTTPException(status_code=429, detail=limited)
        _record_login_fail(ip)
        raise HTTPException(status_code=401, detail="旧密码错误")
    # 临时 token 用完即弃
    auth.revoke_session(new_token)
    _clear_login_fails(ip)

    # 改密码(set_password 会清空所有会话)
    auth.set_password(req.new_password)
    return {"ok": True, "message": "密码已修改, 请重新登录"}
