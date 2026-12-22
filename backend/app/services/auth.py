"""访问密码认证 — 单用户, 自托管场景。

设计:
  - 密码用 PBKDF2-HMAC-SHA256 哈希(标准库 hashlib, 无新依赖), 加随机 salt。
    即使 auth.json 泄露, 也无法逆向出明文密码。
  - 会话用随机 token(token_urlsafe), 内存 + 文件双存(支持多进程/重启不丢失)。
  - 存储: data/user_data/auth.json (chmod 0600), 仿 secrets_store 模式。

安全要点:
  - 首次设密码接口必须限制本机回环(见 auth router), 防黑客抢占域名抢先设密码。
  - 登录限流: 错5次锁5分钟(见 auth router 内存计数)。
  - 单密码, 不做多用户(避免重构全项目数据层)。
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import secrets as _secrets
import string
import threading
import time
from pathlib import Path
from typing import Literal

from app.services.fs_utils import atomic_write_text

logger = logging.getLogger(__name__)

# PBKDF2 参数(NIST 推荐, 单次校验 ~100ms, 兼顾安全与响应)
_PBKDF2_ITER = 200_000
_SALT_LEN = 16
_TOKEN_BYTES = 32

# 会话有效期: 30 天(自托管单用户, 长一点减少重登频率)
SESSION_TTL = 30 * 24 * 3600

_lock = threading.RLock()
# 内存中的有效会话: { token: expire_ts }。进程重启后从磁盘恢复。
_sessions: dict[str, float] = {}

# 「是否已设密码」缓存: 每个 /api/ 请求都要判定, auth_middleware 原先每次 read_text
# 磁盘 (阻塞事件循环)。此处缓存并在凭证修改及恢复时同步更新。
_configured_cache: bool | None = None


def _path() -> Path:
    from app.config import settings
    p = settings.data_dir / "user_data" / "auth.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _load() -> dict | None:
    """需持锁调用。缺文件返回空对象，损坏/不可读则禁止登录和首次配置。"""
    global _configured_cache
    try:
        p = _path()
        try:
            text = p.read_text(encoding="utf-8")
        except FileNotFoundError:
            if p.is_symlink():
                raise
            return {}
        data = json.loads(text)
        if not _valid_credentials(data):
            raise ValueError("访问凭证结构无效")
        return data
    except (OSError, ValueError) as exc:
        # 已存在但不可用的认证文件不能当成未设置密码，也不能自动覆盖。
        _configured_cache = True
        _sessions.clear()
        logger.warning("auth.json unavailable: %s", type(exc).__name__)
        return None


def _save(data: dict) -> None:
    p = _path()
    atomic_write_text(
        p, json.dumps(data, indent=2, ensure_ascii=False), mode=0o600,
    )


def _hash_password(password: str, salt: bytes | None = None) -> tuple[str, str]:
    """返回 (salt_hex, hash_hex)。salt 为 None 时生成新 salt。"""
    if salt is None:
        salt = os.urandom(_SALT_LEN)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _PBKDF2_ITER)
    return salt.hex(), dk.hex()


def _verify_password(password: str, salt_hex: str, hash_hex: str) -> bool:
    """恒定时间比较, 防时序攻击。"""
    try:
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
    except (TypeError, ValueError):
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _PBKDF2_ITER)
    return _secrets.compare_digest(actual, expected)


# ================================================================
# 密码管理
# ================================================================

def invalidate_runtime_caches() -> None:
    """auth.json 被外部写入后 (配置备份导入) 失效进程内缓存。

    密码判定缓存 + 会话内存态都基于旧文件; 导入覆盖后必须重读,
    否则新设备恢复的密码/会话在本进程内不可见。
    """
    _restore_sessions()


def is_configured() -> bool:
    """是否已设置访问密码 (带缓存)。

    热路径 (auth_middleware 每请求调用): 命中缓存则不碰磁盘, 不阻塞事件循环。
    首次读取 auth.json，修改及恢复时同步更新。文件不可用时仍要求认证。
    """
    global _configured_cache
    with _lock:
        if _configured_cache is None:
            d = _load()
            _configured_cache = d is None or bool(d.get("password_hash"))
        return _configured_cache


def set_password(password: str) -> None:
    """设置/修改访问密码。清空所有现有会话(强制重新登录)。"""
    if len(password) < 6:
        raise ValueError("密码至少 6 位")
    salt_hex, hash_hex = _hash_password(password)
    with _lock:
        if _load() is None:
            raise ValueError("访问凭证文件不可用")
        _set_password_locked(salt_hex, hash_hex)


def _set_password_locked(salt_hex: str, hash_hex: str) -> None:
    global _configured_cache
    _save({
        "password_hash": hash_hex,
        "password_salt": salt_hex,
        "updated_at": int(time.time()),
        "sessions": {},
    })
    _sessions.clear()  # 改密码 = 旧会话全部失效
    _configured_cache = True
    logger.info("access password set")


def _valid_hex(value: object, byte_length: int) -> bool:
    return (
        isinstance(value, str)
        and len(value) == byte_length * 2
        and all(char in string.hexdigits for char in value)
    )


def _valid_credentials(data: object) -> bool:
    return (
        isinstance(data, dict)
        and _valid_hex(data.get("password_hash"), hashlib.sha256().digest_size)
        and _valid_hex(data.get("password_salt"), _SALT_LEN)
    )


def restore_from_backup(data: dict) -> None:
    """校验并原子恢复认证文件，仅保留备份中的未过期会话。"""
    global _sessions, _configured_cache
    with _lock:
        if not _valid_credentials(data):
            raise ValueError("访问凭证结构无效")
        sessions = _active_sessions(data.get("sessions", {}), strict=True)
        _save({**data, "sessions": sessions})
        _sessions = sessions
        _configured_cache = True


def initialize_password(password: str) -> bool:
    """Only the first setup in this server process can initialize the password."""
    with _lock:
        data = _load()
        if data is None or data:
            return False
        set_password(password)
        return True


def bootstrap_from_env() -> bool:
    """首次初始化: 若环境变量 AUTH_PASSWORD 已配置且尚未设过密码, 则用它设密码。

    公网服务器部署场景: 避免每次都要 SSH 端口转发才能设首个密码。
    明文密码只在内存/配置中, 经 set_password() 哈希后写入 auth.json (chmod 0600)。
    一旦设置成功, 后续重启不再覆盖 (用户改密码走 UI, 不受环境变量影响)。

    Returns:
        True 表示本次用环境变量初始化了密码; False 表示无需初始化。
    """
    from app.config import _ENV_FILE, settings

    pwd = (settings.auth_password or "").strip()
    # Compose 会对 env_file 中未加单引号的 $VAR 做插值。Docker 部署时同时
    # 只读挂载原始 .env,首次初始化密码直接按 dotenv 语义读取,避免特殊字符被截断。
    if _ENV_FILE.is_file():
        from dotenv import dotenv_values

        raw_pwd = dotenv_values(_ENV_FILE, encoding="utf-8", interpolate=False).get("AUTH_PASSWORD")
        if isinstance(raw_pwd, str) and raw_pwd.strip():
            pwd = raw_pwd.strip()
    if not pwd:
        return False
    try:
        if not initialize_password(pwd):
            return False
        logger.info("access password bootstrapped from AUTH_PASSWORD env (one-time)")
        return True
    except ValueError as e:
        # 密码不合规 (< 6 位), 记日志但不阻断启动
        logger.warning("AUTH_PASSWORD bootstrap skipped: %s", e)
        return False


def verify_and_create_session(password: str) -> str | None:
    """验证密码, 成功则创建会话并返回 token, 失败返回 None。"""
    with _lock:
        d = _load()
    if not d:
        return None
    if not _verify_password(password, d.get("password_salt", ""), d["password_hash"]):
        return None
    token = _secrets.token_urlsafe(_TOKEN_BYTES)
    with _lock:
        current = _load()
        # PBKDF2 runs outside the lock, so recheck credentials before committing.
        if not _same_credentials(d, current):
            return None
        sessions = {**_sessions, token: time.time() + SESSION_TTL}
        _persist_sessions_locked(sessions, current)
    return token


def _same_credentials(previous: dict, current: dict | None) -> bool:
    return bool(current) and (
        previous["password_hash"], previous["password_salt"],
    ) == (current["password_hash"], current["password_salt"])


def change_password(
    token: str, old_password: str, new_password: str,
) -> Literal["ok", "invalid_session", "invalid_password", "not_configured"]:
    """验证当前会话和旧密码，在提交前再次核验，避免并发恢复或改密覆盖凭证。"""
    if len(new_password) < 6:
        raise ValueError("密码至少 6 位")
    with _lock:
        if not is_valid_session(token):
            return "invalid_session"
        data = _load()
        if data is None:
            return "invalid_session"
        if not data:
            return "not_configured"
    if not _verify_password(old_password, data["password_salt"], data["password_hash"]):
        return "invalid_password"
    salt_hex, hash_hex = _hash_password(new_password)
    with _lock:
        if not _same_credentials(data, _load()) or not is_valid_session(token):
            return "invalid_session"
        _set_password_locked(salt_hex, hash_hex)
        return "ok"


def revoke_session(token: str) -> None:
    """注销会话(登出)。"""
    with _lock:
        if token in _sessions:
            sessions = _sessions.copy()
            sessions.pop(token)
            _persist_sessions_locked(sessions)


def is_valid_session(token: str) -> bool:
    """检查会话是否有效(存在且未过期)。过期则清理。"""
    if not token:
        return False
    with _lock:
        expire = _sessions.get(token)
        if expire is None:
            return False
        if expire <= time.time():
            sessions = _sessions.copy()
            sessions.pop(token)
            _persist_sessions_locked(sessions)
            return False
        return True


def _persist_sessions_locked(sessions: dict[str, float], data: dict | None = None) -> None:
    """先写入会话快照，成功后更新内存(需持锁调用)。"""
    global _sessions
    if data is None:
        data = _load()
        if data is None:
            return
    if not data:
        # 文件已不存在，不能以会话快照重新创建无密码的凭证文件。
        _sessions.clear()
        return
    _save({**data, "sessions": sessions})
    _sessions = sessions


def _finite_expiry(expire: object) -> bool:
    if type(expire) not in (int, float):
        return False
    try:
        return math.isfinite(expire)
    except OverflowError:
        return False


def _active_sessions(saved: object, *, strict: bool = False) -> dict[str, float]:
    if not isinstance(saved, dict):
        if strict:
            raise ValueError("访问凭证会话结构无效")
        return {}
    now = time.time()
    active = {}
    for token, expire in saved.items():
        if not isinstance(token, str) or not token or not _finite_expiry(expire):
            if strict:
                raise ValueError("访问凭证会话结构无效")
            continue
        if expire > now:
            active[token] = expire
    return active


def _restore_sessions() -> None:
    """启动时从 auth.json 恢复未过期会话(支持进程重启不丢登录态)。"""
    global _sessions, _configured_cache
    with _lock:
        d = _load()
        if d is None:
            return
        saved = d.get("sessions", {})
        _sessions = _active_sessions(saved)
        _configured_cache = bool(d.get("password_hash"))
        if _sessions != saved:
            # 有过期会话被清理, 落盘一次
            _persist_sessions_locked(_sessions, d)


# 模块加载时恢复会话
try:
    _restore_sessions()
except Exception as e:  # noqa: BLE001
    logger.warning("restore sessions failed: %s", type(e).__name__)
