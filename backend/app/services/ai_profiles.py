"""Named AI configurations. Flat credentials remain the active compatibility view."""
from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit
from uuid import uuid4

from app import secrets_store
from app.config import settings
from app.services import ai_provider as ai

_PROFILES = "ai_profiles"
_ACTIVE = "ai_profile_active"
_PRIMARY = "ai_profile_primary"
_MAIN = "main"


class ProfileNotFoundError(ValueError):
    pass


def _defaults() -> dict:
    return {
        "ai_provider": ai.OPENAI_COMPAT_PROVIDER,
        "ai_protocol": ai.CHAT_COMPLETIONS_PROTOCOL,
        "ai_base_url": "", "ai_api_key": "", "ai_model": "",
        "ai_reasoning_effort": ai.OPENAI_DEFAULT_REASONING_EFFORT,
        "ai_codex_model": ai.normalize_codex_model(""),
        "ai_codex_command": "codex", "ai_codex_reasoning_effort": "",
        "ai_user_agent": "", "ai_max_output_tokens": settings.ai_max_output_tokens,
        "ai_context_window": settings.ai_context_window, "ai_round_checkpoint": settings.ai_round_checkpoint,
    }


def _active_values(store: dict) -> dict:
    config = {key: store.get(key, getattr(settings, key, default)) for key, default in _defaults().items()}
    if _ACTIVE not in store:
        for key in ("ai_api_key", "ai_provider", "ai_base_url", "ai_model", "ai_protocol", "ai_codex_command",
                    "ai_codex_reasoning_effort", "ai_user_agent"):
            config[key] = config[key] or getattr(settings, key)
    if config["ai_provider"] == ai.CODEX_CLI_PROVIDER and "ai_codex_model" not in store:
        config["ai_codex_model"] = ai.normalize_codex_model(config["ai_model"])
    return config


@dataclass
class ProfileBook:
    profiles: dict[str, dict]
    active: str
    primary: str

    def get(self, profile_id: str) -> dict:
        if profile_id not in self.profiles:
            raise ProfileNotFoundError("找不到该 AI 配置")
        return self.profiles[profile_id]

    def public(self) -> dict:
        rows = []
        for profile_id, profile in self.profiles.items():
            values = profile["config"]
            key = str(values["ai_api_key"] or "")
            row = {field.removeprefix("ai_"): value for field, value in values.items() if field != "ai_api_key"}
            if values["ai_provider"] == ai.CODEX_CLI_PROVIDER:
                row["model"] = values["ai_codex_model"]
                row["protocol"] = ai.CHAT_COMPLETIONS_PROTOCOL
            rows.append({**row, "id": profile_id, "name": profile["name"],
                         "has_api_key": bool(key), "api_key_masked": secrets_store.mask(key)})
        return {"active_id": self.active, "primary_id": self.primary, "profiles": rows}


def _book(store: dict) -> ProfileBook:
    stored_profiles = store.get(_PROFILES)
    profiles = {}
    if isinstance(stored_profiles, dict):
        for profile_id, profile in stored_profiles.items():
            if isinstance(profile, dict) and isinstance(profile.get("config"), dict):
                values = profile["config"]
                profiles[profile_id] = {"name": str(profile.get("name") or profile_id),
                                        "config": {key: values.get(key, default) for key, default in _defaults().items()}}
    if not profiles:
        profiles[_MAIN] = {"name": "主配置", "config": _active_values(store)}
    primary = store.get(_PRIMARY)
    if not isinstance(primary, str) or primary not in profiles:
        primary = next(iter(profiles))
    active = store.get(_ACTIVE)
    if not isinstance(active, str) or active not in profiles:
        active = primary
    # Honor flat-field edits and imports from legacy backups, including for an
    # already-active profile. Capture them before switching to another profile.
    profiles[active]["config"] = _active_values(store)
    return ProfileBook(profiles, active, primary)


def _change(operation) -> dict:
    def transaction(store: dict) -> None:
        book = _book(store)
        operation(book)
        store.update({_PROFILES: book.profiles, _ACTIVE: book.active, _PRIMARY: book.primary})
        store.update(book.get(book.active)["config"])

    return _book(secrets_store.update(transaction)).public()


def list_profiles() -> dict:
    return _book(secrets_store.load()).public()


def _origin(url: str | None) -> tuple[str, str, int] | None:
    if not isinstance(url, str):
        return None
    try:
        parsed = urlsplit(url.strip())
        if parsed.scheme in {"http", "https"} and parsed.hostname and not parsed.username and not parsed.password:
            return parsed.scheme, parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        return None
    return None


def profile_key(profile_id: str | None, base_url: str) -> str:
    if profile_id == "":
        return ""
    book = _book(secrets_store.load())
    config = book.get(profile_id or book.active)["config"]
    origin = _origin(base_url)
    return str(config["ai_api_key"] or "") if origin and origin == _origin(config["ai_base_url"]) else ""


def save_profile(name: str, updates: dict, profile_id: str | None = None) -> dict:
    name = name.strip()
    if not name:
        raise ValueError("请填写 AI 配置名称")
    base = updates.get("ai_base_url")
    if base and not _origin(base):
        raise ValueError("API 地址必须是有效的 HTTP 或 HTTPS 地址")

    def save(book: ProfileBook) -> None:
        if any(profile["name"].casefold() == name.casefold() for key, profile in book.profiles.items() if key != profile_id):
            raise ValueError("已有同名 AI 配置")
        config = book.get(profile_id)["config"].copy() if profile_id else _defaults()
        if base is not None and _origin(base) != _origin(config["ai_base_url"]) and "ai_api_key" not in updates:
            config["ai_api_key"] = ""
        config.update(updates)
        book.profiles[profile_id or uuid4().hex] = {"name": name, "config": config}

    return _change(save)


def activate(profile_id: str) -> dict:
    def switch(book: ProfileBook) -> None:
        config = book.get(profile_id)["config"]
        if config["ai_provider"] != ai.CODEX_CLI_PROVIDER and not all(
            config[key] for key in ("ai_api_key", "ai_base_url", "ai_model")
        ):
            raise ValueError("请先填写该配置的 API 地址、模型和密钥")
        book.active = profile_id

    return _change(switch)


def make_primary(profile_id: str) -> dict:
    def set_primary(book: ProfileBook) -> None:
        book.get(profile_id)
        book.primary = profile_id

    return _change(set_primary)


def remove(profile_id: str) -> dict:
    def delete(book: ProfileBook) -> None:
        book.get(profile_id)
        if book.primary == profile_id:
            raise ValueError("请先选择其他配置作为主配置，再删除此配置")
        del book.profiles[profile_id]
        if book.active == profile_id:
            book.active = book.primary

    return _change(delete)


def reset_active() -> None:
    def reset(book: ProfileBook) -> None:
        profile = book.get(book.active)
        config = _defaults()
        for field in ("ai_user_agent", "ai_round_checkpoint"):
            config[field] = profile["config"][field]
        profile["config"] = config

    _change(reset)


def patch_active(updates: dict) -> dict:
    def save(book: ProfileBook) -> None:
        config = book.get(book.active)["config"]
        address_changed = (
            "ai_base_url" in updates and _origin(updates["ai_base_url"]) != _origin(config["ai_base_url"])
        )
        if address_changed and "ai_api_key" not in updates and config["ai_api_key"]:
            raise ValueError("更换 API 主机时请填写该服务商的 API Key")
        config.update(updates)

    return _change(save)
